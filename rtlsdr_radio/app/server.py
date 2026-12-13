"""RTL-SDR Radio: tune RTL-SDR dongles from the URL and stream the audio.

    /<MHz>                 MP3 stream for speakers and players (Cast, Echo,
                           Music Assistant, VLC, ...);
                           browsers get the web player instead
    /<MHz>.mp3             always the MP3 stream
    /<MHz>/stream.mp3      always the MP3 stream
    /<MHz>.m3u             playlist with the stream URL
    /<mode>/<MHz>[.mp3]    the same with the demodulation in the path,
                           e.g. /am/118.3, /fm/162.55.mp3, /wfm/100.1
    /station/<name>        stream a preset from the "stations" option
    /playlist.m3u          playlist of all presets
    /api/status            JSON status

Each dongle plays one frequency at a time. Listeners on the same frequency
share a stream. A new frequency goes to a free dongle; when every dongle is
busy, the one with the fewest listeners is retuned. A dongle stops shortly
after its last listener leaves.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import signal
import ssl
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from aiohttp import web

from device import resolve_devices

OPTIONS_FILE = Path(os.environ.get("OPTIONS_FILE", "/data/options.json"))
DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))
WEB_DIR = Path(__file__).with_name("web")
PORT = int(os.environ.get("PORT", "8443"))
HTTP_PORT = int(os.environ.get("HTTP_PORT", "8180"))
RTL_FM = os.environ.get("RTL_FM", "rtl_fm")
FFMPEG = os.environ.get("FFMPEG", "ffmpeg")

# Supported tuning range of common R820T/R828D dongles, in MHz.
MIN_MHZ, MAX_MHZ = 24.0, 1766.0
CHUNK = 4096
IDLE_STOP_SECONDS = 2  # short grace so a page reload doesn't drop the tuner
FREQ = r"[0-9]+(?:\.[0-9]+)?"
ICY_METAINT = 16000

# mode -> (rtl_fm -M value, rtl_fm sample rate, audio output rate)
MODES = {
    "wfm": ("wbfm", 200_000, 48_000),
    "fm": ("fm", 24_000, 24_000),
    "am": ("am", 24_000, 24_000),
    "usb": ("usb", 12_000, 12_000),
    "lsb": ("lsb", 12_000, 12_000),
}

_LOGGER = logging.getLogger("rtlsdr_radio")


def load_options() -> dict:
    options = {
        "devices": [],
        "modulation": "wfm",
        "gain": "auto",
        "ppm": 0,
        "squelch": 0,
        "bitrate": 128,
        "stations": [],
        "ssl": True,
        "certfile": "fullchain.pem",
        "keyfile": "privkey.pem",
        "log_level": "info",
    }
    if OPTIONS_FILE.exists():
        options.update(json.loads(OPTIONS_FILE.read_text()))
    # Version 0.1.0 had a single "device" option.
    if options.get("device") and not options.get("devices"):
        options["devices"] = [options["device"]]
    return options


def slugify(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


@dataclass(frozen=True)
class Tuning:
    mhz: float
    mode: str

    @property
    def hz(self) -> int:
        return int(round(self.mhz * 1_000_000))

    def label(self) -> str:
        return f"{self.mhz:g} MHz {self.mode.upper()}"


class Tuner:
    """One dongle: one rtl_fm | ffmpeg pipeline shared by all its listeners."""

    def __init__(self, options: dict, device_index: str, label: str) -> None:
        self.options = options
        self.device_index = device_index
        self.label = label
        self.tuning: Tuning | None = None
        self.started_at = 0.0
        self.listeners: set[asyncio.Queue] = set()
        self.error: str | None = None
        self._procs: list[asyncio.subprocess.Process] = []
        self._pump: asyncio.Task | None = None
        self._idle: asyncio.Task | None = None
        self._lock = asyncio.Lock()

    def _commands(self, tuning: Tuning) -> tuple[list[str], list[str]]:
        mode, sample_rate, out_rate = MODES[tuning.mode]
        rtl = [RTL_FM, "-d", self.device_index, "-f", str(tuning.hz),
               "-M", mode, "-s", str(sample_rate), "-r", str(out_rate)]
        gain = str(self.options.get("gain", "auto")).strip().lower()
        if gain not in ("", "auto"):
            rtl += ["-g", gain]
        if int(self.options.get("ppm", 0)):
            rtl += ["-p", str(int(self.options["ppm"]))]
        if int(self.options.get("squelch", 0)) and tuning.mode != "wfm":
            rtl += ["-l", str(int(self.options["squelch"]))]
        if tuning.mode == "wfm":
            rtl += ["-E", "deemp"]
        rtl.append("-")
        ffmpeg = [FFMPEG, "-hide_banner", "-loglevel", "error",
                  "-f", "s16le", "-ar", str(out_rate), "-ac", "1", "-i", "pipe:0",
                  # Speakers such as Cast and Echo expect 44.1/48 kHz stereo-capable MP3.
                  "-ar", "44100", "-ac", "2",
                  "-f", "mp3", "-b:a", f"{int(self.options.get('bitrate', 128))}k",
                  "-flush_packets", "1", "pipe:1"]
        return rtl, ffmpeg

    @property
    def running(self) -> bool:
        return bool(self._procs) and all(p.returncode is None for p in self._procs)

    @property
    def free(self) -> bool:
        return not self.listeners

    async def subscribe(self, tuning: Tuning) -> asyncio.Queue:
        async with self._lock:
            if self._idle:
                self._idle.cancel()
                self._idle = None
            if tuning != self.tuning or not self.running:
                await self._stop()
                await self._start(tuning)
            queue: asyncio.Queue = asyncio.Queue(maxsize=128)
            self.listeners.add(queue)
            return queue

    async def unsubscribe(self, queue: asyncio.Queue) -> None:
        self.listeners.discard(queue)
        if not self.listeners and self.running and not self._idle:
            self._idle = asyncio.create_task(self._stop_when_idle())

    async def _start(self, tuning: Tuning) -> None:
        rtl_cmd, ffmpeg_cmd = self._commands(tuning)
        _LOGGER.info("%s: tuning to %s", self.label, tuning.label())
        _LOGGER.debug("rtl_fm: %s", " ".join(rtl_cmd))
        read_fd, write_fd = os.pipe()
        try:
            rtl = await asyncio.create_subprocess_exec(
                *rtl_cmd, stdout=write_fd, stderr=asyncio.subprocess.PIPE)
            ffmpeg = await asyncio.create_subprocess_exec(
                *ffmpeg_cmd, stdin=read_fd, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE)
        finally:
            os.close(read_fd)
            os.close(write_fd)
        self._procs = [rtl, ffmpeg]
        self.tuning = tuning
        self.started_at = time.monotonic()
        self.error = None
        asyncio.create_task(self._log_stderr("rtl_fm", rtl))
        asyncio.create_task(self._log_stderr("ffmpeg", ffmpeg))
        self._pump = asyncio.create_task(self._pump_audio(ffmpeg))

    async def _log_stderr(self, name: str, proc: asyncio.subprocess.Process) -> None:
        assert proc.stderr
        async for raw in proc.stderr:
            line = raw.decode(errors="replace").rstrip()
            if not line:
                continue
            lowered = line.lower()
            if proc not in self._procs:  # output from a pipeline being stopped
                _LOGGER.debug("%s %s: %s", self.label, name, line)
            elif any(word in lowered for word in ("error", "failed", "no supported", "no matching")):
                self.error = line
                _LOGGER.error("%s %s: %s", self.label, name, line)
            else:
                _LOGGER.debug("%s %s: %s", self.label, name, line)

    async def _pump_audio(self, ffmpeg: asyncio.subprocess.Process) -> None:
        assert ffmpeg.stdout
        while True:
            chunk = await ffmpeg.stdout.read(CHUNK)
            if not chunk:
                break
            for queue in list(self.listeners):
                if queue.full():  # slow client: drop its oldest audio
                    with contextlib.suppress(asyncio.QueueEmpty):
                        queue.get_nowait()
                queue.put_nowait(chunk)
        # Pipeline ended (retuned, stopped or crashed): end every stream on it.
        for queue in list(self.listeners):
            with contextlib.suppress(asyncio.QueueFull):
                queue.put_nowait(None)
            self.listeners.discard(queue)

    async def _stop_when_idle(self) -> None:
        await asyncio.sleep(IDLE_STOP_SECONDS)
        async with self._lock:
            if not self.listeners:
                _LOGGER.info("%s: no listeners, stopping", self.label)
                await self._stop()
            self._idle = None

    async def _stop(self) -> None:
        procs, self._procs = self._procs, []
        for proc in procs:
            if proc.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    proc.terminate()
        for proc in procs:
            try:
                await asyncio.wait_for(proc.wait(), 3)
            except asyncio.TimeoutError:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
                await proc.wait()
        if self._pump:
            with contextlib.suppress(asyncio.CancelledError):
                await self._pump
            self._pump = None
        self.tuning = None

    async def close(self) -> None:
        async with self._lock:
            await self._stop()

    def status(self) -> dict:
        return {
            "device": self.label,
            "device_index": self.device_index,
            "tuned": self.running,
            "frequency_mhz": self.tuning.mhz if self.tuning and self.running else None,
            "mode": self.tuning.mode if self.tuning and self.running else None,
            "listeners": len(self.listeners),
            "error": self.error,
        }


class TunerPool:
    """Picks which dongle serves a frequency."""

    def __init__(self, tuners: list[Tuner]) -> None:
        self.tuners = tuners
        self._lock = asyncio.Lock()

    def _pick(self, tuning: Tuning) -> Tuner:
        # 1. A dongle already playing this frequency: share it.
        for tuner in self.tuners:
            if tuner.running and tuner.tuning == tuning:
                return tuner
        # 2. A free dongle, preferring one that's fully stopped.
        free = [t for t in self.tuners if t.free]
        if free:
            return min(free, key=lambda t: (t.running, t.started_at))
        # 3. Every dongle is busy: retune the one with the fewest listeners
        #    (oldest broadcast on a tie). Its listeners' streams end.
        return min(self.tuners, key=lambda t: (len(t.listeners), t.started_at))

    async def subscribe(self, tuning: Tuning) -> tuple[Tuner, asyncio.Queue]:
        async with self._lock:
            tuner = self._pick(tuning)
            return tuner, await tuner.subscribe(tuning)

    async def close(self) -> None:
        for tuner in self.tuners:
            await tuner.close()

    def status(self) -> list[dict]:
        return [t.status() for t in self.tuners]


def validate(mhz: float, mode: str) -> Tuning:
    if not MIN_MHZ <= mhz <= MAX_MHZ:
        raise web.HTTPBadRequest(
            text=f"{mhz:g} MHz is outside the RTL-SDR range ({MIN_MHZ:g}-{MAX_MHZ:g} MHz)")
    if mode not in MODES:
        raise web.HTTPBadRequest(text=f"Unknown mode {mode!r}. Use one of: {', '.join(MODES)}")
    return Tuning(round(mhz, 6), mode)


def icy_block(title: str) -> bytes:
    """An ICY metadata block: a length byte (in 16-byte units) then padded text."""
    text = f"StreamTitle='{title.replace(chr(39), '')}';".encode()[:255 * 16]
    blocks = -(-len(text) // 16)
    return bytes([blocks]) + text.ljust(blocks * 16, b"\0")


def wants_html(request: web.Request) -> bool:
    """Browsers ask for text/html; speakers and media players don't."""
    return "text/html" in request.headers.get("Accept", "")


