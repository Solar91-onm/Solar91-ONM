"""The O&M Head waiver that lets a PM record be completed when its checkpoint photos are missing.

PM checkpoint evidence is compulsory and paired, enforced twice: the uploader refuses an After
photo whose Before photos are not already saved, and the submission refuses to go through while
an applicable checkpoint is missing either set. An engineer who did the work but did not get the
photos is otherwise stuck with a record that can never be completed.

These tests hold the shape of the way out, and — just as importantly — the limits on it:

  * a waiver covers a range of **PM dates**, not upload dates; future windows are allowed but do
    not make an activity submittable before its scheduled date;
  * the window may not run longer than the cap;
  * inside a window both halves go, so a record can be submitted with no photographs at all —
    which is why every window names a reason and every record that leans on one is audited;
  * only the O&M Head may set or remove one.
"""
from datetime import date

import pytest
from sqlalchemy import select

from app.core.models import AppSetting, AuditLog, Plant, SitePhoto, UserPlantAssignment
from app.photos.router import PM_CHECKPOINT_SLOTS
from app.pmplan.photo_waiver import MAX_WAIVERS, MAX_WINDOW_DAYS, WAIVER_SETTING
from app.pmplan.tracking import CHECKLISTS, PMTrackingActivity, _checklist_item_id
from tests.conftest import login_user

PM_SLOTS = tuple(range(1, PM_CHECKPOINT_SLOTS + 1))
BASE = "/api/pm-plan/tracking"
WAIVERS = f"{BASE}/photo-waivers"
TODAY = date(2026, 11, 25)


@pytest.fixture
def pm_day(db, monkeypatch):
    """One Inverter activity on 10 November, a fortnight before 'today'."""
    for module in ("app.pmplan.tracking", "app.pmplan.photo_waiver"):
        monkeypatch.setattr(f"{module}.business_today", lambda: TODAY)
    plant = Plant(site_code="ABH01", plant_name="ABHANERI", status="active")
    db.add(plant)
    db.flush()
    row = PMTrackingActivity(plant_id=plant.id, equipment="Inverter",
                             equipment_id="INV-01", scheduled_on=date(2026, 11, 10))
    db.add(row)
    db.commit()
    return plant, row


def _photos(db, row, item_id, phase, slots=PM_SLOTS):
    db.add_all([
        SitePhoto(plant_id=row.plant_id, uploader_name="Test Engineer", category="pm",
                  link_type="pm", link_id=str(row.id),
                  storage_path=f"pm/{phase}-{slot}.webp", file_name=f"{phase}-{slot}.webp",
                  content_type="image/webp", size_bytes=100,
                  phase=phase, slot=slot, checklist_item_id=item_id)
        for slot in slots
    ])
    db.commit()


def _engineer(client, db, plant, email):
    """A Site Engineer scoped to the plant; without the assignment the activity is a 404."""
    user = login_user(client, db, role="Site Engineer", email=email)
    db.add(UserPlantAssignment(user_id=user.id, plant_id=plant.id))
    db.commit()
    return user


def _submit(client, row, checks):
    return client.post(f"{BASE}/{row.id}/action", json={
        "action": "submit", "inspected_on": "2026-11-25", "checks": checks})


def _one_ok_check():
    return [{"result": "OK"} if i == 0 else {"result": "N/A", "note": "Not applicable"}
            for i, _ in enumerate(CHECKLISTS["Inverter"])]


def test_only_the_om_head_can_waive_and_everyone_recording_pm_can_read(client, db, pm_day):
    plant, _row = pm_day
    login_user(client, db, role="Site Engineer", email="se-waiver@example.com")
    read = client.get(WAIVERS)
    assert read.status_code == 200, read.text
    assert read.json() == {"waivers": [], "canEdit": False, "maxWaivers": MAX_WAIVERS,
                           "maxWindowDays": MAX_WINDOW_DAYS, "today": TODAY.isoformat()}

    refused = client.post(WAIVERS, json={"start": "2026-11-01", "end": "2026-11-15",
                                         "reason": "Backlog"})
    assert refused.status_code == 403, refused.text
    assert db.get(AppSetting, WAIVER_SETTING) is None

    login_user(client, db, role="O&M Head", email="head-waiver@example.com")
    created = client.post(WAIVERS, json={"start": "2026-11-01", "end": "2026-11-15",
                                         "reason": "Cyclone week: phones were packed away"})
    assert created.status_code == 200, created.text
    body = created.json()
    assert body["canEdit"] is True
    assert [(w["from"], w["to"]) for w in body["waivers"]] == [("2026-11-01", "2026-11-15")]
    assert body["waivers"][0]["reason"] == "Cyclone week: phones were packed away"
    assert body["waivers"][0]["set_by"]

    entry = db.scalars(select(AuditLog).where(AuditLog.entity_id == WAIVER_SETTING)).all()
    assert len(entry) == 1 and entry[0].action == "Waived PM checkpoint photos"
    assert entry[0].metadata_json["from_windows"] == []
    assert entry[0].metadata_json["to_windows"][0]["to"] == "2026-11-15"


