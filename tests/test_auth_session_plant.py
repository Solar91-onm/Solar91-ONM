"""`/api/auth/session` names a unique assigned plant when one exists.

The PWA is installed on a phone and opened from the home screen, so the first thing on screen is
the dashboard with no indication of which plant it belongs to. The manifest cannot answer that --
it is one static file served to everyone -- so the session does.

The plant comes from `user_scoped_plant_ids`, the same authority every endpoint uses, so the
topbar can never show a plant the server would not also serve data for. `plants.assigned_engineer`
and the legacy supervisor display name are free text and are deliberately not consulted.
"""
from __future__ import annotations

from uuid import UUID

import pytest

from app.core.models import Plant, User, UserPlantAssignment
from tests.conftest import login_user


def _plant(db, code, name):
    row = Plant(site_code=code, plant_name=name)
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _assign(db, user, plant):
    db.add(UserPlantAssignment(user_id=user.id, plant_id=UUID(str(plant.id))))
    db.commit()


def test_a_site_engineer_session_names_their_plant(client, db):
    plant = _plant(db, "ASA01", "Asadi")
    engineer = login_user(client, db, role="Site Engineer",
                          name="Gulab", email="gulab@example.com")
    _assign(db, engineer, plant)

    body = client.get("/api/auth/session").json()
    assert body["plant"] == {
        "id": str(plant.id), "site_code": "ASA01", "plant_name": "Asadi",
    }


def test_a_portfolio_wide_role_has_no_single_plant(client, db):
    # An O&M Head sees every plant, so naming one in the topbar would be wrong, not just empty.
    _plant(db, "ASA02", "Asadi Two")
    login_user(client, db, role="O&M Head", name="Head", email="head@example.com")
    assert client.get("/api/auth/session").json()["plant"] is None


@pytest.mark.parametrize("role", ["Assignee", "Administration"])
def test_the_other_portfolio_roles_also_have_no_single_plant(client, db, role):
    _plant(db, "ASA03", "Asadi Three")
    login_user(client, db, role=role, name=role, email=f"{role.lower()}@example.com")
    assert client.get("/api/auth/session").json()["plant"] is None


def test_a_site_engineer_without_an_assignment_is_pending_not_broken(client, db):
    # Zero plants is the pending-access state: the session still succeeds and says "no plant",
    # so the portal can tell them to ask their O&M Head rather than failing to start.
    login_user(client, db, role="Site Engineer", name="New", email="new@example.com")
    response = client.get("/api/auth/session")
    assert response.status_code == 200
    assert response.json()["plant"] is None


def test_a_site_engineer_on_two_plants_is_refused_not_guessed(client, db):
    # More than one plant is a configuration error. Picking one of them would quietly show the
    # wrong plant's name on every screen, so the 403 from user_scoped_plant_ids is left to stand.
    first = _plant(db, "ASA04", "Asadi Four")
    second = _plant(db, "ASA05", "Asadi Five")
    engineer = login_user(client, db, role="Site Engineer",
                          name="Two Plants", email="two@example.com")
    _assign(db, engineer, first)
    _assign(db, engineer, second)

    assert client.get("/api/auth/session").status_code == 403


def test_the_rest_of_the_session_payload_is_unchanged(client, db):
    # `plant` is an addition; nothing that already shipped may move or disappear.
    login_user(client, db, role="O&M Head", name="Head", email="shape@example.com")
    body = client.get("/api/auth/session").json()
    assert body["authenticated"] is True
    assert body["provider"] == "clerk"
    assert set(body["user"]) == {"id", "external_id", "name", "email", "role"}
    assert body["role_model"] == ["O&M Head", "Assignee", "Administration", "Supervisor", "Site Engineer"]
    assert "plants.view" in body["permissions"]
