"""A Module Cleaning draft holds a whole day, and a database failure on one photo says which.

Two defects met on the Record Module Cleaning sheet. The sheet asked the server for one phase's
worth of a draft's photos when a draft holds both phases, so once the After set started, the
newest won and saved Before photos dropped off the screen as though they had never been taken.
And when a save did fail in the database, every cause arrived as the same sentence, "The database
operation could not be completed.", which the engineer cannot act on and which leaves no way to
find the failure in the server log afterwards.

The counts here come from `WASHING_SLOTS` in `app/photos/router.py`: a day holds that many Before
and that many After photographs, and the sheet must ask for at least all of them.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest
from sqlalchemy.exc import OperationalError

from app.core.models import SitePhoto, UserPlantAssignment, WashingConfig
from app.core.timeutil import business_today
from tests.conftest import login_user
from app.photos.router import WASHING_SLOT_TUPLE, WASHING_SLOTS
from tests.test_photo_live_api import StorageStub, photo_file, plant

ROOT = Path(__file__).resolve().parents[1]
PER_DAY = WASHING_SLOTS * 2   # both phases of one cleaning day


@pytest.fixture(autouse=True)
def fake_storage(monkeypatch):
    from app.storage.usage import clear_bucket_usage_cache
    StorageStub.objects = {}
    StorageStub.signed = []
    StorageStub.fail_after = 0
    monkeypatch.setattr("app.photos.router.SupabaseStorage", StorageStub)
    clear_bucket_usage_cache()


def _engineer_at_a_washing_plant(client, db, name):
    site = plant(db, name)
    engineer = login_user(client, db, role="Site Engineer", name="Field Engineer",
                          email=f"{name.replace(' ', '').lower()}@example.com")
    db.add_all([
        UserPlantAssignment(user_id=engineer.id, plant_id=site.id, assignment_role="Site Engineer"),
        WashingConfig(plant_id=site.id, tables_per_cycle=4),
    ])
    db.commit()
    return site


def _upload(client, site, ref, phase, slot):
    return client.post("/api/photos", data={
        "plant_id": str(site.id), "category": "washing", "link_type": "washing_draft",
        "link_id": ref, "phase": phase, "slot": str(slot),
    }, files=[photo_file(f"{phase}-{slot}.jpg")])


def test_a_full_draft_of_a_whole_day_is_all_returned(client, db):
    """Every Before then every After: the Before set must still be there when the day reopens."""
    site = _engineer_at_a_washing_plant(client, db, "Full Day Plant")
    ref = f"{site.id}|{business_today().isoformat()}"
    for slot in WASHING_SLOT_TUPLE:
        assert _upload(client, site, ref, "before", slot).status_code == 201, f"Before {slot}"
    for slot in WASHING_SLOT_TUPLE:
        assert _upload(client, site, ref, "after", slot).status_code == 201, f"After {slot}"

    listed = client.get("/api/photos", params={
        "link": "washing_draft", "link_id": ref, "phase_slots": "true",
        "window": "all", "limit": PER_DAY, "meta": "false",
    })
    assert listed.status_code == 200, listed.text
    items = listed.json()["items"]
    assert len(items) == PER_DAY
    assert sorted((i["phase"], i["slot"]) for i in items) == sorted(
        (phase, slot) for phase in ("before", "after") for slot in WASHING_SLOT_TUPLE)
    # Asking for one phase's worth would have answered with the After set alone.
    truncated = client.get("/api/photos", params={
        "link": "washing_draft", "link_id": ref, "phase_slots": "true",
        "window": "all", "limit": WASHING_SLOTS, "meta": "false"}).json()["items"]
    assert {i["phase"] for i in truncated} == {"after"}, "the truncation this fix is about"


def test_the_sheet_asks_for_every_slot_a_draft_can_hold():
    """The sheet's request must cover a whole day, and days recorded with more slots than today.

    The number is one `var` in the file, so this reads that `var` rather than a literal in the
    URL: lowering WASHING_SLOTS must not quietly start truncating an older day's photographs.
    """
    calendar = (ROOT / "assets" / "js" / "operations-calendar.js").read_text(encoding="utf-8")
    fetch = re.search(r"var WASHING_PHOTO_FETCH = (\d+);", calendar)
    assert fetch, "operations-calendar.js must declare WASHING_PHOTO_FETCH"
    assert int(fetch.group(1)) >= PER_DAY, (
        "the Record sheet asks for fewer photographs than a cleaning day holds, so the oldest "
        "drop out of the sheet and read as never taken")

    draft = calendar[calendar.index("function loadDraftPhotos("):]
    draft = draft[:draft.index("function ", 20)]
    assert "link=washing_draft" in draft
    assert 'limit=" + WASHING_PHOTO_FETCH' in draft, (
        "the draft request must use WASHING_PHOTO_FETCH, not a literal of its own")


def test_a_database_failure_names_a_reference_instead_of_a_dead_end(client, db, monkeypatch, caplog):
    """The engineer gets something to quote, and the log gets everything needed to find it."""
    site = _engineer_at_a_washing_plant(client, db, "Failing Plant")
    ref = f"{site.id}|{business_today().isoformat()}"

    import app.photos.router as photos_router
    real_add_all = photos_router.Session.add_all

    def explode(self, instances):
        if any(isinstance(obj, SitePhoto) for obj in instances):
            raise OperationalError("INSERT INTO site_photos", {}, Exception("connection lost"))
        return real_add_all(self, instances)

    monkeypatch.setattr(photos_router.Session, "add_all", explode)

    with caplog.at_level("ERROR", logger="solar91.photos"):
        response = _upload(client, site, ref, "before", WASHING_SLOTS)

    assert response.status_code == 503
    detail = response.json()["detail"]
    assert "This photo could not be saved" in detail
    assert "Try it again" in detail
    assert "database operation could not be completed" not in detail.lower()

    reference = detail.rsplit(" ", 1)[-1].rstrip(".")
    assert len(reference) == 6 and reference.isalnum() and reference.isupper()

    logged = "\n".join(record.getMessage() for record in caplog.records)
    assert f"ref={reference}" in logged, "the engineer's reference must find the log line"
    assert "link_type=washing_draft" in logged and "phase=before" in logged
    assert f"slot={WASHING_SLOTS}" in logged
    assert f"plant={site.site_code}" in logged
    assert "field-engineer" not in logged.lower(), "no personal detail in the log line"

    # Nothing half-written: no row, and the storage objects are cleaned up again.
    assert db.query(SitePhoto).filter(SitePhoto.link_id == ref).count() == 0
    assert StorageStub.objects == {}


# ─── Every photo route, not just the upload ───────────────────────────────────

def _one_saved_photo(client, db, name):
    site = _engineer_at_a_washing_plant(client, db, name)
    ref = f"{site.id}|{business_today().isoformat()}"
    saved = _upload(client, site, ref, "before", 1)
    assert saved.status_code == 201, saved.text
    return site, saved.json()["records"][0]["id"]


def test_deleting_a_photo_also_answers_with_a_reference(client, db, monkeypatch, caplog):
    """Uploading is not the only way a photo action reaches the database."""
    _site, photo_id = _one_saved_photo(client, db, "Delete Fail Plant")

    import app.photos.router as photos_router
    real_delete = photos_router.Session.delete

    def explode(self, instance):
        if isinstance(instance, SitePhoto):
            raise OperationalError("DELETE FROM site_photos", {}, Exception("connection lost"))
        return real_delete(self, instance)

    monkeypatch.setattr(photos_router.Session, "delete", explode)
    with caplog.at_level("ERROR", logger="solar91.photos"):
        response = client.delete(f"/api/photos/{photo_id}")

    assert response.status_code == 503
    detail = response.json()["detail"]
    assert "database operation could not be completed" not in detail.lower()
    assert "give your O&M Head reference" in detail
    reference = detail.rsplit(" ", 1)[-1].rstrip(".")
    logged = "\n".join(record.getMessage() for record in caplog.records)
    assert f"ref={reference}" in logged
    assert "path=/api/photos/" in logged and "method=DELETE" in logged


def test_a_missing_migration_keeps_its_own_instruction(client, db, monkeypatch):
    """The guard must not swallow the one database message an administrator can act on."""
    import app.photos.router as photos_router
    from sqlalchemy.exc import ProgrammingError

    def explode(self, instance):
        raise ProgrammingError(
            "DELETE FROM site_photos", {},
            Exception('column site_photos.some_new_column does not exist'))

    _site, photo_id = _one_saved_photo(client, db, "Migration Plant")
    monkeypatch.setattr(photos_router.Session, "delete", explode)
    response = client.delete(f"/api/photos/{photo_id}")

    assert response.status_code == 503
    body = response.json()
    assert body.get("error") == "database_migration_pending", body
    assert "migration" in body["detail"].lower()
    assert "reference" not in body["detail"].lower(), "this one names the fix, not a log line"
