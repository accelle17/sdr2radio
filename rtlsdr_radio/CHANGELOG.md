# Changelog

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
