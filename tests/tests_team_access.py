from __future__ import annotations

from app.core.models import Plant, User, UserPlantAssignment
from tests import conftest as test_context
from tests.conftest import login_user


def _person(db, email, role="Viewer", name=None):
    u = User(auth_provider="supabase", external_subject=f"x:{email}", email=email,
             display_name=name or email, role=role, is_active=True)
    db.add(u); db.commit(); db.refresh(u)
    return u


def _plants(db, n=2):
    rows = [Plant(site_code=f"T{i:02d}", plant_name=f"Plant {i}") for i in range(n)]
    db.add_all(rows); db.commit()
    return rows


def test_head_assigns_site_engineer_role_and_plant_atomically(client, db):
    p1, p2 = _plants(db)
    login_user(client, db, name="Head", email="head@example.com")
    pending = _person(db, "new@example.com")
    r = client.put(f"/api/users/{pending.id}/access", json={
        "role": "Site Engineer", "plant_ids": [str(p1.id), str(p2.id)],
    })
    assert r.status_code == 200, r.text
    assert r.json()["role"] == "Site Engineer"
    listing = {u["email"]: u for u in client.get("/api/users").json()}
    assert [p["site_code"] for p in listing["new@example.com"]["plants"]] == ["T00", "T01"]


def test_site_engineer_requires_at_least_one_plant(client, db):
    _plants(db)
    login_user(client, db, email="head@example.com")
    target = _person(db, "se@example.com")
    r = client.put(f"/api/users/{target.id}/access", json={"role": "Site Engineer", "plant_ids": []})
    assert r.status_code == 422


def test_portfolio_roles_drop_plant_rows(client, db):
    p1, _ = _plants(db)
    login_user(client, db, email="head@example.com")
    target = _person(db, "cto@example.com")
    r = client.put(f"/api/users/{target.id}/access", json={"role": "Administration", "plant_ids": [str(p1.id)]})
    assert r.status_code == 200
    assert db.query(UserPlantAssignment).filter_by(user_id=target.id).count() == 0


def test_assignee_has_portfolio_access_without_plant_assignments(client, db):
    first, second = _plants(db)
    login_user(client, db, email="head@example.com")
    target = _person(db, "assignee@example.com")
    response = client.put(
        f"/api/users/{target.id}/access",
        json={"role": "Assignee", "plant_ids": []},
    )
    assert response.status_code == 200, response.text
    listing = {u["email"]: u for u in client.get("/api/users").json()}
    assert listing["assignee@example.com"]["plants"] == []
    assert db.query(UserPlantAssignment).filter_by(user_id=target.id).count() == 0

    db.refresh(target)
    test_context._CURRENT_USER = target
    assert {row["id"] for row in client.get("/api/plants").json()} == {str(first.id), str(second.id)}


def test_assignee_rejects_plant_scope_assignment(client, db):
    first, _ = _plants(db)
    login_user(client, db, email="head@example.com")
    target = _person(db, "assignee@example.com")
    response = client.put(
        f"/api/users/{target.id}/access",
        json={"role": "Assignee", "plant_ids": [str(first.id)]},
    )
    assert response.status_code == 422
    assert db.query(UserPlantAssignment).filter_by(user_id=target.id).count() == 0
    legacy_route = client.put(
        f"/api/users/{target.id}/plants",
        json={"plant_ids": [str(first.id)]},
    )
    assert legacy_route.status_code == 422
    assert client.get(f"/api/users/{target.id}/plants").json() == []
    assert db.query(UserPlantAssignment).filter_by(user_id=target.id).count() == 0


def test_assignee_invite_does_not_require_or_assign_plants(client, db):
    _plants(db, 1)
    login_user(client, db, email="head@example.com")
    response = client.post("/api/users/invite", json={
        "name": "New Assignee", "email": "new-assignee@example.com", "role": "Assignee",
    })
    assert response.status_code == 201, response.text
    target = db.query(User).filter_by(email="new-assignee@example.com").one()
    assert db.query(UserPlantAssignment).filter_by(user_id=target.id).count() == 0


def test_site_engineer_invite_assigns_multiple_plants(client, db, monkeypatch):
    first, second = _plants(db)
    from app.users import invites as inv
    sent = []
    monkeypatch.setattr(inv, "send_invite_email", lambda **kw: (sent.append(kw) or (True, "sent")))
    login_user(client, db, email="head@example.com")

    response = client.post("/api/users/invite", json={
        "name": "Shared Engineer", "email": "shared-engineer@example.com", "role": "Site Engineer",
        "plants": [first.site_code, second.site_code],
    })
    assert response.status_code == 201, response.text
    target = db.query(User).filter_by(email="shared-engineer@example.com").one()
    assert {row.plant_id for row in db.query(UserPlantAssignment).filter_by(user_id=target.id)} == {
        first.id, second.id,
    }
    assert sent[0]["scope"] == "Plant 0, Plant 1"


