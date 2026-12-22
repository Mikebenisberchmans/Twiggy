"""Distance and delivery-ETA math."""

from __future__ import annotations

import math

from twiggy.config import get_settings

# Centroids of each city's restaurants in the dataset; used when a user has no geocoded address.
CITY_CENTROIDS: dict[str, tuple[float, float]] = {
    "Bengaluru": (12.9680, 77.5871),
    "Chennai": (13.0689, 80.2747),
    "Delhi": (28.6225, 77.2146),
    "Hyderabad": (17.3892, 78.4804),
    "Mumbai": (19.0590, 72.8782),
    "Pune": (18.5116, 73.8745),
}
CITIES = tuple(sorted(CITY_CENTROIDS))


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    r = 6371.0088
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi = p2 - p1
    dlmb = math.radians(lng2 - lng1)
    a = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlmb / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def travel_minutes(distance_km: float) -> int:
    """Distance-based travel time, rounded up, never below the configured minimum."""
    s = get_settings()
    return max(s.min_travel_minutes, math.ceil(distance_km * s.travel_minutes_per_km))


def eta_minutes(prep_minutes: int, distance_km: float) -> int:
    """Delivery ETA = prep time + distance-based travel time."""
    return int(prep_minutes) + travel_minutes(distance_km)


def canonical_city(name: str) -> str | None:
    n = name.strip().lower()
    aliases = {
        "bangalore": "bengaluru",
        "bombay": "mumbai",
        "new delhi": "delhi",
        "madras": "chennai",
    }
    n = aliases.get(n, n)
    for c in CITY_CENTROIDS:
        if c.lower() == n:
            return c
    return None