def build_app(pool: TunerPool, options: dict) -> web.Application:
    default_mode = options.get("modulation", "wfm")
    if default_mode not in MODES:
        default_mode = "wfm"
    stations = {}
    for station in options.get("stations") or []:
        try:
            name = str(station["name"])
            stations[slugify(name)] = (name, validate(
                float(station["frequency"]), str(station.get("mode") or default_mode).lower()))
        except (KeyError, ValueError, web.HTTPException) as err:
            _LOGGER.warning("Skipping station %r: %s", station, getattr(err, "text", err))
    player_html = (WEB_DIR / "player.html").read_text()

    def tuning_from(request: web.Request) -> Tuning:
        mode = request.match_info.get("mode") or request.query.get("mode", default_mode)
        return validate(float(request.match_info["freq"]), mode.lower())

    def base_url(request: web.Request) -> str:
        return f"{request.scheme}://{request.host}"

    def stream_url(request: web.Request, tuning: Tuning) -> str:
        return f"{base_url(request)}/{tuning.mode}/{tuning.mhz:g}.mp3"

    async def stream_audio(request: web.Request, tuning: Tuning, title: str) -> web.StreamResponse:
        headers = {
            "Content-Type": "audio/mpeg",
            "Cache-Control": "no-cache, no-store",
            "Access-Control-Allow-Origin": "*",
            "icy-name": title,
            "icy-description": f"RTL-SDR {tuning.label()}",
            "icy-br": str(int(options.get("bitrate", 128))),
            "X-Tuned-Frequency": f"{tuning.mhz:g}",
        }
        # Music Assistant and most radio players ask for ICY metadata, which
        # lets them show the station name as the "now playing" title.
        metaint = ICY_METAINT if request.headers.get("Icy-MetaData") == "1" else 0
        if metaint:
            headers["icy-metaint"] = str(metaint)
        if request.method == "HEAD":  # players probing the content type
            return web.Response(headers=headers)
        tuner, queue = await pool.subscribe(tuning)
        response = web.StreamResponse(headers=headers)
        meta = icy_block(f"{title} ({tuning.label()})" if title != tuning.label() else title)
        until_meta = metaint
        try:
            await response.prepare(request)
            while True:
                chunk = await queue.get()
                if chunk is None:
                    break
                if not metaint:
                    await response.write(chunk)
                    continue
                while chunk:
                    part, chunk = chunk[:until_meta], chunk[until_meta:]
                    await response.write(part)
                    until_meta -= len(part)
                    if until_meta == 0:
                        await response.write(meta)
                        until_meta = metaint
        except (ConnectionResetError, asyncio.CancelledError):
            pass
        finally:
            await tuner.unsubscribe(queue)
        return response

    def playlist(entries: list[tuple[str, str]]) -> web.Response:
        lines = ["#EXTM3U"]
        for title, url in entries:
            lines += [f"#EXTINF:-1,{title}", url]
        return web.Response(text="\n".join(lines) + "\n", content_type="audio/x-mpegurl")

    async def index(request: web.Request) -> web.Response:
        return web.Response(text=player_html, content_type="text/html")

    async def frequency(request: web.Request) -> web.StreamResponse:
        tuning = tuning_from(request)
        if wants_html(request):
            return web.Response(text=player_html, content_type="text/html")
        return await stream_audio(request, tuning, tuning.label())

    async def frequency_stream(request: web.Request) -> web.StreamResponse:
        tuning = tuning_from(request)
        return await stream_audio(request, tuning, tuning.label())

    async def frequency_m3u(request: web.Request) -> web.Response:
        tuning = tuning_from(request)
        return playlist([(tuning.label(), stream_url(request, tuning))])

    async def station(request: web.Request) -> web.StreamResponse:
        slug = slugify(request.match_info["name"].removesuffix(".mp3"))
        if slug not in stations:
            raise web.HTTPNotFound(text=f"No station named {request.match_info['name']!r}")
        name, tuning = stations[slug]
        return await stream_audio(request, tuning, name)

    async def stations_m3u(request: web.Request) -> web.Response:
        return playlist([(name, f"{base_url(request)}/station/{slug}.mp3")
                         for slug, (name, _) in stations.items()])

    async def status(request: web.Request) -> web.Response:
        return web.json_response({
            "tuners": pool.status(),
            "default_mode": default_mode,
            "modes": list(MODES),
            "range_mhz": [MIN_MHZ, MAX_MHZ],
            "stations": [{"name": name, "slug": slug, "frequency_mhz": t.mhz, "mode": t.mode}
                         for slug, (name, t) in stations.items()],
        })

    app = web.Application()
    app.router.add_get("/", index)
    app.router.add_get("/api/status", status)
    app.router.add_get("/playlist.m3u", stations_m3u)
    app.router.add_get("/station/{name}", station)
    app.router.add_get(rf"/{{freq:{FREQ}}}", frequency)
    app.router.add_get(rf"/{{freq:{FREQ}}}/", frequency)
    app.router.add_get(rf"/{{freq:{FREQ}}}.mp3", frequency_stream)
    app.router.add_get(rf"/{{freq:{FREQ}}}/stream.mp3", frequency_stream)
    app.router.add_get(rf"/{{freq:{FREQ}}}.m3u", frequency_m3u)
    # Mode in the path, e.g. /am/118.3 or /fm/162.55.mp3: easiest for players
    # such as Music Assistant that keep a URL but may drop the query string.
    mode_re = "|".join(MODES)
    app.router.add_get(rf"/{{mode:{mode_re}}}/{{freq:{FREQ}}}", frequency)
    app.router.add_get(rf"/{{mode:{mode_re}}}/{{freq:{FREQ}}}/", frequency)
    app.router.add_get(rf"/{{mode:{mode_re}}}/{{freq:{FREQ}}}.mp3", frequency_stream)
    app.router.add_get(rf"/{{mode:{mode_re}}}/{{freq:{FREQ}}}.m3u", frequency_m3u)

    async def on_shutdown(_app: web.Application) -> None:
        await pool.close()

    app.on_shutdown.append(on_shutdown)
    return app


