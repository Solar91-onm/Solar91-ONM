"""Movable Assets: units of each named part per plant (Views tab and each plant's tab)."""
from __future__ import annotations

from pathlib import Path

from app.core.models import (
    AuditLog, MovableAsset, MovableAssetEdit, Notification, Plant, UserPlantAssignment,
)
from tests.conftest import login_user

ROOT = Path(__file__).resolve().parents[1]


def _plants(client, codes=("MA01", "MA02")):
    for code in codes:
        created = client.post("/api/plants", json={"site_code": code, "plant_name": "Movable " + code, "address": "Movable test address"})
        assert created.status_code == 201, created.text


def _head(client, db):
    login_user(client, db, role="O&M Head", name="MA Head", email="ma-head@example.com")


def _engineer(client, db, plant, email="ma-engineer@example.com"):
    user = login_user(client, db, role="Site Engineer", name="MA Engineer", email=email)
    db.add(UserPlantAssignment(user_id=user.id, plant_id=plant.id))
    db.commit()
    return user


def test_add_part_creates_a_zero_row_for_every_plant(client, db):
    _head(client, db)
    _plants(client)
    response = client.post("/api/movable-assets/parts", json={"part": "  Ladder "})
    assert response.status_code == 201, response.text
    assert response.json() == {"part": "Ladder", "plantsAdded": 2}
    body = client.get("/api/movable-assets").json()
    assert body["parts"] == ["Ladder"]
    assert sorted((r["siteCode"], r["units"]) for r in body["records"]) == [("MA01", 0), ("MA02", 0)]


def test_setting_units_updates_one_cell_and_reuses_the_existing_spelling(client, db):
    _head(client, db)
    _plants(client)
    client.post("/api/movable-assets/parts", json={"part": "Ladder"})
    saved = client.put("/api/movable-assets", json={"site_code": "MA01", "part": "ladder", "units": 4})
    assert saved.status_code == 200, saved.text
    assert saved.json()["part"] == "Ladder", "a different case must not create a second column"
    assert db.query(MovableAsset).count() == 2
    one = client.get("/api/movable-assets?site_code=MA01").json()
    assert one["records"] == [{"siteCode": "MA01", "part": "Ladder", "units": 4}]


def test_plant_dialog_saves_many_parts_at_once_and_rejects_unknown_parts(client, db):
    _head(client, db)
    _plants(client)
    client.post("/api/movable-assets/parts", json={"part": "Ladder"})
    client.post("/api/movable-assets/parts", json={"part": "Drill"})
    saved = client.put("/api/movable-assets/plant", json={
        "site_code": "MA01", "items": [{"part": "ladder", "units": 3}, {"part": "Drill", "units": 5}]})
    assert saved.status_code == 200, saved.text
    assert saved.json()["changed"] == 2
    one = client.get("/api/movable-assets?site_code=MA01").json()
    assert sorted((r["part"], r["units"]) for r in one["records"]) == [("Drill", 5), ("Ladder", 3)]
    other = client.get("/api/movable-assets?site_code=MA02").json()
    assert all(r["units"] == 0 for r in other["records"]), "another plant must not change"
    # nothing is written when any part is unknown or repeated
    bad = client.put("/api/movable-assets/plant", json={
        "site_code": "MA01", "items": [{"part": "Ladder", "units": 9}, {"part": "Ghost", "units": 1}]})
    assert bad.status_code == 422
    dup = client.put("/api/movable-assets/plant", json={
        "site_code": "MA01", "items": [{"part": "Ladder", "units": 9}, {"part": "ladder", "units": 1}]})
    assert dup.status_code == 422
    again = client.get("/api/movable-assets?site_code=MA01").json()
    assert sorted((r["part"], r["units"]) for r in again["records"]) == [("Drill", 5), ("Ladder", 3)]


def test_units_must_be_a_non_negative_whole_number(client, db):
    _head(client, db)
    _plants(client)
    assert client.put("/api/movable-assets", json={"site_code": "MA01", "part": "Ladder", "units": -1}).status_code == 422
    assert client.put("/api/movable-assets", json={"site_code": "MA01", "part": "  ", "units": 1}).status_code == 422


def test_removing_a_part_deletes_its_rows(client, db):
    _head(client, db)
    _plants(client)
    client.post("/api/movable-assets/parts", json={"part": "Ladder"})
    removed = client.delete("/api/movable-assets/parts?part=Ladder")
    assert removed.status_code == 200 and removed.json()["removed"] == 2
    assert client.get("/api/movable-assets").json() == {
        "parts": [], "records": [], "pendingChanges": []
    }


def test_a_role_without_plants_manage_can_read_but_not_write(client, db):
    _head(client, db)
    _plants(client)
    client.post("/api/movable-assets/parts", json={"part": "Ladder"})
    login_user(client, db, role="Viewer", name="MA Viewer", email="ma-viewer@example.com")
    assert client.put("/api/movable-assets", json={"site_code": "MA01", "part": "Ladder", "units": 9}).status_code == 403
    assert client.put("/api/movable-assets/plant", json={
        "site_code": "MA01", "items": [{"part": "Ladder", "units": 9}]}).status_code == 403
    assert client.post("/api/movable-assets/parts", json={"part": "Drill"}).status_code == 403
    assert client.delete("/api/movable-assets/parts?part=Ladder").status_code == 403


