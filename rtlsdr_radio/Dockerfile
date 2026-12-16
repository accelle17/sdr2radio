# Home Assistant base image (Alpine). Pin a specific version for reproducible builds.
FROM ghcr.io/home-assistant/base:latest

RUN apk add --no-cache \
        ffmpeg \
        libusb \
        openssl \
        py3-aiohttp \
        python3 \
        rtl-sdr

# librtlsdr must not compete with the kernel's DVB driver for the dongle.
# The host normally blacklists dvb_usb_rtl28xxu; see DOCS.md if it does not.

COPY app /app
WORKDIR /app

# The base image's s6 entrypoint is not needed; Docker's init (init: true) runs the server.
ENTRYPOINT []
CMD ["python3", "-u", "/app/server.py"]

LABEL \
    io.hass.type="app" \
    io.hass.version="0.6.0" \
    io.hass.arch="aarch64|amd64"
