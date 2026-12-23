"""Driving distance between two places, for trips that are not in the past quotes.

Uses two free OpenStreetMap services (no account or key needed):
  * Nominatim turns a place name into coordinates
  * OSRM works out the driving distance between two coordinates

Only the two place names are sent (schools and destinations are public places).
Standard library only. Raises DistanceError when a distance cannot be worked out,
so the caller can ask the user to type it instead.
"""
from __future__ import annotations

import json
import math
import re
import time
import urllib.parse
import urllib.request

NOMINATIM = "https://nominatim.openstreetmap.org/search"
OSRM = "https://router.project-osrm.org/route/v1/driving/{lon1},{lat1};{lon2},{lat2}?overview=false"
USER_AGENT = "coach-quote-assistant/1.0"  # Nominatim requires an identifying agent
TIMEOUT = 12

_geo_cache: dict[tuple, tuple[float, float]] = {}
_last_call = 0.0


class DistanceError(Exception):
    pass


def _get_json(url: str):
    global _last_call
    if "nominatim" in url:  # their policy: at most one request per second
        wait = 1.1 - (time.monotonic() - _last_call)
        if wait > 0:
            time.sleep(wait)
        _last_call = time.monotonic()
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception as exc:  # network down, timeout, bad reply
        raise DistanceError(f"map service not reachable: {exc}") from exc


EIRCODE = re.compile(r"^[A-Za-z]\d{2}\s?[A-Za-z0-9]{4}$")


def _queries(name: str) -> list[str]:
    """Full name first, then the address with the leading part dropped each time
    ("Ardagh East, Rosscarbery, ..." -> "Rosscarbery, ..."), so an unknown place still resolves
    to its town. Just before giving in to the town, try the name with only its county, which
    finds a school or venue whose address is written differently on the map."""
    parts = [p.strip() for p in name.split(",") if p.strip() and not EIRCODE.match(p.strip())]
    if not any(p.lower() == "ireland" for p in parts):
        parts += ["County Cork", "Ireland"]
    queries = [", ".join(parts[i:]) for i in range(0, max(len(parts) - 2, 1))]
    if len(queries) > 1:
        queries.insert(-1, ", ".join(parts[:1] + parts[-2:]))
    return list(dict.fromkeys(queries))


def _apart(a: tuple[float, float], b: tuple[float, float]) -> float:
    """Rough straight-line distance in degrees of latitude, only used to compare candidates."""
    return math.hypot(a[0] - b[0], (a[1] - b[1]) * math.cos(math.radians(a[0])))


def _best(hits: list[dict], near: tuple[float, float] | None) -> tuple[float, float]:
    """The map's first match, unless `near` is given and another match of about the same
    importance is closer. (Importance keeps a city suburb from losing to a tiny townland.)"""
    top = float(hits[0].get("importance") or 0)
    points = [(float(h["lat"]), float(h["lon"])) for h in hits
              if float(h.get("importance") or 0) >= top - 0.05]
    return min(points, key=lambda p: _apart(p, near)) if near else points[0]


def geocode(name: str, near: tuple[float, float] | None = None) -> tuple[float, float]:
    """(lat, lon) of a place in Ireland. Many places share a name (there is a Gortroe near
    Skibbereen and another near Fermoy), so with `near` given, the closest match is taken."""
    name = name.strip()
    if (name, near) in _geo_cache:
        return _geo_cache[(name, near)]
    for q in _queries(name):
        params = urllib.parse.urlencode({"q": q, "format": "json", "limit": 10, "countrycodes": "ie"})
        hits = _get_json(f"{NOMINATIM}?{params}")
        if hits:
            point = _best(hits, near)
            _geo_cache[(name, near)] = point
            return point
    raise DistanceError(f"could not find '{name}' on the map")


def road_km(origin: str, destination: str) -> float:
    """One-way driving distance in km (rounded to 1 decimal)."""
    lat1, lon1 = geocode(origin)
    lat2, lon2 = geocode(destination, near=(lat1, lon1))
    data = _get_json(OSRM.format(lat1=lat1, lon1=lon1, lat2=lat2, lon2=lon2))
    try:
        km = round(data["routes"][0]["distance"] / 1000, 1)
    except (KeyError, IndexError, TypeError) as exc:
        raise DistanceError("no driving route found") from exc
    if km < 1:  # both names only resolved to the same town: not a real distance
        raise DistanceError("the two places could not be told apart on the map")
    return km
