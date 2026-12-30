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


def _plants(db, *, engineer_name="Asha", extra=0):
    """Source (where the engineer already registers) plus a Destination, and optionally more
    plain plants for multi-plant-request tests."""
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
    extras = []
    for i in range(extra):
        plant = Plant(
            site_code=f"RELO{30 + i}",
            plant_name=f"Extra {i}",
            custom_fields={"security_contacts": {"site_engineers": [], "guards": []}},
        )
        db.add(plant)
        extras.append(plant)
    db.commit()
    if extra:
        return source, destination, *extras
    return source, destination


def test_site_engineer_can_request_access_to_a_plant(client, db):
    source, destination = _plants(db)
    engineer = login_user(client, db, role="Site Engineer", name="Asha", email="relo-eng@example.com")
    grant_assignee_plants(db, engineer.id, source.id)

    response = client.post("/api/relocation-requests", json={
        "from_site_code": source.site_code,
        "to_site_codes": [destination.site_code],
        "note": "Need access for a second site",
    })
    assert response.status_code == 201, response.text
    body = response.json()
    assert len(body) == 1
    row = body[0]
    assert row["fromSiteCode"] == source.site_code
    assert row["toSiteCode"] == destination.site_code
    assert row["status"] == "pending"
    assert row["userName"] == "Asha"
    assert row["note"] == "Need access for a second site"


def test_requesting_two_new_plants_with_one_existing_assignment_creates_separate_rows(client, db):
    source, destination, extra0 = _plants(db, extra=1)
    engineer = login_user(client, db, role="Site Engineer", name="Asha", email="relo-eng-multi@example.com")
    grant_assignee_plants(db, engineer.id, source.id)

    response = client.post("/api/relocation-requests", json={
        "from_site_code": source.site_code,
        "to_site_codes": [destination.site_code, extra0.site_code],
    })
    assert response.status_code == 201, response.text
    body = response.json()
    assert {row["toSiteCode"] for row in body} == {destination.site_code, extra0.site_code}
    assert len({row["id"] for row in body}) == 2

    head = login_user(client, db, role="O&M Head", email="relo-head-multi@example.com")
    _login_as(head)
    only_destination_confirmed = next(row for row in body if row["toSiteCode"] == destination.site_code)
    confirmed = client.post(f"/api/relocation-requests/{only_destination_confirmed['id']}/confirm")
    assert confirmed.status_code == 200, confirmed.text
    still_pending = next(row for row in body if row["toSiteCode"] == extra0.site_code)
    pending_list = client.get("/api/relocation-requests")
    assert [row["id"] for row in pending_list.json()] == [still_pending["id"]]


def test_site_engineer_cannot_request_from_a_plant_they_are_not_assigned_to(client, db):
    source, destination = _plants(db)
    login_user(client, db, role="Site Engineer", name="Asha", email="relo-eng2@example.com")
    # No grant_assignee_plants call: this engineer has no assignment at all.
    response = client.post("/api/relocation-requests", json={
        "from_site_code": source.site_code,
        "to_site_codes": [destination.site_code],
    })
    assert response.status_code == 403


def test_relocation_request_rejects_bad_input(client, db):
    source, destination, extra0, extra1, extra2 = _plants(db, extra=3)
    engineer = login_user(client, db, role="Site Engineer", name="Asha", email="relo-eng3@example.com")
    grant_assignee_plants(db, engineer.id, source.id)

    same_plant = client.post("/api/relocation-requests", json={
        "from_site_code": source.site_code, "to_site_codes": [source.site_code],
    })
    assert same_plant.status_code == 400

    unknown = client.post("/api/relocation-requests", json={
        "from_site_code": source.site_code, "to_site_codes": ["NOPE99"],
    })
    assert unknown.status_code == 404

    # Three destinations is the cap (MAX_PLANTS_PER_ACCESS_REQUEST); a fourth is refused.
    over_limit = client.post("/api/relocation-requests", json={
        "from_site_code": source.site_code,
        "to_site_codes": [destination.site_code, extra0.site_code, extra1.site_code, extra2.site_code],
    })
    assert over_limit.status_code == 422

    first = client.post("/api/relocation-requests", json={
        "from_site_code": source.site_code, "to_site_codes": [destination.site_code],
    })
    assert first.status_code == 201
    duplicate = client.post("/api/relocation-requests", json={
        "from_site_code": source.site_code, "to_site_codes": [destination.site_code],
    })
    assert duplicate.status_code == 409