def test_assignee_csv_import_accepts_plants_column(client, db):
    plant = _plants(db, 1)[0]
    login_user(client, db, email="head@example.com")
    csv_data = (
        "Name,Email,Role,Plants\n"
        f"Imported Assignee,imported@example.com,Assignee,{plant.site_code}\n"
    ).encode()
    response = client.post(
        "/api/users/import",
        files={"file": ("team.csv", csv_data, "text/csv")},
    )
    assert response.status_code == 200, response.text
    assert response.json()["created"] == 1
    target = db.query(User).filter_by(email="imported@example.com").one()
    assert db.query(UserPlantAssignment).filter_by(user_id=target.id).count() == 0


def _plant_by_code(client, site_code):
    rows = client.get("/api/plants").json()
    return next(row for row in rows if row["site_code"] == site_code)


def test_access_edit_carries_site_engineer_register_entry_to_the_new_plant(client, db):
    """A direct User Management -> Access plant change should sync the Security Register exactly
    like a confirmed relocation request already does -- not leave it stale at the old plant."""
    source = Plant(site_code="ACC01", plant_name="Source", custom_fields={
        "security_contacts": {
            "site_engineers": [{"name": "Asha", "mobile_no": "9876543210", "shift": "day",
                                 "reporting_manager": "R. Mehta"}],
            "guards": [],
        },
    })
    destination = Plant(site_code="ACC02", plant_name="Destination")
    db.add_all([source, destination]); db.commit()
    login_user(client, db, email="head@example.com")
    engineer = _person(db, "asha@example.com", role="Site Engineer", name="Asha")
    db.add(UserPlantAssignment(user_id=engineer.id, plant_id=source.id, assignment_role="Site Engineer"))
    db.commit()

    r = client.put(f"/api/users/{engineer.id}/access", json={
        "role": "Site Engineer", "plant_ids": [str(destination.id)],
    })
    assert r.status_code == 200, r.text

    assert _plant_by_code(client, "ACC01")["custom_fields"]["security_contacts"]["site_engineers"] == []
    arrived = _plant_by_code(client, "ACC02")["custom_fields"]["security_contacts"]["site_engineers"]
    assert len(arrived) == 1
    assert arrived[0]["name"] == "Asha"
    assert arrived[0]["mobile_no"] == "9876543210"
    assert arrived[0]["reporting_manager"] == "R. Mehta"


def test_access_edit_away_from_site_engineer_clears_the_register_and_keeps_it_for_undo(client, db):
    """A role changed away from Site Engineer is a leaver: they are no longer the person to ring
    for that plant, so every register entry comes off. The removed entries are kept verbatim in
    the audit row so the Undo can put them back -- this used to leave them in place, which is how
    the register filled up with people who had not worked there for months."""
    source = Plant(site_code="ACC03", plant_name="Source", custom_fields={
        "design_link": "https://example.test/acc03",
        "security_contacts": {
            "site_engineers": [{"name": "Rohit", "mobile_no": "9111111111", "shift": "day",
                                 "reporting_manager": "Manager"}],
            "guards": [{"name": "Gopal", "mobile_no": "9222222221", "shift": "night"}],
        },
    })
    destination = Plant(site_code="ACC04", plant_name="Destination")
    db.add_all([source, destination]); db.commit()
    login_user(client, db, email="head@example.com")
    engineer = _person(db, "rohit@example.com", role="Site Engineer", name="Rohit")
    db.add(UserPlantAssignment(user_id=engineer.id, plant_id=source.id, assignment_role="Site Engineer"))
    db.commit()

    r = client.put(f"/api/users/{engineer.id}/access", json={"role": "Administration", "plant_ids": []})
    assert r.status_code == 200, r.text
    assert [row["site_code"] for row in r.json()["register_changes"]["removed"]] == ["ACC03"]

    source_fields = _plant_by_code(client, "ACC03")["custom_fields"]
    assert source_fields["security_contacts"]["site_engineers"] == []
    # Only the engineer list changed: the guards and every other custom_fields key survive.
    assert [g["name"] for g in source_fields["security_contacts"]["guards"]] == ["Gopal"]
    assert source_fields["design_link"] == "https://example.test/acc03"
    assert not (_plant_by_code(client, "ACC04")["custom_fields"] or {}).get("security_contacts", {}).get("site_engineers")

    # And it is undoable, with the mobile number and reporting manager intact.
    undo = client.post(f"/api/users/{engineer.id}/register-entries/restore")
    assert undo.status_code == 200, undo.text
    assert undo.json()["site_codes"] == ["ACC03"]
    restored = _plant_by_code(client, "ACC03")["custom_fields"]["security_contacts"]["site_engineers"]
    assert len(restored) == 1
    assert restored[0]["name"] == "Rohit"
    assert restored[0]["mobile_no"] == "9111111111"
    assert restored[0]["reporting_manager"] == "Manager"


