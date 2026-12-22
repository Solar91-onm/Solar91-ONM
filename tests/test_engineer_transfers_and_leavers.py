"""Transfers, leavers and undo: the three workflows that CHANGE a Site Engineer's access.

* a **transfer** request grants access at one plant and withdraws it at another, carrying the
  register entry across whole;
* a **leaver** (disabled login, or a role changed away from Site Engineer) comes off every plant's
  register at once;
* **undo** puts a leaver's entries back, and refuses when the state has moved on.
"""
from __future__ import annotations

from sqlalchemy import select

import tests.conftest as conftest
from app.core.models import AuditLog, Plant, User, UserPlantAssignment
from tests.conftest import login_user


def _login_as(user):
    conftest._CURRENT_USER = user


def _plant(db, code, engineers=None):
    row = Plant(site_code=code, plant_name="Plant " + code, custom_fields={
        "design_link": "https://example.test/" + code,
        "security_contacts": {
            "site_engineers": list(engineers or []),
            "guards": [{"name": "Guard " + code, "mobile_no": "9000000009", "shift": "night"}],
        },
    })
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _engineer(db, name, email):
    row = User(auth_provider="supabase", external_subject="xfer:" + email, email=email,
               display_name=name, role="Site Engineer", is_active=True)
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _assign(db, user, *plants):
    for plant in plants:
        db.add(UserPlantAssignment(user_id=user.id, plant_id=plant.id,
                                   assignment_role="Site Engineer"))
    db.commit()


def _assigned(db, user_id):
    return set(db.scalars(
        select(UserPlantAssignment.plant_id).where(UserPlantAssignment.user_id == user_id)))


def _register(db, plant):
    row = db.get(Plant, plant.id)
    db.refresh(row)
    return (row.custom_fields or {}).get("security_contacts", {}).get("site_engineers", [])


# ── Transfers ───────────────────────────────────────────────────────────────────────────────

def test_a_transfer_moves_access_and_the_whole_register_entry(client, db):
    source = _plant(db, "XFR01", [{"name": "Asha", "mobile_no": "9876543210", "shift": "night",
                                   "reporting_manager": "R. Mehta"}])
    destination = _plant(db, "XFR02")
    head = login_user(client, db, role="O&M Head", email="xfer-head@example.com")
    asha = _engineer(db, "Asha", "asha-xfer@example.com")
    _assign(db, asha, source)

    _login_as(asha)
    created = client.post("/api/relocation-requests", json={
        "from_site_code": "XFR01", "to_site_codes": ["XFR02"], "request_kind": "transfer",
    })
    assert created.status_code == 201, created.text
    assert created.json()[0]["requestKind"] == "transfer"

    _login_as(head)
    confirmed = client.post(f"/api/relocation-requests/{created.json()[0]['id']}/confirm")
    assert confirmed.status_code == 200, confirmed.text
    note = confirmed.json()["decisionNote"]
    assert "Transferred from XFR01 to XFR02" in note
    assert "withdrawn" in note
    assert "carried over" in note.lower()

    # Access: the old plant is given up, the new one taken on. This is what an "add" never does.
    assert _assigned(db, asha.id) == {destination.id}
    assert _register(db, source) == []
    arrived = _register(db, destination)
    assert len(arrived) == 1
    assert arrived[0]["name"] == "Asha"
    assert arrived[0]["mobile_no"] == "9876543210"
    assert arrived[0]["reporting_manager"] == "R. Mehta"
    assert arrived[0]["shift"] == "night"
    assert arrived[0]["user_id"] == str(asha.id)
    # Only site_engineers changed on either plant.
    assert [g["name"] for g in (db.get(Plant, source.id).custom_fields["security_contacts"]
                                ["guards"])] == ["Guard XFR01"]
    assert db.get(Plant, destination.id).custom_fields["design_link"] == "https://example.test/XFR02"


