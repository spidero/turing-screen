"""System data collected once per tick and exposed to themes as a flat dict of values."""

import datetime as dt
import socket
import time
from typing import Optional

import psutil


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


class Sensors:
    def __init__(self, net_interface: str = "auto", disk_path: str = "/", temp_sensor: str = "auto",
                 io_device: str = "auto"):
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
        psutil.cpu_percent(None)  # first call only primes the counter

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
        return v
