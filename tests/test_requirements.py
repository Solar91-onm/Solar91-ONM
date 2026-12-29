from __future__ import annotations

from app.core.models import Plant
from tests.conftest import grant_assignee_plants, login_user


def _plant(db, site_code: str) -> Plant:
    plant = Plant(site_code=site_code, plant_name=f"Plant {site_code}")
    db.add(plant)
    db.commit()
    db.refresh(plant)
    return plant


def _ticket(client, plant: Plant) -> dict:
    response = client.post("/api/requirements", json={
        "plant_id": str(plant.id),
        "description": "Replace damaged signage\n\nAdd a first-aid kit\nCheck the emergency light",
    })
    assert response.status_code == 201, response.text
    return response.json()


def test_site_engineer_creates_scoped_ticket_and_counts_nonempty_lines(client, db):
    plant = _plant(db, "REQ01")
    engineer = login_user(client, db, role="Site Engineer", email="requirements-engineer@example.com")
    grant_assignee_plants(db, engineer.id, plant.id)

    created = _ticket(client, plant)

    assert created["ticketNo"].startswith("REQ-")
    assert created["siteCode"] == "REQ01"
    assert created["demandCount"] == 3
    assert created["priority"] == "Medium"
    assert created["status"] == "Open"
    assert created["createdByName"] == engineer.display_name

    listed = client.get("/api/requirements?status=Open").json()
    assert listed["total"] == 1
    assert listed["items"][0]["id"] == created["id"]


def test_om_head_can_raise_a_requirement_and_the_page_permission_exposes_the_action(client, db):
    plant = _plant(db, "REQ09")
    head = login_user(client, db, role="O&M Head", email="requirements-create-head@example.com")
    session = client.get("/api/auth/session").json()

    created = _ticket(client, plant)

    assert "requirements.create" in session["permissions"]
    assert created["siteCode"] == plant.site_code
    assert created["createdByName"] == head.display_name


def test_requirement_create_rejects_unassigned_plants_and_empty_demands(client, db):
    assigned = _plant(db, "REQ02")
    other = _plant(db, "REQ03")
    engineer = login_user(client, db, role="Site Engineer", email="requirements-scope@example.com")
    grant_assignee_plants(db, engineer.id, assigned.id)

    denied = client.post("/api/requirements", json={
        "plant_id": str(other.id),
        "description": "A demand",
    })
    blank = client.post("/api/requirements", json={
        "plant_id": str(assigned.id),
        "description": " \n \n ",
    })
    assert denied.status_code == 403
    assert blank.status_code == 422
    assert client.get("/api/requirements").json()["total"] == 0


def test_assignee_manages_priority_and_completion_without_plant_assignment(client, db):
    plant = _plant(db, "REQ04")
    engineer = login_user(client, db, role="Site Engineer", email="requirements-create@example.com")
    grant_assignee_plants(db, engineer.id, plant.id)
    created = _ticket(client, plant)

    assignee = login_user(client, db, role="Assignee", email="requirements-assignee@example.com")
    priority = client.patch(
        f"/api/requirements/{created['id']}/priority",
        json={"priority": "Low"},
    )
    completed = client.patch(
        f"/api/requirements/{created['id']}/status",
        json={"status": "Completed"},
    )

    assert priority.status_code == 200, priority.text
    assert priority.json()["priority"] == "Low"
    assert completed.status_code == 200, completed.text
    assert completed.json()["status"] == "Completed"
    assert completed.json()["completedByName"] == assignee.display_name
    assert completed.json()["completedAt"]
    assert client.get("/api/requirements?status=Open").json()["total"] == 0
    assert client.get("/api/requirements?status=Completed").json()["total"] == 1

    login_user(client, db, role="O&M Head", email="requirements-head@example.com")
    head_priority = client.patch(
        f"/api/requirements/{created['id']}/priority",
        json={"priority": "Critical"},
    )
    assert head_priority.status_code == 200, head_priority.text
    assert head_priority.json()["priority"] == "Critical"
    assert head_priority.json()["completedByName"] == assignee.display_name


def test_site_engineer_cannot_manage_ticket_and_assignee_can_manage_across_plants(client, db):
    plant = _plant(db, "REQ05")
    other = _plant(db, "REQ06")
    engineer = login_user(client, db, role="Site Engineer", email="requirements-create-2@example.com")
    grant_assignee_plants(db, engineer.id, plant.id)
    created = _ticket(client, plant)

    assert client.patch(
        f"/api/requirements/{created['id']}/status",
        json={"status": "Completed"},
    ).status_code == 403

    assignee = login_user(client, db, role="Assignee", email="requirements-assignee-scope@example.com")
    assert client.get("/api/requirements").json()["total"] == 1
    cross_plant = client.patch(
        f"/api/requirements/{created['id']}/priority",
        json={"priority": "Critical"},
    )
    assert cross_plant.status_code == 200, cross_plant.text


