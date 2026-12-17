"""RTL-SDR Radio: tune RTL-SDR dongles from the URL and stream the audio.

    /<MHz>                 MP3 stream for speakers and players (Cast, Echo,
                           Music Assistant, VLC, ...);
                           browsers get the web player instead
    /<MHz>.mp3             always the MP3 stream
    /<MHz>/stream.mp3      always the MP3 stream
    /<MHz>.m3u, /<MHz>.pls playlists with the stream URL
    /<mode>/<MHz>[.mp3]    the same with the demodulation in the path,
                           e.g. /am/118.3, /fm/162.55.mp3, /wfm/100.1
    /station/<name>[.mp3|.m3u|.pls]
                           a preset (built-in pack or the "stations" option)
    /playlist.m3u, /playlist.pls
                           playlists of all presets
    /api/stations.json     presets in Radio Browser's station format
    /api/homeassistant/script.yaml
                           Home Assistant scripts to play presets via Music Assistant or Cast
    /api/health            200 when every dongle is healthy, else 503
    POST /api/dongles/<n>/release
                           force-free dongle n (cuts off its listeners)
    POST /api/dongles/<n>/reset
                           reset dongle n's USB connection (like replugging it);
                           its listeners stay on and the station restarts
    POST /api/tune?station=<name> | ?freq=<MHz>[&mode=..]
    POST /api/dongles/<n>/tune?...
                           force a dongle onto a station now, freeing it if busy
    ?force=1 on a stream URL takes a busy dongle instead of the busy tone
    /api/status            JSON status

Each dongle plays one frequency at a time. Listeners on the same frequency
share a stream. A new frequency goes to a free dongle. When every dongle is
busy, the "when_busy" option decides: play a short busy tone (default), answer
503, or retune the dongle with the fewest listeners. A dongle keeps its
frequency for "linger_seconds" after its last listener leaves, so speakers that
reconnect (Cast does) get the same dongle back.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import shlex
import signal
import ssl
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlencode

from aiohttp import web

from device import reset_usb, resolve_devices
from ha_sensors import publish_forever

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
STATIONS_DIR = Path(__file__).with_name("stations")
BUSY_POLICIES = ("tone", "error", "take_over")
WATCHDOG_INTERVAL = 5
MAX_RESTARTS = 3  # restarts in a row that bring no audio back, before giving up
HEALTHY_RUN_SECONDS = 60  # a pipeline that ran this long resets the restart count
STARTUP_LOG_LINES = 20  # rtl_fm/ffmpeg lines logged at INFO after each start
CLIENT_CHECK_SECONDS = 2  # how often a waiting stream checks its client is still there
FREQ = r"[0-9]+(?:\.[0-9]+)?"
ICY_METAINT = 16000

# mode -> rtl_fm -M value. Default sample rates and -E options come from the
# app options (wfm_sample_rate, wfm_options, ...), see MODE_DEFAULTS.
MODES = {"wfm": "wbfm", "fm": "fm", "am": "am", "usb": "usb", "lsb": "lsb"}
# Option-name prefix for each mode; usb and lsb share the "ssb" settings.
MODE_PREFIX = {"wfm": "wfm", "fm": "fm", "am": "am", "usb": "ssb", "lsb": "ssb"}
MODE_DEFAULTS = {
    "wfm_sample_rate": 200_000, "wfm_options": "deemp",
    "fm_sample_rate": 24_000, "fm_options": "",
    "am_sample_rate": 24_000, "am_options": "",
    "ssb_sample_rate": 12_000, "ssb_options": "",
}
# rtl_fm -E flags.
ENABLE_OPTIONS = ("edge", "dc", "deemp", "direct", "offset", "pad")
MIN_SAMPLE_RATE, MAX_SAMPLE_RATE = 1_000, 3_200_000
MAX_AUDIO_RATE = 48_000

_LOGGER = logging.getLogger("rtlsdr_radio")


def load_options() -> dict:
    options = {
        "devices": [],
        "whitelist": [],
        "blacklist": [],
        "modulation": "wfm",
        "gain": "auto",
        "ppm": 0,
        "squelch": 0,
        "bitrate": 128,
        "extra_args": "",
        **MODE_DEFAULTS,
        "linger_seconds": 15,
        "when_busy": "tone",
        "allow_override": True,
        "stall_seconds": 20,
        "ha_sensors": True,
        "builtin_stations": "ph_metro_manila",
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
    """What to listen to (mhz, mode) and how (the rtl_fm settings)."""

    mhz: float
    mode: str
    sample_rate: int = 0
    gain: str = "auto"
    squelch: int = 0
    enable: tuple[str, ...] = field(default=())

    @property
    def hz(self) -> int:
        return int(round(self.mhz * 1_000_000))

    @property
    def key(self) -> tuple[float, str]:
        """Listeners with the same key share one dongle, whatever their settings."""
        return (self.mhz, self.mode)

    @property
    def audio_rate(self) -> int:
        return min(self.sample_rate, MAX_AUDIO_RATE)

    def label(self) -> str:
        return f"{self.mhz:g} MHz {self.mode.upper()}"

    def settings(self) -> str:
        return (f"sample_rate={self.sample_rate} gain={self.gain} squelch={self.squelch} "
                f"options={','.join(self.enable) or 'none'}")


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
        self.title: str | None = None  # station name shown as stream metadata
        self.last_audio = 0.0
        self.failed_starts = 0  # failures in a row (no audio, or died within a minute)
        self.got_audio = False  # has the current pipeline produced any audio?
        self.usb_reset_done = False  # already reset the USB in this run of failures?
        self.total_restarts = 0
        self._procs: list[asyncio.subprocess.Process] = []
        self._pump: asyncio.Task | None = None
        self._idle: asyncio.Task | None = None
        self._stopping = False
        self._lock = asyncio.Lock()

    def _commands(self, tuning: Tuning) -> tuple[list[str], list[str]]:
        out_rate = tuning.audio_rate
        rtl = [RTL_FM, "-d", self.device_index, "-f", str(tuning.hz),
               "-M", MODES[tuning.mode], "-s", str(tuning.sample_rate), "-r", str(out_rate)]
        if tuning.gain != "auto":
            rtl += ["-g", tuning.gain]
        if int(self.options.get("ppm", 0)):
            rtl += ["-p", str(int(self.options["ppm"]))]
        flags = list(tuning.enable)
        if tuning.squelch:
            rtl += ["-l", str(tuning.squelch)]
            # Without padding rtl_fm sends nothing while squelched, which
            # stalls speakers and would trip the watchdog.
            if "pad" not in flags:
                flags.append("pad")
        for flag in flags:
            rtl += ["-E", flag]
        rtl += shlex.split(str(self.options.get("extra_args") or ""))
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

    async def subscribe(self, tuning: Tuning, title: str | None = None) -> asyncio.Queue:
        async with self._lock:
            if self._idle:
                self._idle.cancel()
                self._idle = None
            if not self.running or self.tuning is None or tuning.key != self.tuning.key:
                await self._stop()
                self.failed_starts = 0  # a new broadcast gets a fresh restart budget
                self.usb_reset_done = False
                await self._start(tuning)
                self.title = title
            elif tuning != self.tuning:
                _LOGGER.info("%s: joining %s with its current settings (%s), not %s",
                             self.label, self.tuning.label(), self.tuning.settings(),
                             tuning.settings())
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
        self.started_at = self.last_audio = time.monotonic()
        self.got_audio = False
        self.error = None
        asyncio.create_task(self._log_stderr("rtl_fm", rtl))
        asyncio.create_task(self._log_stderr("ffmpeg", ffmpeg))
        self._pump = asyncio.create_task(self._pump_audio(ffmpeg))

    async def _log_stderr(self, name: str, proc: asyncio.subprocess.Process) -> None:
        assert proc.stderr
        lines = 0
        while True:
            try:
                raw = await proc.stderr.readline()
            except ValueError:  # an overlong line: skip it, but keep draining stderr
                continue
            if not raw:
                break
            line = raw.decode(errors="replace").rstrip()
            if not line:
                continue
            lines += 1
            lowered = line.lower()
            if proc not in self._procs:  # output from a pipeline being stopped
                _LOGGER.debug("%s %s: %s", self.label, name, line)
            elif "zero-copy" in lowered or "falling back" in lowered:
                # librtlsdr's harmless notice inside containers, not an error
                _LOGGER.debug("%s %s: %s", self.label, name, line)
            elif any(word in lowered for word in ("error", "failed", "no supported", "no matching")):
                self.error = line
                _LOGGER.error("%s %s: %s", self.label, name, line)
            elif lines <= STARTUP_LOG_LINES:
                # rtl_fm's startup lines (device, tuner, gain, rates) help diagnose silence
                _LOGGER.info("%s %s: %s", self.label, name, line)
            else:
                _LOGGER.debug("%s %s: %s", self.label, name, line)

    async def _pump_audio(self, ffmpeg: asyncio.subprocess.Process) -> None:
        assert ffmpeg.stdout
        while True:
            chunk = await ffmpeg.stdout.read(CHUNK)
            if not chunk:
                break
            self.last_audio = time.monotonic()
            if not self.got_audio:
                self.got_audio = True
                _LOGGER.info("%s: audio flowing on %s", self.label,
                             self.tuning.label() if self.tuning else "?")
            for queue in list(self.listeners):
                if queue.full():  # slow client: drop its oldest audio
                    with contextlib.suppress(asyncio.QueueEmpty):
                        queue.get_nowait()
                queue.put_nowait(chunk)
        if not self._stopping and self.listeners and self.tuning:
            # rtl_fm or ffmpeg died (or the watchdog killed a stalled one) while
            # people were listening: restart it and keep their streams open.
            asyncio.create_task(self._recover(self.tuning))
            return
        self._end_listeners()

    def _end_listeners(self) -> None:
        """End every stream on this dongle (retuned, released, stopped or failed)."""
        for queue in list(self.listeners):
            with contextlib.suppress(asyncio.QueueFull):
                queue.put_nowait(None)
            self.listeners.discard(queue)

    async def _recover(self, tuning: Tuning) -> None:
        async with self._lock:
            if self._stopping or not self.listeners or self.tuning != tuning:
                return
            title = self.title
            # A pipeline that played for a while before failing was fine: start
            # counting afresh. One that never played, or died quickly, counts.
            if self.got_audio and time.monotonic() - self.started_at >= HEALTHY_RUN_SECONDS:
                self.failed_starts = 0
                self.usb_reset_done = False
            self.failed_starts += 1
            reset_error = None
            if self.failed_starts > MAX_RESTARTS and not self.usb_reset_done:
                # Restarting rtl_fm didn't help: reset the dongle's USB connection
                # (the software version of replugging it) and try once more.
                self.usb_reset_done = True
                _LOGGER.warning("%s: %s still has no audio after %d restarts, resetting the "
                                "dongle's USB connection", self.label, tuning.label(), MAX_RESTARTS)
                last_error = self.error
                await self._stop()
                reset_error = await self._reset_usb()
                if reset_error is None:
                    self.total_restarts += 1
                    await self._start(tuning)
                    self.title = title
                    return
                self.error = last_error
            if self.failed_starts > MAX_RESTARTS:
                _LOGGER.error(
                    "%s: %s failed again after %d restarts and a USB reset, giving up and "
                    "stopping the stream. If rtl_fm's startup lines above look normal but "
                    "there's no audio, unplug and replug the dongle.",
                    self.label, tuning.label(), MAX_RESTARTS)
                if reset_error:
                    error = f"No audio after {MAX_RESTARTS} restarts; {reset_error}"
                elif self.error and not self.error.startswith("Stalled"):
                    error = self.error
                else:
                    error = (f"No audio from rtl_fm after {MAX_RESTARTS} restarts and a USB "
                             "reset; unplug and replug the dongle")
                await self._stop()
                self._end_listeners()
                self.error = error
                return
            self.total_restarts += 1
            _LOGGER.warning("%s: restarting %s (%s)", self.label, tuning.label(),
                            self.error or "pipeline stopped")
            await self._stop()
            await asyncio.sleep(1)
            await self._start(tuning)
            self.title = title

    def check_stalled(self, stall_seconds: float) -> bool:
        """Watchdog: kill a pipeline that has stopped producing audio for its listeners."""
        if not (self.listeners and self.running and stall_seconds > 0):
            return False
        silent = time.monotonic() - self.last_audio
        if silent < stall_seconds:
            return False
        _LOGGER.warning("%s: no audio for %.0fs on %s, killing rtl_fm", self.label, silent,
                        self.tuning.label() if self.tuning else "?")
        self.error = f"Stalled: no audio for {silent:.0f}s"
        # SIGTERM lets rtl_fm release the dongle cleanly; a SIGKILL mid-transfer can
        # leave it returning no samples. The pump then sees EOF and _recover restarts
        # it (and _stop sends SIGKILL if rtl_fm ignores SIGTERM).
        for proc in self._procs:
            with contextlib.suppress(ProcessLookupError):
                proc.terminate()
        return True

    async def release(self) -> None:
        """Force-free the dongle: stop its broadcast and end every stream on it."""
        async with self._lock:
            if self._idle:
                self._idle.cancel()
                self._idle = None
            await self._stop()
            self._end_listeners()
            self.error = None  # freeing a dongle also clears its last error
            self.failed_starts = 0
            self.usb_reset_done = False

    async def _reset_usb(self) -> str | None:
        """Reset the dongle's USB connection (rtl_fm must be stopped). Returns an error or None."""
        try:
            path = await asyncio.get_running_loop().run_in_executor(
                None, reset_usb, self.device_index)
        except (OSError, LookupError) as err:
            _LOGGER.error("%s: USB reset failed: %s", self.label, err)
            return f"USB reset failed ({err}); unplug and replug the dongle"
        _LOGGER.info("%s: USB connection reset (%s)", self.label, path)
        return None

    async def reset(self) -> str | None:
        """Reset the dongle's USB connection now. Listeners stay; the station restarts.

        Returns an error message, or None when the reset worked.
        """
        async with self._lock:
            if self._idle:
                self._idle.cancel()
                self._idle = None
            tuning, title = self.tuning, self.title
            # Hold the listeners aside so stopping the pipeline doesn't end their streams.
            keep, self.listeners = self.listeners, set()
            await self._stop()
            self.listeners = keep
            error = await self._reset_usb()
            self.failed_starts = 0
            self.usb_reset_done = False
            if error:
                self._end_listeners()
                self.error = error
                return error
            self.error = None
            if tuning and self.listeners:
                await self._start(tuning)
                self.title = title
            return None

    async def force_tune(self, tuning: Tuning, title: str | None = None) -> None:
        """Retune now, cutting off current listeners; lingers until someone listens."""
        async with self._lock:
            if self._idle:
                self._idle.cancel()
                self._idle = None
            await self._stop()
            self._end_listeners()
            self.failed_starts = 0
            self.usb_reset_done = False
            await self._start(tuning)
            self.title = title
            self._idle = asyncio.create_task(self._stop_when_idle())

    async def _stop_when_idle(self) -> None:
        await asyncio.sleep(max(0, int(self.options.get("linger_seconds", 15))))
        async with self._lock:
            if not self.listeners:
                _LOGGER.info("%s: no listeners, stopping", self.label)
                await self._stop()
            self._idle = None

    async def _stop(self) -> None:
        self._stopping = True
        try:
            await self._stop_procs()
        finally:
            self._stopping = False
        self.tuning = None
        self.title = None

    async def _stop_procs(self) -> None:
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
                try:
                    await asyncio.wait_for(proc.wait(), 3)
                except asyncio.TimeoutError:
                    _LOGGER.warning("%s: process %s did not exit", self.label, proc.pid)
        if self._pump and self._pump is not asyncio.current_task():
            with contextlib.suppress(asyncio.CancelledError):
                await self._pump
        self._pump = None

    async def close(self) -> None:
        async with self._lock:
            await self._stop()

    @property
    def healthy(self) -> bool:
        return not self.error

    def status(self) -> dict:
        on = bool(self.tuning and self.running)
        return {
            "device": self.label,
            "device_index": self.device_index,
            "tuned": self.running,
            "frequency_mhz": self.tuning.mhz if on else None,
            "mode": self.tuning.mode if on else None,
            "title": (self.title or self.tuning.label()) if on else None,
            "settings": self.tuning.settings() if on else None,
            "listeners": len(self.listeners),
            "seconds_since_audio": round(time.monotonic() - self.last_audio, 1) if on else None,
            "restarts": self.total_restarts,
            "healthy": self.healthy,
            "error": self.error,
        }