def test_requesting_a_plant_already_held_is_rejected(client, db):
    source, destination = _plants(db)
    engineer = login_user(client, db, role="Site Engineer", name="Asha", email="relo-eng-already@example.com")
    grant_assignee_plants(db, engineer.id, source.id, destination.id)

    response = client.post("/api/relocation-requests", json={
        "from_site_code": source.site_code, "to_site_codes": [destination.site_code],
    })
    assert response.status_code == 400
    assert "already have access" in response.text


def test_only_a_site_engineer_can_create_a_relocation_request(client, db):
    source, destination = _plants(db)
    login_user(client, db, role="O&M Head", email="relo-head@example.com")
    response = client.post("/api/relocation-requests", json={
        "from_site_code": source.site_code, "to_site_codes": [destination.site_code],
    })
    assert response.status_code == 403


def test_only_om_head_or_assignee_can_list_or_decide_requests(client, db):
    source, destination = _plants(db)
    engineer = login_user(client, db, role="Site Engineer", name="Asha", email="relo-eng4@example.com")
    grant_assignee_plants(db, engineer.id, source.id)
    created = client.post("/api/relocation-requests", json={
        "from_site_code": source.site_code, "to_site_codes": [destination.site_code],
    }).json()[0]

    # The Site Engineer who raised it cannot review the queue or act on their own request.
    assert client.get("/api/relocation-requests").status_code == 403
    assert client.post(f"/api/relocation-requests/{created['id']}/confirm").status_code == 403
    assert client.post(f"/api/relocation-requests/{created['id']}/reject", json={}).status_code == 403

    login_user(client, db, role="Administration", email="relo-admin@example.com")
    assert client.get("/api/relocation-requests").status_code == 403


def test_site_engineer_can_request_two_new_plants_even_when_they_already_have_one(client, db):
    source, destination, extra0 = _plants(db, extra=1)
    engineer = login_user(client, db, role="Site Engineer", name="Asha", email="relo-eng-cap@example.com")
    grant_assignee_plants(db, engineer.id, source.id)

    response = client.post("/api/relocation-requests", json={
        "from_site_code": source.site_code, "to_site_codes": [destination.site_code, extra0.site_code],
    })
    assert response.status_code == 201, response.text
    assert {row["toSiteCode"] for row in response.json()} == {destination.site_code, extra0.site_code}


def test_a_site_engineer_can_request_one_additional_plant(client, db):
    source, destination = _plants(db)
    engineer = login_user(client, db, role="Site Engineer", name="Asha", email="relo-eng-cap2@example.com")
    grant_assignee_plants(db, engineer.id, source.id)

    response = client.post("/api/relocation-requests", json={
        "from_site_code": source.site_code, "to_site_codes": [destination.site_code],
    })
    assert response.status_code == 201, response.text


def test_a_site_engineer_already_assigned_to_multiple_plants_can_request_two_more(client, db):
    source, destination, extra0, extra1 = _plants(db, extra=2)
    engineer = login_user(client, db, role="Site Engineer", name="Asha", email="relo-eng-cap3@example.com")
    grant_assignee_plants(db, engineer.id, source.id, destination.id)

    response = client.post("/api/relocation-requests", json={
        "from_site_code": source.site_code, "to_site_codes": [extra0.site_code, extra1.site_code],
    })
    assert response.status_code == 201, response.text
    assert len(response.json()) == 2


def test_a_site_engineer_can_request_three_new_plants_in_one_request(client, db):
    """A Site Engineer covering several nearby sites asks once. Each plant becomes its own
    reviewable row, so an O&M Head can approve some and reject others."""
    source, destination, extra0, extra1 = _plants(db, extra=2)
    engineer = login_user(client, db, role="Site Engineer", name="Asha", email="relo-eng-three@example.com")
    grant_assignee_plants(db, engineer.id, source.id)

    response = client.post("/api/relocation-requests", json={
        "from_site_code": source.site_code,
        "to_site_codes": [destination.site_code, extra0.site_code, extra1.site_code],
    })
    assert response.status_code == 201, response.text
    rows = response.json()
    assert len(rows) == 3
    assert {row["toSiteCode"] for row in rows} == {
        destination.site_code, extra0.site_code, extra1.site_code}
    assert {row["fromSiteCode"] for row in rows} == {source.site_code}
    assert {row["requestKind"] for row in rows} == {"add"}