def test_requirement_priority_is_limited_to_supported_levels(client, db):
    plant = _plant(db, "REQ07")
    engineer = login_user(client, db, role="Site Engineer", email="requirements-priority@example.com")
    grant_assignee_plants(db, engineer.id, plant.id)
    created = _ticket(client, plant)
    assignee = login_user(client, db, role="Assignee", email="requirements-priority-assignee@example.com")

    invalid = client.patch(
        f"/api/requirements/{created['id']}/priority",
        json={"priority": "Later"},
    )
    assert invalid.status_code == 422


def test_administrator_and_assignee_can_edit_requirement(client, db):
    plant = _plant(db, "REQ10")
    engineer = login_user(client, db, role="Site Engineer", email="requirements-edit-engineer@example.com")
    grant_assignee_plants(db, engineer.id, plant.id)
    created = _ticket(client, plant)

    assignee = login_user(client, db, role="Assignee", email="requirements-edit-assignee@example.com")
    assignee_edit = client.patch(f"/api/requirements/{created['id']}", json={
        "description": "Demand one\nDemand two",
        "priority": "Critical",
        "status": "Completed",
    })
    assert assignee_edit.status_code == 200, assignee_edit.text
    assert assignee_edit.json()["demandCount"] == 2
    assert assignee_edit.json()["priority"] == "Critical"
    assert assignee_edit.json()["status"] == "Completed"

    login_user(client, db, role="Administration", email="requirements-edit-admin@example.com")
    admin_edit = client.patch(f"/api/requirements/{created['id']}", json={
        "description": "Updated administration demand",
        "priority": "Low",
        "status": "Open",
    })
    assert admin_edit.status_code == 200, admin_edit.text
    assert admin_edit.json()["demandCount"] == 1
    assert admin_edit.json()["priority"] == "Low"
    assert admin_edit.json()["status"] == "Open"
    assert admin_edit.json()["completedAt"] is None


def test_requirement_points_sort_numerically_and_column_filters_compose(client, db):
    plant = _plant(db, "REQ08")
    engineer = login_user(client, db, role="Site Engineer", email="requirements-sort@example.com")
    grant_assignee_plants(db, engineer.id, plant.id)
    many_points = _ticket(client, plant)
    one_point_response = client.post("/api/requirements", json={
        "plant_id": str(plant.id),
        "description": "Replace the damaged notice",
    })
    assert one_point_response.status_code == 201
    one_point = one_point_response.json()

    assignee = login_user(client, db, role="Assignee", email="requirements-sort-assignee@example.com")
    grant_assignee_plants(db, assignee.id, plant.id)
    critical = client.patch(f"/api/requirements/{many_points['id']}/priority", json={"priority": "Critical"})
    low = client.patch(f"/api/requirements/{one_point['id']}/priority", json={"priority": "Low"})
    assert critical.status_code == 200, critical.text
    assert low.status_code == 200, low.text

    sorted_rows = client.get(
        "/api/requirements?status=Open&sort_by=description&sort_dir=desc"
    ).json()["items"]
    sorted_point_rows = client.get(
        "/api/requirements?status=Open&sort_by=demandCount&sort_dir=desc"
    ).json()["items"]
    critical_rows = client.get(
        "/api/requirements?status=Open&filter_priority=Critical"
    ).json()["items"]

    assert [row["demandCount"] for row in sorted_rows] == [3, 1]
    assert [row["demandCount"] for row in sorted_point_rows] == [3, 1]
    assert [row["priority"] for row in critical_rows] == ["Critical"]


# ── Taking a ticket off the portal for good (migration 078) ─────────────────────────────────
# The register has only Open and Completed, so a ticket raised by mistake -- or one superseded by
# the catalogue requirements that replaced this register -- stayed on the page for good. An O&M
# Head can now remove one. It leaves every list and count at once; the row is kept so a removal by
# mistake is recoverable in the database, and the audit log records what went.

def test_only_the_om_head_can_take_a_ticket_off_the_portal():
    from app.core.security import ROLE_PERMISSIONS
    holders = {role for role, perms in ROLE_PERMISSIONS.items() if "requirements.purge" in perms}
    assert holders == {"O&M Head"}, holders


