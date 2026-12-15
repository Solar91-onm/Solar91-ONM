"""The cleaning staff's Entry and Exit photographs: their own evidence, on the same day.

A Module Cleaning day records the site (two Before, three After) and, separately, who cleaned it:
one photograph as the staff arrive and one as they leave. What this file holds to:

  * Entry and Exit are their own phases with one slot each -- never a Before or After slot, and
    never counted as site evidence.
  * They are saved before the day has an entry (as drafts) and adopted by the entry when it is,
    the same way the site photographs are.
  * They carry no Before-photo dependency: staff arrive before any site photograph exists.
  * The confirmation gate is unchanged: it still asks for the site's photographs only, so days
    recorded before staff photographs existed can still be confirmed.

The database's own CHECK constraint on site_photos.phase has to name the two new phases:
database/migrations/070_washing_staff_photo_phases.sql. SQLite (this suite) does not carry it,
so these tests prove the application's rules, not that migration's presence; the contract test
in tests/test_photo_slot_constraint_contract.py and scripts/check_photo_slot_constraint.py are
what speak for the live database.
"""
from __future__ import annotations

import io
from datetime import date

import pytest

from app.core.models import SitePhoto, WashingConfig, WashingDailyReport
from app.photos.router import (WASHING_AFTER_SLOT_TUPLE, WASHING_SLOT_TUPLE, WASHING_STAFF_PHASES,
                               washing_slots)
from tests.conftest import login_user
from tests.test_photo_live_api import StorageStub
from tests.test_photo_storage_budget import _photo_bytes, _plant, _post

WASH = "/api/scheduled/washing"


@pytest.fixture(autouse=True)
def storage(monkeypatch):
    from app.storage.usage import clear_bucket_usage_cache
    StorageStub.objects = {}
    StorageStub.fail_after = 0
    monkeypatch.setattr("app.photos.router.SupabaseStorage", StorageStub)
    monkeypatch.setattr("app.scheduled.router.SupabaseStorage", StorageStub)
    clear_bucket_usage_cache()
    yield StorageStub
    clear_bucket_usage_cache()


def _day(db, plant, *, reported_by="Field Engineer", report_date=None):
    db.add(WashingConfig(plant_id=plant.id, tables_per_cycle=6, team=["Washer"]))
    report = WashingDailyReport(
        plant_id=plant.id, report_date=report_date or date.today(),
        cycle_month=(report_date or date.today()).strftime("%Y-%m"),
        cycle_no=1, tables_cleaned=2, job_status="Done", review_status="Pending",
        reported_by=reported_by)
    db.add(report)
    db.commit()
    db.refresh(report)
    return report


def _draft_post(client, plant, report_date, *, phase, slot=1):
    return client.post("/api/photos", data={
        "plant_id": str(plant.id), "category": "washing", "tags": "[]",
        "description": "module cleaning evidence", "link_type": "washing_draft",
        "link_id": f"{plant.id}|{report_date.isoformat()}", "phase": phase, "slot": str(slot),
    }, files=[("files", ("staff.jpg", io.BytesIO(_photo_bytes()), "image/jpeg"))])


def test_the_staff_photos_take_one_slot_each_of_their_own(client, db):
    head = login_user(client, db, role="O&M Head", name="Staff Head", email="staff-head@example.com")
    plant = _plant(db, "STF01", "Staff Photo Plant")
    report = _day(db, plant, reported_by=head.display_name)

    for phase in WASHING_STAFF_PHASES:
        assert washing_slots(phase) == 1
        saved = _post(client, plant, category="washing", link_type="washing",
                      link_id=str(report.id), phase=phase, slot=1)
        assert saved.status_code == 201, saved.text

    rows = {(p.phase, p.slot) for p in db.query(SitePhoto)}
    assert rows == {("entry", 1), ("exit", 1)}

    # A second slot is not on offer in either staff phase.
    for phase in WASHING_STAFF_PHASES:
        beyond = _post(client, plant, category="washing", link_type="washing",
                       link_id=str(report.id), phase=phase, slot=2)
        assert beyond.status_code == 409, beyond.text


def test_a_staff_photo_waits_for_no_before_photo(client, db):
    """Staff arrive before any site photograph is taken; the Before gate is a site rule."""
    head = login_user(client, db, role="O&M Head", name="Entry Head", email="entry-head@example.com")
    plant = _plant(db, "STF02", "Entry Plant")
    report = _day(db, plant, reported_by=head.display_name)

    # An After photo with no Before is refused...
    refused = _post(client, plant, category="washing", link_type="washing",
                    link_id=str(report.id), phase="after", slot=1)
    assert refused.status_code == 409, refused.text
    # ...while Entry, on the same empty day, is accepted.
    entry = _post(client, plant, category="washing", link_type="washing",
                  link_id=str(report.id), phase="entry", slot=1)
    assert entry.status_code == 201, entry.text


