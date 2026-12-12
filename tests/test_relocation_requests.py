from __future__ import annotations

from sqlalchemy import select

import tests.conftest as conftest
from app.core.models import Plant, UserPlantAssignment
from tests.conftest import grant_assignee_plants, login_user


def _login_as(user):
    """Switch the request identity back to an already-created user, without inserting a
    duplicate row (login_user always inserts, so it can't be called twice for the same person)."""
    conftest._CURRENT_USER = user


def _by_code(client, site_code):
    rows = client.get("/api/plants").json()
    return next(row for row in rows if row["site_code"] == site_code)


def _assigned_plant_ids(db, user_id):
    return set(db.scalars(
        select(UserPlantAssignment.plant_id).where(UserPlantAssignment.user_id == user_id)
    ))


def _plants(db, *, engineer_name="Asha"):
    source = Plant(
        site_code="RELO01",
        plant_name="Source",
        custom_fields={
            "security_contacts": {
                "site_engineers": [{"name": engineer_name, "mobile_no": "9876543210", "shift": "day"}],
                "guards": [],
            },
        },
    )
    destination = Plant(
        site_code="RELO02",
        plant_name="Destination",
        custom_fields={"security_contacts": {"site_engineers": [], "guards": []}},
    )
    db.add_all([source, destination])
    db.commit()
    return source, destination


def test_site_engineer_can_request_a_move_from_their_own_plant(client, db):
    source, destination = _plants(db)
    engineer = login_user(client, db, role="Site Engineer", name="Asha", email="relo-eng@example.com")
    grant_assignee_plants(db, engineer.id, source.id)

    response = client.post("/api/relocation-requests", json={
        "from_site_code": source.site_code,
        "to_site_code": destination.site_code,
        "note": "Transferring next week",
    })
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["fromSiteCode"] == source.site_code
    assert body["toSiteCode"] == destination.site_code
    assert body["status"] == "pending"
    assert body["userName"] == "Asha"
    assert body["note"] == "Transferring next week"


def test_site_engineer_cannot_request_a_move_from_a_plant_they_are_not_assigned_to(client, db):
    source, destination = _plants(db)
    login_user(client, db, role="Site Engineer", name="Asha", email="relo-eng2@example.com")
    # No grant_assignee_plants call: this engineer has no assignment at all.
    response = client.post("/api/relocation-requests", json={
        "from_site_code": source.site_code,
        "to_site_code": destination.site_code,
    })
    assert response.status_code == 403, response.text


def test_relocation_request_rejects_bad_input(client, db):
    source, destination = _plants(db)
    engineer = login_user(client, db, role="Site Engineer", name="Asha", email="relo-eng3@example.com")
    grant_assignee_plants(db, engineer.id, source.id)

    same_plant = client.post("/api/relocation-requests", json={
        "from_site_code": source.site_code, "to_site_code": source.site_code,
    })
    assert same_plant.status_code == 400

    unknown = client.post("/api/relocation-requests", json={
        "from_site_code": source.site_code, "to_site_code": "NOPE99",
    })
    assert unknown.status_code == 404

    first = client.post("/api/relocation-requests", json={
        "from_site_code": source.site_code, "to_site_code": destination.site_code,
    })
    assert first.status_code == 201
    duplicate = client.post("/api/relocation-requests", json={
        "from_site_code": source.site_code, "to_site_code": destination.site_code,
    })
    assert duplicate.status_code == 409


def test_only_a_site_engineer_can_create_a_relocation_request(client, db):
    source, destination = _plants(db)
    login_user(client, db, role="O&M Head", email="relo-head@example.com")
    response = client.post("/api/relocation-requests", json={
        "from_site_code": source.site_code, "to_site_code": destination.site_code,
    })
    assert response.status_code == 403


