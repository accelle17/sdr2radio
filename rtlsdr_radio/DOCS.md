# RTL-SDR Radio

Stream any frequency your RTL-SDR USB dongles can receive to a browser, a Cast
speaker, an Amazon Echo or Music Assistant.

## URLs

| URL | What you get |
| --- | --- |
| `https://homeassistant.local:8443/100.1` | Broadcast FM at 100.1 MHz. Browsers get the web player; speakers and players get the MP3 stream. |
| `https://homeassistant.local:8443/100.1.mp3` | Always the MP3 stream (best for players that look at the file extension) |
| `https://homeassistant.local:8443/wfm/100.1.mp3` | Broadcast FM, with the demodulation in the path |
| `https://homeassistant.local:8443/fm/162.55.mp3` | NOAA weather radio (narrow FM) |
| `https://homeassistant.local:8443/am/118.3.mp3` | Airband (AM) |
| `https://homeassistant.local:8443/162.55.mp3?mode=fm` | The same as `/fm/162.55.mp3`, as a query string |
| `https://homeassistant.local:8443/100.1.m3u` | An M3U playlist pointing to the stream |
| `https://homeassistant.local:8443/station/<name>` | A preset from the **stations** option |
| `https://homeassistant.local:8443/playlist.m3u` | An M3U playlist of all presets |
| `http://homeassistant.local:8180/...` | The same streams over plain HTTP, for speakers that reject the certificate |
| `/api/status` | What each dongle is tuned to and how many listeners it has |

## Demodulation

Pick the mode for what you are listening to, either in the path (`/am/118.3`) or as
`?mode=am`. Without one, the **Default demodulation** option is used.

| Mode | Use it for | rtl_fm settings |
| --- | --- | --- |
| `wfm` | Broadcast FM radio (88–108 MHz) | `-M wbfm -s 200k -r 48k`, de-emphasis on |
| `fm` | Narrowband FM: NOAA weather, PMR/FRS, amateur repeaters, marine VHF | `-M fm -s 24k` |
| `am` | Airband (118–137 MHz), AM broadcast via an upconverter, CB | `-M am -s 24k` |
| `usb`, `lsb` | Single sideband (amateur HF via an upconverter) | `-M usb`/`-M lsb -s 12k` |

The audio is always resampled to 44.1 kHz stereo MP3, which every common speaker accepts.

## Sharing and multiple dongles

Each dongle plays one frequency at a time.

- Everyone listening to the same frequency shares one stream.
- A new frequency goes to a **free** dongle, so with two dongles two frequencies can play at once.
- When every dongle is busy, the dongle with the fewest listeners is retuned to the new
  frequency, and the streams of its old listeners stop.
- A dongle stops 2 seconds after its last listener leaves.

## Playing on speakers

**Google Cast / Nest.** Cast devices only accept HTTPS with a trusted certificate. If you use
the self-signed certificate, use the plain HTTP port instead:

```yaml
action: media_player.play_media
target:
  entity_id: media_player.kitchen_speaker
data:
  media_content_type: music
  media_content_id: http://192.168.1.10:8180/100.1.mp3
```

Use your Home Assistant's IP address: speakers often can't resolve `homeassistant.local`.

**Amazon Echo.** Echo devices only play HTTPS streams with a publicly trusted certificate,
so set up a certificate (for example with the Let's Encrypt or DuckDNS app) and use
`https://<your-domain>:8443/100.1.mp3`. Play it through an integration that can send a
stream URL to Echo, such as Music Assistant.

**Music Assistant.** Open **Radio**, click the add icon in the top right corner and paste
a stream URL, for example `http://192.168.1.10:8180/fm/162.55.mp3` or
`http://192.168.1.10:8180/station/noaa-weather`. Use the plain HTTP port unless you have a
trusted certificate. The stream sends ICY metadata, so Music Assistant shows the station
name and frequency as the title. Music Assistant can then play it on any of its players,
including Cast and Echo.

## Options

| Option | Description |
| --- | --- |
| `devices` | USB device nodes of the dongles to use, for example `/dev/bus/usb/001/004`. Pick them from the list. Leave empty to use every RTL-SDR dongle found. |
| `modulation` | Default demodulation when the URL has no `?mode=`. |
| `gain` | `auto` or a tuner gain in dB, such as `40.2`. |
| `ppm` | Frequency correction for the dongles' crystals. |
| `squelch` | `0` disables squelch. Not used for `wfm`. |
| `bitrate` | MP3 bitrate in kbps. |
| `stations` | Presets, each with `name`, `frequency` (MHz) and optional `mode`. |
| `ssl` | Serve port 8443 over HTTPS. Uses `certfile`/`keyfile` from `/ssl`; if they are missing, a self-signed certificate is created and your browser shows a warning the first time. Port 8180 is always plain HTTP. |
| `certfile`, `keyfile` | Certificate and key file names in `/ssl`. |
| `log_level` | `debug` logs the exact `rtl_fm` command and its output. |

Example presets:

```yaml
stations:
  - name: KQED
    frequency: 88.5
  - name: NOAA Weather
    frequency: 162.55
    mode: fm
```

The ports can be changed, or port 8180 turned off, under the app's **Network** section.

### Finding the device paths

Plug in the dongles, then open the app's **Configuration** tab and pick them in the
`devices` list. You can also find them under **Settings > System > Hardware > All hardware**:
look for entries like `/dev/bus/usb/001/004` with vendor `0bda` (Realtek).
USB device numbers change when a dongle is unplugged, so pick it again after replugging,
or leave `devices` empty to use whatever dongles are plugged in.

## Troubleshooting

- **"usb_claim_interface error -6"** or **"Kernel driver is active"** in the log: the host's
  DVB TV driver has grabbed the dongle. Home Assistant OS does not load it by default;
  on other hosts blacklist `dvb_usb_rtl28xxu` and replug the dongle.
- **"is not a supported RTL-SDR dongle"**: a selected device is something else on USB.
  The log lists the RTL-SDR devices it did find.
- **A Cast speaker shows an error right away**: use the `http://…:8180/` URL, or a trusted certificate.
- **No sound on iOS/Safari after switching apps**: press Play again; browsers stop background audio.