def test_access_edit_adds_a_blank_register_entry_for_a_brand_new_site_engineer(client, db):
    plant = _plants(db, 1)[0]
    login_user(client, db, email="head@example.com")
    engineer = _person(db, "new-eng@example.com", role="Site Engineer", name="New Engineer")

    r = client.put(f"/api/users/{engineer.id}/access", json={
        "role": "Site Engineer", "plant_ids": [str(plant.id)],
    })
    assert r.status_code == 200, r.text

    arrived = _plant_by_code(client, plant.site_code)["custom_fields"]["security_contacts"]["site_engineers"]
    assert len(arrived) == 1
    assert arrived[0]["name"] == "New Engineer"
    assert arrived[0]["mobile_no"] == ""


def test_access_edit_dropping_one_of_two_plants_removes_its_register_entry(client, db):
    """Login access is the register's source of truth, so a plant taken away takes the register
    entry with it. This used to leave the entry in place on the argument that the person might
    still be at that plant in some other capacity -- which is how the register came to list
    engineers at plants they no longer cover, with nothing to say which listings were real."""
    kept, dropped = _plants(db)
    db.refresh(dropped)
    dropped.custom_fields = {
        "security_contacts": {
            "site_engineers": [{"name": "Priya", "mobile_no": "9222222222", "shift": "night",
                                 "reporting_manager": "Boss"}],
            "guards": [],
        },
    }
    db.add(dropped); db.commit()
    login_user(client, db, email="head@example.com")
    engineer = _person(db, "priya@example.com", role="Site Engineer", name="Priya")
    db.add_all([
        UserPlantAssignment(user_id=engineer.id, plant_id=kept.id, assignment_role="Site Engineer"),
        UserPlantAssignment(user_id=engineer.id, plant_id=dropped.id, assignment_role="Site Engineer"),
    ])
    db.commit()

    r = client.put(f"/api/users/{engineer.id}/access", json={
        "role": "Site Engineer", "plant_ids": [str(kept.id)],
    })
    assert r.status_code == 200, r.text

    assert _plant_by_code(client, dropped.site_code)["custom_fields"]["security_contacts"]["site_engineers"] == []
    # The plant they kept now carries their details, moved across rather than retyped.
    still_there = _plant_by_code(client, kept.site_code)["custom_fields"]["security_contacts"]["site_engineers"]
    assert [p["name"] for p in still_there] == ["Priya"]
    assert still_there[0]["mobile_no"] == "9222222222"
    assert still_there[0]["reporting_manager"] == "Boss"
    assert still_there[0]["shift"] == "night"


def test_cannot_demote_or_deactivate_self_or_last_head(client, db):
    head = login_user(client, db, email="head@example.com")
    r = client.put(f"/api/users/{head.id}/access", json={"role": "Viewer", "plant_ids": []})
    assert r.status_code == 409
    r = client.patch(f"/api/users/{head.id}/active", json={"is_active": False})
    assert r.status_code == 409
    r = client.patch(f"/api/users/{head.id}/role", json={"role": "Assignee"})
    assert r.status_code == 409


def test_non_head_cannot_manage_users(client, db):
    login_user(client, db, role="Assignee", email="a@example.com")
    other = _person(db, "o@example.com")
    assert client.get("/api/users").status_code == 403
    assert client.put(f"/api/users/{other.id}/access", json={"role": "O&M Head", "plant_ids": []}).status_code == 403


def test_deactivate_and_reactivate_user(client, db):
    login_user(client, db, email="head@example.com")
    target = _person(db, "gone@example.com", role="Assignee")
    assert client.patch(f"/api/users/{target.id}/active", json={"is_active": False}).json()["active"] is False
    assert client.patch(f"/api/users/{target.id}/active", json={"is_active": True}).json()["active"] is True

def test_invite_sends_designed_email_and_reports_failure(client, db, monkeypatch):
    from app.users import invites as inv
    plant = _plants(db, 1)[0]
    sent = []
    monkeypatch.setattr(inv, "send_invite_email", lambda **kw: (sent.append(kw) or (True, "sent")))
    login_user(client, db, email="head@example.com")
    r = client.post("/api/users/invite", json={
        "name": "Vikash", "email": "vikash@example.com", "role": "Assignee", "plants": [plant.site_code]})
    assert r.status_code == 201, r.text
    assert r.json()["email_sent"] is True
    assert sent[0]["to_email"] == "vikash@example.com" and sent[0]["scope"] == "All plants"

    monkeypatch.setattr(inv, "send_invite_email", lambda **kw: (False, "not set up"))
    r2 = client.post("/api/users/invite", json={
        "name": "B", "email": "b@example.com", "role": "Administration"})
    assert r2.status_code == 201 and r2.json()["email_sent"] is False  # person is still saved
    uid = r2.json()["id"]
    assert client.post(f"/api/users/{uid}/resend-invite").json()["email_note"] == "not set up"


def test_email_template_renders_and_escapes():
    from app.notifications.mailer import _invite_html
    html = _invite_html("<b>Ravi</b>", "r@x.com", "Assignee", "Inverter — in every plant", "Head", "https://app.example.com")
    assert "&lt;b&gt;Ravi" in html and "<b>Ravi</b>" not in html and "https://app.example.com" in html
