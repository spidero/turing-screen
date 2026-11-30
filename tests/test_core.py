"""Unit tests that need no screen: protocol packing, RGB565, formatting, theme loading."""

import datetime as dt
import unittest

from PIL import Image

from tss.lcd import Command, image_to_rgb565le, pack_command
from tss.theme import Renderer, Theme, ValueFormatter, human_duration, human_size, list_themes


def rgb565_reference(pixels):
    out = b""
    for r, g, b in pixels:
        out += (((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3)).to_bytes(2, "little")
    return out


class ProtocolTest(unittest.TestCase):
    def test_pack_matches_reference_layout(self):
        x, y, ex, ey = 123, 45, 479, 319
        expected = bytes((
            (x >> 2) & 255, (((x & 3) << 6) + (y >> 4)) & 255, (((y & 15) << 4) + (ex >> 6)) & 255,
            (((ex & 63) << 2) + (ey >> 8)) & 255, ey & 255, Command.DISPLAY_BITMAP,
        ))
        self.assertEqual(pack_command(Command.DISPLAY_BITMAP, x, y, ex, ey), expected)

    def test_rgb565_little_endian(self):
        pixels = [(255, 0, 0), (0, 255, 0), (0, 0, 255), (18, 52, 86), (255, 255, 255), (7, 3, 7)]
        img = Image.new("RGB", (len(pixels), 1))
        for i, p in enumerate(pixels):
            img.putpixel((i, 0), p)
        self.assertEqual(image_to_rgb565le(img), rgb565_reference(pixels))


class FormatTest(unittest.TestCase):
    def setUp(self):
        self.f = ValueFormatter("pl")

    def test_sizes(self):
        self.assertEqual(human_size(512), "512B")
        self.assertEqual(human_size(1536), "1.5K")
        self.assertEqual(human_size(2 * 1024 ** 3), "2.0G")
        self.assertEqual(human_size(1986 * 1024 ** 2, "M"), "1986M")
        self.assertEqual(self.f.format("{x:rate}", x=5.7 * 1024 ** 2), "5.7M/s")
        self.assertEqual(self.f.format("{x:size>6}", x=1024), "  1.0K")

    def test_duration_and_date(self):
        self.assertEqual(human_duration(845), "0:14:05")
        self.assertEqual(human_duration(90061), "1d 01:01")
        now = dt.datetime(2026, 11, 29, 16, 1, 35)
        self.assertEqual(self.f.format("{n:date}", n=now), "29 lis 2026")
        self.assertEqual(self.f.format("{n:weekday}", n=now), "nd")
        self.assertEqual(self.f.format("{n:%H:%M:%S}", n=now), "16:01:35")

    def test_missing_value(self):
        self.assertEqual(self.f.format("{x:.0f}°C", x=None), "--°C")


class ThemeTest(unittest.TestCase):
    def test_all_themes_render(self):
        values = {
            "hostname": "test", "ip": "10.0.0.1", "now": dt.datetime(2026, 1, 1, 12, 0, 0), "uptime": 100,
            "net_interface": "wlan0", "cpu_percent": 50.0, "cpu_freq": 1512.0, "cpu_ghz": 1.512,
            "load1": 1, "load5": 1, "load15": 1, "cpu_temp": 50.0, "gpu_temp": 48.0,
            "mem_total": 2 * 1024 ** 3, "mem_used": 1024 ** 3, "mem_free": 1024 ** 3, "mem_percent": 50.0,
            "disk_total": 7 * 1024 ** 3, "disk_used": 5 * 1024 ** 3, "disk_free": 2 * 1024 ** 3,
            "disk_percent": 71.0, "net_down": 1000.0, "net_up": 10.0, "net_rx": 1e6, "net_tx": 1e5,
        }
        self.assertTrue(list_themes())
        for name in list_themes():
            with self.subTest(theme=name):
                theme = Theme(name)
                renderer = Renderer(theme)
                frame = renderer.render(values, now=0)
                self.assertEqual(frame.size, theme.size)
                first = list(renderer.changes(frame))
                self.assertEqual(len(first), 1)  # full frame first
                values["cpu_percent"] = 10.0
                second = list(renderer.changes(renderer.render(values, now=1)))
                self.assertTrue(second)
                self.assertTrue(all(img.width * img.height < 480 * 320 for _, _, img in second))

    def test_unchanged_values_send_nothing(self):
        theme = Theme("minimal")
        renderer = Renderer(theme)
        values = {"hostname": "h", "ip": "1.2.3.4", "now": dt.datetime(2026, 1, 1, 12, 0, 0), "uptime": 5,
                  "cpu_percent": 20.0, "cpu_temp": 50.0, "mem_used": 1024 ** 3, "mem_percent": 40.0,
                  "disk_percent": 70.0}
        list(renderer.changes(renderer.render(values, now=0)))
        self.assertEqual(list(renderer.changes(renderer.render(values, now=100))), [])
        values["now"] = dt.datetime(2026, 1, 1, 12, 0, 1)
        regions = list(renderer.changes(renderer.render(values, now=101)))
        self.assertEqual(len(regions), 1)  # only the clock digit area
        self.assertLess(regions[0][2].width, 100)


class StopTest(unittest.TestCase):
    def test_stop_event_interrupts_long_tick(self):
        import threading
        import time
        from tss.app import wait_next_tick
        stop = threading.Event()
        threading.Timer(0.2, stop.set).start()
        t0 = time.monotonic()
        self.assertTrue(wait_next_tick(30, stop))
        self.assertLess(time.monotonic() - t0, 2)


if __name__ == "__main__":
    unittest.main()
