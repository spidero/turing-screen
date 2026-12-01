"""System data collected once per tick and exposed to themes as a flat dict of values."""

import datetime as dt
import os
import re
import socket
import time
from typing import Iterable, Optional

import psutil

from . import sysinfo


def local_ip() -> Optional[str]:
    """IP of the interface used for outgoing traffic (UDP connect sends no packets)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except OSError:
        return None


def default_interface() -> Optional[str]:
    """First interface that is up and has an IPv4 address (skips loopback and virtual ones)."""
    stats = psutil.net_if_stats()
    for name, addrs in psutil.net_if_addrs().items():
        if name == "lo" or name.startswith(("docker", "br-", "veth", "virbr", "tailscale")):
            continue
        if stats.get(name) and stats[name].isup and any(a.family == socket.AF_INET for a in addrs):
            return name
    return None


# Optional groups of values: computed only when the theme uses a value whose name matches
GROUPS = {
    "cores": r"core\d|cores_",
    "procs": r"proc\d|procs_",
    "thermal": r"temp\d|temps_|temp_headroom|trip_|cpu_freq_max|cpu_freq_cap|cpu_freq_percent|fan_|"
               r"undervoltage|throttl",
    "disks": r"disk\d|disks_",
    "drives": r"drive",
    "raid": r"raid",
    "zfs": r"zpool",
    "ifaces": r"if\d|ifaces_",
    "tcp": r"tcp_",
    "host": r"os_name|kernel|arch|failed_|reboot_required|users",
    "ping": r"ping",
    "services": r"svc\d|services_",
    "dns": r"dns_",
    "public_ip": r"public_ip",
    "weather": r"weather_|fc\d",
}

DEFAULT_PING = [{"name": "gateway", "host": "gateway"}, {"name": "1.1.1.1", "host": "1.1.1.1"},
                {"name": "8.8.8.8", "host": "8.8.8.8"}]


def wanted_groups(keys: Optional[Iterable[str]]) -> set:
    """Groups needed for the given value names; None = all groups."""
    if keys is None:
        return set(GROUPS)
    keys = list(keys)
    return {name for name, pattern in GROUPS.items() if any(re.match(pattern, k) for k in keys)}


class Sensors:
    def __init__(self, net_interface: str = "auto", disk_path: str = "/", temp_sensor: str = "auto",
                 io_device: str = "auto", options: Optional[dict] = None, keys: Optional[Iterable[str]] = None):
        options = options or {}
        self.options = options
        self.groups = wanted_groups(keys)
        self.net_interface = default_interface() if net_interface == "auto" else net_interface
        self.disk_path = disk_path
        self.temp_sensor = temp_sensor
        self.hostname = socket.gethostname()
        self._ip = None
        self._ip_checked = 0.0
        self._net_prev = None
        self._cache = {}  # name -> (time, value) for slow, slowly changing readings
        self.io_device = self._device_of(disk_path) if io_device == "auto" else io_device
        self._io_prev = None
        self._cpu_prev = None
        self._temp_range = (None, None)
        psutil.cpu_percent(None)  # first call only primes the counter
        self._setup_groups(options, disk_path)

    def _setup_groups(self, options: dict, disk_path: str):
        g = self.groups
        root = options.get("host_root", "auto")
        if root == "auto":
            root = disk_path if disk_path != "/" and os.path.isfile(os.path.join(disk_path, "etc/os-release")) else "/"
        self.host_root = root
        if "cores" in g:
            psutil.cpu_percent(None, percpu=True)
        self._top = sysinfo.ProcessTop(int(options.get("processes", 8))) if "procs" in g else None
        mounts = options.get("disks", "auto")
        if "disks" in g:
            if mounts == "auto":
                self._mounts = sysinfo.find_mounts(root)
            else:
                self._mounts = [(m["path"], m.get("name", m["path"])) if isinstance(m, dict) else (str(m), str(m))
                                for m in mounts]
        ifaces = options.get("interfaces", "auto")
        if "ifaces" in g:
            self._ifaces = sysinfo.list_interfaces() if ifaces == "auto" else list(ifaces)
        self._drive_prev, self._if_prev = {}, {}
        self.probes = []
        if "ping" in g:
            from .probes import PingProbe
            ping = options.get("ping") or {}
            self.probes.append(PingProbe(ping.get("targets") or DEFAULT_PING, ping.get("interval", 5),
                                         ping.get("method", "auto"), ping.get("port", 80),
                                         ping.get("timeout", 1.0)).start())
        if "services" in g and options.get("services"):
            from .probes import ServiceProbe
            self.probes.append(ServiceProbe(options["services"], options.get("services_interval", 30)).start())
        if "dns" in g:
            from .dnsfilter import DnsFilterProbe
            dns = dict(options.get("dns_filter") or {})
            kind = dns.pop("type", "pihole")
            self.probes.append(DnsFilterProbe(kind, **dns).start())
        if "weather" in g:
            from .weather import WeatherProbe
            weather = dict(options.get("weather") or {})
            if not weather:
                raise SystemExit("the theme shows weather: set `weather:` in config.yaml (see README)")
            weather.setdefault("language", options.get("language", "pl"))
            self.probes.append(WeatherProbe(**weather).start())
        if "public_ip" in g and (options.get("public_ip") or {}).get("url"):
            from .probes import PublicIpProbe
            pub = options["public_ip"]
            self.probes.append(PublicIpProbe(pub["url"], pub.get("interval", 600)).start())

    def close(self):
        for probe in self.probes:
            probe.stop()

    def _temperatures(self) -> dict:
        try:
            temps = psutil.sensors_temperatures()
        except (AttributeError, OSError):
            return {}
        out = {}
        for name, entries in temps.items():
            if entries:
                out[name] = entries[0].current
        return out

    def _cpu_temp(self, temps: dict) -> Optional[float]:
        if self.temp_sensor != "auto":
            return temps.get(self.temp_sensor)
        for key in ("cpu_thermal", "coretemp", "k10temp", "cpu-thermal", "soc_thermal"):
            if key in temps:
                return temps[key]
        for key, value in temps.items():
            if "cpu" in key:
                return value
        return next(iter(temps.values()), None)

    @staticmethod
    def _device_of(path: str) -> Optional[str]:
        """Block device (e.g. mmcblk0p1) holding the mount point `path`; None = all disks."""
        try:
            for part in psutil.disk_partitions(all=False):
                if part.mountpoint == path and part.device.startswith("/dev/"):
                    return part.device.rsplit("/", 1)[-1]
        except OSError:
            pass
        return None

    def _io(self, now: float) -> dict:
        """Disk read/write rates and busy share (like iostat %util) since the previous read."""
        out = dict(io_device=self.io_device or "all", io_read=None, io_write=None, io_busy=None,
                   io_read_total=None, io_write_total=None)
        try:
            if self.io_device:
                c = psutil.disk_io_counters(perdisk=True).get(self.io_device)
            else:
                c = psutil.disk_io_counters(perdisk=False)
        except (OSError, RuntimeError):
            c = None
        if c is None:
            return out
        busy = getattr(c, "busy_time", None)  # ms, Linux only
        out.update(io_read_total=c.read_bytes, io_write_total=c.write_bytes)
        if self._io_prev:
            t0, r0, w0, b0 = self._io_prev
            dt = max(now - t0, 1e-3)
            out["io_read"] = max(0.0, (c.read_bytes - r0) / dt)
            out["io_write"] = max(0.0, (c.write_bytes - w0) / dt)
            if busy is not None and b0 is not None:
                out["io_busy"] = min(100.0, max(0.0, (busy - b0) / (dt * 1000) * 100))
        else:
            out.update(io_read=0.0, io_write=0.0, io_busy=0.0 if busy is not None else None)
        self._io_prev = (now, c.read_bytes, c.write_bytes, busy)
        return out

    def _iowait(self) -> Optional[float]:
        """Share of CPU time spent waiting for I/O since the previous read (Linux)."""
        t = psutil.cpu_times()
        wait = getattr(t, "iowait", None)
        if wait is None:
            return None
        total = sum(t)
        prev, self._cpu_prev = self._cpu_prev, (wait, total)
        if not prev or total <= prev[1]:
            return 0.0
        return 100.0 * (wait - prev[0]) / (total - prev[1])

    def _cached(self, name: str, ttl: float, func):
        now = time.monotonic()
        hit = self._cache.get(name)
        if hit is None or now - hit[0] >= ttl:
            hit = (now, func())
            self._cache[name] = hit
        return hit[1]

    def _disk(self) -> dict:
        try:
            du = psutil.disk_usage(self.disk_path)
            return dict(disk_total=du.total, disk_used=du.used, disk_free=du.free, disk_percent=du.percent)
        except OSError:
            return dict(disk_total=None, disk_used=None, disk_free=None, disk_percent=None)

    def read(self) -> dict:
        now = time.monotonic()
        v = {
            "hostname": self.hostname,
            "now": dt.datetime.now(),
            "uptime": time.time() - psutil.boot_time(),
            "net_interface": self.net_interface or "-",
        }

        # IP can change (DHCP, Wi-Fi reconnect): refresh every 30 s
        if now - self._ip_checked > 30 or self._ip is None:
            self._ip = local_ip()
            self._ip_checked = now
        v["ip"] = self._ip

        # CPU
        v["cpu_percent"] = psutil.cpu_percent(None)
        freq = psutil.cpu_freq()
        v["cpu_freq"] = freq.current if freq else None  # MHz
        v["cpu_ghz"] = freq.current / 1000 if freq else None
        v["load1"], v["load5"], v["load15"] = psutil.getloadavg()
        v["cpu_count"] = psutil.cpu_count() or 1
        v["load_percent"] = 100.0 * v["load1"] / v["cpu_count"]  # 100 % = all cores busy
        # sensors_temperatures() reads every hwmon/thermal file: refresh every 2 s only
        temps = self._cached("temps", 2.0, self._temperatures)
        v["cpu_temp"] = self._cpu_temp(temps)
        v["gpu_temp"] = temps.get("gpu_thermal")

        # Memory ("free" means available to applications, like `free -h` column "available")
        mem = psutil.virtual_memory()
        v["mem_total"] = mem.total
        v["mem_used"] = mem.total - mem.available
        v["mem_free"] = mem.available
        v["mem_percent"] = 100.0 * (mem.total - mem.available) / mem.total

        # Disk usage changes slowly
        v.update(self._cached("disk", 10.0, self._disk))

        # Network: rate since the previous read
        v.update(net_down=None, net_up=None, net_rx=None, net_tx=None)
        if self.net_interface:
            counters = psutil.net_io_counters(pernic=True).get(self.net_interface)
            if counters:
                v["net_rx"], v["net_tx"] = counters.bytes_recv, counters.bytes_sent
                if self._net_prev:
                    t0, rx0, tx0 = self._net_prev
                    dt_s = max(now - t0, 1e-3)
                    v["net_down"] = max(0.0, (counters.bytes_recv - rx0) / dt_s)
                    v["net_up"] = max(0.0, (counters.bytes_sent - tx0) / dt_s)
                else:
                    v["net_down"] = v["net_up"] = 0.0
                self._net_prev = (now, counters.bytes_recv, counters.bytes_sent)
        # Disk I/O (the usual bottleneck of SD-card boards)
        v.update(self._io(now))
        v["cpu_iowait"] = self._iowait()

        # Session minimum / maximum of the CPU temperature
        lo, hi = self._temp_range
        t = v["cpu_temp"]
        if t is not None:
            lo, hi = min(lo, t) if lo is not None else t, max(hi, t) if hi is not None else t
            self._temp_range = (lo, hi)
        v["cpu_temp_min"], v["cpu_temp_max"] = lo, hi

        swap = psutil.swap_memory()
        v.update(swap_total=swap.total, swap_used=swap.used, swap_percent=swap.percent)
        self._optional(now, v)
        return v

    def _optional(self, now: float, v: dict):
        g = self.groups
        if "cores" in g:
            v.update(sysinfo.cores())
        if self._top is not None:
            v.update(self._top.read())
        if "thermal" in g:
            v.update(self._cached("thermal", 2.0, sysinfo.thermal))
            fmax, trip = v.get("cpu_freq_max"), v.get("trip_passive")
            v["cpu_freq_percent"] = 100.0 * v["cpu_freq"] / fmax if fmax and v["cpu_freq"] else None
            v["temp_headroom"] = trip - v["cpu_temp"] if trip and v["cpu_temp"] is not None else None
        if "disks" in g:
            v.update(self._cached("disks", 10.0, lambda: sysinfo.mounts_usage(self._mounts)))
        if "drives" in g:
            v.update(sysinfo.drives(self._drive_prev, now))
        if "raid" in g:
            v.update(self._cached("raid", 5.0, sysinfo.raid))
        if "zfs" in g:
            v.update(self._cached("zfs", 10.0, sysinfo.zfs))
        if "ifaces" in g:
            v.update(sysinfo.interfaces(self._ifaces, self._if_prev, now))
        if "tcp" in g:
            v["tcp_established"] = sysinfo.tcp_established()
        if "host" in g:
            v.update(self._cached("host", 60.0, lambda: sysinfo.host_state(self.host_root)))
        if "public_ip" in g:
            v.setdefault("public_ip", None)
        for probe in self.probes:
            v.update(probe.values())