def test_a_transfer_naming_two_destinations_is_refused_at_creation(client, db):
    _plant(db, "XFR03")
    _plant(db, "XFR04")
    source = _plant(db, "XFR05")
    login_user(client, db, role="O&M Head", email="xfer-head2@example.com")
    asha = _engineer(db, "Asha", "asha-xfer2@example.com")
    _assign(db, asha, source)

    _login_as(asha)
    response = client.post("/api/relocation-requests", json={
        "from_site_code": "XFR05", "to_site_codes": ["XFR03", "XFR04"],
        "request_kind": "transfer",
    })
    # A person cannot be in two places at once.
    assert response.status_code == 422, response.text
    assert "one plant" in response.text


def test_a_transfer_is_refused_at_confirm_when_the_requester_no_longer_holds_the_from_plant(client, db):
    """The requester's access may change while the request sits in the queue -- perhaps because
    someone has already moved them. Withdrawing access to a plant they no longer hold is not what
    the reviewer thinks they are approving, so it is re-checked here, not only at creation."""
    source = _plant(db, "XFR06", [{"name": "Asha", "mobile_no": "9876543210", "shift": "day",
                                   "reporting_manager": "R"}])
    destination = _plant(db, "XFR07")
    head = login_user(client, db, role="O&M Head", email="xfer-head3@example.com")
    asha = _engineer(db, "Asha", "asha-xfer3@example.com")
    _assign(db, asha, source)

    _login_as(asha)
    created = client.post("/api/relocation-requests", json={
        "from_site_code": "XFR06", "to_site_codes": ["XFR07"], "request_kind": "transfer",
    }).json()[0]

    # Their access changes underneath the pending request.
    db.query(UserPlantAssignment).filter_by(user_id=asha.id, plant_id=source.id).delete()
    db.commit()

    _login_as(head)
    refused = client.post(f"/api/relocation-requests/{created['id']}/confirm")
    assert refused.status_code == 409, refused.text
    assert "no longer assigned to XFR06" in refused.text
    # Nothing changed: not the access, not the register, and the request is still pending.
    assert _assigned(db, asha.id) == set()
    assert [p["name"] for p in _register(db, source)] == ["Asha"]
    assert _register(db, destination) == []
    assert client.get("/api/relocation-requests").json()[0]["id"] == created["id"]


def test_an_add_request_still_keeps_the_from_plant(client, db):
    source = _plant(db, "XFR08", [{"name": "Asha", "mobile_no": "9876543210", "shift": "day",
                                   "reporting_manager": "R"}])
    destination = _plant(db, "XFR09")
    head = login_user(client, db, role="O&M Head", email="xfer-head4@example.com")
    asha = _engineer(db, "Asha", "asha-xfer4@example.com")
    _assign(db, asha, source)

    _login_as(asha)
    created = client.post("/api/relocation-requests", json={
        "from_site_code": "XFR08", "to_site_codes": ["XFR09"],
    }).json()[0]
    # The default is still 'add', so a client that predates request kinds means what it used to.
    assert created["requestKind"] == "add"

    _login_as(head)
    confirmed = client.post(f"/api/relocation-requests/{created['id']}/confirm")
    assert confirmed.status_code == 200, confirmed.text
    assert "Access at XFR08 is unchanged" in confirmed.json()["decisionNote"]
    assert _assigned(db, asha.id) == {source.id, destination.id}
    # The details come WITH them rather than arriving blank for someone to fill in.
    assert _register(db, destination)[0]["mobile_no"] == "9876543210"
    assert _register(db, destination)[0]["reporting_manager"] == "R"


