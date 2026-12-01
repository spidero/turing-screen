"""Network checks that may take a while (ping, TCP services, DNS filter API, public IP).

They run in one background thread each, so a slow or unreachable host never delays the screen;
read() returns the latest results at once.
"""

import logging
import socket
import struct
import threading
import time
from collections import deque
from typing import Optional

from .sysinfo import default_gateway

log = logging.getLogger(__name__)


class Poller:
    """Calls poll() every `interval` seconds in a daemon thread; values() returns the last result."""

    def __init__(self, interval: float):
        self.interval = max(1.0, float(interval))
        self._values = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None

    def start(self):
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name=type(self).__name__, daemon=True)
            self._thread.start()
        return self

    def stop(self):
        self._stop.set()

    def _run(self):
        while not self._stop.is_set():
            try:
                result = self.poll()
            except Exception as e:  # a broken check must not kill the thread
                log.warning("%s: %s", type(self).__name__, e)
                result = None
            if result is not None:
                with self._lock:
                    self._values = result
            self._stop.wait(self.interval)

    def poll(self) -> Optional[dict]:
        raise NotImplementedError

    def values(self) -> dict:
        with self._lock:
            return dict(self._values)


# --- ping -----------------------------------------------------------------------------

def _checksum(data: bytes) -> int:
    if len(data) % 2:
        data += b"\0"
    total = sum(struct.unpack(f"!{len(data) // 2}H", data))
    total = (total >> 16) + (total & 0xFFFF)
    total += total >> 16
    return ~total & 0xFFFF


def icmp_ping(host: str, timeout: float = 1.0, seq: int = 1) -> Optional[float]:
    """Round trip in ms through an unprivileged ICMP socket (needs net.ipv4.ping_group_range to
    include our group). None = no answer. Raises PermissionError when such sockets are not allowed."""
    addr = socket.gethostbyname(host)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_ICMP) as s:
        s.settimeout(timeout)
        payload = b"turing-screen"
        header = struct.pack("!BBHHH", 8, 0, 0, 0, seq)
        packet = struct.pack("!BBHHH", 8, 0, _checksum(header + payload), 0, seq) + payload
        t0 = time.perf_counter()
        s.sendto(packet, (addr, 0))
        deadline = t0 + timeout
        while True:
            try:
                data = s.recv(1024)
            except socket.timeout:
                return None
            if len(data) >= 8 and data[0] == 0 and struct.unpack("!H", data[6:8])[0] == seq:
                return (time.perf_counter() - t0) * 1000
            if time.perf_counter() > deadline:
                return None


def tcp_ping(host: str, port: int = 80, timeout: float = 1.0) -> Optional[float]:
    """Time to open a TCP connection in ms. A refused connection still proves the host answered."""
    t0 = time.perf_counter()
    try:
        with socket.create_connection((host, port), timeout=timeout):
            pass
    except ConnectionRefusedError:
        pass
    except OSError:
        return None
    return (time.perf_counter() - t0) * 1000


