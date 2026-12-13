"""Resolve the configured RTL-SDR /dev path to the index librtlsdr expects.

librtlsdr (and rtl_fm's ``-d`` flag) selects a dongle by its position in the
list of supported devices that libusb enumerates, or by serial number. Home
Assistant gives us a device node such as ``/dev/bus/usb/001/004``, so we walk
the libusb device list the same way librtlsdr does and find the position of
the dongle on that bus/address.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import logging
import os
import re

_LOGGER = logging.getLogger(__name__)

# Copied from librtlsdr's known_devices[] table (src/librtlsdr.c).
KNOWN_DEVICES = {
    (0x0BDA, 0x2832), (0x0BDA, 0x2838), (0x0413, 0x6680), (0x0413, 0x6F0F),
    (0x0458, 0x707F), (0x0CCD, 0x00A9), (0x0CCD, 0x00B3), (0x0CCD, 0x00B4),
    (0x0CCD, 0x00B5), (0x0CCD, 0x00B7), (0x0CCD, 0x00B8), (0x0CCD, 0x00B9),
    (0x0CCD, 0x00C0), (0x0CCD, 0x00C6), (0x0CCD, 0x00D3), (0x0CCD, 0x00D7),
    (0x0CCD, 0x00E0), (0x1554, 0x5020), (0x15F4, 0x0131), (0x15F4, 0x0133),
    (0x185B, 0x0620), (0x185B, 0x0650), (0x185B, 0x0680), (0x1B80, 0xD393),
    (0x1B80, 0xD394), (0x1B80, 0xD395), (0x1B80, 0xD397), (0x1B80, 0xD398),
    (0x1B80, 0xD39D), (0x1B80, 0xD3A4), (0x1B80, 0xD3A8), (0x1B80, 0xD3AF),
    (0x1B80, 0xD3B0), (0x1D19, 0x1101), (0x1D19, 0x1102), (0x1D19, 0x1103),
    (0x1D19, 0x1104), (0x1F4D, 0xA803), (0x1F4D, 0xB803), (0x1F4D, 0xC803),
    (0x1F4D, 0xD286), (0x1F4D, 0xD803),
}

_USB_PATH = re.compile(r"^/dev/bus/usb/(\d{3})/(\d{3})$")


class _DeviceDescriptor(ctypes.Structure):
    _fields_ = [
        ("bLength", ctypes.c_uint8),
        ("bDescriptorType", ctypes.c_uint8),
        ("bcdUSB", ctypes.c_uint16),
        ("bDeviceClass", ctypes.c_uint8),
        ("bDeviceSubClass", ctypes.c_uint8),
        ("bDeviceProtocol", ctypes.c_uint8),
        ("bMaxPacketSize0", ctypes.c_uint8),
        ("idVendor", ctypes.c_uint16),
        ("idProduct", ctypes.c_uint16),
        ("bcdDevice", ctypes.c_uint16),
        ("iManufacturer", ctypes.c_uint8),
        ("iProduct", ctypes.c_uint8),
        ("iSerialNumber", ctypes.c_uint8),
        ("bNumConfigurations", ctypes.c_uint8),
    ]


def list_rtlsdr_devices() -> list[tuple[int, int, int, int]]:
    """Return (bus, address, vid, pid) for each supported dongle, in librtlsdr order."""
    libname = ctypes.util.find_library("usb-1.0") or "libusb-1.0.so.0"
    lib = ctypes.CDLL(libname)
    lib.libusb_init.argtypes = [ctypes.POINTER(ctypes.c_void_p)]
    lib.libusb_get_device_list.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))]
    lib.libusb_get_device_list.restype = ctypes.c_ssize_t
    lib.libusb_free_device_list.argtypes = [ctypes.POINTER(ctypes.c_void_p), ctypes.c_int]
    lib.libusb_get_device_descriptor.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(_DeviceDescriptor)]
    lib.libusb_get_bus_number.argtypes = [ctypes.c_void_p]
    lib.libusb_get_bus_number.restype = ctypes.c_uint8
    lib.libusb_get_device_address.argtypes = [ctypes.c_void_p]
    lib.libusb_get_device_address.restype = ctypes.c_uint8
    lib.libusb_exit.argtypes = [ctypes.c_void_p]

    ctx = ctypes.c_void_p()
    if lib.libusb_init(ctypes.byref(ctx)) != 0:
        raise OSError("libusb_init failed")
    found: list[tuple[int, int, int, int]] = []
    devs = ctypes.POINTER(ctypes.c_void_p)()
    try:
        count = lib.libusb_get_device_list(ctx, ctypes.byref(devs))
        for i in range(max(count, 0)):
            dev = devs[i]
            desc = _DeviceDescriptor()
            lib.libusb_get_device_descriptor(dev, ctypes.byref(desc))
            if (desc.idVendor, desc.idProduct) in KNOWN_DEVICES:
                found.append((lib.libusb_get_bus_number(dev),
                              lib.libusb_get_device_address(dev),
                              desc.idVendor, desc.idProduct))
        if count > 0:
            lib.libusb_free_device_list(devs, 1)
    finally:
        lib.libusb_exit(ctx)
    return found


def resolve_device(setting: str) -> str:
    """Turn the add-on's ``device`` option into a value for ``rtl_fm -d``.

    Accepts a /dev/bus/usb/BBB/DDD path (or a symlink to one), a plain index
    such as ``0``, or an empty value meaning "the first dongle".
    """
    setting = (setting or "").strip()
    if not setting:
        return "0"
    if setting.isdigit():
        return setting

    path = os.path.realpath(setting)
    match = _USB_PATH.match(path)
    if not match:
        raise ValueError(
            f"{setting!r} is not a USB device node. Pick the RTL-SDR from the "
            "device list (it looks like /dev/bus/usb/001/004).")
    if not os.path.exists(path):
        raise FileNotFoundError(
            f"{path} does not exist in the app. Is the dongle plugged in?")

    bus, addr = int(match.group(1)), int(match.group(2))
    devices = list_rtlsdr_devices()
    for index, (dbus, daddr, vid, pid) in enumerate(devices):
        if (dbus, daddr) == (bus, addr):
            _LOGGER.info("Using RTL-SDR %04x:%04x at %s (librtlsdr index %d)",
                         vid, pid, path, index)
            return str(index)
    raise LookupError(
        f"{path} is not a supported RTL-SDR dongle. Supported dongles found: "
        + (", ".join(f"/dev/bus/usb/{b:03d}/{a:03d}" for b, a, _, _ in devices)
           or "none"))


def resolve_devices(settings: list[str]) -> list[tuple[str, str]]:
    """Return (rtl_fm -d value, label) for every dongle the app should use.

    With no configured devices, every supported dongle found on USB is used.
    """
    settings = [s for s in (settings or []) if str(s).strip()]
    if settings:
        return [(resolve_device(s), s) for s in settings]
    try:
        found = list_rtlsdr_devices()
    except OSError as err:
        _LOGGER.warning("Could not list USB devices (%s); trying dongle 0", err)
        found = []
    if not found:
        _LOGGER.warning("No RTL-SDR dongle found on USB yet; trying dongle 0")
        return [("0", "dongle 0")]
    devices = []
    for index, (bus, addr, vid, pid) in enumerate(found):
        label = f"/dev/bus/usb/{bus:03d}/{addr:03d}"
        _LOGGER.info("Found RTL-SDR %04x:%04x at %s (index %d)", vid, pid, label, index)
        devices.append((str(index), label))
    return devices
