"""Find RTL-SDR dongles, filter them, and map them to librtlsdr indexes.

librtlsdr (and rtl_fm's ``-d`` flag) selects a dongle by its position in the
list of supported devices that libusb enumerates, or by serial number. Home
Assistant gives us a device node such as ``/dev/bus/usb/001/004``, so we walk
the libusb device list the same way librtlsdr does and find the position of
the dongle on that bus/address. Ports and serial numbers come from sysfs, so
the whitelist and blacklist can name a dongle by any of them.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import fcntl
import logging
import os
import re
import time
from dataclasses import dataclass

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


SYSFS_USB = os.environ.get("SYSFS_USB", "/sys/bus/usb/devices")


@dataclass
class Dongle:
    index: int  # librtlsdr device index (rtl_fm -d)
    bus: int
    addr: int
    vid: int
    pid: int
    port: str = ""  # physical port, e.g. "1-1.2"; stays the same across replugs
    serial: str = ""

    @property
    def path(self) -> str:
        return f"/dev/bus/usb/{self.bus:03d}/{self.addr:03d}"

    @property
    def label(self) -> str:
        extra = ", ".join(x for x in (f"port {self.port}" if self.port else "",
                                       f"serial {self.serial}" if self.serial else "") if x)
        return f"{self.path}" + (f" ({extra})" if extra else "")

    def matches(self, rule: str) -> bool:
        """Does a whitelist/blacklist entry name this dongle?

        Entries can be a device path (/dev/bus/usb/001/004), a bus:address
        (001:004 or 1:4), a physical port (port:1-1.2 or 1-1.2), or a serial
        number (serial:00000001 or just 00000001).
        """
        rule = str(rule).strip()
        kind, _, value = rule.partition(":")
        kind = kind.lower()
        if kind == "serial":
            return bool(self.serial) and value == self.serial
        if kind == "port":
            return bool(self.port) and value == self.port
        if rule.startswith("/dev/"):
            return os.path.realpath(rule) == self.path
        address = re.fullmatch(r"(\d{1,3}):(\d{1,3})", rule)
        if address:
            return (int(address.group(1)), int(address.group(2))) == (self.bus, self.addr)
        if re.fullmatch(r"\d+-[\d.]+", rule) and rule == self.port:
            return True
        return bool(self.serial) and rule == self.serial


# USBDEVFS_RESET from linux/usbdevice_fs.h: _IO('U', 20)
USBDEVFS_RESET = 0x5514


def reset_usb(device_index: str) -> str:
    """Reset the dongle's USB connection, as if it were unplugged and plugged back in.

    Takes the librtlsdr index rtl_fm uses (``-d``) and returns the device path
    that was reset. Blocks for a couple of seconds; run it in an executor.
    rtl_fm must not be running on the dongle. Raises OSError or LookupError.
    """
    if not str(device_index).isdigit():
        raise LookupError(f"can only reset a dongle chosen by index, not {device_index!r}")
    found = list_rtlsdr_devices()
    index = int(device_index)
    if index >= len(found):
        raise LookupError(f"dongle {index} is not on USB any more ({len(found)} found)")
    bus, addr, _vid, _pid = found[index]
    path = f"/dev/bus/usb/{bus:03d}/{addr:03d}"
    fd = os.open(path, os.O_WRONLY)
    try:
        fcntl.ioctl(fd, USBDEVFS_RESET, 0)
    finally:
        os.close(fd)
    # Give the kernel time to re-enumerate the device before rtl_fm opens it.
    deadline = time.monotonic() + 5
    time.sleep(1)
    while time.monotonic() < deadline:
        try:
            if len(list_rtlsdr_devices()) > index:
                break
        except OSError:
            pass
        time.sleep(0.5)
    return path


def _sysfs_info(bus: int, addr: int) -> tuple[str, str]:
    """(port, serial) of the USB device at bus/addr, read from sysfs."""
    try:
        entries = os.listdir(SYSFS_USB)
    except OSError:
        return "", ""
    for name in entries:
        base = os.path.join(SYSFS_USB, name)

        def read(attr: str) -> str:
            try:
                with open(os.path.join(base, attr), encoding="utf-8", errors="replace") as f:
                    return f.read().strip()
            except OSError:
                return ""

        if read("busnum") == str(bus) and read("devnum") == str(addr):
            return name, read("serial")
    return "", ""


def list_dongles() -> list[Dongle]:
    dongles = []
    for index, (bus, addr, vid, pid) in enumerate(list_rtlsdr_devices()):
        port, serial = _sysfs_info(bus, addr)
        dongles.append(Dongle(index, bus, addr, vid, pid, port, serial))
    return dongles


def select_dongles(found: list[Dongle], devices: list[str], whitelist: list[str],
                   blacklist: list[str]) -> list[Dongle]:
    """Apply the devices picker, then the whitelist, then the blacklist."""
    chosen = found
    if devices:
        chosen = [d for d in found if any(d.matches(rule) for rule in devices)]
        missing = [r for r in devices if not any(d.matches(r) for d in found)]
        if missing:
            _LOGGER.warning("Selected device(s) not found or not an RTL-SDR: %s", ", ".join(missing))
    if whitelist:
        chosen = [d for d in chosen if any(d.matches(rule) for rule in whitelist)]
    if blacklist:
        for d in chosen:
            if any(d.matches(rule) for rule in blacklist):
                _LOGGER.info("Ignoring blacklisted dongle %s", d.label)
        chosen = [d for d in chosen if not any(d.matches(rule) for rule in blacklist)]
    return chosen


def resolve_devices(devices: list[str], whitelist: list[str] | None = None,
                    blacklist: list[str] | None = None) -> list[tuple[str, str]]:
    """Return (rtl_fm -d value, label) for every dongle the app should use.

    With no configured devices, every supported dongle found on USB is used,
    minus anything the whitelist leaves out or the blacklist names.
    """
    clean = lambda items: [str(s).strip() for s in (items or []) if str(s).strip()]  # noqa: E731
    devices, whitelist, blacklist = clean(devices), clean(whitelist), clean(blacklist)
    if devices and all(d.isdigit() for d in devices):
        # Plain librtlsdr indexes ("0", "1"): pass them straight to rtl_fm.
        return [(d, f"librtlsdr index {d}") for d in devices]
    try:
        found = list_dongles()
    except OSError as err:
        _LOGGER.warning("Could not list USB devices (%s)", err)
        found = []
    for d in found:
        _LOGGER.info("Found RTL-SDR %04x:%04x at %s (index %d)", d.vid, d.pid, d.label, d.index)
    if not found:
        if whitelist or blacklist or devices:
            raise LookupError("No RTL-SDR dongle found on USB. Is it plugged in?")
        _LOGGER.warning("No RTL-SDR dongle found on USB yet; trying dongle 0")
        return [("0", "dongle 0")]
    chosen = select_dongles(found, devices, whitelist, blacklist)
    if not chosen:
        raise LookupError(
            "Every RTL-SDR dongle was filtered out by devices/whitelist/blacklist. Found: "
            + "; ".join(d.label for d in found))
    return [(str(d.index), d.label) for d in chosen]
