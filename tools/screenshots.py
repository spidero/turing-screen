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
    # SD card: background writes with bursts (logs, apt, docker) and occasional reads
    write = max(0.0, 90_000 + 70_000 * math.sin(i / 3) + (2_600_000 if 40 <= i <= 47 else 0))
    read = max(0.0, 40_000 + 35_000 * math.sin(i / 6 + 2) + (900_000 if 12 <= i <= 15 else 0))
    busy = min(100.0, 6 + write / 40_000 + read / 60_000)
    return {
        "hostname": "sbc-node", "ip": "192.168.1.50", "net_interface": "wlan0",
        "now": dt.datetime(2026, 11, 29, 14, 31, 0) + dt.timedelta(seconds=i),
        "uptime": 3 * 86400 + 5 * 3600 + 42 * 60 + i,
        "cpu_percent": cpu, "cpu_freq": 1512.0, "cpu_ghz": 1.512,
        "cpu_temp": 47 + cpu / 6, "gpu_temp": 45 + cpu / 8,
        "load1": load1, "load5": 0.92, "load15": 0.81, "cpu_count": 4, "load_percent": 100 * load1 / 4,
        "mem_total": 1.94 * GiB, "mem_used": 0.61 * GiB, "mem_free": 1.33 * GiB, "mem_percent": 31.4,
        "disk_total": 6.9 * GiB, "disk_used": 5.1 * GiB, "disk_free": 1.8 * GiB, "disk_percent": 74.0,
        "net_down": down, "net_up": up, "net_rx": 2.7 * GiB + i * down, "net_tx": 0.31 * GiB + i * up,
        "io_device": "mmcblk0p1", "io_read": read, "io_write": write, "io_busy": busy,
        "io_read_total": 1.2 * GiB, "io_write_total": 3.4 * GiB, "cpu_iowait": busy / 4,
        **extra(i, cpu),
    }