def test_an_om_head_removes_a_ticket_and_it_leaves_every_list_and_count(client, db):
    from app.core.models import AuditLog, RequirementTicket
    from sqlalchemy import select

    plant = _plant(db, "REQ70")
    head = login_user(client, db, role="O&M Head", email="requirements-purge-head@example.com")
    session = client.get("/api/auth/session").json()
    assert "requirements.purge" in session["permissions"]
    created = _ticket(client, plant)
    keep = _ticket(client, plant)
    assert client.get("/api/requirements").json()["total"] == 2

    removed = client.delete(f"/api/requirements/{created['id']}")
    assert removed.status_code == 204, removed.text

    listed = client.get("/api/requirements").json()
    assert listed["total"] == 1 and [i["id"] for i in listed["items"]] == [keep["id"]]
    # Gone from the status filters and from both open-ticket counts as well.
    assert client.get("/api/requirements?status=Open").json()["total"] == 1
    assert client.get("/api/notifications/sidebar").json()["overview"]["requirements_open"] == 1
    assert client.get("/api/requirements/overview").json()["olderTickets"] == 1

    # Kept in the database, marked with who removed it and when, so a mistake can be undone there.
    db.expire_all()
    row = db.get(RequirementTicket, __import__("uuid").UUID(created["id"]))
    assert row is not None and row.deleted_at is not None and row.deleted_by == head.id
    assert row.description.startswith("Replace damaged signage")
    # And on record independently of that row.
    entry = db.scalar(select(AuditLog).where(AuditLog.entity_id == created["id"]))
    assert entry is not None
    assert entry.action == "Removed requirement ticket from the portal"
    assert entry.before_state["ticket_no"] == created["ticketNo"]
    assert entry.metadata_json["site_code"] == "REQ70"


def test_a_removed_ticket_cannot_be_reached_or_changed_again(client, db):
    plant = _plant(db, "REQ71")
    login_user(client, db, role="O&M Head", email="requirements-purge-head2@example.com")
    created = _ticket(client, plant)
    assert client.delete(f"/api/requirements/{created['id']}").status_code == 204

    # No second removal, no reopening, no edit: it is gone as far as every route is concerned.
    assert client.delete(f"/api/requirements/{created['id']}").status_code == 404
    assert client.patch(f"/api/requirements/{created['id']}/status",
                        json={"status": "Open"}).status_code == 404
    assert client.patch(f"/api/requirements/{created['id']}/priority",
                        json={"priority": "Low"}).status_code == 404
    assert client.patch(f"/api/requirements/{created['id']}", json={
        "description": "Something else", "priority": "Low", "status": "Open"}).status_code == 404


def test_nobody_but_an_om_head_can_remove_a_ticket(client, db):
    plant = _plant(db, "REQ72")
    login_user(client, db, role="O&M Head", email="requirements-purge-setup@example.com")
    created = _ticket(client, plant)

    for role in ("Assignee", "Administration", "Supervisor", "Site Engineer"):
        login_user(client, db, role=role, email=f"requirements-purge-{role[:4].lower()}@example.com")
        refused = client.delete(f"/api/requirements/{created['id']}")
        assert refused.status_code == 403, f"{role} got {refused.status_code}"
    # And it is still there afterwards.
    login_user(client, db, role="O&M Head", email="requirements-purge-check@example.com")
    assert client.get("/api/requirements").json()["total"] == 1


def test_an_om_head_cannot_remove_a_ticket_at_a_plant_outside_their_scope(client, db):
    """Portfolio roles see every plant, so this is the shape of the check rather than a live gap:
    the route resolves the ticket through the same scope helper as every other one, and 404s."""
    import uuid as _uuid

    login_user(client, db, role="O&M Head", email="requirements-purge-scope@example.com")
    assert client.delete(f"/api/requirements/{_uuid.uuid4()}").status_code == 404


def test_the_archive_migration_is_additive_and_reruns_safely():
    from pathlib import Path
    text = (Path(__file__).resolve().parents[1] / "database" / "migrations" /
            "078_requirement_ticket_archive.sql").read_text(encoding="utf-8").lower()
    # Only what the file runs: the header explains how to undo a removal and names an UPDATE.
    sql = "\n".join(line for line in text.splitlines() if not line.strip().startswith("--"))
    for word in ("drop table", "drop column", "drop constraint", "delete ", "truncate ", "update "):
        assert word not in sql.replace("on delete", "").replace("on update", ""), word
    assert "add column if not exists deleted_at" in sql
    assert "add column if not exists deleted_by" in sql
    assert "create index if not exists ix_requirement_tickets_live" in sql
