"""Which intents ask for a dish that the user's city cannot supply (derived from the raw dataset)."""

from __future__ import annotations

import re
from typing import Any

from evals.scoring import diet_ok

_FILLER = {
    "a", "an", "the", "some", "any", "for", "me", "get", "order", "want", "i", "please", "of",
    "and", "with", "to", "one", "two", "three", "four", "five", "plate", "plates", "portion",
}  # fmt: skip


def requested_dish_unavailable(
    intent: dict[str, Any],
    dishes: dict[str, dict[str, Any]],
    restaurants: dict[str, dict[str, Any]],
) -> bool:
    """True when the intent is a plain dish request that nothing in the user's city can satisfy.

    Uses open restaurants in the profile city and dishes that are safe for the profile. Only
    plain dish names qualify: every leftover word must occur in some dish name, so "something
    spicy under 300" or "a light jain lunch" are never treated as unavailable."""
    prof = intent["profile"]
    words = [w for w in re.findall(r"[a-z]+", intent["text"].lower()) if w not in _FILLER]
    vocab = {w for d in dishes.values() for w in re.findall(r"[a-z]+", d["name"].lower())}
    if not words or re.search(r"\d", intent["text"]) or not all(w in vocab for w in words):
        return False
    for d in dishes.values():
        r = restaurants.get(d["restaurant_id"])
        if not r or r["city"] != prof["city"] or not r["is_open"]:
            continue
        unsafe = any(a in d["allergens"] for a in prof.get("allergens", []))
        if unsafe or not diet_ok(prof["diet"], d):
            continue
        if all(w in set(re.findall(r"[a-z]+", d["name"].lower())) for w in words):
            return False
    return True