def test_confirming_one_of_three_requested_plants_leaves_the_others_pending(client, db):
    """Each plant is decided on its own, and the engineer keeps the plant they are already on."""
    source, destination, extra0, extra1 = _plants(db, extra=2)
    head = login_user(client, db, role="O&M Head", email="relo-head-three@example.com")
    engineer = login_user(client, db, role="Site Engineer", name="Asha", email="relo-eng-three2@example.com")
    grant_assignee_plants(db, engineer.id, source.id)
    created = client.post("/api/relocation-requests", json={
        "from_site_code": source.site_code,
        "to_site_codes": [destination.site_code, extra0.site_code, extra1.site_code],
    }).json()

    _login_as(head)
    first = next(row for row in created if row["toSiteCode"] == destination.site_code)
    assert client.post(f"/api/relocation-requests/{first['id']}/confirm").status_code == 200
    still_pending = {row["toSiteCode"] for row in client.get("/api/relocation-requests").json()}
    assert still_pending == {extra0.site_code, extra1.site_code}

    # The current plant is kept, and only the approved one was added.
    assert _assigned_plant_ids(db, engineer.id) == {source.id, destination.id}

    # Approving the remaining two adds them without ever touching the source.
    for row in created:
        if row["toSiteCode"] != destination.site_code:
            assert client.post(f"/api/relocation-requests/{row['id']}/confirm").status_code == 200
    assert _assigned_plant_ids(db, engineer.id) == {
        source.id, destination.id, extra0.id, extra1.id}


def test_om_head_confirms_and_access_is_added_without_removing_the_source_plant(client, db):
    source, destination = _plants(db, engineer_name="Asha")
    head = login_user(client, db, role="O&M Head", email="relo-head2@example.com")
    engineer = login_user(client, db, role="Site Engineer", name="Asha", email="relo-eng5@example.com")
    grant_assignee_plants(db, engineer.id, source.id)
    created = client.post("/api/relocation-requests", json={
        "from_site_code": source.site_code, "to_site_codes": [destination.site_code],
    }).json()[0]

    _login_as(head)
    pending = client.get("/api/relocation-requests")
    assert pending.status_code == 200
    assert [row["id"] for row in pending.json()] == [created["id"]]

    confirmed = client.post(f"/api/relocation-requests/{created['id']}/confirm")
    assert confirmed.status_code == 200, confirmed.text
    body = confirmed.json()
    assert body["status"] == "confirmed"
    assert body["decidedByName"]
    assert "added" in body["decisionNote"]

    # The source register entry is untouched: this is additive, never a move.
    from_plant = _by_code(client, source.site_code)
    to_plant = _by_code(client, destination.site_code)
    assert [p["name"] for p in from_plant["custom_fields"]["security_contacts"]["site_engineers"]] == ["Asha"]
    assert [p["name"] for p in to_plant["custom_fields"]["security_contacts"]["site_engineers"]] == ["Asha"]

    # The account now has BOTH plants -- nothing was taken away.
    assert _assigned_plant_ids(db, engineer.id) == {source.id, destination.id}

    # A decided request can no longer be acted on again.
    assert client.post(f"/api/relocation-requests/{created['id']}/confirm").status_code == 400


def test_confirming_an_already_listed_name_at_the_destination_does_not_duplicate_it(client, db):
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
        "from_site_code": source.site_code, "to_site_codes": [destination.site_code],
    }).json()[0]

    _login_as(head)
    confirmed = client.post(f"/api/relocation-requests/{created['id']}/confirm")
    assert confirmed.status_code == 200, confirmed.text
    assert "already listed" in confirmed.json()["decisionNote"]

    # The row that was already there keeps the details someone had filled in; no empty duplicate
    # is appended beside it.
    arrived = _by_code(client, destination.site_code)["custom_fields"]["security_contacts"]["site_engineers"]
    assert [p["name"] for p in arrived] == ["Asha"]
    assert arrived[0]["mobile_no"] == "9998887776"

    # The source plant keeps the person who was already on it -- and gains Asha, because she
    # holds access to it and the register had not caught up. Reconciling against the whole access
    # set, rather than only the plant this request names, is what stops the register drifting;
    # it is the same self-healing pass the "Fix register" control runs.
    from_plant = _by_code(client, source.site_code)
    listed_at_source = from_plant["custom_fields"]["security_contacts"]["site_engineers"]
    assert sorted(p["name"] for p in listed_at_source) == ["Asha", "Someone Else"]
    assert _assigned_plant_ids(db, engineer.id) == {source.id, destination.id}


