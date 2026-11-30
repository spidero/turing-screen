"""Main loop: read sensors, render the theme, send changed regions to the screen."""

import argparse
import logging
import signal
import sys
import threading
import time
from pathlib import Path

import yaml

from . import __version__
from .lcd import Lcd, Orientation
from .sensors import Sensors
from .theme import ROOT, Renderer, Theme, list_themes

log = logging.getLogger("tss")

DEFAULT_CONFIG = {
    "port": "auto",
    "theme": "sbc-dashboard",
    "brightness": 10,
    "refresh": 1.0,            # seconds between screen updates (widgets refresh at most this often)
    "language": "pl",
    "net_interface": "auto",
    "disk_path": "/",
    "temp_sensor": "auto",
    "io_device": "auto",       # block device for I/O widgets (e.g. mmcblk0p1); auto = the one holding disk_path
    "reset_on_start": False,
    "on_exit": "off",          # off = turn the screen off, keep = leave the last frame
    "log_level": "info",
}


def load_config(path: Path) -> dict:
    config = dict(DEFAULT_CONFIG)
    if path.is_file():
        config.update(yaml.safe_load(path.read_text(encoding="utf-8")) or {})
    return config


def parse_args(argv=None):
    p = argparse.ArgumentParser(prog="tss", description="System monitor for Turing Smart Screen 3.5\"")
    p.add_argument("-c", "--config", type=Path, default=ROOT / "config.yaml", help="config file")
    p.add_argument("-t", "--theme", help="theme name (directory in themes/) or path")
    p.add_argument("-b", "--brightness", type=int, help="backlight 0-100%%")
    p.add_argument("-r", "--refresh", type=float, help="seconds between screen updates")
    p.add_argument("-p", "--port", help="serial port or 'auto'")
    p.add_argument("--disk-path", help="mount point for disk widgets (e.g. /host in a container)")
    p.add_argument("--list-themes", action="store_true", help="list available themes and exit")
    p.add_argument("--simulate", type=Path, metavar="PNG",
                   help="do not use the screen, render frames and save the last one to PNG")
    p.add_argument("--seconds", type=int, default=5, help="simulation length in seconds (default 5)")
    p.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return p.parse_args(argv)


def wait_next_tick(period: float = 1.0, stop: threading.Event = None) -> bool:
    """Sleep until the next tick, aligned to wall-clock seconds so the clock changes on time.
    Returns True if `stop` was set meanwhile (the wait ends at once, not at the next tick)."""
    delay = period - (time.time() % period) + 0.01
    if stop is None:
        time.sleep(delay)
        return False
    return stop.wait(delay)


def simulate(theme: Theme, sensors: Sensors, out: Path, seconds: int, period: float = 1.0):
    renderer = Renderer(theme)
    frame = None
    ticks = max(1, round(seconds / period))
    for i in range(ticks):
        frame = renderer.render(sensors.read())
        sent = sum(img.width * img.height for _, _, img in renderer.changes(frame))
        log.debug("tick %d: %d pixels changed", i, sent)
        if i < ticks - 1:
            wait_next_tick(period)
    frame.save(out)
    log.info("Saved %s (%dx%d)", out, *frame.size)


def run(config: dict, theme: Theme, sensors: Sensors):
    lcd = Lcd(config["port"], Orientation.parse(theme.orientation))
    lcd.open()
    if config["reset_on_start"]:
        log.info("Resetting screen")
        lcd.reset()
    lcd.hello()
    lcd.set_orientation(lcd.orientation)
    lcd.set_brightness(config["brightness"])
    lcd.screen_on()
    if (lcd.width, lcd.height) != theme.size:
        raise SystemExit(f"theme size {theme.size} does not match screen {lcd.width}x{lcd.height}")

    renderer = Renderer(theme)
    period = config["refresh"]

    stopping = threading.Event()

    def stop(signum, _frame):
        # Only set a flag: raising here could cut a bitmap transfer in half.
        # The event also wakes the main loop at once (refresh can be 10 s or more).
        stopping.set()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    log.info("Running theme %s, brightness %d%%, refresh every %gs", theme.name, config["brightness"], period)
    try:
        while not stopping.is_set():
            t0 = time.monotonic()
            frame = renderer.render(sensors.read())
            pixels = 0
            try:
                for x, y, img in renderer.changes(frame):
                    lcd.draw(img, x, y)
                    pixels += img.width * img.height
            except OSError as e:
                # Screen unplugged or reset: reconnect and redraw everything
                log.warning("Screen write failed (%s), reconnecting", e)
                lcd.close()
                lcd.open(attempts=1000, delay=2)
                lcd.set_orientation(lcd.orientation)
                lcd.set_brightness(config["brightness"])
                lcd.screen_on()
                renderer.sent = None
                continue
            log.debug("frame: %d px sent in %.0f ms", pixels, (time.monotonic() - t0) * 1000)
            wait_next_tick(period, stopping)
        log.info("Stopping")
    finally:
        try:
            if config["on_exit"] == "off" and lcd.serial is not None:
                lcd.serial.write_timeout = 2  # never block the shutdown for long
                lcd.screen_off()
        except OSError:
            pass
        lcd.close()


def main(argv=None):
    args = parse_args(argv)
    config = load_config(args.config)
    for key in ("theme", "brightness", "port", "refresh", "disk_path"):
        if getattr(args, key) is not None:
            config[key] = getattr(args, key)

    config["refresh"] = max(0.5, float(config["refresh"]))  # below ~0.5 s graph updates outrun the serial link

    level = logging.DEBUG if args.verbose else getattr(logging, str(config["log_level"]).upper(), logging.INFO)
    logging.basicConfig(level=level, format="%(asctime)s [%(levelname)s] %(message)s", datefmt="%H:%M:%S")
    logging.getLogger("PIL").setLevel(logging.INFO)  # PNG decoder debug output is noise

    if args.list_themes:
        print("\n".join(list_themes()))
        return 0

    theme = Theme(config["theme"], config["language"])
    sensors = Sensors(config["net_interface"], config["disk_path"], config["temp_sensor"], config["io_device"])
    if args.simulate:
        simulate(theme, sensors, args.simulate, args.seconds, config["refresh"])
    else:
        run(config, theme, sensors)
    return 0


if __name__ == "__main__":
    sys.exit(main())