def ssl_context(options: dict) -> ssl.SSLContext | None:
    if not options.get("ssl", True):
        return None
    cert = Path("/ssl") / options.get("certfile", "fullchain.pem")
    key = Path("/ssl") / options.get("keyfile", "privkey.pem")
    if not (cert.is_file() and key.is_file()):
        cert, key = DATA_DIR / "selfsigned.crt", DATA_DIR / "selfsigned.key"
        if not (cert.is_file() and key.is_file()):
            _LOGGER.warning("No certificate in /ssl, creating a self-signed one. "
                            "Cast and Echo won't accept it; use the HTTP port for them.")
            subprocess.run(
                ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                 "-days", "3650", "-subj", "/CN=rtlsdr-radio",
                 "-keyout", str(key), "-out", str(cert)],
                check=True, capture_output=True)
        else:
            _LOGGER.warning("No certificate in /ssl, using the self-signed one")
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.load_cert_chain(cert, key)
    return context


async def main() -> None:
    options = load_options()
    logging.basicConfig(
        level=str(options.get("log_level", "info")).upper(),
        format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    devices = resolve_devices([str(d) for d in options.get("devices") or []])
    pool = TunerPool([Tuner(options, index, label) for index, label in devices])
    _LOGGER.info("Using %d dongle(s): %s", len(devices), ", ".join(l for _, l in devices))
    app = build_app(pool, options)
    context = ssl_context(options)

    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", PORT, ssl_context=context).start()
    _LOGGER.info("Web player: %s://<home-assistant>:%d/<MHz>, e.g. /100.1",
                 "https" if context else "http", PORT)
    if context and HTTP_PORT:
        await web.TCPSite(runner, "0.0.0.0", HTTP_PORT).start()
        _LOGGER.info("Plain HTTP for speakers: http://<home-assistant>:%d/<MHz>.mp3", HTTP_PORT)

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    await stop.wait()
    await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
