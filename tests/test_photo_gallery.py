from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import uuid

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.core.models import (AuditLog, Issue, IssueHistory, Plant, PlantResponsibility, SitePhoto,
                             User, WashingConfig, WashingDailyReport)
from app.photos.retention import (
    PHOTO_EVIDENCE_RETENTION_DAYS, PHOTO_EVIDENCE_RETENTION_BY_LINK_TYPE,
    PHOTO_EVIDENCE_SWEEP_ACTIONS, _purge_photo_originals, purge_expired_photo_evidence,
)
from tests.conftest import login_user


class StorageStub:
    removed: list[str] = []
    fail = False

    def __init__(self):
        self.base = "https://storage.test"
        self.bucket = "photos"

    def remove_strict(self, paths):
        if self.fail:
            raise HTTPException(502, "Storage unavailable")
        self.removed.extend(paths)


@pytest.fixture(autouse=True)
def fake_storage(monkeypatch):
    StorageStub.removed = []
    StorageStub.fail = False
    monkeypatch.setattr("app.photos.router.SupabaseStorage", StorageStub)
    monkeypatch.setattr("app.photos.retention.SupabaseStorage", StorageStub)
    monkeypatch.setattr("app.photos.router.adjust_bucket_usage", lambda *a, **k: None)
    monkeypatch.setattr("app.photos.retention.adjust_bucket_usage", lambda *a, **k: None)


def _plant(db, code="MCG01"):
    plant = Plant(site_code=code, plant_name=f"{code} Cleaning Plant")
    db.add(plant)
    db.commit()
    db.refresh(plant)
    return plant


def _report(db, plant, *, status="Confirmed", day=None):
    day = day or date.today()
    report = WashingDailyReport(
        plant_id=plant.id, cycle_month=day.strftime("%Y-%m"), cycle_no=1,
        report_date=day, job_status="Done", tables_cleaned=2, cleaned_table_codes=["T-01", "T-02"],
        reported_by="Cleaning Engineer", review_status=status, evidence=[],
    )
    db.add(report)
    db.commit()
    db.refresh(report)
    return report


def _photo(db, plant, report, *, age_days=1, phase="before", uploader="Cleaning Engineer", name="before.jpg"):
    photo = SitePhoto(
        plant_id=plant.id, uploader_name=uploader, category="washing", description="Module cleaning evidence",
        tags=["cleaning"], link_type="washing", link_id=str(report.id),
        storage_path=f"site-photos/{plant.id}/{uuid.uuid4()}.webp",
        thumbnail_path=f"site-photo-thumbnails/{plant.id}/{uuid.uuid4()}.webp",
        file_name=name, content_type="image/webp", size_bytes=1000, thumbnail_size_bytes=200,
        width=480, height=360, phase=phase, slot=1,
        created_at=datetime.now(timezone.utc) - timedelta(days=age_days),
    )
    db.add(photo)
    db.flush()
    report.evidence = list(report.evidence or []) + [{"photo_id": str(photo.id), "phase": phase, "slot": 1}]
    db.commit()
    db.refresh(photo)
    return photo


def test_gallery_is_role_gated_and_returns_plant_report_and_uploader_details(client, db):
    head = login_user(client, db, role="O&M Head", name="Gallery Head", email="gallery-head@example.com")
    plant = _plant(db)
    report = _report(db, plant, status="Confirmed")
    photo = _photo(db, plant, report, phase="before")

    response = client.get("/api/photos/gallery")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["total"] == 1 and body["retention_days"] == PHOTO_EVIDENCE_RETENTION_DAYS
    assert body["retention_days_by_source"] == PHOTO_EVIDENCE_RETENTION_BY_LINK_TYPE
    assert body["items"][0]["deleteAfterAt"] == (
        photo.created_at + timedelta(days=PHOTO_EVIDENCE_RETENTION_BY_LINK_TYPE["washing"])
    ).isoformat()
    item = body["items"][0]
    assert item["id"] == str(photo.id)
    assert item["plant"] == plant.plant_name and item["plantCode"] == plant.site_code
    assert item["reportDate"] == report.report_date.isoformat()
    assert item["reviewStatus"] == "Confirmed" and item["uploader"] == "Cleaning Engineer"
    assert item["canDelete"] is True
    assert item["deleteAfterAt"]

    login_user(client, db, role="Site Engineer", name="Gallery Engineer", email="gallery-engineer@example.com")
    assert client.get("/api/photos/gallery").status_code == 403