def test_rejecting_with_a_note_persists_the_note(client, db):
    source = _plant(db, "XFR10")
    _plant(db, "XFR11")
    head = login_user(client, db, role="O&M Head", email="xfer-head5@example.com")
    asha = _engineer(db, "Asha", "asha-xfer5@example.com")
    _assign(db, asha, source)

    _login_as(asha)
    created = client.post("/api/relocation-requests", json={
        "from_site_code": "XFR10", "to_site_codes": ["XFR11"], "request_kind": "transfer",
    }).json()[0]

    _login_as(head)
    rejected = client.post(f"/api/relocation-requests/{created['id']}/reject",
                           json={"note": "Confirm with the site lead first."})
    assert rejected.status_code == 200, rejected.text
    assert rejected.json()["decisionNote"] == "Confirm with the site lead first."
    # Re-read from the queue so this proves PERSISTENCE, not just the response body.
    decided = client.get("/api/relocation-requests?status=rejected").json()
    assert decided[0]["decisionNote"] == "Confirm with the site lead first."
    assert decided[0]["requestKind"] == "transfer"


# ── update_plant_team now syncs ─────────────────────────────────────────────────────────────

def test_assigning_an_engineer_to_a_plant_lists_them_with_their_carried_details(client, db):
    """This endpoint used to write the assignment rows and never touch the register at all."""
    held = _plant(db, "TEAMA", [{"name": "Asha", "mobile_no": "9876543210", "shift": "day",
                                 "reporting_manager": "R. Mehta"}])
    fresh = _plant(db, "TEAMB")
    login_user(client, db, email="team-head@example.com")
    asha = _engineer(db, "Asha", "asha-team@example.com")
    _assign(db, asha, held)

    response = client.put(f"/api/users/plant-teams/{fresh.id}", json={
        "supervisor_user_id": None, "site_engineer_ids": [str(asha.id)],
    })
    assert response.status_code == 200, response.text
    changes = response.json()["register_changes"]
    assert [row["name"] for row in changes] == ["Asha"]

    arrived = _register(db, fresh)
    assert len(arrived) == 1
    assert arrived[0]["mobile_no"] == "9876543210"
    assert arrived[0]["reporting_manager"] == "R. Mehta"
    assert arrived[0]["user_id"] == str(asha.id)


def test_unassigning_an_engineer_from_a_plant_removes_their_register_row(client, db):
    plant = _plant(db, "TEAMC")
    other = _plant(db, "TEAMD")
    login_user(client, db, email="team-head2@example.com")
    asha = _engineer(db, "Asha", "asha-team2@example.com")
    # Assigned to "other" directly, then to this plant through the endpoint, so the register is
    # written by the same path a person would use.
    _assign(db, asha, other)
    client.put(f"/api/users/plant-teams/{plant.id}", json={
        "supervisor_user_id": None, "site_engineer_ids": [str(asha.id)]})
    assert [p["name"] for p in _register(db, plant)] == ["Asha"]

    response = client.put(f"/api/users/plant-teams/{plant.id}", json={
        "supervisor_user_id": None, "site_engineer_ids": [],
    })
    assert response.status_code == 200, response.text
    assert _register(db, plant) == []
    # The audit entry records what the register did, not a hardcoded empty list.
    entry = db.scalars(
        select(AuditLog).where(AuditLog.action == "Changed plant team assignments")
        .order_by(AuditLog.created_at.desc())
    ).first()
    assert "register_changes" in (entry.metadata_json or {})


def test_two_engineers_changing_on_one_plant_both_keep_their_own_entry(client, db):
    """Two syncs run inside ONE request here. The session runs with autoflush off, so without a
    flush between them the second sync re-read a stale register and threw the first one's entry
    away -- the plant ended up listing one engineer instead of two."""
    plant = _plant(db, "TEAME")
    login_user(client, db, email="team-head3@example.com")
    first = _engineer(db, "Engineer One", "one-team@example.com")
    second = _engineer(db, "Engineer Two", "two-team@example.com")

    response = client.put(f"/api/users/plant-teams/{plant.id}", json={
        "supervisor_user_id": None,
        "site_engineer_ids": [str(first.id), str(second.id)],
    })
    assert response.status_code == 200, response.text
    listed = _register(db, plant)
    assert sorted(p["name"] for p in listed) == ["Engineer One", "Engineer Two"]
    assert sorted(p["user_id"] for p in listed) == sorted([str(first.id), str(second.id)])