class AllBusy(Exception):
    """Every dongle is playing another frequency to someone."""

    def __init__(self, tuners: list[Tuner]) -> None:
        self.playing = [t.tuning.label() for t in tuners if t.tuning]
        super().__init__("All RTL-SDR dongles are busy" + (
            f" (playing {', '.join(self.playing)})" if self.playing else ""))


class TunerPool:
    """Picks which dongle serves a frequency."""

    def __init__(self, tuners: list[Tuner], when_busy: str = "tone",
                 stall_seconds: float = 20) -> None:
        self.tuners = tuners
        self.when_busy = when_busy if when_busy in BUSY_POLICIES else "tone"
        self.stall_seconds = stall_seconds
        self._lock = asyncio.Lock()
        self._watchdog: asyncio.Task | None = None

    def start_watchdog(self) -> None:
        self._watchdog = asyncio.create_task(self._watch())

    async def _watch(self) -> None:
        while True:
            await asyncio.sleep(WATCHDOG_INTERVAL)
            for tuner in self.tuners:
                tuner.check_stalled(self.stall_seconds)

    @property
    def healthy(self) -> bool:
        return all(t.healthy for t in self.tuners)

    def _pick(self, tuning: Tuning, force: bool = False) -> Tuner:
        # 1. A dongle already playing this frequency: share it.
        for tuner in self.tuners:
            if tuner.running and tuner.tuning and tuner.tuning.key == tuning.key:
                return tuner
        # 2. A free dongle, preferring one that's fully stopped.
        free = [t for t in self.tuners if t.free]
        if free:
            return min(free, key=lambda t: (t.running, t.started_at))
        # 3. Every dongle is busy. Only with when_busy=take_over do we retune
        #    the one with the fewest listeners (oldest broadcast on a tie),
        #    which ends its listeners' streams.
        if self.when_busy != "take_over" and not force:
            raise AllBusy(self.tuners)
        victim = min(self.tuners, key=lambda t: (len(t.listeners), t.started_at))
        _LOGGER.info("All dongles busy: %s stops %s for %s", victim.label,
                     victim.tuning.label() if victim.tuning else "?", tuning.label())
        return victim

    async def subscribe(self, tuning: Tuning, title: str | None = None,
                        force: bool = False) -> tuple[Tuner, asyncio.Queue]:
        """force=True takes a busy dongle (the one with fewest listeners) if needed."""
        async with self._lock:
            tuner = self._pick(tuning, force)
            return tuner, await tuner.subscribe(tuning, title)

    def get(self, number: int) -> Tuner:
        """Dongles are numbered from 1, in the order /api/status lists them."""
        if not 1 <= number <= len(self.tuners):
            raise web.HTTPNotFound(text=f"No dongle {number}; there are {len(self.tuners)}")
        return self.tuners[number - 1]

    async def release(self, number: int) -> Tuner:
        async with self._lock:
            tuner = self.get(number)
            _LOGGER.info("%s: released on request (%d listener(s) cut off)",
                         tuner.label, len(tuner.listeners))
            await tuner.release()
            return tuner

    async def reset(self, number: int) -> tuple[Tuner, str | None]:
        async with self._lock:
            tuner = self.get(number)
            _LOGGER.info("%s: USB reset on request (%d listener(s))",
                         tuner.label, len(tuner.listeners))
            return tuner, await tuner.reset()

    async def force_tune(self, tuning: Tuning, title: str | None, number: int | None) -> Tuner:
        async with self._lock:
            if number is None:  # same frequency already playing, else a free or the least-used dongle
                tuner = self._pick(tuning, force=True)
            else:
                tuner = self.get(number)
            if tuner.running and tuner.tuning and tuner.tuning.key == tuning.key:
                return tuner
            _LOGGER.info("%s: force-tuned to %s on request", tuner.label, tuning.label())
            await tuner.force_tune(tuning, title)
            return tuner

    async def close(self) -> None:
        if self._watchdog:
            self._watchdog.cancel()
        for tuner in self.tuners:
            await tuner.close()

    def status(self) -> list[dict]:
        return [{"number": n, **t.status()} for n, t in enumerate(self.tuners, 1)]


