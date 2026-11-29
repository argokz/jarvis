"""Погода из Open-Meteo: без ключа и без регистрации.

Город задаётся в `JARVIS_WEATHER_PLACE` — названием («Алматы») или координатами («43.24, 76.89»).
Название один раз переводится в координаты через геокодер Open-Meteo; прогноз кэшируется на 10 минут.
В Open-Meteo уходят только координаты города, ничего о пользователе.

Тексты пишутся так, чтобы их можно было и прочитать, и произнести: «−3°» синтез читает как «минус
три градуса», а скорость ветра — словами («4 метра в секунду»), потому что «м/с» он не знает.
"""
from __future__ import annotations

import asyncio
import re
import time
from datetime import date

import httpx

GEOCODE = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST = "https://api.open-meteo.com/v1/forecast"
TTL = 600  # прогноз на 10 минут
DAYS = 7
TIMEOUT = 8.0

# Коды погоды WMO → русские слова
CODES = {
    0: "ясно", 1: "в основном ясно", 2: "переменная облачность", 3: "пасмурно",
    45: "туман", 48: "туман с изморозью",
    51: "слабая морось", 53: "морось", 55: "сильная морось", 56: "ледяная морось", 57: "ледяная морось",
    61: "небольшой дождь", 63: "дождь", 65: "сильный дождь", 66: "ледяной дождь", 67: "ледяной дождь",
    71: "небольшой снег", 73: "снег", 75: "сильный снег", 77: "снежная крупа",
    80: "небольшой ливень", 81: "ливень", 82: "сильный ливень", 85: "снегопад", 86: "сильный снегопад",
    95: "гроза", 96: "гроза с градом", 99: "гроза с сильным градом",
}
WET = {51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 71, 73, 75, 77, 80, 81, 82, 85, 86, 95, 96, 99}
WEEKDAYS = ("в понедельник", "во вторник", "в среду", "в четверг", "в пятницу", "в субботу", "в воскресенье")
COORDS = re.compile(r"\s*(-?\d{1,2}(?:\.\d+)?)\s*[,;]\s*(-?\d{1,3}(?:\.\d+)?)\s*(.*)")

TOOL = {
    "name": "weather",
    "description": "Погода: что сейчас за окном и прогноз на неделю. day — 0 сегодня, 1 завтра, 2 послезавтра "
                   "и так до 6; place — другой город, пусто — свой. Отвечай по результату коротко.",
    "input_schema": {
        "type": "object",
        "properties": {
            "day": {"type": "integer", "minimum": 0, "maximum": DAYS - 1},
            "place": {"type": "string", "description": "город; пусто — город из настроек"},
        },
    },
}


class WeatherError(Exception):
    pass


def plural(n: int, one: str, few: str, many: str) -> str:
    n = abs(n)
    if n % 10 == 1 and n % 100 != 11:
        return one
    return few if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14 else many


def degrees(t: float) -> str:
    n = round(t)
    return f"−{-n}°" if n < 0 else f"{n}°"


def wind(ms: float) -> str:
    n = round(ms)
    return f"{n} {plural(n, 'метр', 'метра', 'метров')} в секунду"


def sky(code) -> str:
    return CODES.get(int(code), "") if code is not None else ""


def day_word(day: int, on: date) -> str:
    return {0: "сегодня", 1: "завтра", 2: "послезавтра"}.get(day) or WEEKDAYS[on.weekday()]


