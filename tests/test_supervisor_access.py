from __future__ import annotations

from datetime import date, timedelta

from app.core.models import AuditLog, Issue, OMTask, Plant, RequirementTicket, User, UserPlantAssignment
from app.core.security import user_scoped_plant_ids
from tests.conftest import login_user


def _plant(db, code: str) -> Plant:
    row = Plant(site_code=code, plant_name=f"Plant {code}")
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _person(db, email: str, role: str) -> User:
    row = User(
        auth_provider="supabase",
        external_subject=f"test:{role}:{email}",
        email=email,
        display_name=email.split("@")[0],
        role=role,
        is_active=True,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def test_supervisor_reads_only_assigned_plants_and_cannot_write(client, db):
    mine = _plant(db, "SUP01")
    other = _plant(db, "SUP02")
    supervisor = login_user(
        client, db, role="Supervisor", name="Plant Supervisor", email="supervisor-scope@example.com"
    )
    mine.supervisor_user_id = supervisor.id
    db.add_all([
        Issue(ticket_no="SUP-OWN", plant_id=mine.id, description="Own issue", severity="Medium",
              status="Open", vertical="Inverter"),
        Issue(ticket_no="SUP-OTHER", plant_id=other.id, description="Other issue", severity="Medium",
              status="Open", vertical="Inverter"),
        OMTask(work_order_no="SUP-WO-OWN", plant_id=mine.id, task_name="Own task",
               task_type="Inverter", status="Scheduled", due_on=date.today() + timedelta(days=2)),
        OMTask(work_order_no="SUP-WO-OTHER", plant_id=other.id, task_name="Other task",
               task_type="Inverter", status="Scheduled", due_on=date.today() + timedelta(days=2)),
    ])
    db.commit()

    overview = client.get("/api/portal/overview")
    bootstrap = client.get("/api/bootstrap")
    issues = client.get("/api/issues")
    tasks = client.get("/api/scheduled/tasks")
    assert overview.status_code == 200, overview.text
    assert bootstrap.status_code == 200, bootstrap.text
    assert issues.status_code == 200, issues.text
    assert tasks.status_code == 200, tasks.text
    assert "SUP01" in overview.text and "SUP02" not in overview.text
    assert "SUP01" in bootstrap.text and "SUP02" not in bootstrap.text
    assert "SUP-OWN" in issues.text and "SUP-OTHER" not in issues.text
    assert "SUP-WO-OWN" in tasks.text and "SUP-WO-OTHER" not in tasks.text

    ticket = RequirementTicket(
        ticket_no="REQ-SUP-OWN", plant_id=mine.id, site_code=mine.site_code,
        description="Read-only requirement", demand_count=1, priority="Medium", status="Open",
    )
    db.add(ticket)
    db.commit()
    listed = client.get("/api/requirements")
    assert listed.status_code == 200, listed.text
    assert "REQ-SUP-OWN" in listed.text
    assert client.patch(
        f"/api/requirements/{ticket.id}/status", json={"status": "Completed"}
    ).status_code == 403
    assert client.post("/api/requirements", json={
        "plant_id": str(mine.id), "description": "Should not be created",
    }).status_code == 403
    assert user_scoped_plant_ids(db, supervisor) == {mine.id}


def test_plant_team_manager_can_share_engineers_across_plants(client, db):
    first, second = _plant(db, "TEAM01"), _plant(db, "TEAM02")
    supervisor_one = _person(db, "supervisor-one@example.com", "Supervisor")
    supervisor_two = _person(db, "supervisor-two@example.com", "Supervisor")
    engineer_one = _person(db, "engineer-one@example.com", "Site Engineer")
    engineer_two = _person(db, "engineer-two@example.com", "Site Engineer")
    admin = login_user(
        client, db, role="Administration", name="Plant Assignment Admin", email="plant-admin@example.com"
    )

    assert client.get("/api/users/plant-teams").status_code == 200
    assigned = client.put(f"/api/users/plant-teams/{first.id}", json={
        "supervisor_user_id": str(supervisor_one.id),
        "site_engineer_ids": [str(engineer_one.id), str(engineer_two.id)],
    })
    assert assigned.status_code == 200, assigned.text
    shared = client.put(f"/api/users/plant-teams/{second.id}", json={
        "supervisor_user_id": str(supervisor_one.id),
        "site_engineer_ids": [str(engineer_one.id)],
    })
    assert shared.status_code == 200, shared.text
    # Assigning engineer_one to a second plant now lists them on that plant's register too --
    # this endpoint used to write the assignment rows and report a hardcoded empty list.
    shared_changes = shared.json()["register_changes"]
    assert [row["name"] for row in shared_changes] == [engineer_one.display_name]
    assert [entry["site_code"] for entry in shared_changes[0]["added"]
            + shared_changes[0]["moved"]] == [second.site_code]

    assert client.put(f"/api/users/plant-teams/{first.id}", json={
        "supervisor_user_id": str(supervisor_two.id),
        "site_engineer_ids": [str(engineer_one.id), str(engineer_two.id)],
    }).status_code == 200
    teams = client.get("/api/users/plant-teams").json()
    by_plant = {plant["site_code"]: plant for plant in teams["plants"]}
    assert by_plant[first.site_code]["supervisor_user_id"] == str(supervisor_two.id)
    assert {row["id"] for row in by_plant[first.site_code]["site_engineers"]} == {
        str(engineer_one.id), str(engineer_two.id),
    }
    assert [row["id"] for row in by_plant[second.site_code]["site_engineers"]] == [str(engineer_one.id)]
    assert user_scoped_plant_ids(db, supervisor_one) == {second.id}
    assert user_scoped_plant_ids(db, supervisor_two) == {first.id}
    assert user_scoped_plant_ids(db, engineer_one) == {first.id, second.id}
    assert user_scoped_plant_ids(db, engineer_two) == {first.id}
    assert db.query(UserPlantAssignment).filter_by(user_id=engineer_one.id).count() == 2
    teams = client.get("/api/users/plant-teams").json()
    engineer_row = next(row for row in teams["site_engineers"] if row["id"] == str(engineer_one.id))
    assert engineer_row["plant_codes"] == [first.site_code, second.site_code]
    assert db.query(AuditLog).filter_by(
        user_id=admin.id, action="Changed plant team assignments"
    ).count() == 3


def test_administration_can_assign_plants_but_cannot_manage_accounts(client, db):
    plant = _plant(db, "TEAM03")
    supervisor = _person(db, "supervisor-admin@example.com", "Supervisor")
    login_user(client, db, role="Assignee", email="assignment-denied@example.com")
    assert client.get("/api/users/plant-teams").status_code == 403
    admin = login_user(client, db, role="Administration", email="admin-limited@example.com")

    response = client.put(f"/api/users/plant-teams/{plant.id}", json={
        "supervisor_user_id": str(supervisor.id), "site_engineer_ids": [],
    })
    assert response.status_code == 200, response.text
    assert client.get("/api/users").status_code == 403
    assert client.patch(f"/api/users/{supervisor.id}/role", json={"role": "Viewer"}).status_code == 403
    assert client.patch(f"/api/users/{supervisor.id}/active", json={"is_active": False}).status_code == 403
    assert client.post("/api/users/invite", json={
        "name": "Unauthorized", "email": "unauthorized@example.com", "role": "Supervisor",
    }).status_code == 403
    assert admin.role == "Administration"


def test_inactive_site_engineer_assignment_is_visible_and_preserved(client, db):
    plant = _plant(db, "TEAM04")
    engineer = _person(db, "engineer-inactive@example.com", "Site Engineer")
    login_user(client, db, role="O&M Head", email="inactive-engineer-head@example.com")
    assert client.put(f"/api/users/plant-teams/{plant.id}", json={
        "supervisor_user_id": None, "site_engineer_ids": [str(engineer.id)],
    }).status_code == 200
    assert client.patch(f"/api/users/{engineer.id}/active", json={"is_active": False}).status_code == 200

    login_user(client, db, role="Administration", email="inactive-engineer-admin@example.com")
    teams = client.get("/api/users/plant-teams").json()
    team = next(row for row in teams["plants"] if row["id"] == str(plant.id))
    assert team["site_engineers"] == [{
        "id": str(engineer.id), "name": engineer.display_name, "active": False,
    }]
    preserved = client.put(f"/api/users/plant-teams/{plant.id}", json={
        "supervisor_user_id": None, "site_engineer_ids": [str(engineer.id)],
    })
    assert preserved.status_code == 200, preserved.text
    assert db.query(UserPlantAssignment).filter_by(
        user_id=engineer.id, plant_id=plant.id
    ).one()


def test_new_supervisor_invitation_does_not_require_plant_ids(client, db, monkeypatch):
    from app.users import invites

    monkeypatch.setattr(invites, "send_invite_email", lambda **_kwargs: (False, "mail disabled"))
    login_user(client, db, role="O&M Head", email="supervisor-invite-head@example.com")
    response = client.post("/api/users/invite", json={
        "name": "New Supervisor", "email": "new-supervisor@example.com", "role": "Supervisor",
    })

    assert response.status_code == 201, response.text
    row = db.query(User).filter_by(email="new-supervisor@example.com").one()
    assert row.role == "Supervisor"
    assert db.query(UserPlantAssignment).filter_by(user_id=row.id).count() == 0
    assert response.json()["email_note"] == "mail disabled"


def test_supervisor_session_has_no_single_plant_when_assigned_to_multiple(client, db):
    first, second = _plant(db, "SUP03"), _plant(db, "SUP04")
    supervisor = login_user(
        client, db, role="Supervisor", name="Multi-site Supervisor", email="supervisor-multi@example.com"
    )
    first.supervisor_user_id = supervisor.id
    second.supervisor_user_id = supervisor.id
    db.commit()

    session = client.get("/api/auth/session")
    assert session.status_code == 200, session.text
    assert session.json()["plant"] is None
    assert user_scoped_plant_ids(db, supervisor) == {first.id, second.id}