def test_only_om_head_or_assignee_can_list_or_decide_requests(client, db):
    source, destination = _plants(db)
    engineer = login_user(client, db, role="Site Engineer", name="Asha", email="relo-eng4@example.com")
    grant_assignee_plants(db, engineer.id, source.id)
    created = client.post("/api/relocation-requests", json={
        "from_site_code": source.site_code, "to_site_code": destination.site_code,
    }).json()

    # The Site Engineer who raised it cannot review the queue or act on their own request.
    assert client.get("/api/relocation-requests").status_code == 403
    assert client.post(f"/api/relocation-requests/{created['id']}/confirm").status_code == 403
    assert client.post(f"/api/relocation-requests/{created['id']}/reject", json={}).status_code == 403

    login_user(client, db, role="Administration", email="relo-admin@example.com")
    assert client.get("/api/relocation-requests").status_code == 403


def test_om_head_confirms_and_the_register_entry_moves_with_it(client, db):
    source, destination = _plants(db, engineer_name="Asha")
    head = login_user(client, db, role="O&M Head", email="relo-head2@example.com")
    engineer = login_user(client, db, role="Site Engineer", name="Asha", email="relo-eng5@example.com")
    grant_assignee_plants(db, engineer.id, source.id)
    created = client.post("/api/relocation-requests", json={
        "from_site_code": source.site_code, "to_site_code": destination.site_code,
    }).json()

    _login_as(head)
    pending = client.get("/api/relocation-requests")
    assert pending.status_code == 200
    assert [row["id"] for row in pending.json()] == [created["id"]]

    confirmed = client.post(f"/api/relocation-requests/{created['id']}/confirm")
    assert confirmed.status_code == 200, confirmed.text
    body = confirmed.json()
    assert body["status"] == "confirmed"
    assert body["decisionNote"] is None
    assert body["decidedByName"]

    # The register itself moved: Asha is off the source plant and on the destination plant.
    from_plant = _by_code(client, source.site_code)
    to_plant = _by_code(client, destination.site_code)
    assert from_plant["custom_fields"]["security_contacts"]["site_engineers"] == []
    assert [p["name"] for p in to_plant["custom_fields"]["security_contacts"]["site_engineers"]] == ["Asha"]

    # The account's own plant access moved too -- what used to be a manual Login access edit.
    assert _assigned_plant_ids(db, engineer.id) == {destination.id}

    # A decided request can no longer be acted on again.
    assert client.post(f"/api/relocation-requests/{created['id']}/confirm").status_code == 400


def test_confirming_without_a_matching_register_entry_still_confirms_but_explains_why(client, db):
    source, destination = _plants(db, engineer_name="Someone Else")
    head = login_user(client, db, role="O&M Head", email="relo-head3@example.com")
    engineer = login_user(client, db, role="Site Engineer", name="Asha", email="relo-eng6@example.com")
    grant_assignee_plants(db, engineer.id, source.id)
    created = client.post("/api/relocation-requests", json={
        "from_site_code": source.site_code, "to_site_code": destination.site_code,
    }).json()

    _login_as(head)
    confirmed = client.post(f"/api/relocation-requests/{created['id']}/confirm")
    assert confirmed.status_code == 200, confirmed.text
    body = confirmed.json()
    assert body["status"] == "confirmed"
    assert "Asha" in body["decisionNote"]
    # The note names who the register does hold there, so the reviewer can see at a glance
    # whether this is a different spelling of the same person or a genuinely missing entry.
    assert "Someone Else" in body["decisionNote"]

    # The old plant keeps its entry -- nothing there matched, so nothing there is removed...
    from_plant = _by_code(client, source.site_code)
    assert [p["name"] for p in from_plant["custom_fields"]["security_contacts"]["site_engineers"]] == ["Someone Else"]

    # ...but the engineer is at the destination now, so the register there says so without
    # anyone having to add the row by hand. The details it cannot know are left empty.
    arrived = _by_code(client, destination.site_code)["custom_fields"]["security_contacts"]["site_engineers"]
    assert [p["name"] for p in arrived] == ["Asha"]
    assert arrived[0]["mobile_no"] == "" and arrived[0]["reporting_manager"] == ""

    # ...but the account's own plant access still moves: that is a fact about the account, not
    # about whether the directory happened to list this engineer by name.
    assert _assigned_plant_ids(db, engineer.id) == {destination.id}