class Weather:
    def __init__(self, place: str, client: httpx.AsyncClient | None = None, clock=time.time):
        self.place = (place or "").strip()
        self._client = client
        self._clock = clock
        self._where: dict[str, tuple[str, float, float]] = {}
        self._cache: dict[tuple[float, float], tuple[float, dict]] = {}
        self._lock = asyncio.Lock()

    @property
    def available(self) -> bool:
        return bool(self.place)

    def tool(self) -> dict:
        return TOOL

    async def _get(self, url: str, params: dict) -> dict:
        client = self._client or httpx.AsyncClient(timeout=TIMEOUT)
        try:
            r = await client.get(url, params=params)
            r.raise_for_status()
            return r.json()
        except (httpx.HTTPError, ValueError) as e:
            raise WeatherError(f"сервис погоды не ответил ({type(e).__name__})") from e
        finally:
            if self._client is None:
                await client.aclose()

    async def locate(self, place: str = "") -> tuple[str, float, float]:
        """(название, широта, долгота) для города или координат."""
        place = (place or self.place).strip()
        if not place:
            raise WeatherError("город не задан: «Настройки» → «Настройки ядра» → «Город для погоды»")
        key = place.lower()
        if key in self._where:
            return self._where[key]
        m = COORDS.fullmatch(place)
        if m:
            found = (m.group(3).strip(), float(m.group(1)), float(m.group(2)))  # без названия — без подписи
        else:
            data = await self._get(GEOCODE, {"name": place, "count": 1, "language": "ru", "format": "json"})
            results = data.get("results") or []
            if not results:
                raise WeatherError(f"не нашёл город «{place}»")
            top = results[0]
            found = (str(top.get("name") or place), float(top["latitude"]), float(top["longitude"]))
        if len(self._where) > 50:
            self._where.clear()
        self._where[key] = found
        return found

    async def forecast(self, lat: float, lon: float) -> dict:
        key = (round(lat, 3), round(lon, 3))
        async with self._lock:
            hit = self._cache.get(key)
            if hit and self._clock() - hit[0] < TTL:
                return hit[1]
            data = await self._get(FORECAST, {
                "latitude": lat, "longitude": lon, "timezone": "auto", "forecast_days": DAYS,
                "wind_speed_unit": "ms",
                "current": "temperature_2m,apparent_temperature,weather_code,wind_speed_10m",
                "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,"
                         "wind_speed_10m_max",
            })
            if "daily" not in data:
                raise WeatherError("сервис погоды вернул пустой прогноз")
            self._cache[key] = (self._clock(), data)
            return data

    @staticmethod
    def _day(data: dict, day: int) -> dict:
        d = data["daily"]
        try:
            return {k: d[k][day] for k in ("time", "weather_code", "temperature_2m_max", "temperature_2m_min",
                                           "precipitation_probability_max", "wind_speed_10m_max")}
        except (KeyError, IndexError) as e:
            raise WeatherError("в прогнозе нет этого дня") from e

    @staticmethod
    def _range(day: dict) -> str:
        lo, hi = round(day["temperature_2m_min"]), round(day["temperature_2m_max"])
        return f"около {degrees(hi)}" if lo == hi else f"от {degrees(lo)} до {degrees(hi)}"

    @staticmethod
    def _rain(day: dict) -> str:
        p = day.get("precipitation_probability_max")
        if p is None or day.get("weather_code") not in WET or p < 30:
            return ""
        return f"вероятность осадков {round(p)}%"

    async def report(self, day: int = 0, place: str = "") -> str:
        """Ответ на «какая погода»: сейчас (для сегодня) и на день."""
        day = max(0, min(int(day or 0), DAYS - 1))
        name, lat, lon = await self.locate(place)
        data = await self.forecast(lat, lon)
        d = self._day(data, day)
        on = date.fromisoformat(d["time"])
        parts = []
        if day == 0 and data.get("current"):
            c = data["current"]
            now = f"сейчас {degrees(c['temperature_2m'])}"
            feels = c.get("apparent_temperature")
            if feels is not None and abs(round(feels) - round(c["temperature_2m"])) >= 3:
                now += f", ощущается как {degrees(feels)}"
            now += ", " + ", ".join(x for x in (sky(c.get("weather_code")), "ветер " + wind(c.get("wind_speed_10m") or 0)) if x)
            parts.append(now)
        daily = [f"{day_word(day, on)} {self._range(d)}", sky(d["weather_code"]), self._rain(d)]
        if d.get("wind_speed_10m_max") and d["wind_speed_10m_max"] >= 8:
            daily.append("ветер до " + wind(d["wind_speed_10m_max"]))
        parts.append(", ".join(x for x in daily if x))
        text = ". ".join(p[0].upper() + p[1:] for p in parts) + "."
        return f"{name}: {text[0].lower()}{text[1:]}" if name else text

    async def brief(self) -> str:
        """Одна-две фразы для утренней сводки: за окном и на день."""
        _, lat, lon = await self.locate()
        data = await self.forecast(lat, lon)
        d = self._day(data, 0)
        out = []
        if data.get("current"):
            c = data["current"]
            out.append(f"За окном {degrees(c['temperature_2m'])}" + (f", {sky(c.get('weather_code'))}"
                                                                    if sky(c.get("weather_code")) else ""))
        day = ", ".join(x for x in (f"днём {self._range(d)}", sky(d["weather_code"]), self._rain(d)) if x)
        out.append(day[0].upper() + day[1:])
        return ". ".join(out) + "."

    async def call(self, args: dict) -> str:
        try:
            return await self.report(int(args.get("day") or 0), str(args.get("place") or ""))
        except (TypeError, ValueError) as e:
            raise WeatherError("day — число от 0 до 6") from e