class PingProbe(Poller):
    """Pings each target every `interval` s. Values per target i:
    ping{i}_name, ping{i}_host, ping{i}_ms (last, None = lost), ping{i}_avg, ping{i}_jitter,
    ping{i}_loss (% over the last `window` probes), ping{i}_ok (1/0)."""

    def __init__(self, targets: list, interval: float = 5, method: str = "auto", port: int = 80,
                 timeout: float = 1.0, window: int = 20):
        super().__init__(interval)
        self.targets = [t if isinstance(t, dict) else {"host": str(t)} for t in targets]
        self.method = method
        self.port = int(port)
        self.timeout = float(timeout)
        self.history = [deque(maxlen=int(window)) for _ in self.targets]
        self._seq = 0
        self.used = "tcp" if method == "tcp" else "icmp"

    def _host(self, target: dict) -> Optional[str]:
        host = str(target.get("host", ""))
        return default_gateway() if host == "gateway" else host

    def _ping(self, host: str, port: int) -> Optional[float]:
        if self.method in ("auto", "icmp"):
            try:
                self._seq = (self._seq + 1) & 0xFFFF
                return icmp_ping(host, self.timeout, self._seq)
            except PermissionError:
                if self.method == "icmp":
                    raise
                log.info("ICMP sockets not allowed (net.ipv4.ping_group_range), using TCP connect time")
                self.method = self.used = "tcp"
            except OSError:
                return None
        return tcp_ping(host, port, self.timeout)

    def poll(self):
        out = {"ping_method": self.used}
        for i, target in enumerate(self.targets):
            host = self._host(target)
            ms = self._ping(host, int(target.get("port", self.port))) if host else None
            hist = self.history[i]
            hist.append(ms)
            ok = [v for v in hist if v is not None]
            avg = sum(ok) / len(ok) if ok else None
            jitter = (sum(abs(a - b) for a, b in zip(ok, ok[1:])) / (len(ok) - 1)) if len(ok) > 1 else None
            out.update({f"ping{i}_name": target.get("name", host or "?"), f"ping{i}_host": host,
                        f"ping{i}_ms": ms, f"ping{i}_avg": avg, f"ping{i}_jitter": jitter,
                        f"ping{i}_loss": 100.0 * (len(hist) - len(ok)) / len(hist),
                        f"ping{i}_ok": 1 if ms is not None else 0,
                        f"ping{i}_fail": 0 if ms is not None else 1})
        return out


class ServiceProbe(Poller):
    """TCP checks of local services: svc{i}_name, svc{i}_ok (1/0), svc{i}_ms, svc{i}_state (UP/DOWN).
    Unlike ping, a refused connection counts as DOWN (nothing listens on the port)."""

    def __init__(self, services: list, interval: float = 30, timeout: float = 2.0):
        super().__init__(interval)
        self.services = services
        self.timeout = float(timeout)

    def poll(self):
        out = {"services_count": len(self.services), "services_down": 0}
        for i, svc in enumerate(self.services):
            host, port = str(svc.get("host", "127.0.0.1")), int(svc["port"])
            t0 = time.perf_counter()
            try:
                with socket.create_connection((host, port), timeout=self.timeout):
                    ms = (time.perf_counter() - t0) * 1000
            except OSError:
                ms = None
            out.update({f"svc{i}_name": svc.get("name", f"{host}:{port}"), f"svc{i}_ms": ms,
                        f"svc{i}_ok": 1 if ms is not None else 0, f"svc{i}_fail": 0 if ms is not None else 1,
                        f"svc{i}_state": "UP" if ms is not None else "DOWN"})
            out["services_down"] += 0 if ms is not None else 1
        return out


# --- HTTP (DNS filters, public IP) ---------------------------------------------------------

def http_request(url: str, method: str = "GET", body: Optional[dict] = None, headers: Optional[dict] = None,
                 timeout: float = 5.0):
    """Small JSON/text HTTP helper. Returns (status, parsed JSON or text). Imported lazily: themes
    that do not use network APIs do not load urllib/json."""
    import json
    import urllib.error
    import urllib.request
    data = json.dumps(body).encode() if body is not None else None
    from . import __version__
    # Some CDNs (Cloudflare) reject the default "Python-urllib" agent
    headers = {"User-Agent": f"turing-screen/{__version__}", "Accept": "application/json", **(headers or {})}
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status, raw = resp.status, resp.read()
    except urllib.error.HTTPError as e:
        status, raw = e.code, e.read()
    text = raw.decode("utf-8", errors="replace")
    try:
        return status, json.loads(text)
    except ValueError:
        return status, text


class PublicIpProbe(Poller):
    """Public IPv4 address from a plain-text service (opt-in: it sends a request to a third party)."""

    def __init__(self, url: str = "http://api.ipify.org", interval: float = 600):
        super().__init__(interval)
        self.url = url

    def poll(self):
        status, text = http_request(self.url)
        if status == 200 and isinstance(text, str):
            return {"public_ip": text.strip()[:45]}
        return {"public_ip": None}