def extra(i: int, cpu: float) -> dict:
    """Values of the optional groups (cores, processes, thermal, disks, drives, network, services, DNS)."""
    TiB = 1024 ** 4
    v = {"swap_total": 0.97 * GiB, "swap_used": 0.12 * GiB, "swap_percent": 12.4,
         "cpu_temp_min": 44.0, "cpu_temp_max": 63.0, "cores_count": 4, "procs_total": 156, "procs_running": 2}
    for c in range(4):
        v[f"core{c}_percent"] = max(1.0, min(99.0, cpu + 14 * math.sin(i / 3 + c * 1.7)))
    procs = [("python3", 4.1, 23.1), ("dockerd", 1.9, 41.0), ("containerd", 1.2, 28.4), ("pihole-FTL", 0.9, 19.8),
             ("sshd", 0.6, 6.2), ("systemd-journal", 0.4, 12.5), ("NetworkManager", 0.3, 14.7),
             ("chronyd", 0.1, 2.9)]
    for p, (name, pcpu, mem_m) in enumerate(procs):
        v.update({f"proc{p}_name": name, f"proc{p}_pid": [812, 655, 521, 1043, 977, 287, 604, 590][p],
                  f"proc{p}_cpu": pcpu + (cpu / 20 if p == 0 else 0), f"proc{p}_mem": mem_m * 1024 ** 2,
                  f"proc{p}_mem_percent": 100 * mem_m / 1986})
    temp = 47 + cpu / 6
    zones = [("cpu", temp), ("gpu", temp - 2.1), ("ve", temp - 2.6), ("ddr", temp - 1.4)]
    for z, (name, value) in enumerate(zones):
        v.update({f"temp{z}_name": name, f"temp{z}_value": value})
    v.update(temps_count=4, trip_passive=85.0, trip_critical=100.0, cpu_freq_max=1512.0, cpu_freq_cap=1512.0,
             cpu_freq_percent=100 * (1008 + 504 * (cpu > 40)) / 1512, temp_headroom=85 - temp, fan_level=None,
             fan_rpm=None, undervoltage=None, throttled=0, throttle_status="OK")
    v["cpu_freq"] = 1008.0 + 504 * (cpu > 40)
    # mount points
    for d, (name, total, used) in enumerate([("/", 6.9, 4.3), ("/srv", 916.0, 611.0), ("/mnt/backup", 3726.0, 3400.0)]):
        v.update({f"disk{d}_name": name, f"disk{d}_total": total * GiB, f"disk{d}_used": used * GiB,
                  f"disk{d}_free": (total - used) * GiB, f"disk{d}_percent": 100 * used / total})
    v["disks_count"] = 3
    # drives
    drives = [("mmcblk0", "SA08G", 7.4 * GiB, "SD", None), ("sda", "WDC WD40EFRX-68N", 3.64 * TiB, "HDD", 38.0),
              ("sdb", "WDC WD40EFRX-68N", 3.64 * TiB, "HDD", 39.0), ("nvme0n1", "Samsung SSD 980", 0.93 * TiB, "NVMe", 44.0)]
    for d, (name, model, size, kind, t) in enumerate(drives):
        v.update({f"drive{d}_name": name, f"drive{d}_model": model, f"drive{d}_size": size, f"drive{d}_type": kind,
                  f"drive{d}_temp": t, f"drive{d}_read": max(0.0, 2e5 * math.sin(i / 4 + d)) * (d + 1),
                  f"drive{d}_write": max(0.0, 9e4 * math.sin(i / 5 + d * 2))})
    v.update(drives_count=4, drives_temp_max=44.0, raid_count=1, raid_degraded=0, raid0_name="md0",
             raid0_level="raid1", raid0_state="active", raid0_disks="[UU]", raid0_degraded=0, raid0_sync=None,
             raid0_status="OK", raid0_alert=0, zpools_count=1, zpool0_name="tank", zpool0_state="ONLINE",
             zpool0_alert=0)
    # host
    v.update(os_name="Debian GNU/Linux 12 (bookworm)", kernel="6.12.58-current-sunxi64", arch="aarch64",
             failed_units=0, failed_status="OK", reboot_required=0, reboot_status="no reboot needed", users=1,
             tcp_established=23, public_ip="203.0.113.24")
    services = [("ssh", 1.2), ("pi-hole", 2.4), ("nextcloud", 8.1), ("jellyfin", 5.6), ("grafana", None),
                ("mqtt", 1.9)]
    for s, (name, ms) in enumerate(services):
        v.update({f"svc{s}_name": name, f"svc{s}_ms": ms, f"svc{s}_ok": int(ms is not None),
                  f"svc{s}_fail": int(ms is None), f"svc{s}_state": "UP" if ms is not None else "DOWN"})
    v.update(services_count=6, services_down=1)
    # ping: gateway, Cloudflare, Google; one lost packet
    for p, (name, host, base) in enumerate([("gateway", "192.168.1.1", 3.0), ("1.1.1.1", "1.1.1.1", 14.0),
                                            ("8.8.8.8", "8.8.8.8", 21.0)]):
        ms = base + base * 0.25 * math.sin(i / 3 + p) + (25 if p == 2 and 33 <= i <= 35 else 0)
        lost = p == 1 and i == 41
        v.update({f"ping{p}_name": name, f"ping{p}_host": host, f"ping{p}_ms": None if lost else ms,
                  f"ping{p}_avg": base * 1.05, f"ping{p}_jitter": base * 0.12, f"ping{p}_loss": 5.0 if p == 1 else 0.0,
                  f"ping{p}_ok": int(not lost), f"ping{p}_fail": int(lost)})
    v["ping_method"] = "tcp"
    ifaces = [("wlan0", "192.168.1.50", 1, 3.8e5, 2.9e4), ("eth0", "192.168.1.51", 1, 1.4e6, 3.1e5),
              ("wg0", "10.8.0.1", 1, 4.2e4, 1.1e4), ("tailscale0", "100.101.102.103", 0, 0.0, 0.0)]
    for n, (name, ip, up, down, upl) in enumerate(ifaces):
        wave = 1 + 0.5 * math.sin(i / 4 + n)
        v.update({f"if{n}_name": name, f"if{n}_ip": ip, f"if{n}_up_state": up, f"if{n}_state": "UP" if up else "DOWN",
                  f"if{n}_speed": 1000 if name == "eth0" else None, f"if{n}_down": down * wave,
                  f"if{n}_up": upl * wave, f"if{n}_rx": 2.1 * GiB * (n + 1), f"if{n}_tx": 0.4 * GiB * (n + 1)})
    v["ifaces_count"] = 4
    # Pi-hole
    qpm = 42 + 18 * math.sin(i / 6) + (60 if 20 <= i <= 24 else 0)
    v.update(dns_name="Pi-hole", dns_ok=1, dns_status="enabled", dns_enabled=1, dns_alert=0,
             dns_queries=48213.0 + i * 40, dns_blocked=9127.0 + i * 8, dns_blocked_percent=18.9,
             dns_clients=14.0, dns_domains=178432.0, dns_cached=21877.0, dns_forwarded=17209.0,
             dns_qpm=qpm, dns_bpm=qpm * (0.15 + 0.08 * math.sin(i / 5)), dns_avg_ms=None)
    # weather (shape of the wbieszczady.eu / Open-Meteo readings)
    v.update(weather_ok=1, weather_city="Cisna", weather_temp=-4.8, weather_feels=-8.4,
             weather_desc="zachmurzenie umiarkowane", weather_icon="04d", weather_wind=2.2, weather_humidity=68.0,
             weather_pressure=1039.0, weather_sunrise="07:04", weather_sunset="15:35",
             weather_updated=dt.datetime(2026, 11, 29, 14, 25, 9))
    forecast = [(-6, -4, 0, "04d", "zachmurzenie umiarkowane"), (-5, 1, 0, "02d", "zachmurzenie małe"),
                (-6, 3, 80, "10d", "słaby deszcz"), (-2, 0, 55, "13d", "słabe opady śniegu"),
                (-4, -1, 95, "11d", "burza")]
    for d, (lo, hi, rain, icon, desc) in enumerate(forecast):
        v.update({f"fc{d}_date": dt.datetime(2026, 11, 29) + dt.timedelta(days=d), f"fc{d}_min": float(lo),
                  f"fc{d}_max": float(hi), f"fc{d}_rain": float(rain), f"fc{d}_icon": icon, f"fc{d}_desc": desc})
    return v


def main():
    out_dir = ROOT / "docs" / "screenshots"
    out_dir.mkdir(parents=True, exist_ok=True)
    for name in list_themes():
        theme = Theme(name)
        renderer = Renderer(theme)
        frame = None
        for i in range(60):  # fill graph history
            frame = renderer.render(sample(i), now=float(i * 30))  # 30 s steps fill slow graphs too
        path = out_dir / f"{name}.png"
        frame.save(path, optimize=True)
        print(path.relative_to(ROOT))


if __name__ == "__main__":
    main()
