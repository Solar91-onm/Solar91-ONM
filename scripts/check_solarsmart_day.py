"""Print one real SolarSmart day for one site, to confirm the magnitude of ``generation``.

The API reference does not state the unit for ``generation``. Its worked example implies kWh
(generation 500 against dc_capacity 125 gives cuf_gen 16.6667 % and generation_per_kw 4, i.e. a
daily specific yield of 4 kWh/kWp), but implied is not measured, and being wrong by 1000x on the
tile's label is worse than leaving the tile blank. This prints a real response and the arithmetic
that settles it.

READ-ONLY: it fetches and prints. It writes nothing, to the database or anywhere else.

Usage::

    python scripts/check_solarsmart_day.py                 # first site, yesterday
    python scripts/check_solarsmart_day.py --site <uuid> --date 2026-12-05
    python scripts/check_solarsmart_day.py --raw           # also dump the whole JSON report

Needs SOLARSMART_API_KEY in the environment.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import get_settings
from app.generation.calc import yesterday
from app.generation.client import SolarSmartClient, SolarSmartError


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--site", help="site UUID (default: the first site the key can see)")
    parser.add_argument("--date", help="IST date, YYYY-MM-DD (default: yesterday in IST)")
    parser.add_argument("--raw", action="store_true", help="dump the full JSON report too")
    args = parser.parse_args(argv)

    if not get_settings().generation_configured:
        print("SolarSmart is not configured: set SOLARSMART_API_KEY (and SOLARSMART_BASE_URL).",
              file=sys.stderr)
        return 2

    try:
        day = date.fromisoformat(args.date) if args.date else yesterday()
    except ValueError:
        print("--date must be YYYY-MM-DD", file=sys.stderr)
        return 2

    try:
        with SolarSmartClient() as client:
            site_id = args.site
            if not site_id:
                sites = client.get_sites()
                if not sites:
                    print("The key can see no active sites.", file=sys.stderr)
                    return 1
                site_id = sites[0].get("id")
                print(f"site: {sites[0].get('name')}  id={site_id}  "
                      f"capacity={sites[0].get('capacity')}")
            units = client.get_site_units(site_id)
            reports = client.get_site_data(site_id, day, day)
    except SolarSmartError as exc:
        print(f"Request failed: {exc}", file=sys.stderr)
        return 1

    print(f"units: {len(units)} "
          f"({sum(1 for u in units if u.get('type') == 'inverter')} inverters, "
          f"{sum(1 for u in units if u.get('type') == 'meter')} meters)")
    for unit in units:
        meta = unit.get("metadata") or {}
        print(f"  {unit.get('type'):<9} {str(unit.get('name'))[:28]:<28} "
              f"dc_capacity={meta.get('dc_capacity')}")

    if not reports:
        print(f"\nNo DGR for {day}. Try an earlier date.")
        return 0

    report = reports[0]
    data = report.get("data") or {}
    summary = (data.get("summary") or {})
    total = summary.get("total_generation") or {}
    day_summary = summary.get("day_summary") or {}

    print(f"\nDGR {report.get('dgr_id')} for {report.get('date')}")
    print(f"  summary.total_generation.generation       = {total.get('generation')}")
    print(f"  summary.total_generation.dc_capacity      = {total.get('dc_capacity')}")
    print(f"  summary.total_generation.generation_per_kw= {total.get('generation_per_kw')}")
    print(f"  summary.day_summary.cuf_gen              = {day_summary.get('cuf_gen')} %")

    # The unit falls out of the CUF identity: cuf_gen = generation / (dc_capacity x 24 h).
    # If that holds with dc_capacity in kW, then generation is in kWh.
    try:
        generation = float(total.get("generation"))
        capacity = float(total.get("dc_capacity"))
        cuf = float(day_summary.get("cuf_gen"))
        implied = 100.0 * generation / (capacity * 24.0)
        print(f"\n  generation / (dc_capacity x 24) = {implied:.4f} %   "
              f"vs reported cuf_gen {cuf:.4f} %")
        if abs(implied - cuf) < 0.5:
            print("  -> the identity holds, so generation and dc_capacity share a unit.")
            print(f"  -> specific yield {generation / capacity:.2f} per unit of capacity per day.")
            print("     1-7 is a normal daily kWh/kWp for India: generation is kWh, capacity kW.")
            print("     1000x that would mean Wh; a thousandth would mean MWh.")
        else:
            print("  -> the identity does NOT hold. Do not label the tile until this is explained.")
    except (TypeError, ValueError, ZeroDivisionError):
        print("\n  Could not check the CUF identity: a field was null or zero.")

    inverters = data.get("inverters") or []
    if inverters:
        print(f"\n  {len(inverters)} inverter row(s); first: "
              f"generation={inverters[0].get('generation')} "
              f"dc_capacity={inverters[0].get('dc_capacity')} "
              f"generation_per_kw={inverters[0].get('generation_per_kw')}")

    if args.raw:
        print("\nfull report:")
        print(json.dumps(report, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
