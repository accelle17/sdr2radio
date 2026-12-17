# Changelog

## 0.7.2

- USB reset instead of replugging: when 3 rtl_fm restarts in a row bring no audio back, the app resets the dongle's USB connection and tries once more. If it's still silent, it stops the stream and reports the error.
- **Reset** button for each dongle in the web player, and `POST /api/dongles/<n>/reset`. Listeners stay connected and the station restarts after the reset.

## 0.7.1

- Fix: a listener that disconnected while the dongle sent no audio was never noticed, so the watchdog kept restarting rtl_fm for nobody. Streams now check every 2 seconds whether the client is still there.
- Fix: the watchdog gives up after 3 restarts in a row that bring no audio back (the old 3-per-minute limit never tripped at the 25-second stall cadence), ends the stream and reports the error in `/api/health` and the problem sensor. **Free** or a new tune starts fresh.
- The watchdog stops a stalled rtl_fm with SIGTERM instead of SIGKILL, which could leave the dongle returning no samples until it was replugged.
- rtl_fm's and ffmpeg's first startup lines are now in the log at INFO, plus an "audio flowing" line, so a silent dongle is easy to diagnose. The harmless "zero-copy buffer" warning is no longer treated as an error.

## 0.7.0

- Stream metadata: presets name their frequency on any URL (`/88.3` plays as "Jam 88.3"); more ICY headers (genre, url, sample rate); a "Cast SDR radio station" script that shows the name on Cast.
- Health: a watchdog restarts a stalled or crashed rtl_fm without dropping listeners (up to 3 times a minute); `/api/health`; Supervisor watchdog; squelch pads with silence.
- Home Assistant sensors per dongle, total listeners, free dongles, and a problem binary sensor (`ha_sensors`).
- Busy override: **Free** and **Play anyway** in the web player, `?force=1` on stream URLs, `POST /api/dongles/<n>/release`, `POST /api/tune` (`allow_override`).

## 0.6.0

- Linger: a dongle stays tuned for `linger_seconds` (default 15) after the last listener leaves, so reconnecting speakers get it straight back.
- Busy handling: when every dongle is in use, new listeners get a short busy tone (`when_busy: tone`, default) or HTTP 503 (`error`) instead of cutting someone off. `take_over` keeps the old behaviour.
- Built-in Metro Manila FM presets (`builtin_stations: ph_metro_manila`, 26 stations).
- PLS playlists next to M3U for every frequency, preset and the full preset list.
- `/api/homeassistant/script.yaml`: a script that plays any preset on a Music Assistant player. `/api/stations.json`: the presets in Radio Browser's format.

## 0.5.0

- `whitelist` and `blacklist` options pick which dongles the app may use, by serial number, USB port, bus:address or device path.
- The log lists every dongle found with its port and serial number.

## 0.4.0

- rtl_fm settings as options: sample rate/bandwidth and `-E` flags (deemp, dc, edge, direct, offset) per mode, plus `extra_args`.
- Per-URL and per-preset overrides: `gain`, `sample_rate`/`bw`, `squelch`, `options`.
- Listeners on the same frequency and mode always share one dongle, even if their URL settings differ (the running settings win).
- `/api/status` shows each dongle's current rtl_fm settings.

## 0.3.0

- Demodulation in the path: `/am/118.3`, `/fm/162.55.mp3`, `/wfm/100.1`. `?mode=` still works.
- ICY metadata (`StreamTitle`) when the player asks for it, so Music Assistant and other radio players show the station name.
- Docs: table of modes and rtl_fm settings, Music Assistant setup. Plex dropped from the docs.

## 0.2.0

- Multiple dongles: a new frequency goes to a free dongle, so two dongles stream two frequencies at once. The `device` option is now `devices` (a list; empty uses every dongle found). An existing `device` setting is still honoured.
- `/<MHz>` is now a stream URL for speakers and players (browsers still get the player). Added `/<MHz>.mp3`, `/<MHz>.m3u`, presets at `/station/<name>`, and `/playlist.m3u`.
- Plain HTTP port 8180 for Cast/Echo when HTTPS uses a self-signed certificate.
- Streams are 44.1 kHz stereo MP3 with ICY headers; HEAD requests supported.

## 0.1.0

- First version: browse to `/<MHz>` to tune and listen; WFM/FM/AM/USB/LSB; HTTPS; device picked by `/dev` path.
