"""The whole Module Cleaning photo round trip, slot by slot, including the failure paths.

Prove that each Before and each After slot of a cleaning day can be filled, that a retry
after a failure does not double-write or leave an orphan in Storage, that a repeated submission
is idempotent rather than duplicated, and that the day's draft photos end up on the saved record
and can be read back from it.

Every count here is derived from `WASHING_SLOTS` in `app/photos/router.py`, so changing how many
photographs a cleaning day takes changes this file's expectations with it rather than breaking
it. `tests/test_washing_draft_photo_recovery.py` covers the draft listing and the reference-ID
error messages; this file covers the slots, the retries and the hand-over to the saved entry.
"""
from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from app.core.models import SitePhoto, UserPlantAssignment, WashingConfig, WashingDailyReport
from app.core.timeutil import business_today
from tests.conftest import login_user
from tests.test_photo_live_api import StorageStub, photo_file, plant

from app.photos.router import WASHING_SLOT_TUPLE, WASHING_SLOTS

SLOTS = WASHING_SLOT_TUPLE
PHASES = ("before", "after")
# Every slot of both phases: what one cleaning day holds.
PER_DAY = [(phase, slot) for phase in PHASES for slot in SLOTS]
EXPECTED = sorted(PER_DAY)
LAST = WASHING_SLOTS


@pytest.fixture(autouse=True)
def fake_storage(monkeypatch):
    from app.storage.usage import clear_bucket_usage_cache
    StorageStub.objects = {}
    StorageStub.signed = []
    StorageStub.fail_after = 0
    monkeypatch.setattr("app.photos.router.SupabaseStorage", StorageStub)
    clear_bucket_usage_cache()


@pytest.fixture
def site(client, db):
    """A Site Engineer assigned to one washing plant: the person who records a cleaning day."""
    plant_row = plant(db, "Round Trip Plant")
    engineer = login_user(client, db, role="Site Engineer", name="Field Engineer",
                          email="round-trip@example.com")
    db.add_all([
        UserPlantAssignment(user_id=engineer.id, plant_id=plant_row.id,
                            assignment_role="Site Engineer"),
        WashingConfig(plant_id=plant_row.id, tables_per_cycle=4),
    ])
    db.commit()
    return plant_row


def draft_ref(site):
    return f"{site.id}|{business_today().isoformat()}"


def upload(client, site, phase, slot, submission_id=None):
    data = {"plant_id": str(site.id), "category": "washing", "link_type": "washing_draft",
            "link_id": draft_ref(site), "phase": phase, "slot": str(slot)}
    if submission_id:
        data["submission_id"] = submission_id
    return client.post("/api/photos", data=data, files=[photo_file(f"{phase}-{slot}.jpg")])


# ── every slot, one at a time ───────────────────────────────────────────────────

@pytest.mark.parametrize("phase", PHASES)
@pytest.mark.parametrize("slot", SLOTS)
def test_one_slot_of_one_phase_is_stored_against_the_right_day(client, db, site, phase, slot):
    """Each slot is checked on its own, so a failure names the slot that failed.

    Parametrised over WASHING_SLOT_TUPLE, so every slot a cleaning day offers is covered and no
    slot is covered that the upload API would refuse.
    """
    if phase == "after":
        # An After photo is evidence that a table was cleaned, so the portal requires the
        # matching Before photo first. See test_an_after_photo_needs_its_before_photo below.
        assert upload(client, site, "before", slot).status_code == 201
    response = upload(client, site, phase, slot)
    assert response.status_code == 201, f"{phase} {slot}: {response.text}"
    record = response.json()["records"][0]
    assert record["phase"] == phase
    assert record["slot"] == slot

    stored = db.scalars(select(SitePhoto).where(
        SitePhoto.link_type == "washing_draft", SitePhoto.phase == phase)).all()
    assert len(stored) == 1
    photo = stored[0]
    assert photo.plant_id == site.id
    assert photo.link_id == draft_ref(site)
    assert photo.phase == phase
    assert photo.slot == slot
    assert photo.category == "washing"
    assert photo.content_type.startswith("image/"), photo.content_type
    assert photo.storage_path and str(site.id) in photo.storage_path


def test_an_after_photo_needs_its_before_photo(client, db, site):
    """An After photo on its own proves nothing: there is no record of what it replaced. The
    portal refuses it rather than storing half a pair."""
    lonely = upload(client, site, "after", 1)
    assert lonely.status_code == 409, lonely.text
    assert db.scalars(select(SitePhoto)).all() == []

    assert upload(client, site, "before", 1).status_code == 201
    assert upload(client, site, "after", 1).status_code == 201
    assert len(db.scalars(select(SitePhoto)).all()) == 2


def test_every_slot_of_a_day_holds_its_own_separate_photograph(client, db, site):
    for phase in PHASES:
        for slot in SLOTS:
            assert upload(client, site, phase, slot).status_code == 201, f"{phase} {slot}"
    rows = db.scalars(select(SitePhoto).where(SitePhoto.link_type == "washing_draft")).all()
    assert sorted((r.phase, r.slot) for r in rows) == EXPECTED
    # Each photo is stored as its original plus a thumbnail, and nothing beyond that.
    assert len(StorageStub.objects) == len(PER_DAY) * 2


