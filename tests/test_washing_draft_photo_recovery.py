"""A Module Cleaning draft holds eight photos, and a database failure on one says which one.

Two defects met on the Record Module Cleaning sheet. The sheet asked the server for four of a
draft's photos when a draft holds eight -- four Before and four After, the same as a saved entry
-- so once the After set started, the newest four won and saved Before photos dropped off the
screen as though they had never been taken. And when a save did fail in the database, every cause
arrived as the same sentence, "The database operation could not be completed.", which the
engineer cannot act on and which leaves no way to find the failure in the server log afterwards.
"""
from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy.exc import OperationalError

from app.core.models import SitePhoto, UserPlantAssignment, WashingConfig
from app.core.timeutil import business_today
from tests.conftest import login_user
from tests.test_photo_live_api import StorageStub, photo_file, plant

ROOT = Path(__file__).resolve().parents[1]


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


def test_a_full_draft_of_eight_photos_is_all_returned(client, db):
    """Before 1-4 then After 1-4: the Before set must still be there when the day is reopened."""
    site = _engineer_at_a_washing_plant(client, db, "Eight Slot Plant")
    ref = f"{site.id}|{business_today().isoformat()}"
    for slot in (1, 2, 3, 4):
        assert _upload(client, site, ref, "before", slot).status_code == 201, f"Before {slot}"
    for slot in (1, 2, 3, 4):
        assert _upload(client, site, ref, "after", slot).status_code == 201, f"After {slot}"

    listed = client.get("/api/photos", params={
        "link": "washing_draft", "link_id": ref, "phase_slots": "true",
        "window": "all", "limit": 8, "meta": "false",
    })
    assert listed.status_code == 200, listed.text
    items = listed.json()["items"]
    assert len(items) == 8
    assert sorted((i["phase"], i["slot"]) for i in items) == [
        ("after", 1), ("after", 2), ("after", 3), ("after", 4),
        ("before", 1), ("before", 2), ("before", 3), ("before", 4)]
    # The old limit of four would have answered with the After set alone.
    four = client.get("/api/photos", params={
        "link": "washing_draft", "link_id": ref, "phase_slots": "true",
        "window": "all", "limit": 4, "meta": "false"}).json()["items"]
    assert {i["phase"] for i in four} == {"after"}, "the truncation this fix is about"


def test_the_sheet_asks_for_every_slot_a_draft_can_hold():
    calendar = (ROOT / "assets" / "js" / "operations-calendar.js").read_text(encoding="utf-8")
    draft = calendar[calendar.index("function loadDraftPhotos("):]
    draft = draft[:draft.index("function ", 20)]
    assert "link=washing_draft" in draft
    assert "limit=8" in draft, "a draft holds four Before and four After photos"
    assert "limit=4" not in draft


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
        response = _upload(client, site, ref, "before", 3)

    assert response.status_code == 503
    detail = response.json()["detail"]
    assert "This photo could not be saved" in detail
    assert "Try it again" in detail
    assert "database operation could not be completed" not in detail.lower()

    reference = detail.rsplit(" ", 1)[-1].rstrip(".")
    assert len(reference) == 6 and reference.isalnum() and reference.isupper()

    logged = "\n".join(record.getMessage() for record in caplog.records)
    assert f"ref={reference}" in logged, "the engineer's reference must find the log line"
    assert "link_type=washing_draft" in logged and "phase=before" in logged and "slot=3" in logged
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
