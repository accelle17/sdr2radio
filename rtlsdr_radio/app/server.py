"""RTL-SDR Radio: tune an RTL-SDR dongle from the URL and stream audio to the browser.

    https://<homeassistant>:<port>/<MHz>              player page
    https://<homeassistant>:<port>/<MHz>/stream.mp3   raw MP3 stream
    https://<homeassistant>:<port>/api/status         JSON status
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import signal
import ssl
import subprocess
from dataclasses import dataclass
from pathlib import Path

from aiohttp import web

from device import resolve_device

OPTIONS_FILE = Path(os.environ.get("OPTIONS_FILE", "/data/options.json"))
DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))
WEB_DIR = Path(__file__).with_name("web")
PORT = int(os.environ.get("PORT", "8443"))
RTL_FM = os.environ.get("RTL_FM", "rtl_fm")
FFMPEG = os.environ.get("FFMPEG", "ffmpeg")

# Supported tuning range of common R820T/R828D dongles, in MHz.
MIN_MHZ, MAX_MHZ = 24.0, 1766.0
CHUNK = 4096
IDLE_STOP_SECONDS = 2  # short grace so a page reload doesn't drop the tuner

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
    defaults = {
        "device": "",
        "modulation": "wfm",
        "gain": "auto",
        "ppm": 0,
        "squelch": 0,
        "bitrate": 128,
        "ssl": True,
        "certfile": "fullchain.pem",
        "keyfile": "privkey.pem",
        "log_level": "info",
    }
    if OPTIONS_FILE.exists():
        defaults.update(json.loads(OPTIONS_FILE.read_text()))
    return defaults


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
    """Owns the single dongle: one rtl_fm | ffmpeg pipeline shared by all listeners."""

    def __init__(self, options: dict, device_index: str) -> None:
        self.options = options
        self.device_index = device_index
        self.tuning: Tuning | None = None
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
                  "-f", "mp3", "-b:a", f"{int(self.options.get('bitrate', 128))}k",
                  "-flush_packets", "1", "pipe:1"]
        return rtl, ffmpeg

    async def subscribe(self, tuning: Tuning) -> asyncio.Queue:
        async with self._lock:
            if self._idle:
                self._idle.cancel()
                self._idle = None
            if tuning != self.tuning or not self._running():
                await self._stop()
                await self._start(tuning)
            queue: asyncio.Queue = asyncio.Queue(maxsize=128)
            self.listeners.add(queue)
            return queue

    async def unsubscribe(self, queue: asyncio.Queue) -> None:
        self.listeners.discard(queue)
        if not self.listeners and self._running() and not self._idle:
            self._idle = asyncio.create_task(self._stop_when_idle())

    def _running(self) -> bool:
        return bool(self._procs) and all(p.returncode is None for p in self._procs)

    async def _start(self, tuning: Tuning) -> None:
        rtl_cmd, ffmpeg_cmd = self._commands(tuning)
        _LOGGER.info("Tuning to %s", tuning.label())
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
            if any(word in lowered for word in ("error", "failed", "no supported", "no matching")):
                self.error = line
                _LOGGER.error("%s: %s", name, line)
            else:
                _LOGGER.debug("%s: %s", name, line)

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
        # Pipeline ended (tuner retuned, stopped or crashed): end every stream.
        for queue in list(self.listeners):
            with contextlib.suppress(asyncio.QueueFull):
                queue.put_nowait(None)
        if self.tuning and self._procs and self._procs[1] is ffmpeg:
            _LOGGER.info("Stream for %s ended", self.tuning.label())

    async def _stop_when_idle(self) -> None:
        await asyncio.sleep(IDLE_STOP_SECONDS)
        async with self._lock:
            if not self.listeners:
                _LOGGER.info("No listeners, releasing the tuner")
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
            "tuned": self._running(),
            "frequency_mhz": self.tuning.mhz if self.tuning else None,
            "mode": self.tuning.mode if self.tuning else None,
            "listeners": len(self.listeners),
            "device_index": self.device_index,
            "error": self.error,
        }


def parse_tuning(request: web.Request, default_mode: str) -> Tuning:
    raw = request.match_info["freq"]
    try:
        mhz = float(raw)
    except ValueError:
        raise web.HTTPNotFound(text=f"{raw!r} is not a frequency in MHz") from None
    if not MIN_MHZ <= mhz <= MAX_MHZ:
        raise web.HTTPBadRequest(
            text=f"{mhz:g} MHz is outside the RTL-SDR range ({MIN_MHZ:g}-{MAX_MHZ:g} MHz)")
    mode = request.query.get("mode", default_mode).lower()
    if mode not in MODES:
        raise web.HTTPBadRequest(text=f"Unknown mode {mode!r}. Use one of: {', '.join(MODES)}")
    return Tuning(round(mhz, 6), mode)


def build_app(tuner: Tuner, options: dict) -> web.Application:
    default_mode = options.get("modulation", "wfm")
    if default_mode not in MODES:
        default_mode = "wfm"
    player_html = (WEB_DIR / "player.html").read_text()

    async def index(request: web.Request) -> web.Response:
        return web.Response(text=player_html, content_type="text/html")

    async def player(request: web.Request) -> web.Response:
        parse_tuning(request, default_mode)  # validate before serving the page
        return web.Response(text=player_html, content_type="text/html")

    async def stream(request: web.Request) -> web.StreamResponse:
        tuning = parse_tuning(request, default_mode)
        queue = await tuner.subscribe(tuning)
        response = web.StreamResponse(headers={
            "Content-Type": "audio/mpeg",
            "Cache-Control": "no-cache, no-store",
            "X-Tuned-Frequency": f"{tuning.mhz:g}",
        })
        try:
            await response.prepare(request)
            while True:
                chunk = await queue.get()
                if chunk is None:
                    break
                await response.write(chunk)
        except (ConnectionResetError, asyncio.CancelledError):
            pass
        finally:
            await tuner.unsubscribe(queue)
        return response

    async def status(request: web.Request) -> web.Response:
        return web.json_response({**tuner.status(), "default_mode": default_mode,
                                  "modes": list(MODES), "range_mhz": [MIN_MHZ, MAX_MHZ]})

    app = web.Application()
    app.router.add_get("/", index)
    app.router.add_get("/api/status", status)
    app.router.add_get(r"/{freq:[0-9]+(?:\.[0-9]+)?}", player)
    app.router.add_get(r"/{freq:[0-9]+(?:\.[0-9]+)?}/", player)
    app.router.add_get(r"/{freq:[0-9]+(?:\.[0-9]+)?}/stream.mp3", stream)

    async def on_shutdown(_app: web.Application) -> None:
        await tuner.close()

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
            _LOGGER.warning("No certificate in /ssl, creating a self-signed one")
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
    device_index = resolve_device(str(options.get("device", "")))
    tuner = Tuner(options, device_index)
    app = build_app(tuner, options)
    context = ssl_context(options)

    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", PORT, ssl_context=context).start()
    scheme = "https" if context else "http"
    _LOGGER.info("Listening on %s://0.0.0.0:%d/<frequency in MHz>, e.g. /100.1", scheme, PORT)

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    await stop.wait()
    await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