# ── Leavers and undo ────────────────────────────────────────────────────────────────────────

def test_disabling_a_site_engineer_clears_the_register_and_can_be_undone(client, db):
    first = _plant(db, "LVR01", [{"name": "Ajay Singh", "mobile_no": "9799468857", "shift": "day",
                                  "reporting_manager": "Vikash Buhadiya"}])
    second = _plant(db, "LVR02", [{"name": "Ajay Singh", "mobile_no": "9799468857", "shift": "day",
                                   "reporting_manager": "Vikash Buhadiya"}])
    login_user(client, db, email="leaver-head@example.com")
    ajay = _engineer(db, "Ajay Singh", "ajay@example.com")
    _assign(db, ajay, first, second)

    disabled = client.patch(f"/api/users/{ajay.id}/active", json={"is_active": False})
    assert disabled.status_code == 200, disabled.text
    removed = disabled.json()["register_changes"]["removed"]
    # The toast names the plant codes -- "removed from the register" with no list is not actionable.
    assert sorted(row["site_code"] for row in removed) == ["LVR01", "LVR02"]
    assert _register(db, first) == []
    assert _register(db, second) == []
    # Access rows are deliberately NOT deleted, so re-enabling restores access as it was.
    assert _assigned(db, ajay.id) == {first.id, second.id}

    undo = client.post(f"/api/users/{ajay.id}/register-entries/restore")
    assert undo.status_code == 200, undo.text
    assert sorted(undo.json()["site_codes"]) == ["LVR01", "LVR02"]
    back = _register(db, first)
    assert len(back) == 1
    assert back[0]["mobile_no"] == "9799468857"
    assert back[0]["reporting_manager"] == "Vikash Buhadiya"


def test_restore_is_refused_when_the_person_is_already_listed_again(client, db):
    plant = _plant(db, "LVR03", [{"name": "Ajay Singh", "mobile_no": "9799468857", "shift": "day",
                                  "reporting_manager": "V"}])
    login_user(client, db, email="leaver-head2@example.com")
    ajay = _engineer(db, "Ajay Singh", "ajay2@example.com")
    _assign(db, ajay, plant)
    client.patch(f"/api/users/{ajay.id}/active", json={"is_active": False})
    assert _register(db, plant) == []

    # Somebody re-adds them by hand before the undo is pressed.
    fields = dict(db.get(Plant, plant.id).custom_fields)
    contacts = dict(fields["security_contacts"])
    contacts["site_engineers"] = [{"name": "Ajay Singh", "mobile_no": "9111111111",
                                  "shift": "night", "reporting_manager": "Someone",
                                  "user_id": str(ajay.id)}]
    fields["security_contacts"] = contacts
    db.get(Plant, plant.id).custom_fields = fields
    db.commit()

    refused = client.post(f"/api/users/{ajay.id}/register-entries/restore")
    assert refused.status_code == 409, refused.text
    assert "already listed" in refused.text
    # Refused BEFORE writing anything: the hand-typed row is untouched.
    assert [p["mobile_no"] for p in _register(db, plant)] == ["9111111111"]


def test_restore_is_refused_when_there_is_nothing_to_undo(client, db):
    login_user(client, db, email="leaver-head3@example.com")
    ajay = _engineer(db, "Ajay Singh", "ajay3@example.com")
    response = client.post(f"/api/users/{ajay.id}/register-entries/restore")
    assert response.status_code == 404
    assert "Nothing was changed" in response.text


