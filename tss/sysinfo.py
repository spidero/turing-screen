"""Optional readings from /proc and /sys: per-core load, processes, thermal state, mount points,
drives, RAID and ZFS, network interfaces and host state.

Every function returns a flat dict of values (numbered like `disk0_percent`) and never raises on a
missing file: boards and kernels differ, so anything not found is simply None or left out.
"""

import os
import re
import socket
import subprocess
from glob import glob
from pathlib import Path
from typing import Optional

import psutil


def read_text(path, default=None) -> Optional[str]:
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return default


def read_int(path, default=None) -> Optional[int]:
    text = read_text(path)
    try:
        return int(text) if text is not None else default
    except ValueError:
        return default


# --- CPU cores and processes --------------------------------------------------------

def cores() -> dict:
    per = psutil.cpu_percent(None, percpu=True)
    out = {f"core{i}_percent": v for i, v in enumerate(per)}
    out["cores_count"] = len(per)
    return out


class ProcessTop:
    """Processes sorted by CPU use, like the top of `htop`. Process objects are kept between reads
    so that cpu_percent() measures the time since the previous read."""

    def __init__(self, count: int = 8):
        self.count = count
        self._procs = {}

    def read(self) -> dict:
        rows, running, seen = [], 0, set()
        mem_total = psutil.virtual_memory().total
        for pid in psutil.pids():
            seen.add(pid)
            proc = self._procs.get(pid)
            try:
                if proc is None:
                    proc = self._procs[pid] = psutil.Process(pid)
                with proc.oneshot():
                    cpu = proc.cpu_percent(None)
                    status = proc.status()
                    rss = proc.memory_info().rss
                    rows.append((cpu, rss, pid, proc.name(), status))
                if status == psutil.STATUS_RUNNING:
                    running += 1
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess, OSError):
                self._procs.pop(pid, None)
        for pid in list(self._procs):
            if pid not in seen:
                del self._procs[pid]
        rows.sort(key=lambda r: (r[0], r[1]), reverse=True)
        out = {"procs_total": len(rows), "procs_running": running}
        for i, (cpu, rss, pid, name, _status) in enumerate(rows[:self.count]):
            out.update({f"proc{i}_name": name, f"proc{i}_pid": pid, f"proc{i}_cpu": cpu, f"proc{i}_mem": rss,
                        f"proc{i}_mem_percent": 100.0 * rss / mem_total if mem_total else None})
        return out


# --- thermal ----------------------------------------------------------------------

def _zone_label(kind: str) -> str:
    for suffix in ("_thermal", "-thermal", "_temp", "-temp"):
        if kind.endswith(suffix):
            kind = kind[: -len(suffix)]
    return kind.replace("x86_pkg", "pkg")


def thermal() -> dict:
    """Thermal zones, the throttling trip point, CPU frequency limits, fans and under-voltage."""
    out = {}
    passive, critical = [], []
    zones = sorted(glob("/sys/class/thermal/thermal_zone*"), key=lambda p: int(re.sub(r"\D", "", p) or 0))
    i = 0
    for zone in zones:
        kind = read_text(f"{zone}/type")
        temp = read_int(f"{zone}/temp")
        if kind is None or temp is None:
            continue
        out[f"temp{i}_name"] = _zone_label(kind)
        out[f"temp{i}_value"] = temp / 1000
        i += 1
        is_cpu = "cpu" in kind or "pkg" in kind or "soc" in kind
        for trip in glob(f"{zone}/trip_point_*_type"):
            trip_type = read_text(trip)
            trip_temp = read_int(trip[: -len("_type")] + "_temp")
            if trip_temp is None or trip_temp <= 0:
                continue
            if trip_type == "passive":
                passive.append((not is_cpu, trip_temp / 1000))
            elif trip_type == "critical":
                critical.append((not is_cpu, trip_temp / 1000))
    out["temps_count"] = i
    # CPU zone first, then the lowest limit
    out["trip_passive"] = min(passive)[1] if passive else None
    out["trip_critical"] = min(critical)[1] if critical else None

    # Frequency limits: scaling_max_freq below cpuinfo_max_freq = capped (thermal or power policy)
    hw_max, cap, capped = None, None, False
    for policy in glob("/sys/devices/system/cpu/cpufreq/policy*"):
        hmax = read_int(f"{policy}/cpuinfo_max_freq")
        smax = read_int(f"{policy}/scaling_max_freq")
        if hmax:
            hw_max = max(hw_max or 0, hmax / 1000)
        if smax:
            cap = max(cap or 0, smax / 1000)
        if hmax and smax and smax < hmax * 0.98:
            capped = True
    out["cpu_freq_max"] = hw_max
    out["cpu_freq_cap"] = cap

    # Cooling devices: CPU frequency cooling with state > 0 = throttling right now; fans by level
    cooling_active, fan_level = False, None
    for dev in glob("/sys/class/thermal/cooling_device*"):
        kind = (read_text(f"{dev}/type") or "").lower()
        cur, top = read_int(f"{dev}/cur_state"), read_int(f"{dev}/max_state")
        if cur is None:
            continue
        if kind.startswith("cpufreq") or kind == "processor":
            cooling_active |= cur > 0
        elif "fan" in kind and top:
            fan_level = max(fan_level or 0.0, 100.0 * cur / top)
    out["fan_level"] = fan_level
    try:
        fans = psutil.sensors_fans()
    except (AttributeError, OSError):
        fans = {}
    rpm = [entry.current for entries in fans.values() for entry in entries]
    out["fan_rpm"] = max(rpm) if rpm else None

    # Raspberry Pi firmware reports under-voltage through the rpi_volt hwmon device
    undervolt = None
    for hw in glob("/sys/class/hwmon/hwmon*"):
        if read_text(f"{hw}/name") == "rpi_volt":
            undervolt = read_int(f"{hw}/in0_lcrit_alarm")
    out["undervoltage"] = undervolt

    out["throttled"] = 1 if (capped or cooling_active or undervolt) else 0
    if undervolt:
        status = "UNDERVOLT"
    elif cooling_active:
        status = "THROTTLED"
    elif capped:
        status = "FREQ CAP"
    else:
        status = "OK"
    out["throttle_status"] = status
    return out