def test_assignee_can_reject_with_a_note(client, db):
    source, destination = _plants(db)
    assignee = login_user(client, db, role="Assignee", email="relo-assignee@example.com")
    engineer = login_user(client, db, role="Site Engineer", name="Asha", email="relo-eng7@example.com")
    grant_assignee_plants(db, engineer.id, source.id)
    created = client.post("/api/relocation-requests", json={
        "from_site_code": source.site_code, "to_site_code": destination.site_code,
    }).json()

    _login_as(assignee)
    rejected = client.post(
        f"/api/relocation-requests/{created['id']}/reject",
        json={"note": "Not approved yet"},
    )
    assert rejected.status_code == 200, rejected.text
    body = rejected.json()
    assert body["status"] == "rejected"
    assert body["decisionNote"] == "Not approved yet"

    # Rejecting never touches the register, or the account's plant access.
    from_plant = _by_code(client, source.site_code)
    assert [p["name"] for p in from_plant["custom_fields"]["security_contacts"]["site_engineers"]] == ["Asha"]
    assert _assigned_plant_ids(db, engineer.id) == {source.id}


def test_confirming_does_not_duplicate_an_assignment_already_at_the_destination(client, db):
    """An engineer already granted both plants (e.g. covering two sites) keeps a single row for
    the destination -- the composite primary key would reject a second insert outright."""
    source, destination = _plants(db)
    head = login_user(client, db, role="O&M Head", email="relo-head4@example.com")
    engineer = login_user(client, db, role="Site Engineer", name="Asha", email="relo-eng8@example.com")
    grant_assignee_plants(db, engineer.id, source.id, destination.id)
    created = client.post("/api/relocation-requests", json={
        "from_site_code": source.site_code, "to_site_code": destination.site_code,
    }).json()

    _login_as(head)
    confirmed = client.post(f"/api/relocation-requests/{created['id']}/confirm")
    assert confirmed.status_code == 200, confirmed.text
    assert _assigned_plant_ids(db, engineer.id) == {destination.id}


def test_plant_options_lists_every_plant_for_any_signed_in_role(client, db):
    """The destination dropdown needs the whole portfolio, not just the plants a Site Engineer's
    account can already see -- that is exactly the one plant they are trying to leave."""
    source, destination = _plants(db)
    engineer = login_user(client, db, role="Site Engineer", name="Asha", email="relo-eng9@example.com")
    grant_assignee_plants(db, engineer.id, source.id)

    response = client.get("/api/relocation-requests/plant-options")
    assert response.status_code == 200, response.text
    codes = {row["site_code"] for row in response.json()}
    assert {source.site_code, destination.site_code} <= codes
    # Each row names the plant, not just the code, so the dropdown can show a readable label.
    assert any(row["site_code"] == destination.site_code and row["plant_name"] == "Destination"
               for row in response.json())


def test_a_register_name_typed_with_different_spacing_or_an_initials_dot_still_matches(client, db):
    """The register is typed by hand, so letter case, double spaces and the dot after an initial
    are noise rather than a different person; the entry still travels with the confirmation."""
    source, destination = _plants(db, engineer_name="pranjal  r. DAVE ")
    head = login_user(client, db, role="O&M Head", email="relo-head-spacing@example.com")
    engineer = login_user(client, db, role="Site Engineer", name="Pranjal R Dave",
                          email="relo-eng-spacing@example.com")
    grant_assignee_plants(db, engineer.id, source.id)
    created = client.post("/api/relocation-requests", json={
        "from_site_code": source.site_code, "to_site_code": destination.site_code,
    }).json()

    _login_as(head)
    confirmed = client.post(f"/api/relocation-requests/{created['id']}/confirm")
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["decisionNote"] is None

    assert [p["name"] for p in _by_code(client, source.site_code)["custom_fields"]["security_contacts"]["site_engineers"]] == []
    arrived = _by_code(client, destination.site_code)["custom_fields"]["security_contacts"]["site_engineers"]
    # Stored as it was typed (the API trims the ends); it is the same entry, moved.
    assert [p["name"] for p in arrived] == ["pranjal  r. DAVE"]