@pytest.mark.parametrize("role", ["O&M Head", "Assignee", "Administration"])
def test_approved_roles_can_open_the_central_module_cleaning_gallery(client, db, role):
    login_user(client, db, role=role, name=f"{role} Gallery User", email=f"allowed-{role.lower().replace('&', 'and').replace(' ', '-')}@example.com")
    response = client.get("/api/photos/gallery")
    assert response.status_code == 200, response.text


@pytest.mark.parametrize("role", ["Site Engineer", "Supervisor", "Viewer"])
def test_central_module_cleaning_gallery_and_management_routes_are_denied_to_field_and_supervisor_roles(client, db, role):
    plant = _plant(db, "MCG-ROLE")
    report = _report(db, plant)
    photo = _photo(db, plant, report)
    login_user(client, db, role=role, name=f"{role} Gallery User", email=f"{role.lower().replace(' ', '-')}@example.com")

    assert client.get("/api/photos/gallery").status_code == 403
    assert client.get("/api/photos/gallery/activity").status_code == 403
    assert client.delete(f"/api/photos/gallery/{photo.id}").status_code == 403


def test_activity_history_enriches_older_upload_logs_with_plant_and_report(client, db):
    from app.core.models import AuditLog

    login_user(client, db, role="O&M Head", name="Activity Head", email="activity-head@example.com")
    plant = _plant(db, "MCG-ACT")
    report = _report(db, plant, status="Confirmed")
    db.add(AuditLog(
        actor_name="Old uploader", action="Uploaded washing photo evidence", module="Washing",
        entity_type="washing_daily_report", entity_id=str(report.id),
        metadata_json={"photo_ids": [str(uuid.uuid4())]},
    ))
    db.commit()

    response = client.get("/api/photos/gallery/activity")
    assert response.status_code == 200, response.text
    entry = response.json()[0]
    assert entry["actor"] == "Old uploader"
    assert entry["metadata"]["plant_code"] == plant.site_code
    assert entry["metadata"]["report_date"] == report.report_date.isoformat()
    assert len(entry["metadata"]["photos"]) == 1


def test_gallery_search_phase_status_and_date_filters(client, db):
    login_user(client, db, role="Administration", name="Gallery Admin", email="gallery-admin@example.com")
    plant = _plant(db, "MCG02")
    confirmed = _report(db, plant, status="Confirmed")
    pending = _report(db, plant, status="Pending", day=date.today() - timedelta(days=1))
    before = _photo(db, plant, confirmed, phase="before", name="inverter-before.jpg")
    _photo(db, plant, pending, phase="after", name="module-after.jpg")

    response = client.get("/api/photos/gallery", params={
        "q": "inverter", "phase": "before", "review_status": "Confirmed",
        "from_date": (date.today() - timedelta(days=2)).isoformat(),
    })
    assert response.status_code == 200, response.text
    assert response.json()["total"] == 1
    assert response.json()["items"][0]["id"] == str(before.id)


def test_only_configured_assignee_can_delete_and_delete_removes_storage_and_report_reference(client, db):
    assignee = login_user(client, db, role="Assignee", name="Cleaning Assignee", email="cleaning-assignee@example.com")
    plant = _plant(db, "MCG03")
    db.add(WashingConfig(plant_id=plant.id, assigned_user_id=assignee.id))
    db.commit()
    report = _report(db, plant)
    photo = _photo(db, plant, report)
    paths = [photo.storage_path, photo.thumbnail_path]
    photo_id = photo.id

    deleted = client.delete(f"/api/photos/gallery/{photo_id}")
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["deleted"] is True
    db.expire_all()
    assert db.get(SitePhoto, photo_id) is None
    db.refresh(report)
    assert not report.evidence
    assert set(StorageStub.removed) == set(paths)
    audit = db.scalar(select(AuditLog).where(AuditLog.action == "Deleted module cleaning photo"))
    assert audit and audit.actor_name == assignee.display_name
    assert audit.metadata_json["plant_code"] == plant.site_code
    activity = client.get("/api/photos/gallery/activity")
    assert activity.status_code == 200
    assert any(row["action"] == "Deleted module cleaning photo" and row["actor"] == assignee.display_name
               for row in activity.json())


