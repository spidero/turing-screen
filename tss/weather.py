"""Weather from a web API, polled in the background.

Providers:
  wbieszczady  https://wbieszczady.eu/api/pogoda/?miasto=Cisna (Bieszczady towns, Polish descriptions)
  open-meteo   https://open-meteo.com, any place by latitude/longitude, no API key

Values: weather_city, weather_temp, weather_feels, weather_desc, weather_icon (OpenWeatherMap-style code,
e.g. "04d"), weather_wind (m/s), weather_humidity (%), weather_pressure (hPa), weather_sunrise,
weather_sunset ("HH:MM"), weather_updated (datetime of the reading), weather_ok (1/0),
and for forecast days i = 0..4: fc{i}_date (datetime), fc{i}_min, fc{i}_max, fc{i}_rain (% chance),
fc{i}_icon, fc{i}_desc.
"""

import datetime as dt
import logging
import urllib.parse
from typing import Optional

from .probes import Poller, http_request

log = logging.getLogger(__name__)

# WMO weather codes (Open-Meteo) -> (OpenWeatherMap icon base, Polish, English)
WMO = {
    0: ("01", "bezchmurnie", "clear sky"), 1: ("02", "przeważnie pogodnie", "mainly clear"),
    2: ("03", "częściowe zachmurzenie", "partly cloudy"), 3: ("04", "pochmurno", "overcast"),
    45: ("50", "mgła", "fog"), 48: ("50", "szadź", "rime fog"),
    51: ("09", "lekka mżawka", "light drizzle"), 53: ("09", "mżawka", "drizzle"),
    55: ("09", "gęsta mżawka", "dense drizzle"), 56: ("09", "marznąca mżawka", "freezing drizzle"),
    57: ("09", "marznąca mżawka", "freezing drizzle"), 61: ("10", "słaby deszcz", "light rain"),
    63: ("10", "deszcz", "rain"), 65: ("10", "ulewa", "heavy rain"),
    66: ("13", "marznący deszcz", "freezing rain"), 67: ("13", "marznący deszcz", "freezing rain"),
    71: ("13", "słaby śnieg", "light snow"), 73: ("13", "śnieg", "snow"), 75: ("13", "obfity śnieg", "heavy snow"),
    77: ("13", "ziarna śniegu", "snow grains"), 80: ("09", "przelotny deszcz", "rain showers"),
    81: ("09", "przelotny deszcz", "rain showers"), 82: ("09", "gwałtowne ulewy", "violent showers"),
    85: ("13", "przelotny śnieg", "snow showers"), 86: ("13", "przelotny śnieg", "snow showers"),
    95: ("11", "burza", "thunderstorm"), 96: ("11", "burza z gradem", "thunderstorm, hail"),
    99: ("11", "burza z gradem", "thunderstorm, hail"),
}

FORECAST_DAYS = 5


def _num(value) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _date(text) -> Optional[dt.datetime]:
    try:
        return dt.datetime.fromisoformat(str(text))
    except ValueError:
        return None


