"""One site engineer, four plants.

An engineer who covers a cluster of plants is assigned all of them from Login access, and every
one of those plants is then inside their scope. Nothing caps the count at two: the assignment
table is a plain many-to-many and the access endpoint takes the whole list in one call.
"""
from __future__ import annotations

from app.core.models import Plant, User, UserPlantAssignment
from tests import conftest as test_context
from tests.conftest import login_user


def _engineer(db, email="engineer@example.com"):
    person = User(auth_provider="supabase", external_subject=f"x:{email}", email=email,
                  display_name="Cluster Engineer", role="Viewer", is_active=True)
    db.add(person); db.commit(); db.refresh(person)
    return person


def _plants(db, count):
    rows = [Plant(site_code=f"CL{i:02d}", plant_name=f"Cluster {i}") for i in range(count)]
    db.add_all(rows); db.commit()
    return rows


def test_four_plants_are_assigned_to_one_engineer_in_a_single_save(client, db):
    plants = _plants(db, 4)
    login_user(client, db, name="Head", email="head@example.com")
    person = _engineer(db)

    saved = client.put(f"/api/users/{person.id}/access", json={
        "role": "Site Engineer",
        "plant_ids": [str(plant.id) for plant in plants],
    })
    assert saved.status_code == 200, saved.text
    assert db.query(UserPlantAssignment).filter_by(user_id=person.id).count() == 4

    listing = {row["email"]: row for row in client.get("/api/users").json()}
    assert [p["site_code"] for p in listing["engineer@example.com"]["plants"]] == \
        ["CL00", "CL01", "CL02", "CL03"]


def test_the_engineers_own_session_and_plant_list_cover_every_assigned_plant(client, db):
    plants = _plants(db, 4)
    login_user(client, db, email="head@example.com")
    person = _engineer(db)
    assert client.put(f"/api/users/{person.id}/access", json={
        "role": "Site Engineer", "plant_ids": [str(plant.id) for plant in plants],
    }).status_code == 200

    db.refresh(person)
    test_context._CURRENT_USER = person

    session = client.get("/api/auth/session").json()
    assert session["plant_count"] == 4
    # The portal can only name a plant in the chip when the scope holds exactly one; with four
    # it names none, which is why the top bar draws a tab per plant instead.
    assert session["plant"] is None

    # The scoped catalog the tab strip is built from: their four plants and nothing else.
    visible = {row["site_code"] for row in client.get("/api/portal/plants").json()["plants"]}
    assert visible == {"CL00", "CL01", "CL02", "CL03"}


def test_adding_a_fifth_plant_later_keeps_the_first_four(client, db):
    plants = _plants(db, 5)
    login_user(client, db, email="head@example.com")
    person = _engineer(db)
    first_four = [str(plant.id) for plant in plants[:4]]
    assert client.put(f"/api/users/{person.id}/access", json={
        "role": "Site Engineer", "plant_ids": first_four,
    }).status_code == 200
    assert client.put(f"/api/users/{person.id}/access", json={
        "role": "Site Engineer", "plant_ids": first_four + [str(plants[4].id)],
    }).status_code == 200

    held = {str(row.plant_id) for row in db.query(UserPlantAssignment).filter_by(user_id=person.id)}
    assert held == set(first_four) | {str(plants[4].id)}