def test_unassigned_assignee_cannot_delete_but_administration_can(client, db):
    other = login_user(client, db, role="Assignee", name="Other Assignee", email="other-gallery-assignee@example.com")
    plant = _plant(db, "MCG04")
    owner = User(auth_provider="supabase", external_subject="test:owner-gallery", role="Assignee",
                 display_name="Owner", email="owner-gallery@example.com", is_active=True)
    db.add(owner)
    db.flush()
    db.add(WashingConfig(plant_id=plant.id, assigned_user_id=owner.id))
    db.commit()
    report = _report(db, plant)
    photo = _photo(db, plant, report)

    assert client.delete(f"/api/photos/gallery/{photo.id}").status_code == 403
    login_user(client, db, role="Administration", name="Gallery Admin", email="gallery-delete-admin@example.com")
    photo_id = photo.id
    response = client.delete(f"/api/photos/gallery/{photo_id}")
    assert response.status_code == 200, response.text
    db.expire_all()
    assert db.get(SitePhoto, photo_id) is None


def test_manual_delete_keeps_photo_row_when_private_storage_delete_fails(client, db):
    login_user(client, db, role="O&M Head", name="Storage Head", email="storage-delete-head@example.com")
    plant = _plant(db, "MCG-FAIL")
    report = _report(db, plant)
    photo = _photo(db, plant, report)
    photo_id = photo.id
    StorageStub.fail = True

    response = client.delete(f"/api/photos/gallery/{photo_id}")
    assert response.status_code == 502
    db.expire_all()
    assert db.get(SitePhoto, photo_id) is not None
    assert not db.scalars(select(AuditLog).where(AuditLog.action == "Deleted module cleaning photo")).all()