def test_staff_photos_are_never_mixed_into_the_site_evidence(client, db):
    head = login_user(client, db, role="O&M Head", name="Mix Head", email="mix-head@example.com")
    plant = _plant(db, "STF03", "Mixed Plant")
    report = _day(db, plant, reported_by=head.display_name)

    for slot in WASHING_SLOT_TUPLE:
        assert _post(client, plant, category="washing", link_type="washing",
                     link_id=str(report.id), phase="before", slot=slot).status_code == 201
    for slot in WASHING_AFTER_SLOT_TUPLE:
        assert _post(client, plant, category="washing", link_type="washing",
                     link_id=str(report.id), phase="after", slot=slot).status_code == 201
    for phase in WASHING_STAFF_PHASES:
        assert _post(client, plant, category="washing", link_type="washing",
                     link_id=str(report.id), phase=phase, slot=1).status_code == 201

    listing = client.get("/api/photos", params={
        "link": "washing", "link_id": str(report.id), "phase_slots": True,
        "window": "all", "limit": 20, "meta": False})
    assert listing.status_code == 200, listing.text
    items = listing.json()["items"]
    assert len(items) == 7, [(i["phase"], i["slot"]) for i in items]
    by_phase = {}
    for item in items:
        by_phase.setdefault(item["phase"], []).append(item["slot"])
    assert sorted(by_phase["before"]) == list(WASHING_SLOT_TUPLE)
    assert sorted(by_phase["after"]) == list(WASHING_AFTER_SLOT_TUPLE)
    assert by_phase["entry"] == [1] and by_phase["exit"] == [1]


def test_staff_drafts_are_adopted_by_the_entry_the_day_is_saved_with(client, db):
    engineer = login_user(client, db, role="Site Engineer", name="Draft Engineer",
                          email="staff-draft-engineer@example.com")
    plant = _plant(db, "STF04", "Draft Staff Plant")
    db.add(WashingConfig(plant_id=plant.id, tables_per_cycle=6, team=["Washer"]))
    db.commit()
    from app.core.models import UserPlantAssignment
    db.add(UserPlantAssignment(user_id=engineer.id, plant_id=plant.id, assignment_role="Site Engineer"))
    db.commit()

    today = date.today()
    for phase in WASHING_STAFF_PHASES:
        saved = _draft_post(client, plant, today, phase=phase)
        assert saved.status_code == 201, saved.text
    assert {p.phase for p in db.query(SitePhoto)} == {"entry", "exit"}
    assert {p.link_type for p in db.query(SitePhoto)} == {"washing_draft"}

    created = client.post(f"{WASH}/daily-reports", json={
        "plant_id": str(plant.id), "job_status": "Done", "tables_cleaned": 2,
        "cleaned_table_codes": ["Table 001", "Table 002"], "remarks": "Cleaned",
    })
    assert created.status_code == 200, created.text

    adopted = db.query(SitePhoto).all()
    assert {p.link_type for p in adopted} == {"washing"}, "staff drafts were left behind"
    assert {p.link_id for p in adopted} == {created.json()["id"]}
    report = db.get(WashingDailyReport, __import__("uuid").UUID(created.json()["id"]))
    assert {entry["kind"] for entry in report.evidence} == {"entry", "exit"}


def test_the_confirmation_gate_still_asks_for_the_site_photographs_only():
    """Staff photographs are evidence, not a new condition on confirming a day."""
    from types import SimpleNamespace
    from datetime import datetime, timezone
    import uuid as uuid_module

    from app.scheduled.washing_cycles import _missing_photo_kinds

    report = SimpleNamespace(job_status="Done", tables_cleaned=10, is_extra=False,
                            created_at=datetime.now(timezone.utc),
                            report_date=datetime.now(timezone.utc).date(), evidence=[])
    missing = _missing_photo_kinds(report, 10, True)
    assert all(not kind.startswith(("entry", "exit")) for kind in missing), missing

    report.evidence = (
        [{"kind": "before", "slot": slot, "photo_id": str(uuid_module.uuid4())} for slot in WASHING_SLOT_TUPLE]
        + [{"kind": "after", "slot": slot, "photo_id": str(uuid_module.uuid4())} for slot in WASHING_AFTER_SLOT_TUPLE]
    )
    assert _missing_photo_kinds(report, 10, True) == [], "site photographs alone must satisfy the gate"