def test_confirming_matches_an_existing_entry_with_different_spacing_or_case(client, db):
    """The register is typed by hand, so letter case, double spaces and the dot after an initial
    are noise rather than a different person -- the destination keeps its one existing row."""
    source, destination = _plants(db)
    destination.custom_fields = {
        "security_contacts": {
            "site_engineers": [{"name": "pranjal  r. DAVE ", "mobile_no": "", "shift": "day", "reporting_manager": ""}],
            "guards": [],
        }
    }
    db.add(destination)
    db.commit()
    head = login_user(client, db, role="O&M Head", email="relo-head-spacing@example.com")
    engineer = login_user(client, db, role="Site Engineer", name="Pranjal R Dave",
                          email="relo-eng-spacing@example.com")
    grant_assignee_plants(db, engineer.id, source.id)
    created = client.post("/api/relocation-requests", json={
        "from_site_code": source.site_code, "to_site_codes": [destination.site_code],
    }).json()[0]

    _login_as(head)
    confirmed = client.post(f"/api/relocation-requests/{created['id']}/confirm")
    assert confirmed.status_code == 200, confirmed.text
    assert "already listed" in confirmed.json()["decisionNote"]

    arrived = _by_code(client, destination.site_code)["custom_fields"]["security_contacts"]["site_engineers"]
    # Stored as it was typed; no second row for the same person under different spacing.
    assert [p["name"] for p in arrived] == ["pranjal  r. DAVE"]


def test_a_middle_name_is_not_treated_as_the_same_person(client, db):
    """"Asha Patel" is not "Asha": matching past a name the register does not hold could silently
    skip adding a genuinely new person, so this adds a second, distinct row instead of guessing."""
    source, destination = _plants(db)
    destination.custom_fields = {
        "security_contacts": {
            "site_engineers": [{"name": "Asha Patel", "mobile_no": "", "shift": "day", "reporting_manager": ""}],
            "guards": [],
        }
    }
    db.add(destination)
    db.commit()
    head = login_user(client, db, role="O&M Head", email="relo-head-middle@example.com")
    engineer = login_user(client, db, role="Site Engineer", name="Asha", email="relo-eng-middle@example.com")
    grant_assignee_plants(db, engineer.id, source.id)
    created = client.post("/api/relocation-requests", json={
        "from_site_code": source.site_code, "to_site_codes": [destination.site_code],
    }).json()[0]

    _login_as(head)
    confirmed = client.post(f"/api/relocation-requests/{created['id']}/confirm")
    assert confirmed.status_code == 200, confirmed.text
    assert "added" in confirmed.json()["decisionNote"]
    arrived = _by_code(client, destination.site_code)["custom_fields"]["security_contacts"]["site_engineers"]
    assert sorted(p["name"] for p in arrived) == ["Asha", "Asha Patel"]


def test_confirming_adds_the_requester_to_an_empty_destination_register(client, db):
    source, destination = _plants(db)
    head = login_user(client, db, role="O&M Head", email="relo-head-empty@example.com")
    engineer = login_user(client, db, role="Site Engineer", name="Asha", email="relo-eng-empty@example.com")
    grant_assignee_plants(db, engineer.id, source.id)
    created = client.post("/api/relocation-requests", json={
        "from_site_code": source.site_code, "to_site_codes": [destination.site_code],
    }).json()[0]

    _login_as(head)
    confirmed = client.post(f"/api/relocation-requests/{created['id']}/confirm")
    assert confirmed.status_code == 200, confirmed.text
    assert "added" in confirmed.json()["decisionNote"]
    arrived = _by_code(client, destination.site_code)["custom_fields"]["security_contacts"]["site_engineers"]
    assert [p["name"] for p in arrived] == ["Asha"]
    assert _assigned_plant_ids(db, engineer.id) == {source.id, destination.id}