def test_source_specific_expiry_deletes_only_expired_linked_evidence(client, db):
    plant = _plant(db, "MCG05")
    report = _report(db, plant)
    expired = _photo(db, plant, report, age_days=16, name="expired.jpg")
    recent = _photo(db, plant, report, age_days=10, phase="after", name="recent.jpg")
    activity = _pm_activity(db, plant, equipment_id="INV EXP")
    pm_photo = SitePhoto(
        plant_id=plant.id, uploader_name="PM Engineer", category="pm", link_type="pm", link_id=str(activity.id),
        storage_path="pm-original.webp", thumbnail_path="pm-thumb.webp", file_name="pm.jpg",
        content_type="image/webp", size_bytes=500, thumbnail_size_bytes=100,
        created_at=datetime.now(timezone.utc) - timedelta(days=31),
    )
    issue = _issue(db, plant, ticket="ISS-1")
    issue_photo = SitePhoto(
        plant_id=plant.id, uploader_name="Issue Engineer", category="issue", link_type="issue", link_id=issue.ticket_no,
        storage_path="issue-original.webp", thumbnail_path="issue-thumb.webp", file_name="issue.jpg",
        content_type="image/webp", size_bytes=500, thumbnail_size_bytes=100,
        created_at=datetime.now(timezone.utc) - timedelta(days=31),
    )
    recent_activity = _pm_activity(db, plant, equipment_id="INV RECENT")
    recent_issue = _issue(db, plant, ticket="ISS-RECENT")
    recent_pm_photo = SitePhoto(
        plant_id=plant.id, uploader_name="PM Engineer", category="pm", link_type="pm",
        link_id=str(recent_activity.id), storage_path="pm-recent-original.webp",
        thumbnail_path="pm-recent-thumb.webp", file_name="pm-recent.jpg",
        content_type="image/webp", size_bytes=500, thumbnail_size_bytes=100,
        created_at=datetime.now(timezone.utc) - timedelta(days=16),
    )
    recent_issue_photo = SitePhoto(
        plant_id=plant.id, uploader_name="Issue Engineer", category="issue", link_type="issue",
        link_id=recent_issue.ticket_no, storage_path="issue-recent-original.webp",
        thumbnail_path="issue-recent-thumb.webp", file_name="issue-recent.jpg",
        content_type="image/webp", size_bytes=500, thumbnail_size_bytes=100,
        created_at=datetime.now(timezone.utc) - timedelta(days=16),
    )
    before_draft = SitePhoto(
        plant_id=plant.id, uploader_name="Field Engineer", category="washing",
        link_type="washing_draft", link_id=f"{plant.id}|2026-01-01",
        storage_path="washing-draft-original.webp", thumbnail_path="washing-draft-thumb.webp",
        file_name="before.jpg", content_type="image/webp", size_bytes=500,
        thumbnail_size_bytes=100, phase="before", slot=1,
        created_at=datetime.now(timezone.utc) - timedelta(days=60),
    )
    db.add_all([pm_photo, issue_photo, recent_pm_photo, recent_issue_photo, before_draft])
    db.commit()

    result = purge_expired_photo_evidence(db)
    assert result["photos"] == 3 and result["retention_days"] == PHOTO_EVIDENCE_RETENTION_DAYS
    assert result["by_source"] == {"washing": 1, "issue": 1, "pm": 1}
    assert expired.storage_path in StorageStub.removed and expired.thumbnail_path in StorageStub.removed
    assert db.get(SitePhoto, expired.id) is None
    assert db.get(SitePhoto, recent.id) is not None
    assert db.get(SitePhoto, pm_photo.id) is None
    assert db.get(SitePhoto, issue_photo.id) is None
    assert db.get(SitePhoto, recent_pm_photo.id) is not None
    assert db.get(SitePhoto, recent_issue_photo.id) is not None
    assert db.get(SitePhoto, before_draft.id) is not None
    assert before_draft.storage_path not in StorageStub.removed
    assert _purge_photo_originals(db, dry_run=True)["photos"] == 0
    db.refresh(issue)
    assert issue.photo_count == 0
    assert db.scalar(select(IssueHistory).where(
        IssueHistory.issue_id == issue.id, IssueHistory.action == "issue.photo_expired"
    )) is not None
    db.refresh(report)
    assert all(entry.get("photo_id") != str(expired.id) for entry in report.evidence)
    assert any(entry.get("photo_id") == str(recent.id) for entry in report.evidence)
    for source, photo in (("washing", expired), ("pm", pm_photo), ("issue", issue_photo)):
        audit = db.scalar(select(AuditLog).where(AuditLog.action == PHOTO_EVIDENCE_SWEEP_ACTIONS[source]))
        assert audit and audit.metadata_json["retention_days"] == PHOTO_EVIDENCE_RETENTION_BY_LINK_TYPE[source]
        assert audit.metadata_json["photo_id"] == str(photo.id)


def test_source_specific_sweep_dry_run_and_storage_failure_are_safe(db, monkeypatch):
    plant = _plant(db, "MCG06")
    report = _report(db, plant)
    photo = _photo(db, plant, report, age_days=35)
    preview = purge_expired_photo_evidence(db, dry_run=True)
    assert preview["dry_run"] and preview["photos"] == 1
    assert db.get(SitePhoto, photo.id) is not None

    StorageStub.fail = True
    with pytest.raises(HTTPException):
        purge_expired_photo_evidence(db)
    assert db.get(SitePhoto, photo.id) is not None
    assert not db.scalars(select(AuditLog).where(
        AuditLog.action == PHOTO_EVIDENCE_SWEEP_ACTIONS["washing"]
    )).all()


# ───────────────── the gallery covers Site Issues and PM as well ─────────────────


def _issue(db, plant, ticket="ISS-GAL-1", status="Open"):
    issue = Issue(ticket_no=ticket, plant_id=plant.id, description="Inverter stopped",
                  severity="Major", status=status)
    db.add(issue)
    db.commit()
    db.refresh(issue)
    return issue


def _pm_activity(db, plant, equipment_id="INV 1", status="Approved"):
    from app.pmplan.tracking import PMTrackingActivity

    activity = PMTrackingActivity(plant_id=plant.id, equipment="Inverter",
                                  equipment_id=equipment_id, scheduled_on=date.today(),
                                  status=status)
    db.add(activity)
    db.commit()
    db.refresh(activity)
    return activity