def test_future_waiver_windows_are_allowed_but_remain_bounded(client, db, pm_day):
    login_user(client, db, role="O&M Head", email="head-future@example.com")

    future = client.post(WAIVERS, json={"start": "2026-12-01", "end": "2026-12-05",
                                        "reason": "Approved photo exception for planned visits"})
    assert future.status_code == 200, future.text
    assert future.json()["waivers"][0]["to"] == "2026-12-05"

    backwards = client.post(WAIVERS, json={"start": "2026-11-15", "end": "2026-11-01",
                                           "reason": "Wrong way round"})
    assert backwards.status_code == 422

    too_long = client.post(WAIVERS, json={"start": "2026-01-01", "end": "2026-11-25",
                                          "reason": "Everything"})
    assert too_long.status_code == 422 and str(MAX_WINDOW_DAYS) in too_long.json()["detail"]

    blank_reason = client.post(WAIVERS, json={"start": "2026-11-01", "end": "2026-11-02",
                                              "reason": "   "})
    assert blank_reason.status_code == 422

    assert len(db.get(AppSetting, WAIVER_SETTING).setting_value) == 1


def test_future_photo_waiver_does_not_allow_submission_before_scheduled_date(client, db, pm_day):
    plant, completed = pm_day
    completed.status = "Approved"
    future = PMTrackingActivity(plant_id=plant.id, equipment="Inverter", equipment_id="INV-02",
                                scheduled_on=date(2026, 11, 28))
    db.add(future)
    db.commit()

    login_user(client, db, role="O&M Head", email="head-early-submit@example.com")
    waived = client.post(WAIVERS, json={"start": "2026-11-28", "end": "2026-11-28",
                                        "reason": "Planned photo exception"})
    assert waived.status_code == 200, waived.text

    _engineer(client, db, plant, "se-early-submit@example.com")
    schedule = client.get(BASE, params={"month": "2026-11", "site_code": plant.site_code}).json()
    activity = next(item for item in schedule["activities"] if item["id"] == str(future.id))
    assert activity["can_submit"] is False
    refused = _submit(client, future, _one_ok_check())
    assert refused.status_code == 409


def test_a_waived_pm_date_submits_with_no_checkpoint_photos_and_says_so_in_the_audit_log(
        client, db, pm_day):
    """Inside a window both halves go: the record completes with no photographs at all.

    That is a real loss of evidence, so the audit entry has to carry enough to reconstruct it
    later — which checkpoints had no Before photos, which had no After photos, the PM date, and
    the window and reason that allowed it.
    """
    plant, row = pm_day
    checks = _one_ok_check()

    login_user(client, db, role="O&M Head", email="head-submit@example.com")
    assert client.post(WAIVERS, json={"start": "2026-11-09", "end": "2026-11-11",
                                      "reason": "Site had no phone signal"}).status_code == 200

    _engineer(client, db, plant, "se-submit@example.com")
    accepted = _submit(client, row, checks)
    assert accepted.status_code == 200, accepted.text
    assert not db.scalars(select(SitePhoto).where(SitePhoto.link_id == str(row.id))).all()

    waived_log = db.scalars(select(AuditLog).where(
        AuditLog.action == "PM submitted without checkpoint photos (waived)")).all()
    assert len(waived_log) == 1
    logged = waived_log[0]
    assert logged.entity_id == str(row.id)
    assert logged.metadata_json["scheduled_on"] == "2026-11-10"
    assert logged.metadata_json["waiver"]["reason"] == "Site had no phone signal"
    assert logged.metadata_json["checkpoints_without_before_photos"] == ["1"]
    assert logged.metadata_json["checkpoints_without_after_photos"] == ["1"]