def test_restore_is_refused_when_a_later_change_moved_the_register_on(client, db):
    first = _plant(db, "LVR04", [{"name": "Ajay Singh", "mobile_no": "9799468857", "shift": "day",
                                  "reporting_manager": "V"}])
    second = _plant(db, "LVR05")
    login_user(client, db, email="leaver-head4@example.com")
    ajay = _engineer(db, "Ajay Singh", "ajay4@example.com")
    _assign(db, ajay, first)

    client.patch(f"/api/users/{ajay.id}/active", json={"is_active": False})
    # Re-enabled and put on a different plant: the removal record no longer describes the register.
    client.patch(f"/api/users/{ajay.id}/active", json={"is_active": True})
    client.put(f"/api/users/{ajay.id}/access", json={
        "role": "Site Engineer", "plant_ids": [str(second.id)]})

    refused = client.post(f"/api/users/{ajay.id}/register-entries/restore")
    assert refused.status_code == 409, refused.text
    assert "changed since that removal" in refused.text
    assert "LVR05" in refused.text
    # Refused without writing: LVR04 is still clear and LVR05 still holds the newer entry.
    assert _register(db, first) == []
    assert [p["name"] for p in _register(db, second)] == ["Ajay Singh"]


def test_a_role_change_away_from_site_engineer_clears_the_register(client, db):
    plant = _plant(db, "LVR06", [{"name": "Ajay Singh", "mobile_no": "9799468857", "shift": "day",
                                  "reporting_manager": "V"}])
    login_user(client, db, email="leaver-head5@example.com")
    ajay = _engineer(db, "Ajay Singh", "ajay5@example.com")
    _assign(db, ajay, plant)

    response = client.patch(f"/api/users/{ajay.id}/role", json={"role": "Viewer"})
    assert response.status_code == 200, response.text
    assert [row["site_code"] for row in response.json()["register_changes"]["removed"]] == ["LVR06"]
    assert _register(db, plant) == []


def test_a_role_change_onto_site_engineer_lists_them_at_their_plants(client, db):
    plant = _plant(db, "LVR07")
    login_user(client, db, email="leaver-head6@example.com")
    person = User(auth_provider="supabase", external_subject="xfer:newcomer",
                  email="newcomer@example.com", display_name="New Comer", role="Viewer",
                  is_active=True)
    db.add(person)
    db.commit()
    db.refresh(person)
    db.add(UserPlantAssignment(user_id=person.id, plant_id=plant.id, assignment_role="Viewer"))
    db.commit()

    response = client.patch(f"/api/users/{person.id}/role", json={"role": "Site Engineer"})
    assert response.status_code == 200, response.text
    assert [p["name"] for p in _register(db, plant)] == ["New Comer"]


# ── Permissions on the new surface ──────────────────────────────────────────────────────────

def test_a_supervisor_and_a_site_engineer_cannot_restore_register_entries(client, db):
    plant = _plant(db, "PRM01")
    login_user(client, db, email="perm-head@example.com")
    ajay = _engineer(db, "Ajay Singh", "ajay-perm@example.com")
    _assign(db, ajay, plant)
    client.patch(f"/api/users/{ajay.id}/active", json={"is_active": False})

    for role, email in (("Supervisor", "perm-sup@example.com"),
                        ("Site Engineer", "perm-eng@example.com"),
                        ("Assignee", "perm-assignee@example.com"),
                        ("Administration", "perm-admin@example.com"),
                        ("Viewer", "perm-viewer@example.com")):
        login_user(client, db, role=role, email=email)
        response = client.post(f"/api/users/{ajay.id}/register-entries/restore")
        assert response.status_code == 403, f"{role} reached the restore endpoint: {response.text}"
    # And the register is still cleared: a refused call changed nothing.
    assert _register(db, plant) == []


def test_restore_requires_an_authenticated_bearer_token(client, db):
    plant = _plant(db, "PRM02")
    login_user(client, db, email="perm-head2@example.com")
    ajay = _engineer(db, "Ajay Singh", "ajay-csrf@example.com")
    _assign(db, ajay, plant)
    client.patch(f"/api/users/{ajay.id}/active", json={"is_active": False})

    # Same rule as every other mutation here: an ambient cookie is not enough.
    response = client.post(f"/api/users/{ajay.id}/register-entries/restore",
                           headers={"Authorization": ""})
    assert response.status_code == 403, response.text
    assert _register(db, plant) == []
