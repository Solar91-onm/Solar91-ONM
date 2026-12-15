"""Every photo slot the portal writes must be one the database's own CHECK constraint accepts.

The failure this guards is the one that reaches a site engineer as "a database error after
about three photographs". `site_photos.slot` is governed by a single CHECK constraint that three
migrations widen in turn -- 042 allows slots 1-2, 060 adds PM checkpoint slot 3, 061 adds
Module Cleaning slots 3-4 -- and the application decides which slots exist from two constants,
PM_CHECKPOINT_SLOTS and WASHING_SLOTS. Nothing connected the two, so raising a constant (or
shipping ahead of a migration) produced an upload that every engineer could start and no
engineer could finish.

Since 2026-12-09 both constants are 2, and the constraint (042 plus 060, 061 and 068, all
applied) is deliberately wider than that: rows recorded while three or four slots were offered
must stay valid. So the direction that matters is one-way -- the constraint must accept every
slot the application writes, and the application must never write a slot above it.

These tests build a table carrying the constraint exactly as the newest migration defines it and
try the inserts the application actually makes, so they fail on the mismatch rather than on a
sentence in a file. SQLite enforces CHECK constraints, which is what makes this possible without
a PostgreSQL server; `test_postgres_*` repeats it against a real PostgreSQL database when one is
offered in SOLAR91_PG_TEST_URL, because only that can prove what production will do.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

from app.photos.router import (PM_CHECKPOINT_SLOTS, WASHING_AFTER_SLOTS, WASHING_SLOTS,
                               WASHING_STAFF_PHASES, WASHING_STAFF_SLOTS)

ROOT = Path(__file__).resolve().parents[1]
MIGRATIONS = ROOT / "database" / "migrations"

_ADD_SLOT_CHECK = re.compile(
    r"ADD\s+CONSTRAINT\s+site_photos_slot_check\s+CHECK\s*\(", re.IGNORECASE)


def _balanced(sql: str, start: int) -> str:
    """The text inside the parentheses that open at `start - 1`."""
    depth, index = 1, start
    while index < len(sql) and depth:
        depth += {"(": 1, ")": -1}.get(sql[index], 0)
        index += 1
    return sql[start:index - 1]


def _executable_sql(sql: str) -> str:
    """The file's statements with its `--` commentary removed.

    These migrations document themselves at length, and the notes include alternative
    statements (a NOT VALID variant, a rollback) that are not what the file applies. Reading
    them as the migration's definition is how this test first "found" a constraint that no
    database has.
    """
    return chr(10).join(line.split("--", 1)[0] for line in sql.splitlines())


def _final_slot_check() -> tuple[str, str]:
    """The CHECK expression the newest migration leaves on site_photos.slot, and its file name."""
    found: list[tuple[str, str]] = []
    for path in sorted(MIGRATIONS.glob("*.sql")):
        sql = _executable_sql(path.read_text(encoding="utf-8"))
        for match in _ADD_SLOT_CHECK.finditer(sql):
            found.append((path.name, _balanced(sql, match.end())))
    assert found, "no migration defines site_photos_slot_check"
    return found[-1][1], found[-1][0]


EXPRESSION, SOURCE = _final_slot_check()

# What the application writes. Mirrors app/photos/router.py create_photos: a Module Cleaning
# photo is a washing or washing_draft link with a phase and no checkpoint; a PM checkpoint photo
# always carries its checklist_item_id; everything else leaves phase and slot unset.
WASHING_PHASE_SLOTS = {"before": WASHING_SLOTS, "after": WASHING_AFTER_SLOTS}
WASHING_PHASE_SLOTS.update({phase: WASHING_STAFF_SLOTS for phase in WASHING_STAFF_PHASES})

ACCEPTED = (
    [("washing", phase, slot, None)
     for phase, count in WASHING_PHASE_SLOTS.items() for slot in range(1, count + 1)]
    + [("washing_draft", phase, slot, None)
       for phase, count in WASHING_PHASE_SLOTS.items() for slot in range(1, count + 1)]
    + [("pm", phase, slot, "item-1")
       for phase in ("before", "after") for slot in range(1, PM_CHECKPOINT_SLOTS + 1)]
    + [("issue", None, None, None), ("pm", None, None, None), ("inventory", None, None, None)]
)

# The widest slot any migration has ever permitted. The constraint is deliberately wider than
# the configured sets: PM took three photographs per phase and Module Cleaning four for a
# period, and those rows are evidence that must stay valid and readable. The ceiling the portal
# applies today is the API's -- PM_CHECKPOINT_SLOTS and WASHING_SLOTS -- not the constraint's;
# tests/test_photo_storage_budget.py proves the API refuses a slot above the set.
HISTORICAL_CEILING = 4

# Slots no database may accept, whatever the configured sets are: above every allowance any
# migration has granted, below the first slot, or a PM slot above 2 with no checkpoint named.
REFUSED = [
    ("washing", "before", HISTORICAL_CEILING + 1, None),
    ("washing_draft", "after", HISTORICAL_CEILING + 1, None),
    ("pm", "before", HISTORICAL_CEILING, "item-1"),
    ("washing", "before", 0, None),
    ("washing", "before", -1, None),
    ("issue", "before", 3, None),
    ("inventory", "before", 3, None),
]

PROBE = """
CREATE TABLE slot_probe (
    id integer PRIMARY KEY,
    link_type varchar(30),
    phase varchar(10),
    slot smallint,
    checklist_item_id text,
    CONSTRAINT site_photos_slot_check CHECK (%s)
)
"""

INSERT = ("INSERT INTO slot_probe (id, link_type, phase, slot, checklist_item_id)"
          " VALUES (:id, :link_type, :phase, :slot, :checklist_item_id)")


def _row(index, combination):
    link_type, phase, slot, item = combination
    return {"id": index, "link_type": link_type, "phase": phase, "slot": slot,
            "checklist_item_id": item}


def _probe(engine):
    """Yield (combination, accepted) for every combination, against a live constraint."""
    from sqlalchemy.exc import IntegrityError

    results = []
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE IF EXISTS slot_probe"))
        conn.execute(text(PROBE % EXPRESSION))
    for index, combination in enumerate(ACCEPTED + REFUSED):
        try:
            with engine.begin() as conn:
                conn.execute(text(INSERT), _row(index, combination))
            results.append((combination, True))
        except IntegrityError:
            results.append((combination, False))
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE IF EXISTS slot_probe"))
    return results


@pytest.fixture
def sqlite_probe(tmp_path):
    engine = create_engine(f"sqlite:///{(tmp_path / 'probe.sqlite3').as_posix()}")
    try:
        yield engine
    finally:
        engine.dispose()


def test_the_constraint_accepts_every_slot_the_portal_writes(sqlite_probe):
    outcome = dict(_probe(sqlite_probe))
    rejected = [combination for combination in ACCEPTED if not outcome[combination]]
    assert not rejected, (
        f"{SOURCE} leaves a constraint that refuses slots the application writes: {rejected}. "
        "Either widen the constraint in a new migration or lower PM_CHECKPOINT_SLOTS / "
        "WASHING_SLOTS to match it."
    )


def test_the_constraint_refuses_a_slot_beyond_every_allowance_any_migration_granted(sqlite_probe):
    outcome = dict(_probe(sqlite_probe))
    allowed = [combination for combination in REFUSED if outcome[combination]]
    assert not allowed, f"{SOURCE} permits slots no migration ever granted: {allowed}"


def test_the_configured_sets_stay_within_what_the_constraint_permits():
    """The app may narrow the slot sets; it may never widen past the live constraint.

    The constraint is the outer limit and only a migration moves it. Raising a constant above
    it produces an upload every engineer can start and no engineer can finish, which is the
    failure this file exists for.
    """
    assert PM_CHECKPOINT_SLOTS <= HISTORICAL_CEILING, (
        "raising PM_CHECKPOINT_SLOTS needs a migration widening site_photos_slot_check first")
    assert WASHING_SLOTS <= HISTORICAL_CEILING, (
        "raising WASHING_SLOTS needs a migration widening site_photos_slot_check first")
    assert WASHING_AFTER_SLOTS <= HISTORICAL_CEILING, (
        "raising WASHING_AFTER_SLOTS needs a migration widening site_photos_slot_check first")


def test_pm_checkpoint_slots_need_their_checkpoint_id(sqlite_probe):
    """PM slot 3 is permitted only for a photo that names its checkpoint (migration 060)."""
    if PM_CHECKPOINT_SLOTS < 3:
        pytest.skip("no PM slot above 2 is configured")
    from sqlalchemy.exc import IntegrityError

    with sqlite_probe.begin() as conn:
        conn.execute(text("DROP TABLE IF EXISTS slot_probe"))
        conn.execute(text(PROBE % EXPRESSION))
    with pytest.raises(IntegrityError):
        with sqlite_probe.begin() as conn:
            conn.execute(text(INSERT), _row(1, ("pm", "before", 3, None)))


def test_the_number_the_browser_uses_is_the_number_the_api_enforces():
    """PM_SLOTS in pm-tracking.js is the same rule as PM_CHECKPOINT_SLOTS, written twice."""
    source = (ROOT / "assets" / "js" / "pm-tracking.js").read_text(encoding="utf-8")
    match = re.search(r"const PM_SLOTS=(\d+)", source)
    assert match, "pm-tracking.js must declare PM_SLOTS"
    assert int(match.group(1)) == PM_CHECKPOINT_SLOTS, (
        "the recording screen offers a different number of checkpoint photo slots than the "
        "upload API accepts; submission becomes impossible for whichever is larger"
    )


def test_the_module_cleaning_sheet_offers_exactly_the_slots_the_api_accepts():
    """The sheet's slot counts are the API's, written twice: two Before, three After, one each
    for the cleaning staff's Entry and Exit.

    Every grid -- the draft day and the saved entry -- draws its slots through one panel built
    from those numbers. A literal slot list in either is what this refuses: the sheet offering a
    slot the upload API rejects is a cleaning day no engineer can finish.
    """
    source = (ROOT / "assets" / "js" / "operations-calendar.js").read_text(encoding="utf-8")
    for name, expected in (("WASHING_SLOTS", WASHING_SLOTS),
                           ("WASHING_AFTER_SLOTS", WASHING_AFTER_SLOTS),
                           ("WASHING_STAFF_SLOTS", WASHING_STAFF_SLOTS)):
        match = re.search(rf"var {name} = (\d+);", source)
        assert match, f"operations-calendar.js must declare {name}"
        assert int(match.group(1)) == expected, (
            f"the Record sheet offers a different number of {name} photo slots than the upload "
            "API accepts; a cleaning day becomes impossible to complete for whichever is larger"
        )
    staff = re.search(r"var WASHING_STAFF_PHASES = \[([^\]]*)\];", source)
    assert staff, "operations-calendar.js must declare WASHING_STAFF_PHASES"
    assert [value.strip().strip('"') for value in staff.group(1).split(",")] == list(WASHING_STAFF_PHASES), (
        "the staff photo phases on the sheet are not the ones the upload API accepts"
    )
    # One panel draws both grids, so the slot list is read in exactly one place.
    assert source.count("washingSlotList(phase).map(") == 1, (
        "the sheet must build every phase's slots from washingSlotList(phase), in one place"
    )
    assert source.count("photoEvidencePanel(") == 3, (
        "both grids -- the draft and the saved record -- must draw photoEvidencePanel"
    )
    for literal in ("[1, 2].map(function (slot)", "[1, 2, 3].map(function (slot)",
                    "[1, 2, 3, 4].map(function (slot)"):
        assert literal not in source, f"a literal slot list is a second rule: {literal}"


PG_URL = os.environ.get("SOLAR91_PG_TEST_URL", "")


@pytest.mark.skipif(not PG_URL, reason="set SOLAR91_PG_TEST_URL to a scratch PostgreSQL database")
def test_postgres_constraint_accepts_every_slot_the_portal_writes():
    """The same probe against real PostgreSQL. SQLite cannot prove what Supabase will do."""
    engine = create_engine(PG_URL)
    try:
        outcome = dict(_probe(engine))
    finally:
        engine.dispose()
    rejected = [combination for combination in ACCEPTED if not outcome[combination]]
    allowed = [combination for combination in REFUSED if outcome[combination]]
    assert not rejected, f"PostgreSQL refuses slots the application writes: {rejected}"
    assert not allowed, f"PostgreSQL permits slots the application never writes: {allowed}"