def test_a_waived_date_with_only_the_after_photos_logs_just_the_missing_before_half(
        client, db, pm_day):
    """The common case the waiver was asked for: the work was photographed, the Before set was
    not. The log must say that, and not claim the After photos were missing too."""
    plant, row = pm_day
    item_id = _checklist_item_id(row.id, CHECKLISTS["Inverter"][0])

    login_user(client, db, role="O&M Head", email="head-half@example.com")
    assert client.post(WAIVERS, json={"start": "2026-11-09", "end": "2026-11-11",
                                      "reason": "Phones packed away"}).status_code == 200

    _engineer(client, db, plant, "se-half@example.com")
    _photos(db, row, item_id, "after")
    assert _submit(client, row, _one_ok_check()).status_code == 200

    logged = db.scalars(select(AuditLog).where(
        AuditLog.action == "PM submitted without checkpoint photos (waived)")).one()
    assert logged.metadata_json["checkpoints_without_before_photos"] == ["1"]
    assert logged.metadata_json["checkpoints_without_after_photos"] == []


def test_a_fully_evidenced_waived_date_is_not_logged_as_waived(client, db, pm_day):
    """A waiver is permission, not a label: a record with every photo is an ordinary record."""
    plant, row = pm_day
    item_id = _checklist_item_id(row.id, CHECKLISTS["Inverter"][0])

    login_user(client, db, role="O&M Head", email="head-full@example.com")
    assert client.post(WAIVERS, json={"start": "2026-11-09", "end": "2026-11-11",
                                      "reason": "Backlog"}).status_code == 200

    _engineer(client, db, plant, "se-full@example.com")
    _photos(db, row, item_id, "before")
    _photos(db, row, item_id, "after")
    assert _submit(client, row, _one_ok_check()).status_code == 200
    assert not db.scalars(select(AuditLog).where(
        AuditLog.action == "PM submitted without checkpoint photos (waived)")).all()


def test_a_pm_date_outside_every_window_still_needs_its_before_photos(client, db, pm_day):
    plant, row = pm_day
    item_id = _checklist_item_id(row.id, CHECKLISTS["Inverter"][0])
    checks = _one_ok_check()

    login_user(client, db, role="O&M Head", email="head-outside@example.com")
    # 10 November is the activity's date; this window stops the day before it.
    assert client.post(WAIVERS, json={"start": "2026-11-01", "end": "2026-11-09",
                                      "reason": "First week only"}).status_code == 200

    _engineer(client, db, plant, "se-outside@example.com")
    _photos(db, row, item_id, "after")
    refused = _submit(client, row, checks)
    assert refused.status_code == 422
    assert "Before photos" in refused.json()["detail"]
    assert not db.scalars(select(AuditLog).where(
        AuditLog.action == "PM submitted without checkpoint photos (waived)")).all()


def test_removing_a_waiver_puts_the_requirement_back(client, db, pm_day):
    plant, row = pm_day
    item_id = _checklist_item_id(row.id, CHECKLISTS["Inverter"][0])
    checks = _one_ok_check()

    login_user(client, db, role="O&M Head", email="head-remove@example.com")
    assert client.post(WAIVERS, json={"start": "2026-11-09", "end": "2026-11-11",
                                      "reason": "Signal outage"}).status_code == 200
    # The same range twice is refused rather than stored twice.
    assert client.post(WAIVERS, json={"start": "2026-11-09", "end": "2026-11-11",
                                      "reason": "Again"}).status_code == 409

    missing = client.delete(WAIVERS, params={"start": "2026-11-01", "end": "2026-11-02"})
    assert missing.status_code == 404

    removed = client.delete(WAIVERS, params={"start": "2026-11-09", "end": "2026-11-11"})
    assert removed.status_code == 200 and removed.json()["waivers"] == []
    assert db.scalars(select(AuditLog).where(
        AuditLog.action == "Removed PM checkpoint photo waiver")).all()

    _engineer(client, db, plant, "se-remove@example.com")
    _photos(db, row, item_id, "after")
    refused = _submit(client, row, checks)
    assert refused.status_code == 422 and "Before photos" in refused.json()["detail"]


def test_a_site_engineer_cannot_remove_a_waiver_either(client, db, pm_day):
    plant, _row = pm_day
    login_user(client, db, role="O&M Head", email="head-guard@example.com")
    assert client.post(WAIVERS, json={"start": "2026-11-09", "end": "2026-11-11",
                                      "reason": "Signal outage"}).status_code == 200
    _engineer(client, db, plant, "se-guard@example.com")
    assert client.delete(WAIVERS, params={"start": "2026-11-09",
                                          "end": "2026-11-11"}).status_code == 403
    # Still there, read back by the engineer who was refused the delete.
    assert len(client.get(WAIVERS).json()["waivers"]) == 1


