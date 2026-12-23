"""Current weather per city (Open-Meteo, no key) and the dish rules that follow from it.

Everything here is deterministic; no LLM is involved. A weather failure is never an error for
the caller: ``current`` returns None and the suggestion panel leaves the section out.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass
from typing import Any

import httpx

from twiggy.config import get_settings
from twiggy.geo import CITY_CENTROIDS
from twiggy.schemas import WeatherCondition, WeatherInfo, WeatherTheme

log = logging.getLogger(__name__)

HOT_MIN_C = 32.0
CHILLY_MAX_C = 24.0
SPICY_MIN_LEVEL = 3  # chilly / rainy
PLEASANT_SPICE = range(1, 3)  # 1 and 2
# WMO codes: drizzle and rain (51-67), snow (71-77), showers (80-86), thunderstorm (95-99).
PRECIPITATION_CODES = frozenset([*range(51, 68), *range(71, 78), *range(80, 87), *range(95, 100)])

# Whole words only, so "ice" can never match "rice".
_COOLING = re.compile(
    r"\b(?:rasmalai|custard|ice[\s-]?cream|ice|iced|lassi|kulfi|falooda|fruit|juice|smoothie"
    r"|milkshake)s?\b",
    re.IGNORECASE,
)
_WARM_DESSERT = re.compile(r"\b(?:gulab\s+jamun|brownie)s?\b", re.IGNORECASE)

_LOOK: dict[WeatherCondition, tuple[str, WeatherTheme]] = {
    "hot": ("Hot", "amber"),
    "chilly": ("Chilly", "blue"),
    "rainy": ("Raining", "blue"),
    "pleasant": ("Pleasant", "breeze"),
}


def classify(temp_c: float, weather_code: int, precipitation: float) -> WeatherCondition:
    """Heat is checked first: 32°C and above is "hot" even during a shower."""
    if temp_c >= HOT_MIN_C:
        return "hot"
    if precipitation > 0 or weather_code in PRECIPITATION_CODES:
        return "rainy"
    if temp_c <= CHILLY_MAX_C:
        return "chilly"
    return "pleasant"


@dataclass(frozen=True, slots=True)
class DishFit:
    tier: int  # lower is better
    reason: str


def dish_fit(condition: WeatherCondition, name: str, spice_level: int) -> DishFit | None:
    """How a dish suits this weather, or None when it does not."""
    if condition in ("rainy", "chilly"):
        if spice_level < SPICY_MIN_LEVEL:
            return None
        lead = "Raining now" if condition == "rainy" else "Chilly outside"
        return DishFit(0, f"{lead} · spicy pick")
    if condition == "pleasant":
        return DishFit(0, "Pleasant out · mild pick") if spice_level in PLEASANT_SPICE else None
    if _WARM_DESSERT.search(name):  # not even as a no-spice fallback
        return None
    if _COOLING.search(name):
        return DishFit(0, "Hot outside · cool pick")
    return DishFit(1, "Hot outside · no-spice pick") if spice_level < 1 else None


# city -> (expires at, value). None records a recent failure, so an outage costs one timeout
# per retry window instead of one per page load.
_cache: dict[str, tuple[float, WeatherInfo | None]] = {}


def clear_cache() -> None:
    _cache.clear()


async def _get_json(url: str, params: dict[str, Any], seconds: float) -> Any:
    async with httpx.AsyncClient(timeout=seconds) as client:
        response = await client.get(url, params=params)
        response.raise_for_status()
        return response.json()


async def current(city: str) -> WeatherInfo | None:
    coords = CITY_CENTROIDS.get(city)
    if coords is None:
        return None
    hit = _cache.get(city)
    if hit and hit[0] > time.monotonic():
        return hit[1]

    s = get_settings()
    info: WeatherInfo | None = None
    ttl = s.weather_retry_seconds
    try:
        body = await _get_json(
            s.weather_api_url,
            {
                "latitude": coords[0],
                "longitude": coords[1],
                "current": "temperature_2m,precipitation,weather_code",
            },
            s.weather_timeout_seconds,
        )
        now = body["current"]
        temp = float(now["temperature_2m"])
        condition = classify(temp, int(now["weather_code"]), float(now["precipitation"]))
        label, theme = _LOOK[condition]
        info = WeatherInfo(
            city=city, temp_c=round(temp, 1), condition=condition, label=label, theme=theme
        )
        ttl = s.weather_cache_seconds
    except (httpx.HTTPError, KeyError, TypeError, ValueError, OverflowError) as exc:
        log.warning("weather unavailable for %s: %r", city, exc)
    _cache[city] = (time.monotonic() + ttl, info)
    return info