def _bad(text: str) -> web.HTTPBadRequest:
    return web.HTTPBadRequest(text=text)


def parse_gain(value: object) -> str:
    gain = str(value).strip().lower()
    if gain in ("", "auto"):
        return "auto"
    try:
        if not 0 <= float(gain) <= 60:
            raise ValueError
    except ValueError:
        raise _bad(f"Gain must be 'auto' or 0-60 dB, not {value!r}") from None
    return gain


def parse_enable(value: object) -> tuple[str, ...]:
    flags = [f.strip().lower() for f in str(value or "").replace(" ", ",").split(",") if f.strip()]
    if flags in (["none"], ["off"]):
        return ()
    unknown = [f for f in flags if f not in ENABLE_OPTIONS]
    if unknown:
        raise _bad(f"Unknown rtl_fm -E option(s) {', '.join(unknown)}. "
                   f"Use: {', '.join(ENABLE_OPTIONS)} (or none)")
    return tuple(dict.fromkeys(flags))


def validate(mhz: float, mode: str, options: dict, overrides: dict | None = None) -> Tuning:
    """Build a Tuning from the app options, with optional per-URL/per-station overrides.

    Overrides: sample_rate (or bw), gain, squelch, options (comma list of -E flags).
    """
    overrides = {k: v for k, v in (overrides or {}).items() if v not in (None, "")}
    if not MIN_MHZ <= mhz <= MAX_MHZ:
        raise _bad(f"{mhz:g} MHz is outside the RTL-SDR range ({MIN_MHZ:g}-{MAX_MHZ:g} MHz)")
    if mode not in MODES:
        raise _bad(f"Unknown mode {mode!r}. Use one of: {', '.join(MODES)}")
    prefix = MODE_PREFIX[mode]
    try:
        sample_rate = int(float(overrides.get("sample_rate", overrides.get(
            "bw", options.get(f"{prefix}_sample_rate", MODE_DEFAULTS[f"{prefix}_sample_rate"])))))
        squelch = int(overrides.get("squelch", options.get("squelch", 0)))
    except (TypeError, ValueError):
        raise _bad("sample_rate/bw and squelch must be numbers") from None
    if not MIN_SAMPLE_RATE <= sample_rate <= MAX_SAMPLE_RATE:
        raise _bad(f"Sample rate must be {MIN_SAMPLE_RATE}-{MAX_SAMPLE_RATE} Hz")
    if not 0 <= squelch <= 1000:
        raise _bad("Squelch must be 0-1000")
    if mode == "wfm":
        squelch = 0  # squelch makes no sense on broadcast FM and causes dropouts
    return Tuning(
        mhz=round(mhz, 6), mode=mode, sample_rate=sample_rate,
        gain=parse_gain(overrides.get("gain", options.get("gain", "auto"))),
        squelch=squelch,
        enable=parse_enable(overrides.get("options", options.get(f"{prefix}_options", ""))),
    )