def _linked_photo(db, plant, *, link_type, link_id, name, uploader="Field Engineer"):
    photo = SitePhoto(
        plant_id=plant.id, uploader_name=uploader, description="Evidence",
        category=link_type, link_type=link_type, link_id=str(link_id),
        storage_path=f"site-photos/{plant.id}/{uuid.uuid4()}.webp",
        thumbnail_path=f"site-photo-thumbnails/{plant.id}/{uuid.uuid4()}.webp",
        file_name=name, content_type="image/webp", size_bytes=900, thumbnail_size_bytes=150,
        width=480, height=360,
        created_at=datetime.now(timezone.utc) - timedelta(days=1),
    )
    db.add(photo)
    db.commit()
    db.refresh(photo)
    return photo


def test_gallery_returns_issue_washing_and_pm_evidence_with_each_record_reference(client, db):
    login_user(client, db, role="O&M Head", name="All Sources Head", email="all-sources@example.com")
    plant = _plant(db, "MCG-ALL")
    report = _report(db, plant, status="Confirmed")
    _photo(db, plant, report, phase="before", name="wash.jpg")
    issue = _issue(db, plant, ticket="ISS-GAL-ALL")
    _linked_photo(db, plant, link_type="issue", link_id=issue.ticket_no, name="issue.jpg")
    activity = _pm_activity(db, plant, equipment_id="INV 7")
    _linked_photo(db, plant, link_type="pm", link_id=activity.id, name="pm.jpg")

    body = client.get("/api/photos/gallery").json()
    assert body["total"] == 3
    by_source = {item["linkType"]: item for item in body["items"]}
    assert set(by_source) == {"issue", "washing", "pm"}
    assert by_source["issue"]["sourceLabel"] == "Site Issue"
    assert by_source["issue"]["recordRef"] == "ISS-GAL-ALL"
    assert by_source["issue"]["recordStatus"] == "Open"
    assert by_source["washing"]["sourceLabel"] == "Module Cleaning"
    assert by_source["washing"]["recordRef"] == "Cycle 1"
    assert by_source["pm"]["sourceLabel"] == "Preventive Maintenance"
    assert by_source["pm"]["recordRef"] == "INV 7"
    assert by_source["pm"]["recordStatus"] == "Approved"


def test_pm_photo_gallery_tags_equipment_checkpoint_phase_and_activity_date(client, db):
    login_user(client, db, role="O&M Head", name="PM Gallery Head", email="pm-tags@example.com")
    plant = _plant(db, "MCG-PMTAG")
    activity = _pm_activity(db, plant, equipment_id="INV 10")
    activity.scheduled_on = date(2026, 12, 1)
    activity.checklist = [{
        "id": "checkpoint-1", "task": "Module cleanning robot inspection", "result": "OK", "note": ""
    }]
    photo = _linked_photo(db, plant, link_type="pm", link_id=activity.id, name="pm-after.jpg")
    photo.checklist_item_id = "checkpoint-1"
    photo.phase = "after"
    photo.slot = 1
    db.commit()

    item = client.get("/api/photos/gallery", params={"source": "pm"}).json()["items"][0]
    assert item["pmEquipment"] == "Inverter"
    assert item["pmEquipmentId"] == "INV 10"
    assert item["checkpoint"] == "Module cleanning robot inspection"
    assert item["phase"] == "after"
    assert item["pmDate"] == "2026-12-01"
    assert item["pmDateLabel"] == "Scheduled date"

    activity.inspected_on = date(2026, 12, 2)
    db.commit()
    item = client.get("/api/photos/gallery", params={"source": "pm"}).json()["items"][0]
    assert item["pmDate"] == "2026-12-02"
    assert item["pmDateLabel"] == "Inspection date"


def test_all_linked_evidence_carries_a_deletion_date(client, db):
    login_user(client, db, role="O&M Head", name="Retention Head", email="retention-gallery@example.com")
    plant = _plant(db, "MCG-KEEP")
    report = _report(db, plant)
    _photo(db, plant, report, name="wash.jpg")
    issue = _issue(db, plant, ticket="ISS-GAL-KEEP")
    _linked_photo(db, plant, link_type="issue", link_id=issue.ticket_no, name="issue.jpg")
    activity = _pm_activity(db, plant, equipment_id="INV 8")
    _linked_photo(db, plant, link_type="pm", link_id=activity.id, name="pm.jpg")

    by_source = {item["linkType"]: item for item in client.get("/api/photos/gallery").json()["items"]}
    assert all(item["deleteAfterAt"] for item in by_source.values())


