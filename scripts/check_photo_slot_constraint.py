"""Read-only: report whether the live database accepts every photo slot the portal writes.

Nothing here writes, locks or migrates. It runs four catalog queries and prints what it found.

Why it exists
-------------
`site_photos.slot` is governed by one CHECK constraint, `site_photos_slot_check`, which three
migrations have widened in turn:

  042  slot BETWEEN 1 AND 2
  060  ... OR (link_type = 'pm' AND checklist_item_id IS NOT NULL AND slot = 3)
  061  ... OR (link_type = 'washing' AND phase IN ('before','after') AND slot BETWEEN 3 AND 4)
  068  ... the same, for link_type IN ('washing', 'washing_draft')

Since 2026-12-11 PM checkpoints write slot 1 only -- one Before and one After photograph per
checkpoint. Since 2026-12-15 a Module Cleaning day writes Before slots 1-2 and After slots 1-3,
so the After phase needs the widened constraint migrations 061 and 068 define: on a database
without them the third After photograph is refused by the database itself. 060 remains harmless
where applied: it preserves rows recorded in historical PM slots 2-3.

What this script still answers is the question it was written for, and it answers it from the
configured sets rather than from a fixed list: does the live constraint accept every slot
PM_CHECKPOINT_SLOTS, WASHING_SLOTS and WASHING_AFTER_SLOTS produce? Raise a constant above 2 and
the rows below reappear, naming the migration that has to be applied first.

Migrations in this project are applied by hand in the Supabase SQL editor, and there is no
ledger table, so nothing in the repository can tell you which of them a given database has.

Usage
-----
    python scripts/check_photo_slot_constraint.py              # uses DATABASE_URL
    SOLAR91_CHECK_DB_URL=postgresql+psycopg://... python scripts/check_photo_slot_constraint.py

Exit status: 0 when the live constraint and indexes cover every slot the application writes,
1 when a migration is missing, 2 when the database could not be inspected.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

CONSTRAINT_SQL = """
SELECT conname, pg_get_constraintdef(oid) AS definition
FROM pg_constraint
WHERE conrelid = 'public.site_photos'::regclass AND contype = 'c'
ORDER BY conname
"""

INDEX_SQL = """
SELECT indexname, indexdef
FROM pg_indexes
WHERE schemaname = 'public' AND tablename = 'site_photos'
ORDER BY indexname
"""

from app.photos.router import PM_CHECKPOINT_SLOTS, WASHING_AFTER_SLOTS, WASHING_SLOTS

WASHING_WIDEST = max(WASHING_SLOTS, WASHING_AFTER_SLOTS)

# What the application writes today, and the migration that permits each one. Derived from the
# configured sets, so this script cannot go on demanding a migration for a slot the portal has
# stopped writing -- nor stay quiet about one it has started writing.
EXPECTED_IN_CONSTRAINT = [
    (label, migration, present) for label, migration, present, needed in (
        ("washing slots 3-4 (a saved Module Cleaning entry)", "061_washing_four_photo_slots.sql",
         lambda d: "'washing'" in d and "3 AND 4" in d, WASHING_WIDEST > 2),
        # Checked separately, and deliberately not by searching for the substring "washing":
        # every database carrying 061 contains that, while only 068 names washing_draft, which
        # is what the Record sheet actually writes before the entry exists.
        ("washing_draft slots 3-4 (the Record sheet, before the entry is saved)",
         "068_washing_draft_four_photo_slots.sql",
         lambda d: "'washing_draft'" in d and "3 AND 4" in d, WASHING_WIDEST > 2),
        ("PM checkpoint slot 3", "060_pm_checkpoint_photo_sets.sql",
         lambda d: "'pm'" in d and "checklist_item_id" in d, PM_CHECKPOINT_SLOTS > 2),
    ) if needed
]
EXPECTED_INDEXES = [
    ("ux_site_photos_washing_slot", "042_site_photo_phase_retention.sql"),
    ("ux_site_photos_pm_checkpoint_slot", "060_pm_checkpoint_photo_sets.sql"),
    ("ux_site_photos_washing_draft_slot", "063_washing_before_photo_drafts.sql"),
]


def main() -> int:
    url_text = os.environ.get("SOLAR91_CHECK_DB_URL")
    if not url_text:
        from app.core.config import get_settings
        url_text = get_settings().database_url
    url = make_url(url_text)
    print(f"Database: driver={url.drivername} host={url.host} database={url.database}")
    if not url.drivername.startswith("postgresql"):
        print("NOT POSTGRESQL: this check inspects PostgreSQL catalogs. A SQLite development "
              "database does not carry the migration constraints at all, so it can never "
              "answer this question. Point SOLAR91_CHECK_DB_URL at the Supabase database.")
        return 2
    try:
        # A short connect timeout, so a wrong host or a closed network answers in seconds
        # instead of leaving an operator watching a prompt that never returns.
        engine = create_engine(url_text, pool_pre_ping=True,
                               connect_args={"connect_timeout": 8})
        with engine.connect() as conn:
            checks = conn.execute(text(CONSTRAINT_SQL)).all()
            indexes = {row.indexname: row.indexdef for row in conn.execute(text(INDEX_SQL))}
    except Exception as exc:  # noqa: BLE001 - a connection problem is reported, not raised
        print(f"COULD NOT INSPECT: {type(exc).__name__}: {str(exc)[:200]}")
        return 2

    slot_check = next((row.definition for row in checks if row.conname == "site_photos_slot_check"), None)
    print("\nCHECK constraints on public.site_photos")
    for row in checks:
        print(f"  {row.conname}: {row.definition}")
    if slot_check is None:
        print("\nMISSING: site_photos_slot_check does not exist. Apply "
              "database/migrations/042_site_photo_phase_retention.sql onwards.")
        return 1

    missing: list[str] = []
    print(f"\nSlots the application writes (PM 1-{PM_CHECKPOINT_SLOTS}, Module Cleaning "
          f"Before 1-{WASHING_SLOTS}, After 1-{WASHING_AFTER_SLOTS})")
    if not EXPECTED_IN_CONSTRAINT:
        print("  [OK ] every slot the portal writes is 1 or 2, which migration 042 establishes")
    for label, migration, present in EXPECTED_IN_CONSTRAINT:
        ok = present(slot_check)
        print(f"  [{'OK ' if ok else 'NO '}] {label}  (needs {migration})")
        if not ok:
            missing.append(migration)

    print("\nUnique indexes that make one-photo-per-slot the database's rule")
    for name, migration in EXPECTED_INDEXES:
        ok = name in indexes
        print(f"  [{'OK ' if ok else 'NO '}] {name}  (needs {migration})")
        if not ok:
            missing.append(migration)

    if missing:
        print("\nRESULT: this database does NOT accept every photo slot the portal writes.")
        print("Apply, in this order, on a backed-up database:")
        for migration in sorted(set(missing)):
            print(f"  database/migrations/{migration}")
        print("See docs/RENDER_DEPLOYMENT_RUNBOOK.md (\"Database migration safety\").")
        return 1
    print("\nRESULT: every photo slot the portal writes is permitted by this database.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