OVERRIDE_KEYS = ("sample_rate", "bw", "gain", "squelch", "options")


def icy_block(title: str) -> bytes:
    """An ICY metadata block: a length byte (in 16-byte units) then padded text."""
    text = f"StreamTitle='{title.replace(chr(39), '')}';".encode()[:255 * 16]
    blocks = -(-len(text) // 16)
    return bytes([blocks]) + text.ljust(blocks * 16, b"\0")


def wants_html(request: web.Request) -> bool:
    """Browsers ask for text/html; speakers and media players don't."""
    return "text/html" in request.headers.get("Accept", "")


def load_builtin_stations(options: dict) -> list[dict]:
    pack = str(options.get("builtin_stations") or "none")
    if pack == "none":
        return []
    path = STATIONS_DIR / f"{pack}.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))["stations"]
    except (OSError, ValueError, KeyError) as err:
        _LOGGER.warning("Could not load built-in stations %r: %s", pack, err)
        return []


def make_busy_tone() -> bytes | None:
    """Three seconds of a busy signal (480 + 620 Hz, on/off every half second) as MP3."""
    try:
        return subprocess.run(
            [FFMPEG, "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
             "aevalsrc='0.25*(sin(2*PI*480*t)+sin(2*PI*620*t))*lt(mod(t,1),0.5)':s=44100:d=3",
             "-ac", "2", "-f", "mp3", "-b:a", "128k", "pipe:1"],
            check=True, capture_output=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError) as err:
        _LOGGER.warning("Could not make the busy tone (%s); answering 503 instead", err)
        return None


def build_app(pool: TunerPool, options: dict) -> web.Application:
    default_mode = options.get("modulation", "wfm")
    if default_mode not in MODES:
        default_mode = "wfm"
    # Presets: a built-in pack first, then the user's own (which win on a name clash).
    stations: dict[str, tuple[str, Tuning]] = {}
    for station in load_builtin_stations(options) + list(options.get("stations") or []):
        try:
            name = str(station["name"])
            stations[slugify(name)] = (name, validate(
                float(station["frequency"]), str(station.get("mode") or default_mode).lower(),
                options, {k: station.get(k) for k in OVERRIDE_KEYS}))
        except (KeyError, ValueError, web.HTTPException) as err:
            _LOGGER.warning("Skipping station %r: %s", station, getattr(err, "text", err))
    _LOGGER.info("%d station preset(s) loaded", len(stations))
    names_by_key = {}
    for name, tuning in stations.values():
        names_by_key.setdefault(tuning.key, name)
    allow_override = bool(options.get("allow_override", True))

    def title_for(tuning: Tuning, name: str | None = None) -> str:
        """Station name for a frequency, e.g. /88.3 plays as "Jam 88.3"."""
        return name or names_by_key.get(tuning.key) or tuning.label()

    def check_override() -> None:
        if not allow_override:
            raise web.HTTPForbidden(text="Busy overrides are turned off (allow_override: false)")
    player_html = (WEB_DIR / "player.html").read_text()
    busy_tone = make_busy_tone() if pool.when_busy == "tone" else None

    def tuning_from(request: web.Request) -> Tuning:
        mode = request.match_info.get("mode") or request.query.get("mode", default_mode)
        return validate(float(request.match_info["freq"]), mode.lower(), options,
                        {k: request.query.get(k) for k in OVERRIDE_KEYS})

    def base_url(request: web.Request) -> str:
        return f"{request.scheme}://{request.host}"

    def stream_url(request: web.Request, tuning: Tuning) -> str:
        query = urlencode({k: request.query[k] for k in OVERRIDE_KEYS if request.query.get(k)})
        return f"{base_url(request)}/{tuning.mode}/{tuning.mhz:g}.mp3" + (f"?{query}" if query else "")

    async def stream_audio(request: web.Request, tuning: Tuning,
                           name: str | None = None) -> web.StreamResponse:
        title = title_for(tuning, name)
        force = request.query.get("force", "").lower() in ("1", "true", "yes")
        if force:
            check_override()
        headers = {
            "Content-Type": "audio/mpeg",
            "Cache-Control": "no-cache, no-store",
            "Access-Control-Allow-Origin": "*",
            "icy-name": title,
            "icy-description": f"{tuning.label()} via RTL-SDR",
            "icy-genre": {"wfm": "FM radio", "fm": "Narrowband FM", "am": "AM"}.get(
                tuning.mode, "Sideband"),
            "icy-url": base_url(request),
            "icy-br": str(int(options.get("bitrate", 128))),
            "icy-sr": "44100",
            "icy-pub": "0",
            "X-Tuned-Frequency": f"{tuning.mhz:g}",
            "X-Station-Name": title.encode("ascii", "replace").decode(),
        }
        # Music Assistant and most radio players ask for ICY metadata, which
        # lets them show the station name as the "now playing" title.
        metaint = ICY_METAINT if request.headers.get("Icy-MetaData") == "1" else 0
        if metaint:
            headers["icy-metaint"] = str(metaint)
        if request.method == "HEAD":  # players probing the content type
            return web.Response(headers=headers)
        try:
            tuner, queue = await pool.subscribe(tuning, title, force)
        except AllBusy as busy:
            _LOGGER.info("Busy: %s requested %s", busy, tuning.label())
            if busy_tone:
                # A short busy signal plays and ends, which speakers handle
                # far better than an HTTP error.
                return web.Response(body=busy_tone, headers={
                    "Content-Type": "audio/mpeg", "Cache-Control": "no-cache, no-store",
                    "X-SDR-Busy": "1", "icy-name": "All RTL-SDR dongles busy"})
            raise web.HTTPServiceUnavailable(
                text=f"{busy}. Try again when a listener stops.",
                headers={"Retry-After": "15", "X-SDR-Busy": "1"}) from None
        response = web.StreamResponse(headers=headers)
        meta = icy_block(f"{title} · {tuning.label()}" if title != tuning.label() else title)
        until_meta = metaint
        try:
            await response.prepare(request)
            while True:
                try:
                    chunk = await asyncio.wait_for(queue.get(), CLIENT_CHECK_SECONDS)
                except asyncio.TimeoutError:
                    # No audio yet: make sure the client is still there, so a speaker
                    # that gave up doesn't keep the dongle busy (or the watchdog busy).
                    if request.transport is None or request.transport.is_closing():
                        break
                    continue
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

    def playlist(entries: list[tuple[str, str]], kind: str) -> web.Response:
        if kind == "pls":
            lines = ["[playlist]"]
            for n, (title, url) in enumerate(entries, 1):
                lines += [f"File{n}={url}", f"Title{n}={title}", f"Length{n}=-1"]
            lines += [f"NumberOfEntries={len(entries)}", "Version=2"]
            return web.Response(text="\n".join(lines) + "\n", content_type="audio/x-scpls")
        lines = ["#EXTM3U"]
        for title, url in entries:
            lines += [f"#EXTINF:-1,{title}", url]
        return web.Response(text="\n".join(lines) + "\n", content_type="audio/x-mpegurl")

    def station_url(request: web.Request, slug: str) -> str:
        return f"{base_url(request)}/station/{slug}.mp3"

    async def index(request: web.Request) -> web.Response:
        return web.Response(text=player_html, content_type="text/html")

    async def frequency(request: web.Request) -> web.StreamResponse:
        tuning = tuning_from(request)
        if wants_html(request):
            return web.Response(text=player_html, content_type="text/html")
        return await stream_audio(request, tuning)

    async def frequency_stream(request: web.Request) -> web.StreamResponse:
        tuning = tuning_from(request)
        return await stream_audio(request, tuning)

    async def frequency_playlist(request: web.Request) -> web.Response:
        tuning = tuning_from(request)
        return playlist([(tuning.label(), stream_url(request, tuning))], request.match_info["kind"])

    async def station(request: web.Request) -> web.StreamResponse:
        raw = request.match_info["name"]
        base, _, ext = raw.rpartition(".")
        if ext not in ("mp3", "m3u", "pls"):
            base, ext = raw, "mp3"
        slug = slugify(base)
        if slug not in stations:
            raise web.HTTPNotFound(text=f"No station named {raw!r}")
        name, tuning = stations[slug]
        if ext in ("m3u", "pls"):
            return playlist([(name, station_url(request, slug))], ext)
        return await stream_audio(request, tuning, name)

    async def stations_playlist(request: web.Request) -> web.Response:
        return playlist([(name, station_url(request, slug)) for slug, (name, _) in stations.items()],
                        request.match_info["kind"])

    async def stations_json(request: web.Request) -> web.Response:
        """Presets in Radio Browser's station format, for tools that import it."""
        return web.json_response([{
            "stationuuid": slug, "name": name,
            "url": station_url(request, slug), "url_resolved": station_url(request, slug),
            "homepage": base_url(request), "favicon": "",
            "tags": f"rtl-sdr,{tuning.mode},{tuning.mhz:g} mhz",
            "codec": "MP3", "bitrate": int(options.get("bitrate", 128)), "hls": 0,
            "frequency_mhz": tuning.mhz, "mode": tuning.mode,
        } for slug, (name, tuning) in stations.items()])

    async def ha_script(request: web.Request) -> web.Response:
        """Ready-to-paste Home Assistant scripts: pick a speaker and a preset."""
        q = json.dumps
        station_map = ["        stations:"]
        options_list = []
        for slug, (name, tuning) in stations.items():
            station_map += [f"          {q(slug)}:", f"            name: {q(name)}",
                            f"            url: {q(station_url(request, slug))}",
                            f"            subtitle: {q(tuning.label())}"]
            options_list += [f"            - label: {q(name)}", f"              value: {q(slug)}"]

        def script(key: str, alias: str, comment: str, integration: str | None,
                   step: list[str]) -> list[str]:
            lines = [f"# {comment}", f"{key}:", f"  alias: {alias}", "  icon: mdi:radio-tower",
                     "  mode: restart", "  fields:", "    player:", "      name: Speaker",
                     "      required: true", "      selector:", "        entity:",
                     "          domain: media_player"]
            if integration:
                lines.append(f"          integration: {integration}")
            lines += ["    station:", "      name: Station", "      required: true",
                      "      selector:", "        select:", "          options:", *options_list,
                      "  sequence:", "    - variables:", *station_map,
                      "        # (one entry per preset; download this file again after changing them)",
                      "    - variables:", "        s: \"{{ stations[station] }}\"", *step]
            return lines

        lines = ["# Paste into scripts.yaml, or into a new script in YAML mode.", ""]
        lines += script(
            "sdr_radio_play", "Play SDR radio station",
            "Plays a preset through Music Assistant (shows the name via ICY metadata).",
            "music_assistant",
            ["    - action: music_assistant.play_media", "      target:",
             "        entity_id: \"{{ player }}\"", "      data:",
             "        media_id: \"{{ s.url }}\"", "        media_type: radio"])
        lines += [""]
        lines += script(
            "sdr_radio_cast", "Cast SDR radio station",
            "Plays a preset straight on a Cast speaker or display, with its name as the title.",
            "cast",
            ["    - action: media_player.play_media", "      target:",
             "        entity_id: \"{{ player }}\"", "      data:",
             "        media_content_id: \"{{ s.url }}\"", "        media_content_type: music",
             "        extra:", "          title: \"{{ s.name }}\"", "          metadata:",
             "            metadataType: 0", "            title: \"{{ s.name }}\"",
             "            subtitle: \"{{ s.subtitle }}\""])
        return web.Response(text="\n".join(lines) + "\n", content_type="text/yaml")

    def tuning_and_name_from_query(request: web.Request) -> tuple[Tuning, str | None]:
        """For the API: ?station=<slug>, or ?freq=<MHz>[&mode=..&gain=..]."""
        if request.query.get("station"):
            slug = slugify(request.query["station"])
            if slug not in stations:
                raise web.HTTPNotFound(text=f"No station named {request.query['station']!r}")
            name, tuning = stations[slug]
            return tuning, name
        try:
            mhz = float(request.query["freq"])
        except (KeyError, ValueError):
            raise web.HTTPBadRequest(text="Give ?station=<name> or ?freq=<MHz>") from None
        return validate(mhz, request.query.get("mode", default_mode).lower(), options,
                        {k: request.query.get(k) for k in OVERRIDE_KEYS}), None

    def dongle_number(request: web.Request) -> int:
        return int(request.match_info["number"])

    async def api_release(request: web.Request) -> web.Response:
        check_override()
        tuner = await pool.release(dongle_number(request))
        return web.json_response({"released": dongle_number(request), "device": tuner.label,
                                  "tuners": pool.status()})

    async def api_reset(request: web.Request) -> web.Response:
        check_override()
        tuner, error = await pool.reset(dongle_number(request))
        return web.json_response({"reset": dongle_number(request), "device": tuner.label,
                                  "ok": error is None, "error": error,
                                  "tuners": pool.status()}, status=500 if error else 200)

    async def api_tune(request: web.Request) -> web.Response:
        """Force a dongle onto a frequency now, freeing it if busy. Listeners then share it."""
        check_override()
        tuning, name = tuning_and_name_from_query(request)
        number = dongle_number(request) if "number" in request.match_info else None
        tuner = await pool.force_tune(tuning, title_for(tuning, name), number)
        return web.json_response({
            "dongle": pool.tuners.index(tuner) + 1, "title": title_for(tuning, name),
            "stream_url": stream_url(request, tuning), "tuners": pool.status()})

    async def health(request: web.Request) -> web.Response:
        body = {"healthy": pool.healthy, "dongles": len(pool.tuners),
                "problems": [f"{t.label}: {t.error}" for t in pool.tuners if t.error]}
        return web.json_response(body, status=200 if pool.healthy else 503)

    async def status(request: web.Request) -> web.Response:
        return web.json_response({
            "tuners": pool.status(),
            "default_mode": default_mode,
            "modes": list(MODES),
            "range_mhz": [MIN_MHZ, MAX_MHZ],
            "stations": [{"name": name, "slug": slug, "frequency_mhz": t.mhz, "mode": t.mode}
                         for slug, (name, t) in stations.items()],
            "when_busy": pool.when_busy,
            "allow_override": allow_override,
            "healthy": pool.healthy,
            "linger_seconds": int(options.get("linger_seconds", 15)),
        })

    app = web.Application()
    app.router.add_get("/", index)
    app.router.add_get("/api/status", status)
    app.router.add_get(r"/playlist.{kind:m3u|pls}", stations_playlist)
    app.router.add_get("/api/stations.json", stations_json)
    app.router.add_get("/api/homeassistant/script.yaml", ha_script)
    app.router.add_get("/api/health", health)
    app.router.add_post(r"/api/dongles/{number:\d+}/release", api_release)
    app.router.add_post(r"/api/dongles/{number:\d+}/reset", api_reset)
    app.router.add_post(r"/api/dongles/{number:\d+}/tune", api_tune)
    app.router.add_post("/api/tune", api_tune)
    app.router.add_get("/station/{name}", station)
    app.router.add_get(rf"/{{freq:{FREQ}}}", frequency)
    app.router.add_get(rf"/{{freq:{FREQ}}}/", frequency)
    app.router.add_get(rf"/{{freq:{FREQ}}}.mp3", frequency_stream)
    app.router.add_get(rf"/{{freq:{FREQ}}}/stream.mp3", frequency_stream)
    app.router.add_get(rf"/{{freq:{FREQ}}}.{{kind:m3u|pls}}", frequency_playlist)
    # Mode in the path, e.g. /am/118.3 or /fm/162.55.mp3: easiest for players
    # such as Music Assistant that keep a URL but may drop the query string.
    mode_re = "|".join(MODES)
    app.router.add_get(rf"/{{mode:{mode_re}}}/{{freq:{FREQ}}}", frequency)
    app.router.add_get(rf"/{{mode:{mode_re}}}/{{freq:{FREQ}}}/", frequency)
    app.router.add_get(rf"/{{mode:{mode_re}}}/{{freq:{FREQ}}}.mp3", frequency_stream)
    app.router.add_get(rf"/{{mode:{mode_re}}}/{{freq:{FREQ}}}.{{kind:m3u|pls}}", frequency_playlist)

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
    devices = resolve_devices(options.get("devices") or [], options.get("whitelist") or [],
                              options.get("blacklist") or [])
    pool = TunerPool([Tuner(options, index, label) for index, label in devices],
                     str(options.get("when_busy", "tone")),
                     float(options.get("stall_seconds", 20)))
    pool.start_watchdog()
    _LOGGER.info("Using %d dongle(s): %s", len(devices), "; ".join(l for _, l in devices))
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

    sensors = None
    if options.get("ha_sensors", True):
        sensors = asyncio.create_task(publish_forever(lambda: {"tuners": pool.status()}))

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    await stop.wait()
    if sensors:
        sensors.cancel()
    await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
