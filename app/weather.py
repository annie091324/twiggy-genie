"""Suggestions from the time of day (IST) and the current weather in the user's city.

Weather comes from Open-Meteo (free, no key), cached for 30 minutes per city. If it is
unreachable or WEATHER=off, suggestions fall back to the time of day alone.
"""
import os
import time
from datetime import datetime, timedelta, timezone

import httpx

from . import config

IST = timezone(timedelta(hours=5, minutes=30))
_CACHE: dict[str, tuple[float, dict | None]] = {}
_TTL = 1800

# WMO weather codes: https://open-meteo.com/en/docs
_RAIN = set(range(51, 68)) | set(range(80, 83)) | {95, 96, 99}


def current_weather(city: str) -> dict | None:
    if os.getenv("WEATHER", "on").lower() == "off" or city not in config.CITY_CENTRES:
        return None
    hit = _CACHE.get(city)
    if hit and time.time() - hit[0] < _TTL:
        return hit[1]
    lat, lng = config.CITY_CENTRES[city]
    data = None
    try:
        r = httpx.get("https://api.open-meteo.com/v1/forecast", timeout=4, params={
            "latitude": lat, "longitude": lng, "current": "temperature_2m,precipitation,weather_code"})
        cur = r.json()["current"]
        code = int(cur.get("weather_code", 0))
        temp = float(cur["temperature_2m"])
        cond = ("rain" if code in _RAIN or float(cur.get("precipitation") or 0) > 0.2 else
                "hot" if temp >= 33 else "cool" if temp <= 18 else "clear")
        data = {"temp_c": round(temp), "condition": cond, "source": "Open-Meteo"}
    except Exception:  # noqa: BLE001  network, quota, schema: fall back to time of day
        data = None
    _CACHE[city] = (time.time(), data)
    return data


def suggestions(city: str, now: datetime | None = None) -> dict:
    now = now or datetime.now(IST)
    h = now.hour
    period = ("breakfast" if 6 <= h < 11 else "lunch" if 11 <= h < 16 else
              "evening snack" if 16 <= h < 19 else "dinner" if 19 <= h < 23 else "late night")
    chips = {
        "breakfast": ["idli sambar", "masala dosa under 200", "aloo paratha"],
        "lunch": ["a light lunch under 300", "veg thali", "paneer biryani"],
        "evening snack": ["pav bhaji", "vada pav", "pani puri"],
        "dinner": ["dinner under 400", "butter chicken for two", "dal makhani with jeera rice"],
        "late night": ["something quick in 30 minutes", "chocolate brownie", "egg fried rice"],
    }[period]
    w = current_weather(city)
    headline = {"breakfast": "Good morning", "lunch": "Lunch time", "evening snack": "Snack time",
                "dinner": "Dinner time", "late night": "Late-night cravings"}[period] + f" in {city}"
    if w:
        extra = {"rain": ["something hot and spicy", "pav bhaji"],
                 "hot": ["something light and cool", "fruit custard"],
                 "cool": ["hot medu vada", "something spicy"],
                 "clear": []}[w["condition"]]
        chips = list(dict.fromkeys(extra + chips))[:4]
        mood = {"rain": "It's raining", "hot": "It's hot", "cool": "It's cool", "clear": "Clear skies"}[w["condition"]]
        headline += f" · {mood}, {w['temp_c']}°C"
    return {"period": period, "weather": w, "headline": headline, "chips": chips}
