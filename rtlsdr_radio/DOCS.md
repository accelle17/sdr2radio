# RTL-SDR Radio

Listen to any frequency your RTL-SDR USB dongle can receive, straight from a browser.

## Use it

Open `https://<home-assistant>:8443/<frequency in MHz>`, for example:

| URL | What you hear |
| --- | --- |
| `https://homeassistant.local:8443/100.1` | Broadcast FM at 100.1 MHz (wide FM) |
| `https://homeassistant.local:8443/162.55?mode=fm` | NOAA weather radio (narrow FM) |
| `https://homeassistant.local:8443/118.3?mode=am` | Airband (AM) |

The page has a player, ±0.1/±1 MHz step buttons and a box to type a new frequency.
`/<MHz>/stream.mp3` is the raw MP3 stream, which you can open in VLC or a media player
entity. `/api/status` shows what the dongle is tuned to.

`mode` can be `wfm`, `fm`, `am`, `usb` or `lsb`. Without it, the **Default demodulation**
option is used.

One dongle can only listen to one frequency at a time. Everyone listening to the same
frequency shares the stream; opening a different frequency retunes the dongle and stops
the other listeners' streams. The broadcast stops and the dongle is released 2 seconds after the last listener leaves.

## Options

| Option | Description |
| --- | --- |
| `device` | The dongle's USB device node, for example `/dev/bus/usb/001/004`. Pick it from the list. If empty, the first RTL-SDR found is used. |
| `modulation` | Default demodulation when the URL has no `?mode=`. |
| `gain` | `auto` or a tuner gain in dB, such as `40.2`. |
| `ppm` | Frequency correction for the dongle's crystal. |
| `squelch` | `0` disables squelch. Not used for `wfm`. |
| `bitrate` | MP3 bitrate in kbps. |
| `ssl` | Serve over HTTPS. Uses `certfile`/`keyfile` from `/ssl` (e.g. from the Let's Encrypt or DuckDNS app). If they are missing, a self-signed certificate is created, so your browser will show a warning the first time. |
| `certfile`, `keyfile` | Certificate and key file names in `/ssl`. |
| `log_level` | `debug` logs the exact `rtl_fm` command and its output. |

The port can be changed under the app's **Network** section.

### Finding the device path

Plug in the dongle, then open the app's **Configuration** tab and pick it from the
`device` list. You can also find it under **Settings > System > Hardware > All hardware**:
look for an entry like `/dev/bus/usb/001/004` with vendor `0bda` (Realtek).
USB device numbers change when the dongle is unplugged, so pick it again after replugging.

## Troubleshooting

- **"usb_claim_interface error -6"** or **"Kernel driver is active"** in the log: the host's
  DVB TV driver has grabbed the dongle. Home Assistant OS does not load it by default;
  on other hosts blacklist `dvb_usb_rtl28xxu` and replug the dongle.
- **"is not a supported RTL-SDR dongle"**: the selected device is something else on USB.
  The log lists the RTL-SDR devices it did find.
- **No sound on iOS/Safari after switching apps**: press Play again; browsers stop background audio.