def test_a_middle_name_is_not_treated_as_noise(client, db):
    """"Asha Patel" is not "Asha": matching past a name the register does not hold could carry
    someone else's entry to another plant, so this reports no match instead of guessing."""
    source, destination = _plants(db, engineer_name="Asha Patel")
    head = login_user(client, db, role="O&M Head", email="relo-head-middle@example.com")
    engineer = login_user(client, db, role="Site Engineer", name="Asha", email="relo-eng-middle@example.com")
    grant_assignee_plants(db, engineer.id, source.id)
    created = client.post("/api/relocation-requests", json={
        "from_site_code": source.site_code, "to_site_code": destination.site_code,
    }).json()

    _login_as(head)
    confirmed = client.post(f"/api/relocation-requests/{created['id']}/confirm")
    assert confirmed.status_code == 200, confirmed.text
    assert "Asha Patel" in confirmed.json()["decisionNote"]
    assert [p["name"] for p in _by_code(client, source.site_code)["custom_fields"]["security_contacts"]["site_engineers"]] == ["Asha Patel"]


def test_an_empty_source_register_still_lists_the_engineer_at_the_destination(client, db):
    source, destination = _plants(db)
    source.custom_fields = {"security_contacts": {"site_engineers": [], "guards": []}}
    db.add(source)
    db.commit()
    head = login_user(client, db, role="O&M Head", email="relo-head-empty@example.com")
    engineer = login_user(client, db, role="Site Engineer", name="Asha", email="relo-eng-empty@example.com")
    grant_assignee_plants(db, engineer.id, source.id)
    created = client.post("/api/relocation-requests", json={
        "from_site_code": source.site_code, "to_site_code": destination.site_code,
    }).json()

    _login_as(head)
    confirmed = client.post(f"/api/relocation-requests/{created['id']}/confirm")
    assert confirmed.status_code == 200, confirmed.text
    note = confirmed.json()["decisionNote"]
    assert "no Site Engineer listed at all" in note
    arrived = _by_code(client, destination.site_code)["custom_fields"]["security_contacts"]["site_engineers"]
    assert [p["name"] for p in arrived] == ["Asha"]
    # Access still moves, whatever the register does or does not hold.
    assert _assigned_plant_ids(db, engineer.id) == {destination.id}


def test_an_engineer_already_listed_at_the_destination_is_not_added_twice(client, db):
    source, destination = _plants(db, engineer_name="Someone Else")
    destination.custom_fields = {
        "security_contacts": {
            "site_engineers": [{"name": "Asha", "mobile_no": "9998887776", "shift": "day",
                                "reporting_manager": "R. Mehta"}],
            "guards": [],
        }
    }
    db.add(destination)
    db.commit()
    head = login_user(client, db, role="O&M Head", email="relo-head-dup@example.com")
    engineer = login_user(client, db, role="Site Engineer", name="Asha", email="relo-eng-dup@example.com")
    grant_assignee_plants(db, engineer.id, source.id)
    created = client.post("/api/relocation-requests", json={
        "from_site_code": source.site_code, "to_site_code": destination.site_code,
    }).json()

    _login_as(head)
    confirmed = client.post(f"/api/relocation-requests/{created['id']}/confirm")
    assert confirmed.status_code == 200, confirmed.text
    assert "already listed" in confirmed.json()["decisionNote"]

    # The row that was already there keeps the details someone had filled in; no empty duplicate
    # is appended beside it.
    arrived = _by_code(client, destination.site_code)["custom_fields"]["security_contacts"]["site_engineers"]
    assert [p["name"] for p in arrived] == ["Asha"]
    assert arrived[0]["mobile_no"] == "9998887776"