#!/usr/bin/env python3
"""Render every theme with sample data into docs/screenshots/<theme>.png (no screen, no real host data).

Usage: .venv/bin/python tools/screenshots.py
"""

import datetime as dt
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tss.theme import Renderer, Theme, list_themes  # noqa: E402

GiB = 1024 ** 3


def sample(i: int) -> dict:
    """Deterministic, plausible values for tick i (smooth waves, no randomness)."""
    cpu = 22 + 18 * math.sin(i / 5) + 12 * math.sin(i / 2.3) + (35 if 30 <= i <= 38 else 0)
    cpu = max(2.0, min(97.0, cpu))
    down = max(0.0, 380_000 + 300_000 * math.sin(i / 4) + (1_400_000 if 18 <= i <= 26 else 0))
    up = max(0.0, 28_000 + 20_000 * math.sin(i / 3 + 1))
    load1 = 0.55 + cpu / 60
    return {
        "hostname": "orangepi", "ip": "192.168.1.50", "net_interface": "wlan0",
        "now": dt.datetime(2026, 11, 29, 14, 31, 0) + dt.timedelta(seconds=i),
        "uptime": 3 * 86400 + 5 * 3600 + 42 * 60 + i,
        "cpu_percent": cpu, "cpu_freq": 1512.0, "cpu_ghz": 1.512,
        "cpu_temp": 47 + cpu / 6, "gpu_temp": 45 + cpu / 8,
        "load1": load1, "load5": 0.92, "load15": 0.81, "cpu_count": 4, "load_percent": 100 * load1 / 4,
        "mem_total": 1.94 * GiB, "mem_used": 0.61 * GiB, "mem_free": 1.33 * GiB, "mem_percent": 31.4,
        "disk_total": 6.9 * GiB, "disk_used": 5.1 * GiB, "disk_free": 1.8 * GiB, "disk_percent": 74.0,
        "net_down": down, "net_up": up, "net_rx": 2.7 * GiB + i * down, "net_tx": 0.31 * GiB + i * up,
    }


def main():
    out_dir = ROOT / "docs" / "screenshots"
    out_dir.mkdir(parents=True, exist_ok=True)
    for name in list_themes():
        theme = Theme(name)
        renderer = Renderer(theme)
        frame = None
        for i in range(60):  # fill graph history, one tick per "second"
            frame = renderer.render(sample(i), now=float(i))
        path = out_dir / f"{name}.png"
        frame.save(path, optimize=True)
        print(path.relative_to(ROOT))


if __name__ == "__main__":
    main()
