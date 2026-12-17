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
| `https://homeassistant.local:8443/100.1.m3u`, `/100.1.pls` | An M3U or PLS playlist pointing to the stream |
| `https://homeassistant.local:8443/station/jam-88-3` | A preset (see [Station presets](#station-presets)); add `.m3u` or `.pls` for a playlist |
| `https://homeassistant.local:8443/playlist.m3u`, `/playlist.pls` | A playlist of all presets |
| `/api/stations.json` | All presets in Radio Browser's station format |
| `/api/homeassistant/script.yaml` | Ready-made Home Assistant scripts to play presets through Music Assistant or straight on Cast |
| `/api/health` | `200` when every dongle is healthy, `503` with the problems otherwise |
| `POST /api/dongles/<n>/release` | Free dongle `n` now (see [Busy override](#busy-override)) |
| `POST /api/dongles/<n>/reset` | Reset dongle `n`'s USB connection, like replugging it. Listeners stay on and the station restarts |
| `POST /api/tune?station=<name>` or `?freq=<MHz>&mode=<mode>` | Put a dongle on a station now, freeing one if they're all busy |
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
| `options` | `-E` flags: `deemp`, `dc`, `edge`, `direct`, `offset`, `pad` | `<mode>_options` | `/am/118.3.mp3?options=dc,offset`, or `options=none` |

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
- When every dongle is busy playing other frequencies to someone, the **When all dongles are
  busy** option (`when_busy`) decides what a new listener gets:
  - `tone` (default): a 3-second busy signal, then the stream ends. Speakers handle this
    better than an error, and nobody already listening is cut off.
  - `error`: HTTP 503 with `Retry-After: 15` and a message saying what each dongle is playing.
  - `take_over`: the dongle with the fewest listeners is retuned, and its listeners' streams stop.
- A dongle that nobody is listening to is free, even while it lingers.
- **Linger:** a dongle stays on its frequency for `linger_seconds` (default 15) after the last
  listener leaves, then stops. Speakers that reconnect, which Cast does when it starts a
  stream, get the same dongle back straight away. During the linger, any other frequency
  can still take the dongle.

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
a stream URL, for example `http://192.168.1.10:8180/station/jam-88-3` or
`http://192.168.1.10:8180/fm/162.55.mp3`. Use the plain HTTP port unless you have a
trusted certificate. The stream sends ICY metadata, so Music Assistant shows the station
name and frequency as the title. Music Assistant can then play it on any of its players,
including Cast and Echo.

To pick a preset and a speaker from Home Assistant, open
`http://192.168.1.10:8180/api/homeassistant/script.yaml` and paste it into `scripts.yaml`, or into
a new script in YAML mode. It creates **Play SDR radio station**, with a speaker picker and a
list of every preset, and it plays the preset with `music_assistant.play_media`
(`media_type: radio`). Open the URL on the plain HTTP port so the station URLs in the script
are HTTP. Download it again after you change the presets.

**Radio Browser.** Home Assistant's Radio Browser integration and Music Assistant's Radio
Browser provider both read the public directory at radio-browser.info. A stream on your home
network can't be listed there, so use the presets, playlists or the script above instead.
`/api/stations.json` serves the presets in Radio Browser's station format, for tools that can
import it.

## Stream metadata

Every stream says what it is playing, so speakers and apps can show a name rather than a URL:

- **Station name.** A frequency that matches a preset plays under the preset's name, even
  from a plain URL: `/88.3` shows as **Jam 88.3**. Other frequencies show as `100.1 MHz WFM`.
- **ICY metadata** (Music Assistant, VLC, most radio apps, and Echo through Music Assistant):
  `icy-name`, `icy-description`, `icy-genre`, `icy-url`, `icy-br`, `icy-sr`, plus an in-stream
  `StreamTitle` such as `Jam 88.3 · 88.3 MHz WFM` when the player asks for it.
- **Cast** ignores ICY metadata and shows the title it was given. The **Cast SDR radio
  station** script in `/api/homeassistant/script.yaml` plays a preset with its name as the
  title and the frequency as the subtitle.
- `/api/status` gives each dongle's `title`, frequency, mode and listener count, for dashboards.

## Health and sensors

- **Watchdog.** If a dongle with listeners stops producing audio for `stall_seconds` (default
  20), or rtl_fm crashes, the app restarts it and keeps the listeners connected. If 3
  restarts in a row bring no audio back, it resets the dongle's USB connection (the software
  version of unplugging and replugging it) and tries once more. If that doesn't help either,
  it gives up, ends those streams and reports the error. Pressing **Free** or **Reset** for
  that dongle, or a successful new broadcast on it, clears the error.
- **Squelch** now pads with silence (`-E pad`), so a quiet channel doesn't look like a stall
  and speakers don't drop the stream.
- **`/api/health`** answers `200` when all dongles are healthy and `503` with the problems otherwise.
- **The Supervisor watchdog** restarts the whole app if its web server stops answering. Turn
  it on in the app's **Info** tab.
- **Home Assistant sensors** (`ha_sensors: true`, the default) are updated within 5 seconds of a change:

| Entity | State | Attributes |
| --- | --- | --- |
| `sensor.rtl_sdr_radio_dongle_<n>` | station title, `idle` or `error` | device, frequency, mode, listeners, settings, restarts, error |
| `sensor.rtl_sdr_radio_dongle_<n>_listeners` | listeners on dongle `n` | |
| `sensor.rtl_sdr_radio_listeners` | listeners on all dongles | |
| `sensor.rtl_sdr_radio_free_dongles` | dongles nobody is listening to | `dongles` (total) |
| `binary_sensor.rtl_sdr_radio_problem` | `on` when a dongle has an error | `problems` |

The app creates these sensors through the Supervisor, so they have no unique ID: you can't
rename them in the UI. After Home Assistant restarts they come back within a minute.

## Busy override

When every dongle is busy you can still get your station. This needs `allow_override: true`,
the default.

- **Web player:** the **Dongles** list shows what each dongle is playing, with a **Free**
  button. If the dongle has listeners, press **Free** twice to confirm. **Reset** resets the
  dongle's USB connection, like unplugging and replugging it, and keeps its listeners. When a station gets the
  busy tone, the player offers **Play anyway**.
- **Stream URL:** add `force=1`, for example `/wfm/100.1.mp3?force=1`. If no dongle is free,
  the dongle with the fewest listeners is retuned.
- **API**, for example from a Home Assistant `rest_command`:
  - `POST /api/dongles/2/release` frees dongle 2. Its listeners are cut off.
  - `POST /api/dongles/1/reset` resets dongle 1's USB connection. It answers `500` with the
    reason if the reset failed.
  - `POST /api/tune?station=jam-88-3` puts a dongle on Jam 88.3 now: the dongle already
    playing it, else a free one, else the least-used one. It then lingers like any other
    broadcast, so a speaker you start next shares it. `POST /api/dongles/1/tune?freq=118.3&mode=am`
    picks the dongle.

```yaml
rest_command:
  sdr_free_dongle_1:
    url: http://192.168.1.10:8180/api/dongles/1/release
    method: post
  sdr_tune_jam:
    url: http://192.168.1.10:8180/api/tune?station=jam-88-3
    method: post
```

Dongles are numbered from 1, in the order `/api/status` and the web player list them.

## Station presets

Presets give a station a short, fixed URL (`/station/<name>`), appear as buttons in the web
player and fill the playlists and the Home Assistant script.

- **Built-in:** `builtin_stations: ph_metro_manila` (the default) loads the 26 FM stations
  in Metro Manila, from Republika ni Juan 87.5 to Wish 107.5. The list follows
  [Wikipedia's list of radio stations in Metro Manila](https://en.wikipedia.org/wiki/List_of_radio_stations_in_Metro_Manila)
  as of June 2025. Set `builtin_stations: none` to turn it off.
- **Your own:** add them under `stations`. A preset with the same name as a built-in one
  replaces it, for example to give it a different gain.

A preset's URL is its name in lower case with dashes: `Jam 88.3` becomes `/station/jam-88-3`,
and `90.7 Love Radio` becomes `/station/90-7-love-radio`. `/api/status` lists every preset's URL name.

## Playlists

Every frequency, every preset and the full preset list have an M3U (`.m3u`) and a PLS (`.pls`)
playlist. They point at the same host and port you fetched them from, so fetch them from port
8180 for HTTP stream URLs. Open them in VLC, foobar2000, Kodi, or a speaker or app that
imports playlists.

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
| `linger_seconds` | How long a dongle stays on its frequency after the last listener leaves (0–600, default 15). |
| `when_busy` | What a new listener gets when every dongle is busy: `tone`, `error` or `take_over`. |
| `allow_override` | Allow **Free**, **Play anyway**, `?force=1` and the release/tune API (default `true`). |
| `stall_seconds` | Restart rtl_fm after this many seconds without audio while someone listens (default 20, 0 = off). |
| `ha_sensors` | Publish the Home Assistant sensors (default `true`). |
| `builtin_stations` | `ph_metro_manila` (Metro Manila FM presets) or `none`. |
| `stations` | Your presets, each with `name`, `frequency` (MHz) and optional `mode`, `gain`, `sample_rate`, `squelch` and `options`. |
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
- **No sound and "no audio for 20s, restarting rtl_fm" in the log**: rtl_fm started but the dongle
  sends no samples. The app resets the dongle's USB connection after 3 failed restarts, and you can
  press **Reset** in the web player at any time. If it's still silent, unplug and replug the dongle
  (or reboot the host), then play again. rtl_fm's startup lines in the log show what it found
  (tuner type, sample rate, gain).
- **"USB reset failed"**: the dongle is gone from USB, or the host refused the reset. Unplug and
  replug it.
- **No sound on iOS/Safari after switching apps**: press Play again; browsers stop background audio.