def test_assignee_can_reject_with_a_note(client, db):
    source, destination = _plants(db)
    assignee = login_user(client, db, role="Assignee", email="relo-assignee@example.com")
    engineer = login_user(client, db, role="Site Engineer", name="Asha", email="relo-eng7@example.com")
    grant_assignee_plants(db, engineer.id, source.id)
    created = client.post("/api/relocation-requests", json={
        "from_site_code": source.site_code, "to_site_codes": [destination.site_code],
    }).json()[0]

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


def test_confirming_does_not_duplicate_an_assignment_granted_by_other_means_meanwhile(client, db):
    """If the account was given the destination through some other route (e.g. a manual Access
    edit) while the request was still pending, confirming must not try to insert a second
    ``user_plant_assignments`` row for the same pair -- the composite primary key would reject
    that outright."""
    source, destination = _plants(db)
    head = login_user(client, db, role="O&M Head", email="relo-head4@example.com")
    engineer = login_user(client, db, role="Site Engineer", name="Asha", email="relo-eng8@example.com")
    grant_assignee_plants(db, engineer.id, source.id)
    created = client.post("/api/relocation-requests", json={
        "from_site_code": source.site_code, "to_site_codes": [destination.site_code],
    }).json()[0]

    # Granted through another route while the request sat pending.
    grant_assignee_plants(db, engineer.id, destination.id)

    _login_as(head)
    confirmed = client.post(f"/api/relocation-requests/{created['id']}/confirm")
    assert confirmed.status_code == 200, confirmed.text
    assert _assigned_plant_ids(db, engineer.id) == {source.id, destination.id}


def test_plant_options_lists_every_plant_for_any_signed_in_role(client, db):
    """The destination dropdown needs the whole portfolio, not just the plants a Site Engineer's
    account can already see -- that is exactly the one plant they are trying to add to."""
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


def test_raising_a_request_notifies_every_reviewer_at_once(client, db):
    """Nothing was sent before this: a reviewer learned of a request only by opening the Site
    Engineer and Security page and looking. Both roles that may decide one are told, each
    request gets its own notification, and the requester is not told about their own ask."""
    from app.core.models import Notification

    source, destination, extra0 = _plants(db, extra=1)
    head = login_user(client, db, role="O&M Head", email="relo-notify-head@example.com")
    assignee = login_user(client, db, role="Assignee", email="relo-notify-assignee@example.com")
    engineer = login_user(client, db, role="Site Engineer", name="Asha",
                          email="relo-notify-eng@example.com")
    grant_assignee_plants(db, engineer.id, source.id)

    created = client.post("/api/relocation-requests", json={
        "from_site_code": source.site_code,
        "to_site_codes": [destination.site_code, extra0.site_code],
        "note": "Covering both sites this month",
    })
    assert created.status_code == 201, created.text

    rows = list(db.scalars(
        select(Notification).where(Notification.event_type == "plant_access_requested")
    ))
    # Two requests x two reviewers, and nothing for the engineer who raised them.
    assert len(rows) == 4
    assert {row.user_id for row in rows} == {head.id, assignee.id}
    assert engineer.id not in {row.user_id for row in rows}
    assert {row.target_id for row in rows} == {row["id"] for row in created.json()}
    assert all(row.target_type == "relocation_request" for row in rows)
    for row in rows:
        assert "Asha needs access to" in row.title
        assert "Covering both sites this month" in (row.message or "")


def test_a_move_notifies_reviewers_that_the_old_plant_is_given_up(client, db):
    """A transfer and an added-access request are decided differently, so the two must never
    read alike in the notification either."""
    from app.core.models import Notification

    source, destination = _plants(db)
    head = login_user(client, db, role="O&M Head", email="relo-notify-head2@example.com")
    engineer = login_user(client, db, role="Site Engineer", name="Asha",
                          email="relo-notify-eng2@example.com")
    grant_assignee_plants(db, engineer.id, source.id)

    created = client.post("/api/relocation-requests", json={
        "from_site_code": source.site_code,
        "to_site_codes": [destination.site_code],
        "request_kind": "transfer",
    })
    assert created.status_code == 201, created.text

    row = db.scalar(select(Notification).where(
        Notification.event_type == "plant_access_requested", Notification.user_id == head.id))
    assert row is not None
    assert row.title == f"Asha has moved to {destination.site_code}"
    assert "withdraws access at every plant they hold today" in row.message
    assert f"starting with {source.site_code}" in row.message


