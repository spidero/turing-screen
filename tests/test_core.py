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
        base = {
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
                values = dict(base)
                theme = Theme(name)
                renderer = Renderer(theme)
                frame = renderer.render(values, now=0)
                self.assertEqual(frame.size, theme.size)
                first = list(renderer.changes(frame))
                self.assertEqual(len(first), 1)  # full frame first
                values["cpu_percent"] = 10.0
                values["now"] = dt.datetime(2026, 1, 1, 12, 5, 0)
                values["uptime"] = 500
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
        self.assertTrue(wait_next_tick(3600, stop))  # a long period never ends on its own within the test
        self.assertLess(time.monotonic() - t0, 2)


MDSTAT = """Personalities : [raid1] [raid6] [raid5] [raid4]
md1 : active raid5 sdd1[3] sdc1[1] sdb1[0]
      7813771264 blocks super 1.2 level 5, 512k chunk, algorithm 2 [3/3] [UUU]
      [=====>...............]  check = 27.4% (1070601216/3906885632) finish=360.2min speed=131234K/sec

md0 : active raid1 sda1[0]
      976630464 blocks super 1.2 [2/1] [U_]
      bitmap: 2/8 pages [8KB], 65536KB chunk

unused devices: <none>
"""


class SysinfoTest(unittest.TestCase):
    def test_mdstat(self):
        from tss.sysinfo import parse_mdstat
        md1, md0 = parse_mdstat(MDSTAT)
        self.assertEqual((md1["name"], md1["level"], md1["disks"], md1["degraded"]), ("md1", "raid5", "[UUU]", 0))
        self.assertEqual((md1["action"], md1["sync"]), ("check", 27.4))
        self.assertEqual((md0["name"], md0["level"], md0["disks"], md0["degraded"]), ("md0", "raid1", "[U_]", 1))
        self.assertIsNone(md0["action"])

    def test_groups_follow_theme(self):
        from tss.sensors import wanted_groups
        self.assertEqual(wanted_groups(Theme("sbc-dashboard").keys), set())  # default theme stays cheap
        self.assertEqual(wanted_groups(Theme("htop-retro").keys), {"cores", "procs"})
        self.assertIn("weather", wanted_groups(Theme("weather").keys))
        self.assertEqual(wanted_groups(["dns_queries", "ping0_ms", "if1_up"]), {"dns", "ping", "ifaces"})


class WidgetTest(unittest.TestCase):
    def _theme(self, widgets):
        import tempfile
        from pathlib import Path
        import yaml
        d = Path(tempfile.mkdtemp())
        (d / "theme.yaml").write_text(yaml.safe_dump({"size": [100, 40], "background": "#000000",
                                                      "widgets": widgets}))
        return Theme(str(d))

    def test_show_if(self):
        theme = self._theme([
            {"type": "text", "text": "A", "pos": [0, 0], "size": [20, 20], "show_if": "x", "color": "#ff0000"},
            {"type": "text", "text": "B", "pos": [40, 0], "size": [20, 20], "show_if": "!x", "color": "#00ff00"},
        ])
        r = Renderer(theme)
        frame = r.render({"x": None}, now=0)
        self.assertIsNone(frame.crop((0, 0, 20, 20)).getbbox())       # A hidden
        self.assertIsNotNone(frame.crop((40, 0, 60, 20)).getbbox())   # B shown
        list(r.changes(frame))
        frame = r.render({"x": 1}, now=1)
        self.assertIsNotNone(frame.crop((0, 0, 20, 20)).getbbox())
        self.assertIsNone(frame.crop((40, 0, 60, 20)).getbbox())

    def test_overlapping_widgets_keep_each_other(self):
        theme = self._theme([
            {"type": "text", "text": "{a}", "pos": [0, 0], "size": [100, 20], "color": "#ff0000"},
            {"type": "text", "text": "{b}", "pos": [0, 0], "size": [100, 20], "align": "right", "color": "#00ff00"},
        ])
        r = Renderer(theme)
        list(r.changes(r.render({"a": "x", "b": "y"}, now=0)))
        frame = r.render({"a": "x", "b": "z"}, now=1)  # only b changes
        self.assertIsNotNone(frame.crop((0, 0, 30, 20)).getbbox())  # a is still there

    def test_gauge_clock_icon_render(self):
        theme = self._theme([
            {"type": "gauge", "value": "t", "pos": [0, 0], "size": [40, 40], "background": "#333333"},
            {"type": "analog_clock", "pos": [40, 0], "size": [40, 40], "rim": "#ffffff"},
            {"type": "weather_icon", "value": "i", "pos": [80, 0], "size": [20, 20]},
        ])
        frame = Renderer(theme).render({"t": 50, "now": dt.datetime(2026, 1, 1, 3, 0), "i": "10d"}, now=0)
        for box in ((0, 0, 40, 40), (40, 0, 80, 40), (80, 0, 100, 20)):
            self.assertIsNotNone(frame.crop(box).getbbox())


class NightTest(unittest.TestCase):
    def test_brightness_at(self):
        from tss.app import brightness_at
        cfg = {"brightness": 20, "night": {"start": "22:00", "end": "07:00", "brightness": 1}}
        self.assertEqual(brightness_at(cfg, dt.datetime(2026, 1, 1, 23, 30)), 1)
        self.assertEqual(brightness_at(cfg, dt.datetime(2026, 1, 1, 6, 59)), 1)
        self.assertEqual(brightness_at(cfg, dt.datetime(2026, 1, 1, 7, 0)), 20)
        self.assertEqual(brightness_at({"brightness": 5, "night": {}}, dt.datetime(2026, 1, 1, 23, 0)), 5)


class FakeApiTest(unittest.TestCase):
    """Pi-hole, AdGuard and weather clients against a local HTTP server with canned answers."""

    ROUTES = {
        "/api/stats/summary": {"queries": {"total": 1000, "blocked": 150, "percent_blocked": 15.0, "cached": 400,
                                           "forwarded": 450, "frequency": 0.5},
                               "clients": {"active": 7}, "gravity": {"domains_being_blocked": 123456}},
        "/api/dns/blocking": {"blocking": "enabled"},
        "/admin/api.php": {"dns_queries_today": 900, "ads_blocked_today": 90, "ads_percentage_today": 10.0,
                           "unique_clients": 5, "domains_being_blocked": 99, "status": "disabled"},
        "/control/stats": {"num_dns_queries": 200, "num_blocked_filtering": 20, "num_replaced_safebrowsing": 2,
                           "avg_processing_time": 0.004, "top_clients": [{"a": 1}, {"b": 2}]},
        "/control/status": {"protection_enabled": True},
        "/control/filtering/status": {"filters": [{"enabled": True, "rules_count": 50000}]},
        "/api/pogoda/": {"miasto": "Cisna", "aktualizacja": "2026-12-01 11:10:09", "temp": -4.8, "odczuwalna": -8.4,
                         "opis": "zachmurzenie umiarkowane", "ikona": "04d", "wiatr_ms": 2.2, "wilgotnosc": 68,
                         "cisnienie": 1039, "wschod": "07:04", "zachod": "15:35",
                         "prognoza": [{"data": "2026-12-02", "temp_min": -5, "temp_max": 1, "opad_procent": 0,
                                       "opis": "zachmurzenie małe", "ikona": "03d"}]},
    }

    @classmethod
    def setUpClass(cls):
        import json
        import threading
        from http.server import BaseHTTPRequestHandler, HTTPServer
        routes = cls.ROUTES

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                body = routes.get(self.path.split("?")[0])
                self.send_response(200 if body else 404)
                self.end_headers()
                self.wfile.write(json.dumps(body or {}).encode())

            def log_message(self, *args):
                pass

        cls.server = HTTPServer(("127.0.0.1", 0), Handler)
        cls.url = f"http://127.0.0.1:{cls.server.server_port}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def test_pihole6(self):
        from tss.dnsfilter import DnsFilterProbe
        v = DnsFilterProbe("pihole", self.url).poll()
        self.assertEqual((v["dns_ok"], v["dns_queries"], v["dns_blocked"], v["dns_clients"]), (1, 1000, 150, 7))
        self.assertEqual((v["dns_enabled"], v["dns_alert"], v["dns_qpm"]), (1, 0, 30.0))

    def test_pihole5_and_adguard(self):
        from tss.dnsfilter import DnsFilterProbe
        v = DnsFilterProbe("pihole5", self.url, password="t").poll()
        self.assertEqual((v["dns_queries"], v["dns_enabled"], v["dns_alert"]), (900, 0, 1))
        v = DnsFilterProbe("adguard", self.url, username="u", password="p").poll()
        self.assertEqual((v["dns_queries"], v["dns_blocked"], v["dns_domains"], v["dns_clients"]), (200, 22, 50000, 2))
        self.assertAlmostEqual(v["dns_avg_ms"], 4.0)

    def test_unreachable(self):
        from tss.dnsfilter import DnsFilterProbe
        v = DnsFilterProbe("pihole", "http://127.0.0.1:9", timeout=1).poll()
        self.assertEqual((v["dns_ok"], v["dns_status"], v["dns_alert"]), (0, "offline", 2))

    def test_weather_wbieszczady(self):
        from tss.weather import WeatherProbe
        v = WeatherProbe("wbieszczady", city="Cisna", url=self.url + "/api/pogoda/").poll()
        self.assertEqual((v["weather_ok"], v["weather_temp"], v["weather_icon"], v["fc0_max"]), (1, -4.8, "04d", 1.0))
        self.assertEqual(v["fc0_date"], dt.datetime(2026, 12, 2))


if __name__ == "__main__":
    unittest.main()
