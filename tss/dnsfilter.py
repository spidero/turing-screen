"""Statistics of a DNS ad blocker: Pi-hole v6, Pi-hole v5 or AdGuard Home (polled over HTTP).

Values: dns_name, dns_ok (API reachable 1/0), dns_status (enabled/disabled/offline), dns_enabled (1/0),
dns_queries, dns_blocked, dns_blocked_percent, dns_clients, dns_domains (blocklist size),
dns_cached, dns_forwarded, dns_qpm / dns_bpm (queries / blocked per minute), dns_avg_ms (AdGuard),
dns_alert (0 blocking, 1 disabled, 2 API unreachable).
Counters cover today (Pi-hole v5), the last 24 hours (Pi-hole v6) or the AdGuard statistics period.
"""

import base64
import logging
import time
from pathlib import Path
from typing import Optional

from .probes import Poller, http_request

log = logging.getLogger(__name__)

KEYS = ("dns_queries", "dns_blocked", "dns_blocked_percent", "dns_clients", "dns_domains", "dns_cached",
        "dns_forwarded", "dns_qpm", "dns_bpm", "dns_avg_ms", "dns_enabled")


def _num(value) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


class DnsFilterProbe(Poller):
    def __init__(self, kind: str = "pihole", url: str = "http://127.0.0.1", password: str = "",
                 password_file: str = "", username: str = "", interval: float = 30, timeout: float = 5):
        super().__init__(interval)
        self.kind = kind.lower().replace("-", "").replace("_", "")
        if self.kind not in ("pihole", "pihole6", "pihole5", "adguard", "adguardhome"):
            raise ValueError(f"dns_filter.type: unknown {kind!r} (pihole, pihole5, adguard)")
        self.url = url.rstrip("/")
        if password_file:
            password = Path(password_file).read_text(encoding="utf-8").strip()
        self.password = password
        self.username = username
        self.timeout = float(timeout)
        self._sid = None
        self._prev = None  # (time, queries, blocked) for per-minute rates

    # --- providers -------------------------------------------------------------------

    def _pihole6(self) -> dict:
        def get(path):
            headers = {"X-FTL-SID": self._sid} if self._sid else {}
            return http_request(self.url + path, headers=headers, timeout=self.timeout)

        status, data = get("/api/stats/summary")
        if status == 401 and self.password:
            status, auth = http_request(self.url + "/api/auth", "POST", {"password": self.password},
                                        timeout=self.timeout)
            session = auth.get("session", {}) if isinstance(auth, dict) else {}
            if not session.get("valid"):
                raise RuntimeError(f"Pi-hole login failed (HTTP {status})")
            self._sid = session.get("sid")
            status, data = get("/api/stats/summary")
        if status != 200 or not isinstance(data, dict):
            raise RuntimeError(f"Pi-hole /api/stats/summary: HTTP {status}")
        q, clients, gravity = data.get("queries", {}), data.get("clients", {}), data.get("gravity", {})
        _, blocking = get("/api/dns/blocking")
        state = blocking.get("blocking") if isinstance(blocking, dict) else None
        freq = _num(q.get("frequency"))
        return {"dns_name": "Pi-hole", "dns_queries": _num(q.get("total")), "dns_blocked": _num(q.get("blocked")),
                "dns_blocked_percent": _num(q.get("percent_blocked")), "dns_clients": _num(clients.get("active")),
                "dns_domains": _num(gravity.get("domains_being_blocked")), "dns_cached": _num(q.get("cached")),
                "dns_forwarded": _num(q.get("forwarded")), "dns_status": state,
                "dns_qpm": freq * 60 if freq is not None else None}

    def _pihole5(self) -> dict:
        auth = f"&auth={self.password}" if self.password else ""
        status, data = http_request(f"{self.url}/admin/api.php?summaryRaw{auth}", timeout=self.timeout)
        if status != 200 or not isinstance(data, dict) or "dns_queries_today" not in data:
            raise RuntimeError(f"Pi-hole api.php: HTTP {status} (wrong API token?)")
        return {"dns_name": "Pi-hole", "dns_queries": _num(data.get("dns_queries_today")),
                "dns_blocked": _num(data.get("ads_blocked_today")),
                "dns_blocked_percent": _num(data.get("ads_percentage_today")),
                "dns_clients": _num(data.get("unique_clients")),
                "dns_domains": _num(data.get("domains_being_blocked")),
                "dns_cached": _num(data.get("queries_cached")), "dns_forwarded": _num(data.get("queries_forwarded")),
                "dns_status": data.get("status")}

    def _adguard(self) -> dict:
        headers = {}
        if self.username or self.password:
            token = base64.b64encode(f"{self.username}:{self.password}".encode()).decode()
            headers["Authorization"] = f"Basic {token}"

        def get(path):
            status, data = http_request(self.url + path, headers=headers, timeout=self.timeout)
            if status != 200 or not isinstance(data, dict):
                raise RuntimeError(f"AdGuard Home {path}: HTTP {status}")
            return data

        stats = get("/control/stats")
        status = get("/control/status")
        try:
            filters = get("/control/filtering/status").get("filters") or []
            domains = sum(int(f.get("rules_count", 0)) for f in filters if f.get("enabled", True))
        except RuntimeError:
            domains = None
        queries = _num(stats.get("num_dns_queries"))
        blocked = sum(_num(stats.get(k)) or 0 for k in ("num_blocked_filtering", "num_replaced_safebrowsing",
                                                        "num_replaced_parental", "num_replaced_safesearch"))
        avg = _num(stats.get("avg_processing_time"))
        return {"dns_name": "AdGuard", "dns_queries": queries, "dns_blocked": blocked,
                "dns_blocked_percent": 100.0 * blocked / queries if queries else 0.0,
                "dns_clients": len(stats.get("top_clients") or []) or None, "dns_domains": domains,
                "dns_avg_ms": avg * 1000 if avg is not None else None,
                "dns_status": "enabled" if status.get("protection_enabled") else "disabled"}

    # --- polling ---------------------------------------------------------------------

    def poll(self) -> dict:
        try:
            if self.kind in ("pihole", "pihole6"):
                values = self._pihole6()
            elif self.kind == "pihole5":
                values = self._pihole5()
            else:
                values = self._adguard()
        except Exception as e:
            log.warning("DNS filter %s: %s", self.url, e)
            values = {key: None for key in KEYS}
            values.update(dns_name="Pi-hole" if self.kind.startswith("pihole") else "AdGuard",
                          dns_status="offline", dns_ok=0, dns_enabled=0, dns_alert=2)
            self._prev = None
            return values
        values = {**{key: None for key in KEYS}, **values}
        values["dns_ok"] = 1
        values["dns_enabled"] = 1 if values.get("dns_status") == "enabled" else 0
        values["dns_alert"] = 0 if values["dns_enabled"] else 1  # 0 blocking, 1 disabled, 2 API unreachable
        # Per-minute rates from counter differences (counters may restart at midnight: then skip one poll)
        now, q, b = time.monotonic(), values["dns_queries"], values["dns_blocked"]
        if self._prev and q is not None and b is not None:
            dt = max(now - self._prev[0], 1e-3) / 60
            dq, db = q - self._prev[1], b - self._prev[2]
            if dq >= 0 and db >= 0:
                if values["dns_qpm"] is None:
                    values["dns_qpm"] = dq / dt
                values["dns_bpm"] = db / dt
        self._prev = (now, q, b) if q is not None and b is not None else None
        return values