def test_an_after_photo_never_displaces_the_before_photo_in_the_same_slot(client, db, site):
    assert upload(client, site, "before", LAST).status_code == 201
    assert upload(client, site, "after", LAST).status_code == 201
    rows = db.scalars(select(SitePhoto).where(SitePhoto.slot == LAST)).all()
    assert sorted(row.phase for row in rows) == ["after", "before"]


# ── duplicates and retries ──────────────────────────────────────────────────────

def test_the_same_submission_sent_twice_stores_one_photograph(client, db, site):
    """A phone that loses its answer and resends must not double the evidence."""
    submission = str(uuid.uuid4())
    first = upload(client, site, "before", 1, submission)
    assert first.status_code == 201, first.text
    second = upload(client, site, "before", 1, submission)
    assert second.status_code == 200, second.text
    assert second.json()["records"][0]["id"] == first.json()["records"][0]["id"]
    assert db.scalar(select(SitePhoto).where(SitePhoto.slot == 1)) is not None
    assert len(db.scalars(select(SitePhoto)).all()) == 1
    assert len(StorageStub.objects) == 2, "a duplicate must not add a second stored object"


def test_a_second_photograph_for_a_filled_slot_replaces_it_and_leaves_one_row(client, db, site):
    """The Record sheet offers Replace on a filled slot, so a fresh submission for the same slot
    is a replacement, not a duplicate. What must never happen is two rows in one slot: the
    partial unique index `ux_site_photos_washing_draft_slot` would then be the only thing left
    to catch it, and on a day's draft that index is the last line of defence."""
    first = upload(client, site, "before", 2, str(uuid.uuid4()))
    assert first.status_code == 201, first.text
    replacement = upload(client, site, "before", 2, str(uuid.uuid4()))
    assert replacement.status_code == 201, replacement.text

    rows = db.scalars(select(SitePhoto).where(SitePhoto.slot == 2)).all()
    assert len(rows) == 1, f"slot 2 holds {len(rows)} rows; a slot holds one photograph"
    assert str(rows[0].id) == replacement.json()["records"][0]["id"]
    assert str(rows[0].id) != first.json()["records"][0]["id"], "the slot kept the old photo"
    # The replaced photo's objects must not be left behind in the bucket.
    assert len(StorageStub.objects) == 2, (
        f"replacing a photo left {len(StorageStub.objects)} objects for one slot")


def test_a_database_failure_leaves_nothing_behind_and_the_retry_succeeds(client, db, site,
                                                                        monkeypatch):
    """The engineer's retry is the important half: the first attempt must not poison the slot.

    On a failed insert the uploaded object has to be removed from Storage, or the bucket fills
    with files no record points at and the retention panel can never account for them.
    """
    from app.photos import router as photos_router

    broken = {"on": True}
    real_flush = photos_router.Session.flush

    def flaky_flush(self, *args, **kwargs):
        if broken["on"]:
            broken["on"] = False
            raise OperationalError("INSERT INTO site_photos", {}, Exception("connection lost"))
        return real_flush(self, *args, **kwargs)

    monkeypatch.setattr(photos_router.Session, "flush", flaky_flush, raising=False)

    failed = upload(client, site, "before", LAST, str(uuid.uuid4()))
    assert failed.status_code >= 500, failed.text
    assert "The database operation could not be completed" in failed.text or "reference" in failed.text.lower()
    assert db.scalars(select(SitePhoto)).all() == [], "a failed upload must store no row"
    assert StorageStub.objects == {}, (
        f"a failed upload must leave no orphan in Storage; found {list(StorageStub.objects)}")

    retried = upload(client, site, "before", LAST, str(uuid.uuid4()))
    assert retried.status_code == 201, retried.text
    assert retried.json()["records"][0]["slot"] == LAST
    assert len(db.scalars(select(SitePhoto)).all()) == 1


# ── the draft becomes the record ────────────────────────────────────────────────

def test_saving_the_day_moves_every_photograph_onto_the_entry(client, db, site):
    """Before and After are taken before the entry exists; saving must adopt both sets."""
    for phase in PHASES:
        for slot in SLOTS:
            assert upload(client, site, phase, slot).status_code == 201

    saved = client.post("/api/scheduled/washing/daily-reports", json={
        "plant_id": str(site.id), "tables_cleaned": 4, "job_status": "Done",
        "cleaned_table_codes": [], "report_date": business_today().isoformat(),
    })
    assert saved.status_code in (200, 201), saved.text

    report = db.scalar(select(WashingDailyReport).where(WashingDailyReport.plant_id == site.id))
    assert report is not None, "the day was not saved"
    assert len(report.evidence or []) == len(PER_DAY), report.evidence
    assert sorted((item["phase"], item["slot"]) for item in report.evidence) == EXPECTED

    # No draft is left dangling, and every photo now points at the report.
    assert db.scalars(select(SitePhoto).where(SitePhoto.link_type == "washing_draft")).all() == []
    relinked = db.scalars(select(SitePhoto).where(SitePhoto.link_type == "washing")).all()
    assert len(relinked) == len(PER_DAY)
    assert {photo.link_id for photo in relinked} == {str(report.id)}

    # Reopening the saved day returns every one, which is what the engineer checks.
    listed = client.get("/api/photos", params={
        "link": "washing", "link_id": str(report.id), "phase_slots": "true",
        "window": "all", "limit": 8, "meta": "false"})
    assert listed.status_code == 200, listed.text
    items = listed.json()["items"]
    assert len(items) == len(PER_DAY)
    assert sorted((item["phase"], item["slot"]) for item in items) == EXPECTED