@pytest.mark.parametrize("source,expected", [("issue", "issue.jpg"), ("washing", "wash.jpg"),
                                             ("pm", "pm.jpg")])
def test_the_source_filter_returns_only_that_workflow(client, db, source, expected):
    login_user(client, db, role="O&M Head", name="Source Head", email=f"source-{source}@example.com")
    plant = _plant(db, f"MCG-SRC-{source[:3].upper()}")
    report = _report(db, plant)
    _photo(db, plant, report, name="wash.jpg")
    issue = _issue(db, plant, ticket=f"ISS-SRC-{source}")
    _linked_photo(db, plant, link_type="issue", link_id=issue.ticket_no, name="issue.jpg")
    activity = _pm_activity(db, plant, equipment_id="INV 9")
    _linked_photo(db, plant, link_type="pm", link_id=activity.id, name="pm.jpg")

    body = client.get("/api/photos/gallery", params={"source": source}).json()
    assert body["total"] == 1
    assert body["items"][0]["fileName"] == expected
    assert client.get("/api/photos/gallery", params={"source": "nonsense"}).status_code == 422


def test_deleting_an_issue_photo_records_it_on_the_issue_and_keeps_the_issue(client, db):
    user = login_user(client, db, role="O&M Head", name="Issue Head",
                      email="issue-gallery-head@example.com")
    plant = _plant(db, "MCG-ISS")
    issue = _issue(db, plant, ticket="ISS-GAL-DEL")
    photo = _linked_photo(db, plant, link_type="issue", link_id=issue.ticket_no, name="issue.jpg")
    paths = [photo.storage_path, photo.thumbnail_path]
    photo_id, issue_id = photo.id, issue.id

    response = client.delete(f"/api/photos/gallery/{photo_id}")
    assert response.status_code == 200, response.text
    assert response.json()["source"] == "issue"
    db.expire_all()
    assert db.get(SitePhoto, photo_id) is None
    # The issue itself survives and gains a line in its own action log.
    assert db.get(Issue, issue_id) is not None
    history = db.scalars(select(IssueHistory).where(IssueHistory.issue_id == issue_id)).all()
    assert any(row.action == "issue.photo_removed" and row.actor_name == user.display_name
               for row in history)
    audit = db.scalar(select(AuditLog).where(AuditLog.action == "Deleted site issue photo"))
    assert audit and audit.metadata_json["source"] == "issue"
    assert set(StorageStub.removed) == set(paths)


def test_deleting_a_pm_photo_is_audited_and_keeps_the_activity(client, db):
    login_user(client, db, role="O&M Head", name="PM Head", email="pm-gallery-head@example.com")
    plant = _plant(db, "MCG-PM")
    activity = _pm_activity(db, plant, equipment_id="INV 10")
    photo = _linked_photo(db, plant, link_type="pm", link_id=activity.id, name="pm.jpg")
    photo_id, activity_id = photo.id, activity.id

    assert client.delete(f"/api/photos/gallery/{photo_id}").status_code == 200
    db.expire_all()
    assert db.get(SitePhoto, photo_id) is None
    from app.pmplan.tracking import PMTrackingActivity
    assert db.get(PMTrackingActivity, activity_id) is not None   # the checklist is untouched
    audit = db.scalar(select(AuditLog).where(AuditLog.action == "Deleted PM photo"))
    assert audit and audit.metadata_json["plant_code"] == plant.site_code


