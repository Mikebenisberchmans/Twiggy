"""Meal windows. The catalog has no category or tag columns, so dish names decide."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Literal

MealWindow = Literal["breakfast", "lunch", "snack", "dinner", "late_night"]

WINDOW_LABELS: dict[MealWindow, str] = {
    "breakfast": "breakfast",
    "lunch": "lunch",
    "snack": "evening snack",
    "dinner": "dinner",
    "late_night": "late-night",
}
# (first minute of the day, window). Anything before 05:00 or from 22:00 is late night.
_STARTS: tuple[tuple[int, MealWindow], ...] = (
    (22 * 60, "late_night"),
    (18 * 60 + 30, "dinner"),
    (15 * 60 + 30, "snack"),
    (11 * 60, "lunch"),
    (5 * 60, "breakfast"),
)

# First match wins: "vada pav" (a snack) must be tested before "vada" (breakfast).
_WORDS: tuple[tuple[str, tuple[MealWindow, ...]], ...] = (
    ("vada pav", ("breakfast", "snack")),
    ("pav bhaji|pani puri|bhel puri|dabeli|chaat|kathi roll", ("snack", "dinner")),
    ("chikki", ("snack",)),
    ("idli|medu vada|upma|poha", ("breakfast", "snack")),
    ("paratha|chole bhature", ("breakfast", "lunch")),
    ("dosa", ("breakfast", "snack", "dinner")),
    (
        "gulab jamun|brownie|rasmalai|custard|ice[ -]?cream|kulfi|falooda",
        ("lunch", "snack", "dinner", "late_night"),
    ),
    ("salad|bowl|khichdi", ("lunch", "dinner")),
    (
        "biryani|thali|curry|rice|noodles|manchurian|dal|paneer|chicken|mutton|rogan josh"
        "|crab|fish|prawn",
        ("lunch", "dinner", "late_night"),
    ),
)
_RULES = tuple(
    (re.compile(rf"\b(?:{words})\b", re.IGNORECASE), frozenset(windows))
    for words, windows in _WORDS
)


def meal_window(local: datetime) -> MealWindow:
    minute = local.hour * 60 + local.minute
    return next((w for start, w in _STARTS if minute >= start), "late_night")


def meal_fit(dish_name: str, window: MealWindow) -> int:
    """1 = suits the window, -1 = clearly does not, 0 = no rule for this dish."""
    for pattern, windows in _RULES:
        if pattern.search(dish_name):
            return 1 if window in windows else -1
    return 0
