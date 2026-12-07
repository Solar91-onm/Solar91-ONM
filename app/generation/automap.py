"""Link unmapped plants to SolarSmart sites automatically, on strong evidence only.

Only a pairing whose coordinates are within ``MAX_KM`` is written, and only when it is
unambiguous: the plant has exactly one site that close, and that site has exactly one plant
that close. Anything else is left unmapped (a blank tile beats the wrong plant's numbers).
Plants that already carry a ``solarsmart_site_id`` are never touched.
"""
from __future__ import annotations

import logging
import math
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.models import Plant
from app.generation.client import SolarSmartClient, SolarSmartError

logger = logging.getLogger("solar91.generation")
MAX_KM = 1.0


def _km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    dlat, dlon = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    a = (math.sin(dlat / 2) ** 2
         + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(dlon / 2) ** 2)
    return 12742.0 * math.asin(math.sqrt(a))


def _coords(site: dict[str, Any]) -> tuple[float, float] | None:
    raw = site.get("coordinates")
    if not isinstance(raw, (list, tuple)) or len(raw) != 2:
        return None
    try:
        return float(raw[0]), float(raw[1])
    except (TypeError, ValueError):
        return None


def automap_plants(db: Session, client: SolarSmartClient) -> dict[str, Any]:
    """Map unmapped plants to sites by coordinates. Returns a summary; never raises on bad data."""
    plants = list(db.scalars(select(Plant).where(Plant.solarsmart_site_id.is_(None))))
    if not plants:
        return {"mapped": 0, "unmappedPlants": 0}
    try:
        sites = client.get_sites()
    except SolarSmartError as exc:
        logger.warning("Generation automap could not list sites: %s", exc)
        return {"mapped": 0, "error": str(exc)}

    taken = {str(s) for (s,) in db.execute(
        select(Plant.solarsmart_site_id).where(Plant.solarsmart_site_id.is_not(None))).all()}
    located = [(s, _coords(s)) for s in sites if s.get("id") and str(s["id"]) not in taken]
    located = [(s, c) for s, c in located if c]

    near: dict[str, list[str]] = {}   # plant site_code -> site ids within range
    claims: dict[str, list[str]] = {}  # site id -> plant site_codes within range
    for plant in plants:
        if plant.latitude is None or plant.longitude is None:
            continue
        for site, (lat, lon) in located:
            if _km(float(plant.latitude), float(plant.longitude), lat, lon) <= MAX_KM:
                sid = str(site["id"])
                near.setdefault(plant.site_code, []).append(sid)
                claims.setdefault(sid, []).append(plant.site_code)

    mapped, ambiguous = 0, []
    for plant in plants:
        candidates = near.get(plant.site_code, [])
        if len(candidates) == 1 and len(claims[candidates[0]]) == 1:
            plant.solarsmart_site_id = candidates[0]
            mapped += 1
            logger.info("Generation automap: %s -> %s", plant.site_code, candidates[0])
        elif candidates:
            ambiguous.append(plant.site_code)
    if mapped:
        db.commit()
    return {"mapped": mapped, "ambiguous": ambiguous, "unmappedPlants": len(plants) - mapped}