# --- mount points -------------------------------------------------------------------

_SKIP_MOUNTS = ("/boot", "/snap", "/var/lib/docker", "/var/lib/containers", "/var/snap", "/run", "/sys",
                "/proc", "/dev")


def find_mounts(root: str = "/", limit: int = 4) -> list:
    """Real file systems below `root` (one mount point per device, the shortest one).
    Returns [(mount point, label)] where the label has the `root` prefix removed (/host/srv -> /srv)."""
    root = root.rstrip("/") or "/"
    best = {}
    try:
        parts = psutil.disk_partitions(all=False)
    except OSError:
        return []
    for part in parts:
        mount = part.mountpoint
        if root != "/" and mount != root and not mount.startswith(root + "/"):
            continue
        label = (mount[len(root):] or "/") if root != "/" else mount
        if label != "/" and label.startswith(_SKIP_MOUNTS):
            continue
        if not os.path.isdir(mount) or part.fstype in ("squashfs", "overlay", "tmpfs", "devtmpfs"):
            continue
        dev = part.device
        if dev not in best or len(mount) < len(best[dev][0]):
            best[dev] = (mount, label)
    mounts = sorted(best.values(), key=lambda m: (m[1] != "/", m[1]))
    return mounts[:limit]


def mounts_usage(mounts: list) -> dict:
    out = {"disks_count": len(mounts)}
    for i, (path, label) in enumerate(mounts):
        out[f"disk{i}_name"] = label
        try:
            du = psutil.disk_usage(path)
            out.update({f"disk{i}_total": du.total, f"disk{i}_used": du.used, f"disk{i}_free": du.free,
                        f"disk{i}_percent": du.percent})
        except OSError:
            out.update({f"disk{i}_total": None, f"disk{i}_used": None, f"disk{i}_free": None,
                        f"disk{i}_percent": None})
    return out


# --- drives, RAID, ZFS ----------------------------------------------------------------

_SKIP_DRIVES = ("loop", "ram", "zram", "dm-", "md", "sr", "fd", "mtdblock", "nbd")


def _drive_type(name: str, dev: str) -> str:
    if name.startswith("nvme"):
        return "NVMe"
    if name.startswith("mmcblk"):
        return {"SD": "SD", "MMC": "eMMC"}.get(read_text(f"{dev}/device/type") or "", "SD")
    return "HDD" if read_int(f"{dev}/queue/rotational") == 1 else "SSD"


def drive_list() -> list:
    """Whole block devices: [(name, sysfs dir)], skipping virtual ones and mmc boot partitions."""
    out = []
    for dev in sorted(glob("/sys/block/*")):
        name = os.path.basename(dev)
        if name.startswith(_SKIP_DRIVES) or "boot" in name or "rpmb" in name:
            continue
        if (read_int(f"{dev}/size") or 0) == 0:
            continue
        out.append((name, dev))
    return out


