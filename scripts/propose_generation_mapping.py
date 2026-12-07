"""Propose a Solar91 plant → SolarSmart site mapping, for a person to review. READ-ONLY.

Nothing in either system links a Solar91 plant to a SolarSmart site, and a wrong link shows
one plant's generation under another plant's name — worse than showing nothing. So this script
*proposes* and never writes: it prints every pairing with the evidence behind it, flags the ones
it is not sure about, and lists what is unmatched in both directions. A person reads it and
applies the rows they accept.

It opens no transaction and issues no UPDATE. The SQL it prints at the end is a draft for
review, not something it has run.

Signals, strongest first:

* **coordinates** — ``get_sites`` returns ``[latitude, longitude]`` and ``plants`` stores both.
  Agreement inside a few hundred metres is near-proof, and it is independent of naming.
* **capacity**    — site ``capacity`` against ``plants.dc_capacity_kw``. The reference does not
  state the site capacity's unit, so both MW and kW readings are tried and the better one is
  reported; a capacity agreement is corroboration, never the sole basis for a match.
* **commissioning date** — ``commissioned_on`` (Unix seconds, as a string) against
  ``plants.commissioned_on``.
* **name**        — fuzzy similarity between ``name`` and ``plant_name``, and a check for the
  site code appearing in the site name. Weakest signal, and on its own never enough.

Usage::

    python scripts/propose_generation_mapping.py              # table + draft SQL
    python scripts/propose_generation_mapping.py --json        # machine-readable proposal
    python scripts/propose_generation_mapping.py --min-score 70

Needs SOLARSMART_API_KEY and DATABASE_URL in the environment.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select

from app.core.config import get_settings
from app.core.database import SessionLocal
from app.core.models import Plant
from app.generation.client import SolarSmartClient, SolarSmartError
from app.plants.codes import normalize_site_code

# A pairing at or above this total score is offered as a proposal; below it the site is only
# listed as a near miss, so a weak name match never looks like a decision.
DEFAULT_MIN_SCORE = 60.0
# Two points within this distance are the same site for our purposes (plant coordinates are
# recorded by hand, so they are good to a few hundred metres, not to the metre).
COORDINATE_MATCH_KM = 1.0


@dataclass
class Candidate:
    site: dict[str, Any]
    score: float = 0.0
    reasons: list[str] = field(default_factory=list)
    distance_km: float | None = None
    code_match: bool = False


def _norm(text: Any) -> str:
    """Lowercase, strip punctuation and the noise words that appear in one system only."""
    cleaned = "".join(ch if ch.isalnum() else " " for ch in str(text or "").lower())
    drop = {"solar", "plant", "power", "project", "energy", "pvt", "ltd", "limited",
            "private", "kwp", "mwp", "kw", "mw", "site", "the"}
    return " ".join(word for word in cleaned.split() if word not in drop)


#: A code shorter than this is not distinctive enough to map a plant on its own.
MIN_CODE_LENGTH = 3


def _name_codes(name: Any) -> set[str]:
    """Every run of consecutive words in a site name, put through the portal's canonicaliser.

    ``"Abhaneri- ABH_01"`` gives ``{ABHANERI, ABH, 01, ABHANERIABH, ABH01, ABHANERIABH01}``.
    Equality is decided by :func:`~app.plants.codes.normalize_site_code` on both sides, so
    separators drop out and the recorded alias applies (Khorandi is ``KHO_01`` at SolarSmart
    and ``KH001`` here). A plant code is compared to this set by equality and never as a
    substring of the whole name: the portfolio holds ``RAM01`` next to a site called
    ``"Ramnagar Rampura- RRP_01"``, and a loose substring test is how one plant comes to show
    another plant's generation.
    """
    tokens = [t for t in "".join(
        ch if ch.isalnum() else " " for ch in str(name or "")).split() if t]
    runs: set[str] = set()
    for start in range(len(tokens)):
        joined = ""
        for token in tokens[start:]:
            joined += token.upper()
            runs.add(normalize_site_code(joined))
    return runs


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    radius = 6371.0
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a = (math.sin(dlat / 2) ** 2
         + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(dlon / 2) ** 2)
    return 2 * radius * math.asin(math.sqrt(a))


def _coordinates(site: dict[str, Any]) -> tuple[float, float] | None:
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
        return None  # the unset default on these records, not a place off West Africa
    return lat, lon


def _commissioned(site: dict[str, Any]) -> date | None:
    """``commissioned_on`` is Unix seconds as a decimal string, or null."""
    raw = site.get("commissioned_on")
    if raw in (None, ""):
        return None
    try:
        return datetime.fromtimestamp(float(raw), tz=timezone.utc).date()
    except (TypeError, ValueError, OSError, OverflowError):
        return None


def _capacity_reason(plant: Plant, site: dict[str, Any]) -> tuple[float, str] | None:
    """Compare site capacity with dc_capacity_kw, trying it as MW and as kW.

    The API reference lists ``capacity`` as a bare number with no unit; its own example pairs a
    site capacity of 1.25 with a 125 kW inverter, which reads as MW. Rather than assume, both
    readings are scored and the closer one is named in the output so the reviewer sees which
    one agreed.
    """
    if plant.dc_capacity_kw is None or site.get("capacity") in (None, ""):
        return None
    try:
        site_capacity = float(site["capacity"])
        plant_kw = float(plant.dc_capacity_kw)
    except (TypeError, ValueError):
        return None
    if site_capacity <= 0 or plant_kw <= 0:
        return None
    best = None
    for label, as_kw in (("MW", site_capacity * 1000.0), ("kW", site_capacity)):
        error = abs(as_kw - plant_kw) / plant_kw
        if error <= 0.05 and (best is None or error < best[0]):
            best = (error, f"capacity {site_capacity:g} {label} ≈ {plant_kw:g} kWp "
                           f"({error * 100:.1f}% apart)")
    if best is None:
        return None
    return 25.0 if best[0] <= 0.01 else 18.0, best[1]


def score_pair(plant: Plant, site: dict[str, Any]) -> Candidate:
    candidate = Candidate(site=site)

    coords = _coordinates(site)
    if coords and plant.latitude is not None and plant.longitude is not None:
        distance = _haversine_km(float(plant.latitude), float(plant.longitude), *coords)
        candidate.distance_km = distance
        if distance <= COORDINATE_MATCH_KM:
            candidate.score += 60.0
            candidate.reasons.append(f"coordinates {distance * 1000:.0f} m apart")
        elif distance <= 5.0:
            candidate.score += 20.0
            candidate.reasons.append(f"coordinates {distance:.1f} km apart")
        else:
            candidate.reasons.append(f"coordinates {distance:.0f} km apart — does not agree")

    capacity = _capacity_reason(plant, site)
    if capacity:
        candidate.score += capacity[0]
        candidate.reasons.append(capacity[1])

    site_cod = _commissioned(site)
    if site_cod and plant.commissioned_on:
        delta = abs((site_cod - plant.commissioned_on).days)
        if delta == 0:
            candidate.score += 15.0
            candidate.reasons.append(f"commissioned {site_cod} on both sides")
        elif delta <= 31:
            candidate.score += 8.0
            candidate.reasons.append(f"commissioned {delta} days apart")

    plant_name = _norm(plant.plant_name)
    site_name = _norm(site.get("name"))
    if plant_name and site_name:
        ratio = SequenceMatcher(None, plant_name, site_name).ratio()
        if ratio >= 0.9:
            candidate.score += 25.0
            candidate.reasons.append(f"name {ratio * 100:.0f}% similar")
        elif ratio >= 0.7:
            candidate.score += 15.0
            candidate.reasons.append(f"name {ratio * 100:.0f}% similar")
        elif ratio >= 0.5:
            candidate.score += 6.0
            candidate.reasons.append(f"name {ratio * 100:.0f}% similar")

    code = normalize_site_code(plant.site_code)
    if len(code) >= MIN_CODE_LENGTH and code in _name_codes(site.get("name")):
        # SolarSmart writes "Abhaneri- ABH_01" where plants stores "ABH01": the same code with
        # the separators removed. Scored like agreeing coordinates, because it is an exact
        # match on the operator's own identifier — and on this portfolio it is the only signal
        # that works, most site coordinates being unset or shared between sites.
        candidate.score += 60.0
        candidate.code_match = True
        candidate.reasons.append(f"site code {plant.site_code} matches the site name")

    company = _norm(plant.project_company)
    site_company = _norm(site.get("company_name"))
    if company and site_company and SequenceMatcher(None, company, site_company).ratio() >= 0.8:
        candidate.score += 8.0
        candidate.reasons.append("company name agrees")

    return candidate


def build_proposal(plants: list[Plant], sites: list[dict[str, Any]], min_score: float) -> dict[str, Any]:
    """Score every pairing, then assign greedily from the strongest score down.

    Greedy assignment, not best-per-plant: a site may only back one plant, so taking the
    strongest pairings first stops two plants claiming the same site and leaves the loser
    visible as unmatched rather than silently mis-assigned.
    """
    scored: list[tuple[float, Plant, Candidate]] = []
    for plant in plants:
        for site in sites:
            candidate = score_pair(plant, site)
            if candidate.score > 0:
                scored.append((candidate.score, plant, candidate))
    scored.sort(key=lambda row: row[0], reverse=True)

    taken_plants: set[str] = set()
    taken_sites: set[str] = set()
    proposals: list[dict[str, Any]] = []
    near_misses: list[dict[str, Any]] = []

    for score, plant, candidate in scored:
        site_id = str(candidate.site.get("id") or "")
        if plant.site_code in taken_plants or site_id in taken_sites:
            continue
        row = {
            "siteCode": plant.site_code,
            "plantName": plant.plant_name,
            "solarsmartSiteId": site_id,
            "solarsmartSiteName": candidate.site.get("name"),
            "score": round(score, 1),
            "confidence": _confidence(score, candidate),
            "evidence": candidate.reasons,
        }
        if score >= min_score:
            taken_plants.add(plant.site_code)
            taken_sites.add(site_id)
            proposals.append(row)
        else:
            near_misses.append(row)

    # Why a plant stayed unmatched is the question this script is read for, so each unmatched
    # plant carries its nearest site by distance. That separates "no site is anywhere near this
    # plant" (nothing to map — ask the key owner whether the site is assigned) from "a site is
    # 3 km away" (stored coordinates are off, or it is the neighbouring plant's site).
    nearest_by_code = _nearest_sites(plants, sites)
    unmatched_plants = [
        {"siteCode": p.site_code, "plantName": p.plant_name,
         "dcCapacityKw": float(p.dc_capacity_kw) if p.dc_capacity_kw is not None else None,
         "hasCoordinates": p.latitude is not None and p.longitude is not None,
         **(nearest_by_code.get(p.site_code) or {"nearestSiteName": None, "nearestKm": None})}
        for p in plants if p.site_code not in taken_plants
    ]
    unmatched_sites = [
        {"id": s.get("id"), "name": s.get("name"), "capacity": s.get("capacity"),
         "zone": s.get("zone"), "coordinates": s.get("coordinates")}
        for s in sites if str(s.get("id") or "") not in taken_sites
    ]
    return {
        "proposals": sorted(proposals, key=lambda r: r["siteCode"]),
        "nearMisses": near_misses[:40],
        "unmatchedPlants": sorted(unmatched_plants, key=lambda r: r["siteCode"]),
        "unmatchedSites": unmatched_sites,
        "counts": {
            "plants": len(plants),
            "plantsWithCoordinates": sum(
                1 for p in plants if p.latitude is not None and p.longitude is not None
            ),
            "sites": len(sites),
            "sitesWithCoordinates": sum(1 for s in sites if _coordinates(s)),
            "proposed": len(proposals),
            "unmatchedPlants": len(unmatched_plants),
            "unmatchedSites": len(unmatched_sites),
        },
    }


def _nearest_sites(
    plants: list[Plant], sites: list[dict[str, Any]]
) -> dict[str, dict[str, Any]]:
    """Closest site to each plant that has coordinates on both sides. Read-only, no scoring."""
    located = [(s, c) for s in sites if (c := _coordinates(s))]
    nearest: dict[str, dict[str, Any]] = {}
    if not located:
        return nearest
    for plant in plants:
        if plant.latitude is None or plant.longitude is None:
            continue
        best = min(
            (
                (_haversine_km(float(plant.latitude), float(plant.longitude), *coords), site)
                for site, coords in located
            ),
            key=lambda row: row[0],
        )
        nearest[plant.site_code] = {
            "nearestSiteName": best[1].get("name"),
            "nearestKm": round(best[0], 2),
        }
    return nearest


def _confidence(score: float, candidate: Candidate) -> str:
    """How much of the score came from evidence that does not depend on naming."""
    positional = candidate.distance_km is not None and candidate.distance_km <= COORDINATE_MATCH_KM
    if candidate.code_match and positional:
        return "high (site code and coordinates agree)"
    if candidate.code_match:
        return "high (site code matches the site name)"
    if positional:
        return "high (coordinates agree)"
    if score >= 80:
        return "medium (no coordinates; several fields agree)"
    if score >= 60:
        return "low (check this one by hand)"
    return "very low"


def _print_report(report: dict[str, Any], min_score: float) -> None:
    counts = report["counts"]
    print("SolarSmart ↔ Solar91 plant mapping proposal (nothing has been written)")
    print(f"  plants: {counts['plants']}   sites: {counts['sites']}   "
          f"proposed: {counts['proposed']}   min score: {min_score:g}")
    # The two coverage numbers come first because they decide which problem this is: fewer
    # sites than plants is an API-key assignment question, and missing coordinates on either
    # side is a data question. Neither is fixed by re-running the matcher.
    print(f"  plants with coordinates: {counts['plantsWithCoordinates']}/{counts['plants']}   "
          f"sites with coordinates: {counts['sitesWithCoordinates']}/{counts['sites']}")
    if counts["sites"] < counts["plants"]:
        print(f"  NOTE: the key lists {counts['sites']} active site(s) for {counts['plants']} "
              "plant(s). The plants with no site cannot be mapped from here — ask the "
              "SolarSmart key owner to assign them.")
    print()
    print("PROPOSED MAPPINGS — review every line before applying")
    print("-" * 100)
    for row in report["proposals"]:
        print(f"  {row['siteCode']:<10} {str(row['plantName'])[:34]:<34} -> "
              f"{str(row['solarsmartSiteName'])[:30]:<30} {row['confidence']}")
        print(f"      {row['solarsmartSiteId']}")
        for reason in row["evidence"]:
            print(f"      · {reason}")
    if not report["proposals"]:
        print("  (none)")

    print()
    print(f"UNMATCHED SOLAR91 PLANTS ({counts['unmatchedPlants']}) — these contribute nothing to the tile")
    print("-" * 100)
    for row in report["unmatchedPlants"] or [{"siteCode": "(none)", "plantName": "", "dcCapacityKw": None, "hasCoordinates": False}]:
        if row["siteCode"] == "(none)":
            print("  (none)")
            break
        flags = []
        if not row["hasCoordinates"]:
            flags.append("no coordinates stored")
        elif row.get("nearestKm") is not None:
            flags.append(f"nearest site {row['nearestSiteName']} is {row['nearestKm']:g} km away")
        if row["dcCapacityKw"] is None:
            flags.append("no DC capacity stored")
        print(f"  {row['siteCode']:<10} {str(row['plantName'])[:40]:<40} "
              f"{'; '.join(flags) if flags else ''}")

    print()
    print(f"UNMATCHED SOLARSMART SITES ({counts['unmatchedSites']}) — no Solar91 plant claimed these")
    print("-" * 100)
    for row in report["unmatchedSites"]:
        print(f"  {str(row['name'])[:40]:<40} capacity={row['capacity']} zone={row['zone']}")
        print(f"      {row['id']}  coordinates={row['coordinates']}")
    if not report["unmatchedSites"]:
        print("  (none)")

    if report["nearMisses"]:
        print()
        print(f"BELOW THE THRESHOLD ({len(report['nearMisses'])} shown) — not proposed, listed so nothing is hidden")
        print("-" * 100)
        for row in report["nearMisses"]:
            print(f"  {row['siteCode']:<10} ~ {str(row['solarsmartSiteName'])[:30]:<30} "
                  f"score {row['score']}  {'; '.join(row['evidence'])}")

    print()
    print("DRAFT SQL — not executed. Apply only the lines you have checked.")
    print("-" * 100)
    for row in report["proposals"]:
        print(f"UPDATE plants SET solarsmart_site_id = '{row['solarsmartSiteId']}' "
              f"WHERE site_code = '{row['siteCode']}';  -- {row['solarsmartSiteName']}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="print the proposal as JSON")
    parser.add_argument("--min-score", type=float, default=DEFAULT_MIN_SCORE,
                        help=f"score needed before a pairing is proposed (default {DEFAULT_MIN_SCORE:g})")
    args = parser.parse_args(argv)

    # Windows consoles default to cp1252 and cannot print the characters this report uses, so
    # it would die partway through. The report is read on a Windows laptop: make the stream
    # UTF-8 instead of losing the output.
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):  # a redirected stream that cannot be reconfigured
        pass

    if not get_settings().generation_configured:
        print("SolarSmart is not configured: set SOLARSMART_API_KEY (and SOLARSMART_BASE_URL).",
              file=sys.stderr)
        return 2

    try:
        with SolarSmartClient() as client:
            sites = client.get_sites()
    except SolarSmartError as exc:
        print(f"Could not list SolarSmart sites: {exc}", file=sys.stderr)
        return 1

    with SessionLocal() as db:
        plants = list(db.scalars(select(Plant).order_by(Plant.site_code)))
        already = [(p.site_code, str(p.solarsmart_site_id)) for p in plants if p.solarsmart_site_id]
        report = build_proposal(plants, sites, args.min_score)

    report["alreadyMapped"] = [{"siteCode": code, "solarsmartSiteId": site} for code, site in already]
    if args.json:
        print(json.dumps(report, indent=2, default=str))
    else:
        if already:
            print(f"NOTE: {len(already)} plant(s) already carry a solarsmart_site_id; "
                  "they are re-proposed here so you can confirm or correct them.")
            print()
        _print_report(report, args.min_score)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
