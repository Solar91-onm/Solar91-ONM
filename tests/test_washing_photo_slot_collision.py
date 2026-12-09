"""Two uploads racing for the same Before slot must not read as a database fault.

The slot is re-checked under a row lock just before the insert, but a lock takes nothing when the
row does not exist yet: two uploads aimed at the same Before or After slot can both clear that
check and collide on the unique index. The loser used to surface SQLAlchemy's generic handler --
"The database operation could not be completed." -- which tells the site engineer nothing and
reads like the portal is broken. It now names the slot and says the photo is already saved.
"""
from __future__ import annotations

import uuid

import pytest
from sqlalchemy import event, text
from sqlalchemy.orm import Session

from app.core.database import engine
from app.core.models import SitePhoto, UserPlantAssignment, WashingConfig
from app.core.timeutil import business_today
from app.photos.router import WASHING_SLOT_TUPLE
from tests.conftest import login_user
from tests.test_photo_live_api import StorageStub, photo_file, plant

# The last slot the portal writes. The count is configured once in app/photos/router.py,
# so this test races for a slot that still exists whatever that count is.
LAST = WASHING_SLOT_TUPLE[-1]


@pytest.fixture(autouse=True)
def fake_storage(monkeypatch):
    """The same in-memory bucket the other photo tests use: this is a database path, not a storage one."""
    from app.storage.usage import clear_bucket_usage_cache
    StorageStub.objects = {}
    StorageStub.signed = []
    StorageStub.fail_after = 0
    monkeypatch.setattr("app.photos.router.SupabaseStorage", StorageStub)
    clear_bucket_usage_cache()


@pytest.fixture
def collide_on_flush():
    """Model the rival upload that wins the slot, in the instant this one cannot see it.

    Planting the row any earlier is a different, already-handled case: the locked re-check sees it
    and answers "this slot changed during upload". The race this guards is the one where both
    uploads clear that check and only the unique index separates them, so the row goes in inside
    the flush. It is written again on its own connection once this request has rolled back,
    because in production the winner's row is committed by another request and is still there
    when the loser works out what to tell the engineer.
    """
    state = {"fired": False, "row": None}
    insert = text(
        "INSERT INTO site_photos (id, plant_id, uploader_name, category, description, tags,"
        " link_type, link_id, storage_path, thumbnail_path, file_name, content_type,"
        " size_bytes, phase, slot, created_at)"
        " VALUES (:id, :plant_id, 'Other Engineer', 'washing', '', '[]',"
        " 'washing_draft', :link_id, 'rival.webp', 'rival-thumb.webp', 'rival.webp',"
        " 'image/webp', 10, :phase, :slot, CURRENT_TIMESTAMP)"
    )

    def _before_flush(session, _flush_context, _instances):
        if state["fired"] or state["row"] is None:
            return
        if not any(isinstance(obj, SitePhoto) and obj.link_type == "washing_draft"
                   for obj in session.new):
            return
        state["fired"] = True
        session.execute(insert, dict(state["row"]))

    def _after_rollback(_session):
        if not state["fired"] or state["row"] is None or state.get("settled"):
            return
        state["settled"] = True
        with engine.begin() as connection:
            connection.execute(insert, dict(state["row"]))

    event.listen(Session, "before_flush", _before_flush)
    event.listen(Session, "after_rollback", _after_rollback)
    try:
        yield state
    finally:
        event.remove(Session, "before_flush", _before_flush)
        event.remove(Session, "after_rollback", _after_rollback)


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


def test_the_losing_upload_names_the_slot_instead_of_blaming_the_database(client, db, collide_on_flush):
    site = _engineer_at_a_washing_plant(client, db, "Slot Race Plant")
    ref = f"{site.id}|{business_today().isoformat()}"
    collide_on_flush["row"] = {"id": str(uuid.uuid4()), "plant_id": str(site.id),
                               "link_id": ref, "phase": "before", "slot": LAST}

    response = client.post("/api/photos", data={
        "plant_id": str(site.id), "category": "washing", "link_type": "washing_draft",
        "link_id": ref, "phase": "before", "slot": str(LAST),
    }, files=[photo_file(f"before-{LAST}.jpg")])

    assert collide_on_flush["fired"], "the race never happened, so this proves nothing"
    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert f"Before photo {LAST}" in detail
    assert "already saved by another upload" in detail
    assert "database operation" not in detail.lower()

    # The photo that won is the one on the server, and exactly one holds the slot.
    held = db.query(SitePhoto).filter(
        SitePhoto.link_type == "washing_draft", SitePhoto.link_id == ref,
        SitePhoto.phase == "before", SitePhoto.slot == LAST).all()
    assert len(held) == 1
    assert held[0].uploader_name == "Other Engineer"


def test_an_ordinary_upload_is_untouched_by_the_new_branch(client, db):
    site = _engineer_at_a_washing_plant(client, db, "Calm Plant")
    ref = f"{site.id}|{business_today().isoformat()}"
    response = client.post("/api/photos", data={
        "plant_id": str(site.id), "category": "washing", "link_type": "washing_draft",
        "link_id": ref, "phase": "before", "slot": "1",
    }, files=[photo_file("before-1.jpg")])
    assert response.status_code == 201, response.text
    assert response.json()["records"][0]["slot"] == 1