def drives(prev: dict, now: float, limit: int = 6) -> dict:
    """Drive model, size, type, temperature (drivetemp / NVMe hwmon) and read/write rates.
    `prev` keeps counters between calls."""
    try:
        counters = psutil.disk_io_counters(perdisk=True) or {}
    except (OSError, RuntimeError):
        counters = {}
    out = {}
    temps = []
    items = drive_list()[:limit]
    for i, (name, dev) in enumerate(items):
        model = read_text(f"{dev}/device/model") or read_text(f"{dev}/device/name") or ""
        temp = None
        for path in glob(f"{dev}/device/hwmon*/temp1_input") + glob(f"{dev}/device/hwmon/hwmon*/temp1_input"):
            temp = (read_int(path) or 0) / 1000 or None
            if temp:
                temps.append(temp)
                break
        out.update({f"drive{i}_name": name, f"drive{i}_model": model.strip(),
                    f"drive{i}_size": (read_int(f"{dev}/size") or 0) * 512,
                    f"drive{i}_type": _drive_type(name, dev), f"drive{i}_temp": temp,
                    f"drive{i}_read": None, f"drive{i}_write": None})
        c = counters.get(name)
        if c is not None:
            last = prev.get(name)
            if last:
                dt = max(now - last[0], 1e-3)
                out[f"drive{i}_read"] = max(0.0, (c.read_bytes - last[1]) / dt)
                out[f"drive{i}_write"] = max(0.0, (c.write_bytes - last[2]) / dt)
            else:
                out[f"drive{i}_read"] = out[f"drive{i}_write"] = 0.0
            prev[name] = (now, c.read_bytes, c.write_bytes)
    out["drives_count"] = len(items)
    out["drives_temp_max"] = max(temps) if temps else None
    return out


_MD_HEAD = re.compile(r"^(md\S+)\s*:\s*(\S+)\s*(?:\((?:auto-)?read-only\)\s*)?(raid\d+|linear|multipath)?")
_MD_DISKS = re.compile(r"\[(\d+)/(\d+)\]\s*\[([U_]+)\]")
_MD_SYNC = re.compile(r"(recovery|resync|reshape|check|repair)\s*=\s*([\d.]+)%")


def parse_mdstat(text: str) -> list:
    """Arrays from /proc/mdstat: [{name, level, state, disks, degraded, action, sync}]."""
    arrays, cur = [], None
    for line in text.splitlines():
        head = _MD_HEAD.match(line)
        if head:
            cur = {"name": head.group(1), "state": head.group(2), "level": head.group(3) or "",
                   "disks": "", "degraded": 0, "action": None, "sync": None}
            arrays.append(cur)
            continue
        if cur is None:
            continue
        disks = _MD_DISKS.search(line)
        if disks:
            cur["disks"] = f"[{disks.group(3)}]"
            cur["degraded"] = 1 if "_" in disks.group(3) or int(disks.group(2)) < int(disks.group(1)) else 0
        sync = _MD_SYNC.search(line)
        if sync:
            cur["action"], cur["sync"] = sync.group(1), float(sync.group(2))
        if not line.strip():
            cur = None
    return arrays


def raid() -> dict:
    text = read_text("/proc/mdstat", "")
    arrays = parse_mdstat(text)
    out = {"raid_count": len(arrays), "raid_degraded": sum(a["degraded"] for a in arrays)}
    for i, a in enumerate(arrays):
        if a["degraded"]:
            status = "DEGRADED"
        elif a["action"]:
            status = f"{a['action']} {a['sync']:.1f}%"
        elif a["state"] != "active":
            status = a["state"].upper()
        else:
            status = "OK"
        out.update({f"raid{i}_name": a["name"], f"raid{i}_level": a["level"], f"raid{i}_state": a["state"],
                    f"raid{i}_disks": a["disks"], f"raid{i}_degraded": a["degraded"],
                    f"raid{i}_sync": a["sync"], f"raid{i}_status": status,
                    f"raid{i}_alert": 2 if a["degraded"] else (1 if a["action"] else 0)})
    return out


def zfs() -> dict:
    """Pool health from OpenZFS kstats (/proc/spl/kstat/zfs/<pool>/state), no zpool binary needed."""
    pools = sorted(glob("/proc/spl/kstat/zfs/*/state"))
    out = {"zpools_count": len(pools)}
    for i, path in enumerate(pools):
        state = read_text(path) or "UNKNOWN"
        out.update({f"zpool{i}_name": Path(path).parent.name, f"zpool{i}_state": state,
                    f"zpool{i}_alert": 0 if state == "ONLINE" else 2})
    return out


# --- network interfaces ---------------------------------------------------------------