def test_site_engineer_changes_wait_for_assignee_approval(client, db):
    _head(client, db)
    _plants(client)
    client.post("/api/movable-assets/parts", json={"part": "Ladder"})
    client.put("/api/movable-assets", json={"site_code": "MA01", "part": "Ladder", "units": 2})
    plant_record = db.query(MovableAsset).filter_by(part="Ladder").first()
    plant_model = db.get(Plant, plant_record.plant_id)
    assignee = login_user(client, db, role="Assignee", name="MA Assignee", email="ma-assignee@example.com")
    engineer = _engineer(client, db, plant_model)

    submitted = client.put("/api/movable-assets/plant", json={
        "site_code": "MA01", "items": [{"part": "Ladder", "units": 7}]})
    assert submitted.status_code == 200, submitted.text
    assert submitted.json()["status"] == "Pending"
    assert db.query(MovableAsset).filter_by(plant_id=plant_record.plant_id, part="Ladder").one().units == 2
    assert client.get("/api/movable-assets?site_code=MA01").json()["pendingChanges"][0]["canReview"] is False
    pending_notice = db.query(Notification).filter_by(
        user_id=assignee.id, event_type="movable_asset_edit_pending"
    ).one()
    assert pending_notice.payload["page"] == "movable-assets"
    assert pending_notice.payload["site_code"] == "MA01"
    assert client.put("/api/movable-assets/plant", json={
        "site_code": "MA01", "items": [{"part": "Ladder", "units": 8}]}).status_code == 409

    reviewer = login_user(client, db, role="Assignee", name="MA Reviewer", email="ma-reviewer@example.com")
    pending = client.get("/api/movable-assets?site_code=MA01").json()["pendingChanges"][0]
    assert pending["canReview"] is True
    reviewed = client.post(f"/api/movable-assets/plant-edits/{pending['id']}/review", json={"decision": "approve"})
    assert reviewed.status_code == 200, reviewed.text
    assert reviewed.json()["status"] == "Approved"
    assert client.get("/api/movable-assets?site_code=MA01").json()["records"] == [
        {"siteCode": "MA01", "part": "Ladder", "units": 7}
    ]
    edit = db.query(MovableAssetEdit).one()
    assert edit.status == "Approved" and edit.reviewed_by_id == reviewer.id
    assert db.query(AuditLog).filter_by(action="Approved movable asset edit").count() == 1
    assert db.query(Notification).filter_by(
        user_id=engineer.id, event_type="movable_asset_edit_reviewed"
    ).count() == 1


def test_approval_rejects_a_request_if_saved_counts_changed_after_submission(client, db):
    _head(client, db)
    _plants(client, ("MA01",))
    client.post("/api/movable-assets/parts", json={"part": "Ladder"})
    client.put("/api/movable-assets", json={"site_code": "MA01", "part": "Ladder", "units": 2})
    plant_record = db.query(MovableAsset).one()
    engineer = _engineer(client, db, db.get(Plant, plant_record.plant_id))

    submitted = client.put("/api/movable-assets/plant", json={
        "site_code": "MA01", "items": [{"part": "Ladder", "units": 7}]})
    assert submitted.status_code == 200, submitted.text
    edit_id = submitted.json()["id"]

    saved_row = db.query(MovableAsset).one()
    saved_row.units = 4
    db.commit()
    login_user(client, db, role="Assignee", name="MA Assignee", email="ma-assignee@example.com")
    reviewed = client.post(f"/api/movable-assets/plant-edits/{edit_id}/review", json={"decision": "approve"})
    assert reviewed.status_code == 409
    assert db.query(MovableAsset).one().units == 4
    assert db.query(MovableAssetEdit).one().status == "Pending"


def test_engineer_plant_scope_and_rejection_preserve_saved_counts(client, db):
    _head(client, db)
    _plants(client)
    client.post("/api/movable-assets/parts", json={"part": "Ladder"})
    client.put("/api/movable-assets", json={"site_code": "MA01", "part": "Ladder", "units": 3})
    plant = db.query(MovableAsset).filter_by(part="Ladder").first()
    engineer = _engineer(client, db, db.get(Plant, plant.plant_id))

    outside = client.put("/api/movable-assets/plant", json={
        "site_code": "MA02", "items": [{"part": "Ladder", "units": 9}]})
    assert outside.status_code == 403
    request = client.put("/api/movable-assets/plant", json={
        "site_code": "MA01", "items": [{"part": "Ladder", "units": 9}]})
    assert request.status_code == 200
    pending = request.json()["id"]
    rejected_without_reason = client.post(
        f"/api/movable-assets/plant-edits/{pending}/review", json={"decision": "reject"})
    assert rejected_without_reason.status_code == 422

    login_user(client, db, role="O&M Head", name="MA Reviewer", email="ma-reviewer@example.com")
    rejected = client.post(f"/api/movable-assets/plant-edits/{pending}/review", json={
        "decision": "reject", "reason": "Please verify the physical count."})
    assert rejected.status_code == 200, rejected.text
    assert client.get("/api/movable-assets?site_code=MA01").json()["records"] == [
        {"siteCode": "MA01", "part": "Ladder", "units": 3}
    ]
    edit = db.query(MovableAssetEdit).one()
    assert edit.status == "Rejected" and edit.review_note == "Please verify the physical count."
    assert db.query(AuditLog).filter_by(action="Rejected movable asset edit").count() == 1


def test_the_page_is_wired_into_views_and_every_plant():
    page = (ROOT / "frontend" / "templates" / "index.html").read_text(encoding="utf-8")
    nav = (ROOT / "assets" / "js" / "navigation.js").read_text(encoding="utf-8")
    assert 'data-nav="view:movable-assets"' in page
    assert "data-movable-assets-host" in page
    assert "/assets/js/movable-assets.js" in page
    assert "Solar91PortalMovableAssets.show" in nav and "siteCode: plantCode" in nav
    module = (ROOT / "assets" / "js" / "movable-assets.js").read_text(encoding="utf-8")
    assert 'currentRole() === "Site Engineer"' in module
    assert "pendingEditHTML" in module
    assert 'data-ma-review-reason' in module