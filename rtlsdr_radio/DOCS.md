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

| Mode | Use it for | rtl_fm defaults (change in the options) |
| --- | --- | --- |
| `wfm` | Broadcast FM radio (88–108 MHz) | `-M wbfm -s 200000 -E deemp` |
| `fm` | Narrowband FM: NOAA weather, PMR/FRS, amateur repeaters, marine VHF | `-M fm -s 24000` |
| `am` | Airband (118–137 MHz), AM broadcast via an upconverter, CB | `-M am -s 24000` |
| `usb`, `lsb` | Single sideband (amateur HF via an upconverter) | `-M usb`/`-M lsb -s 12000` |

rtl_fm's output is resampled to 44.1 kHz stereo MP3, which every common speaker accepts.

## rtl_fm settings

Each setting comes from the app options and can be overridden for one URL or one preset:

| URL parameter | rtl_fm flag | Option it overrides | Example |
| --- | --- | --- | --- |
| `gain` | `-g` | `gain` | `?gain=40.2` or `?gain=auto` |
| `sample_rate` (or `bw`) | `-s` (the bandwidth) | `<mode>_sample_rate` | `/fm/162.55.mp3?bw=12500` |
| `squelch` | `-l` | `squelch` (never used for `wfm`) | `/am/118.3.mp3?squelch=40` |
| `options` | `-E` flags: `deemp`, `dc`, `edge`, `direct`, `offset` | `<mode>_options` | `/am/118.3.mp3?options=dc,offset`, or `options=none` |

`extra_args` (options only, not URLs) adds any other rtl_fm arguments, such as `-A fast -F 9`.
`ppm` (options only) is the dongle's frequency correction.

URL parameters can be combined: `/am/118.3.mp3?gain=38.6&bw=12000&squelch=30&options=dc`.

## Sharing and multiple dongles

Each dongle plays one frequency at a time.

- Everyone listening to the same frequency and mode shares one stream and one dongle, even
  if many Cast speakers connect at the same moment. Speakers that join a frequency already
  playing get its current settings (gain, bandwidth, …): a different `?gain=` on the URL never
  takes a second dongle.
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
| `whitelist` | Only use dongles that match one of these entries. Empty allows every dongle. See [Choosing dongles](#choosing-dongles). |
| `blacklist` | Never use dongles that match one of these entries, for example a dongle another app uses for ADS-B or 433 MHz. |
| `modulation` | Default demodulation when the URL has no `?mode=`. |
| `gain` | `auto` or a tuner gain in dB, such as `40.2`. |
| `ppm` | Frequency correction for the dongles' crystals. |
| `squelch` | `0` disables squelch. Not used for `wfm`. |
| `wfm_sample_rate`, `fm_sample_rate`, `am_sample_rate`, `ssb_sample_rate` | rtl_fm `-s` (bandwidth) per mode, in Hz. `ssb` covers `usb` and `lsb`. |
| `wfm_options`, `fm_options`, `am_options`, `ssb_options` | rtl_fm `-E` flags per mode, comma-separated (`deemp`, `dc`, `edge`, `direct`, `offset`). |
| `extra_args` | Extra rtl_fm arguments for every command, e.g. `-A fast`. Don't add `-d`, `-f` or an output. |
| `bitrate` | MP3 bitrate in kbps. |
| `stations` | Presets, each with `name`, `frequency` (MHz) and optional `mode`, `gain`, `sample_rate`, `squelch` and `options`. |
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
    sample_rate: 12500
    squelch: 0
  - name: Tower
    frequency: 118.3
    mode: am
    gain: "38.6"
    options: dc
```

The ports can be changed, or port 8180 turned off, under the app's **Network** section.

### Choosing dongles

The app uses every RTL-SDR it finds, unless you narrow it down. It applies the
`devices` list first, then the `whitelist`, then the `blacklist`. Entries in
`whitelist` and `blacklist` can name a dongle by:

| Entry | Example | Notes |
| --- | --- | --- |
| Serial number | `serial:00000001`, or just `00000001` | The most reliable. Many dongles ship with the same serial (`00000001`); give each a unique one with `rtl_eeprom -s <serial>` on any computer. |
| USB port | `port:1-1.2`, or just `1-1.2` | The physical socket. It stays the same when the dongle is replugged into the same socket. |
| Bus and address | `001:004` or `1:4` | Changes every time the dongle is replugged. |
| Device path | `/dev/bus/usb/001/004` | The same as bus and address. |

The app's log lists every dongle it found with all of these, for example
`Found RTL-SDR 0bda:2838 at /dev/bus/usb/001/007 (port 1-1.3, serial ADSB)`, so you can
copy what you need from there. Example: keep the ADS-B dongle for another app.

```yaml
blacklist:
  - serial:ADSB
```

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