_SKIP_IFACES = ("lo", "docker", "br-", "veth", "virbr", "vnet", "cni", "flannel", "kube", "dummy")


def list_interfaces(limit: int = 4) -> list:
    """Physical and VPN interfaces (Wi-Fi, Ethernet, WireGuard, Tailscale), the ones with traffic first."""
    try:
        stats = psutil.net_if_stats()
        counters = psutil.net_io_counters(pernic=True)
    except OSError:
        return []
    # Bridges (Docker, LXD/Incus, libvirt) only repeat the traffic of their members
    names = [n for n in stats if not n.startswith(_SKIP_IFACES) and not os.path.isdir(f"/sys/class/net/{n}/bridge")]
    names.sort(key=lambda n: (not stats[n].isup, -(counters[n].bytes_recv if n in counters else 0)))
    return names[:limit]


def interfaces(names: list, prev: dict, now: float) -> dict:
    try:
        stats = psutil.net_if_stats()
        addrs = psutil.net_if_addrs()
        counters = psutil.net_io_counters(pernic=True)
    except OSError:
        return {}
    out = {"ifaces_count": len(names)}
    for i, name in enumerate(names):
        st = stats.get(name)
        ip = next((a.address for a in addrs.get(name, []) if a.family == socket.AF_INET), None)
        out.update({f"if{i}_name": name, f"if{i}_ip": ip, f"if{i}_up_state": 1 if st and st.isup else 0,
                    f"if{i}_state": "UP" if st and st.isup else "DOWN",
                    f"if{i}_speed": st.speed if st and st.speed > 0 else None,
                    f"if{i}_down": None, f"if{i}_up": None, f"if{i}_rx": None, f"if{i}_tx": None})
        c = counters.get(name)
        if c is None:
            continue
        out[f"if{i}_rx"], out[f"if{i}_tx"] = c.bytes_recv, c.bytes_sent
        last = prev.get(name)
        if last:
            dt = max(now - last[0], 1e-3)
            out[f"if{i}_down"] = max(0.0, (c.bytes_recv - last[1]) / dt)
            out[f"if{i}_up"] = max(0.0, (c.bytes_sent - last[2]) / dt)
        else:
            out[f"if{i}_down"] = out[f"if{i}_up"] = 0.0
        prev[name] = (now, c.bytes_recv, c.bytes_sent)
    return out


def tcp_established() -> Optional[int]:
    """Established TCP connections of the host network namespace (from /proc/net/tcp, no root needed)."""
    total, found = 0, False
    for path in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            with open(path, encoding="ascii") as f:
                next(f, None)
                total += sum(1 for line in f if line.split()[3:4] == ["01"])
                found = True
        except OSError:
            pass
    return total if found else None


def default_gateway() -> Optional[str]:
    """IPv4 default gateway from /proc/net/route."""
    try:
        with open("/proc/net/route", encoding="ascii") as f:
            for line in f.readlines()[1:]:
                fields = line.split()
                if len(fields) > 3 and fields[1] == "00000000" and int(fields[3], 16) & 2:
                    return socket.inet_ntoa(int(fields[2], 16).to_bytes(4, "little"))
    except (OSError, ValueError):
        pass
    return None


# --- host state -----------------------------------------------------------------------

def os_name(root: str = "/") -> Optional[str]:
    text = read_text(os.path.join(root, "etc/os-release"), "")
    for line in text.splitlines():
        if line.startswith("PRETTY_NAME="):
            return line.split("=", 1)[1].strip().strip('"')
    return None


def failed_units() -> Optional[int]:
    """Number of failed systemd units, None where systemctl is not available (e.g. in a container)."""
    try:
        result = subprocess.run(["systemctl", "list-units", "--state=failed", "--no-legend", "--plain"],
                                capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode not in (0, 1):
        return None
    return sum(1 for line in result.stdout.splitlines() if line.strip())


def host_state(root: str = "/") -> dict:
    failed = failed_units()
    reboot = os.path.exists(os.path.join(root, "run/reboot-required")) or \
        os.path.exists(os.path.join(root, "var/run/reboot-required"))
    try:
        users = len({u.name for u in psutil.users()})
    except OSError:
        users = None
    return {
        "os_name": os_name(root), "kernel": os.uname().release, "arch": os.uname().machine,
        "failed_units": failed,
        "failed_status": "--" if failed is None else ("OK" if failed == 0 else f"{failed} FAILED"),
        "reboot_required": 1 if reboot else 0,
        "reboot_status": "REBOOT NEEDED" if reboot else "no reboot needed",
        "users": users,
    }
