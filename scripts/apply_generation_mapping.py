"""Apply the plant -> SolarSmart site mapping, then pull DGRs right away.

Why this exists: the Generation tile says "No SolarSmart sites mapped; sync skipped." when no row
in `plants` has `solarsmart_site_id`. propose_generation_mapping.py only PRINTS a proposal, and
nothing else ever fills the column, so the daily sync has nothing to call.

Safe by default (dry run). Usage:
    python scripts/apply_generation_mapping.py                 # dry run: show what would be written
    python scripts/apply_generation_mapping.py --apply         # write HIGH-confidence rows only
    python scripts/apply_generation_mapping.py --apply --sync  # ...and run the DGR sync now
    python scripts/apply_generation_mapping.py --sync          # just run the sync

Only pairings whose coordinates agree (confidence starts with "high") are written. Everything
else is listed for a person to check, because a wrong mapping shows one plant's generation
under another plant's name. Plants that already have a site id are never overwritten.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from uuid import UUID

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from sqlalchemy import select, update

from app.core.config import get_settings
from app.core.database import SessionLocal
from app.core.models import Plant
from app.generation.client import SolarSmartClient, SolarSmartError
from app.generation.sync import sync_generation
from propose_generation_mapping import DEFAULT_MIN_SCORE, build_proposal


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--apply", action="store_true", help="write high-confidence mappings")
    parser.add_argument("--sync", action="store_true", help="run the DGR sync after mapping")
    parser.add_argument("--min-score", type=float, default=DEFAULT_MIN_SCORE)
    args = parser.parse_args(argv)

    # Windows consoles default to cp1252 and cannot print the characters this report uses, so
    # it would die partway through. The report is read on a Windows laptop: make the stream
    # UTF-8 instead of losing the output.
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):  # a redirected stream that cannot be reconfigured
        pass

    if not get_settings().generation_configured:
        print("SolarSmart is not configured: set SOLARSMART_API_KEY (and SOLARSMART_BASE_URL).", file=sys.stderr)
        return 2

    with SessionLocal() as db:
        if args.apply or not args.sync:
            try:
                with SolarSmartClient() as client:
                    sites = client.get_sites()
            except SolarSmartError as exc:
                print(f"Could not list SolarSmart sites: {exc}", file=sys.stderr)
                return 1
            plants = list(db.scalars(select(Plant).order_by(Plant.site_code)))
            by_code = {p.site_code: p for p in plants}
            mapped_site_ids = {str(p.solarsmart_site_id) for p in plants if p.solarsmart_site_id}
            available_sites = [
                site for site in sites if str(site.get("id") or "") not in mapped_site_ids
            ]
            report = build_proposal(
                [p for p in plants if p.solarsmart_site_id is None],
                available_sites,
                args.min_score,
            )
            print(f"SolarSmart sites: {len(sites)}   plants: {len(plants)}   "
                  f"already mapped: {sum(1 for p in plants if p.solarsmart_site_id)}")
            applied = 0
            for row in report["proposals"]:
                high = str(row["confidence"]).startswith("high")
                tag = ("APPLY " if args.apply else "DRY RUN") if high else "REVIEW"
                print(f"  [{tag}] {row['siteCode']:<10} -> {row['solarsmartSiteName']}  "
                      f"({row['confidence']}; {'; '.join(row['evidence'])})")
                if high and args.apply:
                    plant = by_code[row["siteCode"]]
                    result = db.execute(
                        update(Plant)
                        .where(
                            Plant.id == plant.id,
                            Plant.solarsmart_site_id.is_(None),
                        )
                        .values(solarsmart_site_id=UUID(row["solarsmartSiteId"]))
                    )
                    applied += result.rowcount or 0
            for row in report["nearMisses"]:
                print(f"  [REVIEW] {row['siteCode']:<10} -> {row['solarsmartSiteName']}  "
                      f"({row['confidence']}; {'; '.join(row['evidence'])})")
            if args.apply:
                db.commit()
                print(f"Wrote {applied} mapping(s).")
            else:
                print("Dry run: nothing written. Re-run with --apply.")
            print(f"Unmatched plants: {len(report['unmatchedPlants'])}   "
                  f"unmatched SolarSmart sites: {len(report['unmatchedSites'])}")

        if args.sync:
            print("Running generation sync...")
            print(sync_generation(db))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())