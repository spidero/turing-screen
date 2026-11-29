"""Driver for Turing Smart Screen 3.5" (hardware revision A) and compatible UsbMonitor screens.

The screen is a USB CDC device (VID 1a86, PID 5722). Every command is a 6-byte frame:
coordinates x, y, ex, ey packed into the first 5 bytes, command code in the last byte.
Bitmaps are sent right after a DISPLAY_BITMAP command as raw RGB565 little-endian pixels.
"""

import logging
import time
from enum import IntEnum
from typing import Optional

from PIL import Image, ImageChops

log = logging.getLogger(__name__)

USB_VID = 0x1A86
USB_PID = 0x5722
USB_SERIAL = "USB35INCHIPSV2"

# Native panel size (portrait)
NATIVE_WIDTH = 320
NATIVE_HEIGHT = 480


class Command(IntEnum):
    RESET = 101
    CLEAR = 102
    SCREEN_OFF = 108
    SCREEN_ON = 109
    SET_BRIGHTNESS = 110
    SET_ORIENTATION = 121
    DISPLAY_BITMAP = 197
    HELLO = 69


class Orientation(IntEnum):
    PORTRAIT = 0
    REVERSE_PORTRAIT = 1
    LANDSCAPE = 2
    REVERSE_LANDSCAPE = 3

    @classmethod
    def parse(cls, name: str) -> "Orientation":
        return cls[name.strip().upper().replace("-", "_")]


def pack_command(cmd: int, x: int = 0, y: int = 0, ex: int = 0, ey: int = 0) -> bytes:
    """Pack a 6-byte command frame (10-bit x, 10-bit y, 10-bit ex, 10-bit ey, command)."""
    return bytes((
        (x >> 2) & 0xFF,
        (((x & 3) << 6) + (y >> 4)) & 0xFF,
        (((y & 15) << 4) + (ex >> 6)) & 0xFF,
        (((ex & 63) << 2) + (ey >> 8)) & 0xFF,
        ey & 0xFF,
        cmd & 0xFF,
    ))


# Lookup tables for RGB888 -> RGB565 conversion done in C by Pillow (no numpy needed).
# value = (r5 << 11) | (g6 << 5) | b5, sent little-endian: low byte first.
class _Lut(Image.ImagePointHandler):
    """Prepared lookup table: Image.point() with a plain list re-rounds all 256 entries
    in Python on every call, this handler passes the table straight to the C core."""

    def __init__(self, table):
        self.table = list(table)

    def point(self, im):
        return im._new(im.im.point(self.table, None))


_HI_R = _Lut(v & 0xF8 for v in range(256))                 # r5 << 3
_HI_G = _Lut(v >> 5 for v in range(256))                   # g6 >> 3
_LO_G = _Lut(((v >> 2) & 0x07) << 5 for v in range(256))   # (g6 & 7) << 5
_LO_B = _Lut(v >> 3 for v in range(256))                   # b5


def image_to_rgb565le(image: Image.Image) -> bytes:
    """Convert a PIL image to raw RGB565 little-endian bytes."""
    if image.mode != "RGB":
        image = image.convert("RGB")
    r, g, b = image.split()
    # Bit fields never overlap, so a saturating add is the same as a bitwise OR
    hi = ImageChops.add(r.point(_HI_R), g.point(_HI_G))
    lo = ImageChops.add(g.point(_LO_G), b.point(_LO_B))
    # "LA" interleaves the two planes: lo, hi, lo, hi ...
    return Image.merge("LA", (lo, hi)).tobytes()


def find_port() -> Optional[str]:
    from serial.tools.list_ports import comports
    for p in comports():
        if p.serial_number == USB_SERIAL or (p.vid == USB_VID and p.pid == USB_PID):
            return p.device
    return None


class Lcd:
    """Serial connection to the screen. Coordinates are in the current orientation."""

    def __init__(self, port: str = "auto", orientation: Orientation = Orientation.LANDSCAPE):
        self.port_setting = port
        self.orientation = orientation
        self.serial = None

    # --- connection -------------------------------------------------------------

    def open(self, attempts: int = 10, delay: float = 1.0):
        import serial
        last_error = None
        for attempt in range(1, attempts + 1):
            port = find_port() if self.port_setting == "auto" else self.port_setting
            if port:
                try:
                    self.serial = serial.Serial(port, 115200, timeout=1, write_timeout=10, rtscts=True)
                    log.info("Connected to screen on %s", port)
                    return
                except serial.SerialException as e:
                    last_error = e
            log.debug("Screen not available (attempt %d/%d)", attempt, attempts)
            time.sleep(delay)
        raise RuntimeError(f"Cannot open screen serial port: {last_error or 'device not found'}")

    def close(self):
        if self.serial is not None:
            try:
                self.serial.close()
            finally:
                self.serial = None

    def _write(self, data: bytes):
        self.serial.write(data)

    def hello(self) -> bytes:
        """Ask for the model. Original Turing 3.5" does not answer (returns b'')."""
        self._write(bytes([Command.HELLO] * 6))
        answer = self.serial.read(6)
        self.serial.reset_input_buffer()
        return answer

    def reset(self):
        """Hardware reset: the USB device disconnects and comes back after a few seconds."""
        self._write(pack_command(Command.RESET))
        self.close()
        time.sleep(5)
        self.open()

    # --- geometry ---------------------------------------------------------------

    @property
    def width(self) -> int:
        portrait = self.orientation in (Orientation.PORTRAIT, Orientation.REVERSE_PORTRAIT)
        return NATIVE_WIDTH if portrait else NATIVE_HEIGHT

    @property
    def height(self) -> int:
        portrait = self.orientation in (Orientation.PORTRAIT, Orientation.REVERSE_PORTRAIT)
        return NATIVE_HEIGHT if portrait else NATIVE_WIDTH

    # --- commands ---------------------------------------------------------------

    def screen_on(self):
        self._write(pack_command(Command.SCREEN_ON))

    def screen_off(self):
        self._write(pack_command(Command.SCREEN_OFF))

    def set_brightness(self, percent: int):
        percent = max(0, min(100, int(percent)))
        # Hardware scale: 0 = brightest, 255 = darkest
        self._write(pack_command(Command.SET_BRIGHTNESS, 255 - int(percent * 255 / 100)))

    def set_orientation(self, orientation: Orientation):
        self.orientation = orientation
        frame = bytearray(16)
        frame[0:6] = pack_command(Command.SET_ORIENTATION)
        frame[6] = orientation + 100
        frame[7] = self.width >> 8
        frame[8] = self.width & 0xFF
        frame[9] = self.height >> 8
        frame[10] = self.height & 0xFF
        self._write(bytes(frame))

    def draw(self, image: Image.Image, x: int = 0, y: int = 0):
        """Send an image to the screen at (x, y). The image must fit on screen."""
        w, h = image.size
        if w <= 0 or h <= 0:
            return
        if x + w > self.width or y + h > self.height:
            raise ValueError(f"image {w}x{h} at {x},{y} does not fit {self.width}x{self.height}")
        self._write(pack_command(Command.DISPLAY_BITMAP, x, y, x + w - 1, y + h - 1))
        data = image_to_rgb565le(image)
        chunk = self.width * 8
        for i in range(0, len(data), chunk):
            self._write(data[i:i + chunk])