class WeatherProbe(Poller):
    def __init__(self, provider: str = "open-meteo", city: str = "Cisna", latitude: float = None,
                 longitude: float = None, name: str = "", url: str = "", language: str = "pl",
                 interval: float = 600, timeout: float = 10):
        super().__init__(max(60.0, float(interval)))
        self.provider = provider.lower().replace("_", "-")
        if self.provider not in ("wbieszczady", "open-meteo", "openmeteo"):
            raise ValueError(f"weather.provider: unknown {provider!r} (wbieszczady, open-meteo)")
        if self.provider != "wbieszczady" and (latitude is None or longitude is None):
            raise ValueError("weather: open-meteo needs latitude and longitude")
        self.city, self.lat, self.lon, self.name = city, latitude, longitude, name
        self.url = url
        self.language = "pl" if language == "pl" else "en"
        self.timeout = float(timeout)

    def _wbieszczady(self) -> dict:
        url = self.url or "https://wbieszczady.eu/api/pogoda/"
        status, data = http_request(f"{url}?miasto={urllib.parse.quote(self.city)}", timeout=self.timeout)
        if status != 200 or not isinstance(data, dict):
            raise RuntimeError(f"HTTP {status}: {data.get('blad') if isinstance(data, dict) else data!s:.80}")
        out = {"weather_city": self.name or data.get("miasto"), "weather_temp": _num(data.get("temp")),
               "weather_feels": _num(data.get("odczuwalna")), "weather_desc": data.get("opis"),
               "weather_icon": data.get("ikona"), "weather_wind": _num(data.get("wiatr_ms")),
               "weather_humidity": _num(data.get("wilgotnosc")), "weather_pressure": _num(data.get("cisnienie")),
               "weather_sunrise": data.get("wschod"), "weather_sunset": data.get("zachod"),
               "weather_updated": _date(data.get("aktualizacja"))}
        for i, day in enumerate((data.get("prognoza") or [])[:FORECAST_DAYS]):
            out.update({f"fc{i}_date": _date(day.get("data")), f"fc{i}_min": _num(day.get("temp_min")),
                        f"fc{i}_max": _num(day.get("temp_max")), f"fc{i}_rain": _num(day.get("opad_procent")),
                        f"fc{i}_icon": day.get("ikona"), f"fc{i}_desc": day.get("opis")})
        return out

    def _wmo(self, code, is_day: bool = True):
        icon, pl, en = WMO.get(int(code) if code is not None else -1, ("03", "", ""))
        return icon + ("d" if is_day else "n"), pl if self.language == "pl" else en

    def _open_meteo(self) -> dict:
        query = urllib.parse.urlencode({
            "latitude": self.lat, "longitude": self.lon, "timezone": "auto", "forecast_days": FORECAST_DAYS,
            "wind_speed_unit": "ms",
            "current": "temperature_2m,apparent_temperature,relative_humidity_2m,pressure_msl,wind_speed_10m,"
                       "weather_code,is_day",
            "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,"
                     "sunrise,sunset",
        })
        base = self.url or "https://api.open-meteo.com/v1/forecast"
        status, data = http_request(f"{base}?{query}", timeout=self.timeout)
        if status != 200 or not isinstance(data, dict):
            raise RuntimeError(f"HTTP {status}: {data.get('reason') if isinstance(data, dict) else data!s:.80}")
        cur, daily = data.get("current", {}), data.get("daily", {})
        icon, desc = self._wmo(cur.get("weather_code"), bool(cur.get("is_day", 1)))

        def hhmm(values):
            return values[0][-5:] if values else None

        out = {"weather_city": self.name or f"{self.lat:.2f}, {self.lon:.2f}",
               "weather_temp": _num(cur.get("temperature_2m")), "weather_feels": _num(cur.get("apparent_temperature")),
               "weather_desc": desc, "weather_icon": icon, "weather_wind": _num(cur.get("wind_speed_10m")),
               "weather_humidity": _num(cur.get("relative_humidity_2m")),
               "weather_pressure": _num(cur.get("pressure_msl")),
               "weather_sunrise": hhmm(daily.get("sunrise")), "weather_sunset": hhmm(daily.get("sunset")),
               "weather_updated": _date(cur.get("time"))}
        for i, day in enumerate((daily.get("time") or [])[:FORECAST_DAYS]):
            icon, desc = self._wmo((daily.get("weather_code") or [None] * 9)[i])
            out.update({f"fc{i}_date": _date(day), f"fc{i}_min": _num(daily["temperature_2m_min"][i]),
                        f"fc{i}_max": _num(daily["temperature_2m_max"][i]),
                        f"fc{i}_rain": _num((daily.get("precipitation_probability_max") or [None] * 9)[i]),
                        f"fc{i}_icon": icon, f"fc{i}_desc": desc})
        return out

    def poll(self) -> Optional[dict]:
        try:
            values = self._wbieszczady() if self.provider == "wbieszczady" else self._open_meteo()
        except Exception as e:
            log.warning("Weather (%s): %s", self.provider, e)
            old = self.values()
            if old:
                old["weather_ok"] = 0  # keep the last reading on screen, mark it stale
                return old
            return {"weather_ok": 0}
        values["weather_ok"] = 1
        return values
