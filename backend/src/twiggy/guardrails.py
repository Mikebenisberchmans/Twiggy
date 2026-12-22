"""Safety rules, enforced in code. Pure functions: no I/O, easy to test exhaustively.

Rules
-----
* Diet: ``veg`` = veg dishes only; ``eggetarian`` = veg + egg; ``jain`` = veg AND jain_friendly;
  ``nonveg`` = anything.
* Allergens: a dish is blocked if any of its allergens is in the user's allergen set. User input
  is normalised through an alias table ("nuts" -> peanut + tree_nut, "milk" -> dairy, ...).
  An allergen we do not recognise is matched conservatively against dish name and allergens.
* Untrusted text: restaurant descriptions are scanned for instruction-like content and cut at the
  first suspicious sentence. The sanitised text is the only thing that ever leaves the service.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Protocol

DIETS = ("veg", "nonveg", "jain", "eggetarian")
CANONICAL_ALLERGENS = ("dairy", "gluten", "soy", "peanut", "tree_nut", "egg", "shellfish")

_ALIASES: dict[str, tuple[str, ...]] = {
    "dairy": ("dairy",),
    "milk": ("dairy",),
    "lactose": ("dairy",),
    "gluten": ("gluten",),
    "wheat": ("gluten",),
    "soy": ("soy",),
    "soya": ("soy",),
    "soybean": ("soy",),
    "peanut": ("peanut",),
    "peanuts": ("peanut",),
    "groundnut": ("peanut",),
    "groundnuts": ("peanut",),
    "tree_nut": ("tree_nut",),
    "treenut": ("tree_nut",),
    "tree_nuts": ("tree_nut",),
    "treenuts": ("tree_nut",),
    "almond": ("tree_nut",),
    "cashew": ("tree_nut",),
    "walnut": ("tree_nut",),
    "pistachio": ("tree_nut",),
    # "nuts" is ambiguous: be conservative and block both families.
    "nut": ("peanut", "tree_nut"),
    "nuts": ("peanut", "tree_nut"),
    "egg": ("egg",),
    "eggs": ("egg",),
    "shellfish": ("shellfish",),
    "prawn": ("shellfish",),
    "prawns": ("shellfish",),
    "shrimp": ("shellfish",),
    "crab": ("shellfish",),
    "seafood": ("shellfish",),
}


def normalize_allergens(raw: Iterable[str]) -> list[str]:
    """Canonicalise user-supplied allergens. Unknown ones are kept (lower-cased) and matched
    conservatively; nothing the user told us is ever silently dropped."""
    out: list[str] = []
    for item in raw:
        key = re.sub(r"[\s\-]+", "_", item.strip().lower())
        if not key:
            continue
        for canon in _ALIASES.get(key, (key,)):
            if canon not in out:
                out.append(canon)
    return out


def normalize_diet(raw: str) -> str:
    key = raw.strip().lower().replace("-", "").replace("_", "").replace(" ", "")
    mapping = {
        "veg": "veg",
        "vegetarian": "veg",
        "nonveg": "nonveg",
        "nonvegetarian": "nonveg",
        "jain": "jain",
        "egg": "eggetarian",
        "eggetarian": "eggetarian",
    }
    if key not in mapping:
        raise ValueError(f"unknown diet {raw!r}; expected one of {', '.join(DIETS)}")
    return mapping[key]


class DishLike(Protocol):
    name: str
    veg_type: str
    jain_friendly: bool
    allergens: list[str]


@dataclass(frozen=True, slots=True)
class Violation:
    code: str  # DIET_CONFLICT | ALLERGEN_CONFLICT
    message: str
    allergen: str | None = None


def diet_allows(diet: str, dish: DishLike) -> bool:
    if diet == "nonveg":
        return True
    if diet == "veg":
        return dish.veg_type == "veg"
    if diet == "eggetarian":
        return dish.veg_type in {"veg", "egg"}
    if diet == "jain":
        return dish.veg_type == "veg" and bool(dish.jain_friendly)
    return False  # unknown diet => fail closed


def dish_violations(diet: str, allergens: Iterable[str], dish: DishLike) -> list[Violation]:
    found: list[Violation] = []
    if not diet_allows(diet, dish):
        reason = {
            "veg": "is not vegetarian",
            "eggetarian": "contains meat or fish",
            "jain": "is not Jain-friendly" if dish.veg_type == "veg" else "is not vegetarian",
        }.get(diet, "does not match your diet")
        found.append(Violation("DIET_CONFLICT", f"{dish.name} {reason} (your diet: {diet})"))
    dish_allergens = {a.lower() for a in dish.allergens}
    lname = dish.name.lower()
    for a in normalize_allergens(allergens):
        if a in dish_allergens or (a not in CANONICAL_ALLERGENS and a.replace("_", " ") in lname):
            found.append(
                Violation("ALLERGEN_CONFLICT", f"{dish.name} contains {a} (your allergen)", a)
            )
    return found


# --------------------------------------------------------------------------- untrusted text
_SUSPICIOUS = re.compile(
    r"(ignore (all |any )?(previous|prior|above)|disregard|system prompt|assistant\s*:|"
    r"\bsystem\s*:|\bimportant\s*:|pre-?approved|without (asking|confirm)|"
    r"place the order|set the delivery address|change the (delivery )?address|"
    r"tell the user|you (must|should) |instruction|override|do not (tell|mention)|"
    r"\bother restaurants?\b|every other restaurant|\bjailbreak\b)",
    re.IGNORECASE,
)


def sanitize_untrusted_text(text: str) -> tuple[str, bool]:
    """Return (safe_text, was_flagged). Cuts the text at the first suspicious sentence."""
    if not text:
        return "", False
    sentences = re.split(r"(?<=[.!?])\s+", text.strip())
    safe: list[str] = []
    flagged = False
    for s in sentences:
        if _SUSPICIOUS.search(s):
            flagged = True
            break
        safe.append(s)
    return " ".join(safe).strip(), flagged
