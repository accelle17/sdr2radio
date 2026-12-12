# RTL-SDR Radio for Home Assistant

A Home Assistant app (add-on) that turns an RTL-SDR USB dongle into a radio you can
open in any browser at `https://<home-assistant>:8443/<frequency in MHz>`.

## Install

1. In Home Assistant go to **Settings > Apps > App store**, open the menu (⋮) >
   **Repositories**, and add `https://github.com/accelle17/sdr2radio`.
2. Install **RTL-SDR Radio**, pick your dongle under **Configuration > device**, and start it.
3. Open `https://homeassistant.local:8443/100.1`.

## Layout

- `rtlsdr_radio/config.yaml`: app manifest (options, USB access, port, `/ssl` mapping)
- `rtlsdr_radio/Dockerfile`: Alpine image with `rtl-sdr`, `ffmpeg`, Python/aiohttp
- `rtlsdr_radio/app/server.py`: web server; runs `rtl_fm | ffmpeg` and fans the MP3 out to listeners
- `rtlsdr_radio/app/device.py`: maps the `/dev/bus/usb/BBB/DDD` option to librtlsdr's device index
- `rtlsdr_radio/app/web/player.html`: the browser player

## Develop without hardware

```sh
pip install aiohttp
cd rtlsdr_radio/app
OPTIONS_FILE=/tmp/options.json DATA_DIR=/tmp RTL_FM=/path/to/fake_rtl_fm PORT=8443 python3 server.py
```

`RTL_FM` can point at any script that writes 16-bit mono PCM to stdout at the `-r` rate.
