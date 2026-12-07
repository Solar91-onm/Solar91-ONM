"""Link unmapped plants to SolarSmart sites automatically, on strong evidence only.

Two rules, strongest first, and a pairing is written only when it is unambiguous in both
directions — the plant matched exactly one site and that site matched exactly one plant.
Anything else is left unmapped, because a blank tile beats the wrong plant's numbers.

1. **Site code inside the site name.** SolarSmart names a site after the plant and its code,
   as in ``"Abhaneri- ABH_01"``, while ``plants.site_code`` stores ``ABH01``: the same code
   with the separators removed. Comparing the two with punctuation stripped is an exact match
   on the operator's own identifier, so it is the strongest signal available here.
2. **Coordinates within ``MAX_KM``**, for whatever rule 1 could not place.

Rule 1 leads because the site coordinates cannot be relied on: a large part of the portfolio
is returned at ``[0, 0]``, and several sites share one point (four at the same Delhi
coordinates, four at the same Jaipur ones), which rule 2 can only ever read as ambiguous.

Plants that already carry a ``solarsmart_site_id`` are never touched.
"""
from __future__ import annotations

import logging
import math
import re
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.models import Plant
from app.generation.client import SolarSmartClient, SolarSmartError
from app.plants.codes import normalize_site_code

logger = logging.getLogger("solar91.generation")
MAX_KM = 1.0
#: A code shorter than this is not distinctive enough to map a plant on its own.
MIN_CODE_LENGTH = 3


def _km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    dlat, dlon = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    a = (math.sin(dlat / 2) ** 2
         + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(dlon / 2) ** 2)
    return 12742.0 * math.asin(math.sqrt(a))


def _coords(site: dict[str, Any]) -> tuple[float, float] | None:
    """A site's position, or ``None`` when it does not have a usable one.

    ``[0, 0]`` is rejected: it is the unset default on these records, not a place, and nine
    sites carry it. Treating it as a location would put them all on one point in the Gulf of
    Guinea, where they would shadow each other as ambiguous for ever.
    """
    raw = site.get("coordinates")
    if not isinstance(raw, (list, tuple)) or len(raw) != 2:
        return None
    try:
        lat, lon = float(raw[0]), float(raw[1])
    except (TypeError, ValueError):
        return None
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return None
    if lat == 0.0 and lon == 0.0:
        return None
    return lat, lon


def _name_codes(name: Any) -> set[str]:
    """Every run of consecutive words in a site name, put through the portal's own canonicaliser.

    ``"Abhaneri- ABH_01"`` gives ``{ABHANERI, ABH, 01, ABHANERIABH, ABH01, ABHANERIABH01}``.

    :func:`~app.plants.codes.normalize_site_code` is what decides equality on both sides, so
    separators drop out and the portfolio's recorded alias applies — Khorandi is ``KHO_01`` at
    SolarSmart and ``KH001`` here, and the alias table already holds that pair.

    A plant's code is compared to this set by equality, never as a substring of the whole name:
    the portfolio holds ``RAM01`` alongside a site called ``"Ramnagar Rampura- RRP_01"``, and a
    substring test against a name that merely starts with the same letters is exactly how one
    plant ends up showing another plant's generation.
    """
    tokens = re.findall(r"[A-Za-z0-9]+", str(name or ""))
    runs: set[str] = set()
    for start in range(len(tokens)):
        joined = ""
        for token in tokens[start:]:
            joined += token.upper()
            runs.add(normalize_site_code(joined))
    return runs


def _site_id(site: dict[str, Any]) -> str | None:
    """The site's id in canonical UUID form, or ``None`` if it is not one.

    It ends up in ``plants.solarsmart_site_id``, a uuid column, and becomes a URL path segment
    on the next sync, so anything that is not a UUID is dropped here rather than later.
    """
    try:
        return str(UUID(str(site.get("id"))))
    except (AttributeError, TypeError, ValueError):
        return None


def _pair_by_code(
    plants: list[Plant], sites: list[tuple[str, dict[str, Any]]]
) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """Candidate pairings where the plant's site code appears as a word run in the site name."""
    by_plant: dict[str, list[str]] = {}
    by_site: dict[str, list[str]] = {}
    indexed = [(site_id, _name_codes(site.get("name"))) for site_id, site in sites]
    for plant in plants:
        code = normalize_site_code(plant.site_code)
        if len(code) < MIN_CODE_LENGTH:
            continue
        for site_id, codes in indexed:
            if code in codes:
                by_plant.setdefault(plant.site_code, []).append(site_id)
                by_site.setdefault(site_id, []).append(plant.site_code)
    return by_plant, by_site


def _pair_by_coordinates(
    plants: list[Plant], sites: list[tuple[str, dict[str, Any]]]
) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """Candidate pairings where the two positions are within ``MAX_KM`` of each other."""
    by_plant: dict[str, list[str]] = {}
    by_site: dict[str, list[str]] = {}
    located = [(site_id, point) for site_id, site in sites if (point := _coords(site))]
    for plant in plants:
        if plant.latitude is None or plant.longitude is None:
            continue
        for site_id, (lat, lon) in located:
            if _km(float(plant.latitude), float(plant.longitude), lat, lon) <= MAX_KM:
                by_plant.setdefault(plant.site_code, []).append(site_id)
                by_site.setdefault(site_id, []).append(plant.site_code)
    return by_plant, by_site


def _unambiguous(
    by_plant: dict[str, list[str]], by_site: dict[str, list[str]]
) -> dict[str, str]:
    """Keep only the pairings that are one-to-one; everything else is left for a person."""
    return {
        code: candidates[0]
        for code, candidates in by_plant.items()
        if len(candidates) == 1 and len(by_site[candidates[0]]) == 1
    }


def automap_plants(db: Session, client: SolarSmartClient) -> dict[str, Any]:
    """Map unmapped plants to sites. Returns a summary; never raises on bad data."""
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
    available = [
        (site_id, site) for site in sites
        if (site_id := _site_id(site)) is not None and site_id not in taken
    ]

    code_pairs = _pair_by_code(plants, available)
    by_code = _unambiguous(*code_pairs)

    # Coordinates only decide what the code did not, and only among sites still free, so the
    # two rules can never hand the same site to two plants.
    claimed = set(by_code.values())
    left_over_plants = [p for p in plants if p.site_code not in by_code]
    left_over_sites = [pair for pair in available if pair[0] not in claimed]
    coordinate_pairs = _pair_by_coordinates(left_over_plants, left_over_sites)
    by_coordinates = _unambiguous(*coordinate_pairs)

    mapped = 0
    for plant in plants:
        site_id = by_code.get(plant.site_code)
        rule = "site code"
        if site_id is None:
            site_id = by_coordinates.get(plant.site_code)
            rule = "coordinates"
        if site_id is None:
            continue
        # A UUID object, not the string: the column is uuid, and SQLAlchemy's bind processor
        # reads ``.hex`` off the value for any dialect without native uuid support.
        plant.solarsmart_site_id = UUID(site_id)
        mapped += 1
        logger.info("Generation automap: %s -> %s (%s)", plant.site_code, site_id, rule)
    if mapped:
        db.commit()

    # Plants that matched something but not one thing: the list an operator needs to read.
    ambiguous = sorted(
        {code for code in code_pairs[0] if code not in by_code}
        | {code for code in coordinate_pairs[0] if code not in by_coordinates}
    )
    return {
        "mapped": mapped,
        "byCode": len(by_code),
        "byCoordinates": len(by_coordinates),
        "ambiguous": ambiguous,
        "unmappedPlants": len(plants) - mapped,
    }