def test_a_move_withdraws_every_plant_the_engineer_held(client, db):
    """Somebody who has moved has left all of their old sites.

    A transfer used to give up only the plant named in ``from_site_code``, so an engineer
    covering three sites who moved kept access to the other two -- plants they no longer visit.
    The request still records where they moved FROM; it no longer limits what is withdrawn.
    """
    source, destination, second, third = _plants(db, extra=2)
    head = login_user(client, db, role="O&M Head", email="relo-move-head@example.com")
    engineer = login_user(client, db, role="Site Engineer", name="Asha",
                          email="relo-move-eng@example.com")
    grant_assignee_plants(db, engineer.id, source.id, second.id, third.id)
    assert _assigned_plant_ids(db, engineer.id) == {source.id, second.id, third.id}

    created = client.post("/api/relocation-requests", json={
        "from_site_code": source.site_code,
        "to_site_codes": [destination.site_code],
        "request_kind": "transfer",
    }).json()[0]

    _login_as(head)
    confirmed = client.post(f"/api/relocation-requests/{created['id']}/confirm")
    assert confirmed.status_code == 200, confirmed.text
    # Only the plant they moved to is left.
    assert _assigned_plant_ids(db, engineer.id) == {destination.id}
    # The note names every plant given up, not just the one the request was raised from.
    note = confirmed.json()["decisionNote"]
    for code in (source.site_code, second.site_code, third.site_code):
        assert code in note
    # The register follows: they are listed at the new plant and nowhere else.
    for code, expected in ((destination.site_code, ["Asha"]), (source.site_code, []),
                           (second.site_code, []), (third.site_code, [])):
        plant = _by_code(client, code)
        listed = [p["name"] for p in plant["custom_fields"]["security_contacts"]["site_engineers"]]
        assert listed == expected, f"{code} should list {expected}, got {listed}"


def test_a_move_keeps_a_destination_granted_while_the_request_waited(client, db):
    """The plant being moved TO is never in the set being given up.

    Creation refuses a destination the engineer already holds, so this can only arise the way
    it does in practice: the account was granted the destination through some other route while
    the request sat pending. Withdrawing it and re-granting it in the same confirmation would
    churn the register for nothing -- and a bug that dropped it would leave them with no plant
    at all.
    """
    source, destination, second = _plants(db, extra=1)
    head = login_user(client, db, role="O&M Head", email="relo-move-head2@example.com")
    engineer = login_user(client, db, role="Site Engineer", name="Asha",
                          email="relo-move-eng2@example.com")
    grant_assignee_plants(db, engineer.id, source.id, second.id)
    created = client.post("/api/relocation-requests", json={
        "from_site_code": source.site_code,
        "to_site_codes": [destination.site_code],
        "request_kind": "transfer",
    }).json()[0]

    # Granted through another route while the request was pending.
    grant_assignee_plants(db, engineer.id, destination.id)

    _login_as(head)
    confirmed = client.post(f"/api/relocation-requests/{created['id']}/confirm")
    assert confirmed.status_code == 200, confirmed.text
    assert _assigned_plant_ids(db, engineer.id) == {destination.id}
    note = confirmed.json()["decisionNote"]
    assert source.site_code in note and second.site_code in note
    assert f"withdrawn" in note


def test_asking_for_another_plant_still_keeps_every_plant_they_hold(client, db):
    """Only a MOVE withdraws. "I need access to another plant too" is unchanged: a three-plant
    engineer who asks for a fourth ends up with four."""
    source, destination, second, third = _plants(db, extra=2)
    head = login_user(client, db, role="O&M Head", email="relo-add-head@example.com")
    engineer = login_user(client, db, role="Site Engineer", name="Asha",
                          email="relo-add-eng@example.com")
    grant_assignee_plants(db, engineer.id, source.id, second.id, third.id)
    created = client.post("/api/relocation-requests", json={
        "from_site_code": source.site_code,
        "to_site_codes": [destination.site_code],
    }).json()[0]

    _login_as(head)
    assert client.post(f"/api/relocation-requests/{created['id']}/confirm").status_code == 200
    assert _assigned_plant_ids(db, engineer.id) == {source.id, second.id, third.id, destination.id}