def test_a_malformed_stored_window_is_ignored_rather_than_widening_the_waiver(client, db, pm_day):
    """This setting decides whether evidence may be incomplete, so bad data must fail closed."""
    plant, row = pm_day
    item_id = _checklist_item_id(row.id, CHECKLISTS["Inverter"][0])

    db.add(AppSetting(setting_key=WAIVER_SETTING, setting_value=[
        {"from": "not-a-date", "to": "2026-11-30", "reason": "junk"},
        {"from": "2026-11-30", "to": "2026-11-01", "reason": "backwards"},
        "a bare string",
    ]))
    db.commit()

    _engineer(client, db, plant, "se-malformed@example.com")
    assert client.get(WAIVERS).json()["waivers"] == []
    _photos(db, row, item_id, "after")
    refused = _submit(client, row, _one_ok_check())
    assert refused.status_code == 422 and "Before photos" in refused.json()["detail"]


def test_the_uploader_accepts_an_after_photo_only_while_the_pm_date_is_waived(client, db, monkeypatch):
    """The gate the engineer meets first: `POST /api/photos` refuses an After photo whose Before
    photos are missing. A waiver on that activity's PM date is what lets the upload through."""
    import io as _io
    import uuid as _uuid
    from fastapi import HTTPException
    from PIL import Image

    from app.core.models import User
    from app.pmplan.tracking import PMTrackingActivity

    class _Storage:
        objects: dict = {}
        base, bucket = "https://storage.test", "photos"

        def __init__(self):
            pass

        def upload(self, path, data, content_type):
            self.objects[path] = (data, content_type)

        def download(self, path):
            if path not in self.objects:
                raise HTTPException(404, "Not found")
            return self.objects[path]

        def remove(self, paths):
            for path in paths:
                self.objects.pop(path, None)

        remove_strict = remove

        def usage_bytes(self):
            return sum(len(data) for data, _ in self.objects.values())

    _Storage.objects = {}
    monkeypatch.setattr("app.photos.router.SupabaseStorage", _Storage)
    from app.storage.usage import clear_bucket_usage_cache
    clear_bucket_usage_cache()
    for module in ("app.pmplan.tracking", "app.pmplan.photo_waiver"):
        monkeypatch.setattr(f"{module}.business_today", lambda: TODAY)

    plant = Plant(site_code="WVR01", plant_name="Waiver Plant", status="active")
    db.add(plant)
    db.flush()
    # Recording is only open on the activity's own day, so this one is dated today; the
    # waiver window still has to contain that date for the upload to be let through.
    row = PMTrackingActivity(plant_id=plant.id, equipment="Inverter", equipment_id="INV 1",
                             scheduled_on=TODAY, checklist=[], status="Scheduled")
    db.add(row)
    db.commit()
    item_id = _checklist_item_id(row.id, CHECKLISTS["Inverter"][0])

    head = login_user(client, db, role="O&M Head", email="head-upload@example.com")

    def shoot():
        image = Image.new("RGB", (60, 40), "#168d47")
        out = _io.BytesIO()
        image.save(out, format="JPEG")
        out.seek(0)
        return client.post("/api/photos", data={
            "plant_id": str(plant.id), "category": "pm", "link_type": "pm",
            "link_id": str(row.id), "checklist_item_id": item_id, "phase": "after", "slot": "1",
            "submission_id": str(_uuid.uuid4()),
        }, files=[("files", ("after.jpg", out, "image/jpeg"))])

    refused = shoot()
    assert refused.status_code == 409, refused.text
    assert "Before photos first" in refused.json()["detail"]

    assert client.post(WAIVERS, json={"start": TODAY.isoformat(), "end": TODAY.isoformat(),
                                      "reason": "Phone replaced mid-visit"}).status_code == 200
    accepted = shoot()
    assert accepted.status_code == 201, accepted.text

    assert client.delete(WAIVERS, params={"start": TODAY.isoformat(),
                                          "end": TODAY.isoformat()}).status_code == 200
    # Slot 1 is occupied now, so use slot 2 to prove the pairing rule is back, not the slot rule.
    image = Image.new("RGB", (60, 40), "#168d47")
    out = _io.BytesIO()
    image.save(out, format="JPEG")
    out.seek(0)
    again = client.post("/api/photos", data={
        "plant_id": str(plant.id), "category": "pm", "link_type": "pm",
        "link_id": str(row.id), "checklist_item_id": item_id, "phase": "after", "slot": "2",
        "submission_id": str(_uuid.uuid4()),
    }, files=[("files", ("after2.jpg", out, "image/jpeg"))])
    assert again.status_code == 409 and "Before photos first" in again.json()["detail"]