@pytest.mark.parametrize("checklist_item_id", [None, "checkpoint-1"], ids=["untagged", "tagged"])
def test_assignee_can_remove_their_own_post_submission_pm_supplement(client, db, checklist_item_id):
    assignee = login_user(client, db, role="Assignee", name="PM Photo Assignee",
                          email="pm-photo-supplement-owner@example.com")
    plant = _plant(db, "MCG-PM-SUP")
    activity = _pm_activity(db, plant, equipment_id="INV 12")
    activity.submitted_at = datetime.now(timezone.utc) - timedelta(minutes=2)
    db.commit()
    photo = _linked_photo(db, plant, link_type="pm", link_id=activity.id, name="supplement.webp",
                          uploader=assignee.display_name)
    photo.uploaded_by = assignee.id
    photo.created_at = datetime.now(timezone.utc)
    photo.checklist_item_id = checklist_item_id
    db.commit()
    photo_id, activity_id = photo.id, activity.id
    checklist_before = activity.checklist

    listed = client.get("/api/photos", params={
        "link": "pm", "link_id": str(activity.id), "window": "all", "meta": "false",
    })
    assert listed.status_code == 200, listed.text
    assert listed.json()["items"][0]["canDelete"] is True

    response = client.delete(f"/api/photos/gallery/{photo_id}")
    assert response.status_code == 200, response.text
    assert response.json()["pm_photo_count"] == 0
    db.expire_all()
    assert db.get(SitePhoto, photo_id) is None
    from app.pmplan.tracking import PMTrackingActivity
    saved_activity = db.get(PMTrackingActivity, activity_id)
    assert saved_activity.status == "Approved"
    assert saved_activity.checklist == checklist_before


def test_assignee_cannot_remove_another_uploaders_pm_photo_or_original_submission_photo(client, db):
    assignee = login_user(client, db, role="Assignee", name="PM Photo Assignee",
                          email="pm-photo-supplement-denied@example.com")
    plant = _plant(db, "MCG-PM-SUP-DENY")
    activity = _pm_activity(db, plant, equipment_id="INV 13")
    activity.submitted_at = datetime.now(timezone.utc) - timedelta(minutes=2)
    db.commit()
    other_upload = _linked_photo(db, plant, link_type="pm", link_id=activity.id, name="other.webp")
    original_upload = _linked_photo(db, plant, link_type="pm", link_id=activity.id, name="original.webp",
                                    uploader=assignee.display_name)
    original_upload.uploaded_by = assignee.id
    original_upload.created_at = activity.submitted_at - timedelta(seconds=1)
    db.commit()

    listed = client.get("/api/photos", params={
        "link": "pm", "link_id": str(activity.id), "window": "all", "meta": "false",
    })
    assert listed.status_code == 200, listed.text
    assert all(not row["canDelete"] for row in listed.json()["items"])
    assert client.delete(f"/api/photos/gallery/{other_upload.id}").status_code == 403
    assert client.delete(f"/api/photos/gallery/{original_upload.id}").status_code == 403


@pytest.mark.parametrize("link_type,area", [("pm", "pm"), ("issue", "health")])
def test_an_assignee_may_delete_only_the_area_they_are_configured_for(client, db, link_type, area):
    """PlantResponsibility is the PM/Health counterpart of WashingConfig, so it decides which
    Assignee owns a PM or Site Issue photograph."""
    assignee = login_user(client, db, role="Assignee", name="Area Assignee",
                          email=f"area-{area}@example.com")
    plant = _plant(db, f"MCG-AREA-{area[:3].upper()}")
    if link_type == "issue":
        link_id = _issue(db, plant, ticket=f"ISS-AREA-{area}").ticket_no
    else:
        link_id = _pm_activity(db, plant, equipment_id="INV 11").id
    photo = _linked_photo(db, plant, link_type=link_type, link_id=link_id, name=f"{link_type}.jpg")

    # Nobody is configured for this plant yet, so the Assignee may not delete.
    assert client.delete(f"/api/photos/gallery/{photo.id}").status_code == 403
    assert client.get("/api/photos/gallery").json()["items"][0]["canDelete"] is False

    # Configured for the OTHER area: still not theirs to delete.
    other = "health" if area == "pm" else "pm"
    db.add(PlantResponsibility(plant_id=plant.id, area=other, assigned_user_id=assignee.id))
    db.commit()
    assert client.delete(f"/api/photos/gallery/{photo.id}").status_code == 403

    # Configured for the owning area: allowed, and the listing agrees.
    db.add(PlantResponsibility(plant_id=plant.id, area=area, assigned_user_id=assignee.id))
    db.commit()
    assert client.get("/api/photos/gallery").json()["items"][0]["canDelete"] is True
    photo_id = photo.id
    assert client.delete(f"/api/photos/gallery/{photo_id}").status_code == 200
    db.expire_all()
    assert db.get(SitePhoto, photo_id) is None
