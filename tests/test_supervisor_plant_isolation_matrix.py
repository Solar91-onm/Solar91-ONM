"""The Supervisor / Site Engineer access matrix, checked on records as well as on lists.

    Plant A - Supervisor A, Site Engineers A1 A2 A3
    Plant B - Supervisor A, Site Engineers B1 B2
    Plant C - Supervisor B, Site Engineer  C1

A list endpoint that filters correctly is not proof of isolation: the record routes take an
id straight from the URL, so each one is asked here for a plant the caller is not assigned
to. Withdrawing an assignment must also take the access away on the next request.
"""
from __future__ import annotations

import uuid

from sqlalchemy import select

from app.core.models import Issue, Plant, SitePhoto, User, UserPlantAssignment
from app.core.security import user_scoped_plant_ids
from tests import conftest
from tests.conftest import login_user


def _plant(db, code: str) -> Plant:
    row = Plant(site_code=code, plant_name="Matrix " + code)
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _person(db, email: str, role: str) -> User:
    row = User(auth_provider="supabase", external_subject="matrix:" + role + ":" + email,
               email=email, display_name=email.split("@")[0], role=role, is_active=True)
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _act_as(db, person: User) -> None:
    conftest._CURRENT_USER = db.get(User, person.id)


def _issue(db, plant: Plant, ticket: str) -> Issue:
    row = Issue(ticket_no=ticket, plant_id=plant.id, description=ticket + " description",
                severity="Medium", status="Open", vertical="Inverter")
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _photo(db, plant: Plant, uploader: User) -> SitePhoto:
    row = SitePhoto(id=uuid.uuid4(), plant_id=plant.id, uploaded_by=uploader.id,
                    uploader_name=uploader.display_name, category="issue", description="Evidence",
                    storage_path="site-photos/" + str(plant.id) + "/x.webp",
                    thumbnail_path="site-photo-thumbnails/" + str(plant.id) + "/x.webp",
                    file_name="x.webp", content_type="image/webp", size_bytes=10, thumbnail_size_bytes=5)
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _matrix(client, db):
    head = login_user(client, db, role="O&M Head", name="Matrix Head",
                      email="matrix-head@example.com")
    plant_a, plant_b, plant_c = _plant(db, "MTXA"), _plant(db, "MTXB"), _plant(db, "MTXC")
    supervisor_a = _person(db, "matrix-sup-a@example.com", "Supervisor")
    supervisor_b = _person(db, "matrix-sup-b@example.com", "Supervisor")
    engineers = {
        name: _person(db, "matrix-" + name.lower() + "@example.com", "Site Engineer")
        for name in ("A1", "A2", "A3", "B1", "B2", "C1")
    }
    plant_a.supervisor_user_id = supervisor_a.id
    plant_b.supervisor_user_id = supervisor_a.id
    plant_c.supervisor_user_id = supervisor_b.id
    for name, plant in (("A1", plant_a), ("A2", plant_a), ("A3", plant_a),
                        ("B1", plant_b), ("B2", plant_b), ("C1", plant_c)):
        db.add(UserPlantAssignment(user_id=engineers[name].id, plant_id=plant.id,
                                   assignment_role="Site Engineer"))
    db.commit()
    return head, (plant_a, plant_b, plant_c), (supervisor_a, supervisor_b), engineers


def test_scope_sets_match_the_assignment_matrix(client, db):
    _, (plant_a, plant_b, plant_c), (supervisor_a, supervisor_b), engineers = _matrix(client, db)

    assert user_scoped_plant_ids(db, supervisor_a) == {plant_a.id, plant_b.id}
    assert user_scoped_plant_ids(db, supervisor_b) == {plant_c.id}
    # One plant carries several Site Engineers; assignments do not widen one another's scope.
    for name in ("A1", "A2", "A3"):
        assert user_scoped_plant_ids(db, engineers[name]) == {plant_a.id}
    for name in ("B1", "B2"):
        assert user_scoped_plant_ids(db, engineers[name]) == {plant_b.id}
    assert user_scoped_plant_ids(db, engineers["C1"]) == {plant_c.id}


def test_record_routes_refuse_an_id_from_an_unassigned_plant(client, db):
    head, (plant_a, _b, plant_c), (supervisor_a, _sb), engineers = _matrix(client, db)
    mine = _issue(db, plant_a, "MTX-A-1")
    theirs = _issue(db, plant_c, "MTX-C-1")
    my_photo = _photo(db, plant_a, head)
    their_photo = _photo(db, plant_c, head)

    for actor in (supervisor_a, engineers["A1"]):
        _act_as(db, actor)
        assert client.get("/api/issues/" + str(mine.id) + "/activity").status_code == 200
        assert client.get("/api/issues/" + str(theirs.id) + "/activity").status_code == 403
        assert client.get("/api/issues/by-ticket/" + theirs.ticket_no).status_code == 403
        assert client.get("/api/photos/" + str(my_photo.id)).status_code == 200
        assert client.get("/api/photos/" + str(their_photo.id)).status_code == 403
        assert client.get("/api/pm-plan/cycle-plans/" + plant_c.site_code).status_code == 403


def test_a_supervisor_sees_both_assigned_plants_and_no_others(client, db):
    _, _plants, (supervisor_a, supervisor_b), _ = _matrix(client, db)

    _act_as(db, supervisor_a)
    overview = client.get("/api/portal/overview")
    assert overview.status_code == 200, overview.text
    assert "MTXA" in overview.text and "MTXB" in overview.text
    assert "MTXC" not in overview.text

    _act_as(db, supervisor_b)
    other = client.get("/api/portal/overview")
    assert other.status_code == 200, other.text
    assert "MTXC" in other.text
    assert "MTXA" not in other.text and "MTXB" not in other.text


def test_withdrawing_an_assignment_removes_access_on_the_next_request(client, db):
    _, (plant_a, plant_b, _c), (supervisor_a, _sb), engineers = _matrix(client, db)
    issue_b = _issue(db, plant_b, "MTX-B-1")

    _act_as(db, supervisor_a)
    assert client.get("/api/issues/" + str(issue_b.id) + "/activity").status_code == 200

    plant_b.supervisor_user_id = None
    db.commit()
    _act_as(db, supervisor_a)
    assert client.get("/api/issues/" + str(issue_b.id) + "/activity").status_code == 403
    assert user_scoped_plant_ids(db, supervisor_a) == {plant_a.id}
    assert "MTXB" not in client.get("/api/portal/overview").text

    removed = engineers["A3"]
    db.query(UserPlantAssignment).filter_by(user_id=removed.id).delete()
    db.commit()
    _act_as(db, removed)
    assert user_scoped_plant_ids(db, removed) == set()
    # Their scope is empty, so there is nothing left to read. The unfiltered register is refused
    # to a Site Engineer whatever their scope (test_issue_status_counts.py ::
    # test_portfolio_issue_register_is_role_limited); naming a plant they no longer hold returns
    # no rows rather than the plant's tickets.
    assert client.get("/api/issues").status_code == 403
    assert client.get("/api/issues?site_code=" + plant_b.site_code).json() == []


def test_one_plant_never_holds_two_supervisors(client, db):
    head, (plant_a, plant_b, plant_c), (supervisor_a, supervisor_b), engineers = _matrix(client, db)
    _act_as(db, head)

    replaced = client.put("/api/users/plant-teams/" + str(plant_a.id), json={
        "supervisor_user_id": str(supervisor_b.id),
        "site_engineer_ids": [str(engineers["A1"].id), str(engineers["A2"].id)],
    })
    assert replaced.status_code == 200, replaced.text
    db.expire_all()
    assert db.get(Plant, plant_a.id).supervisor_user_id == supervisor_b.id
    # Replacing plant A's Supervisor leaves plant B's assignment alone.
    assert db.get(Plant, plant_b.id).supervisor_user_id == supervisor_a.id
    assert user_scoped_plant_ids(db, supervisor_b) == {plant_a.id, plant_c.id}
    assert user_scoped_plant_ids(db, supervisor_a) == {plant_b.id}
    # A3 was dropped from the team; A1 and A2 keep the plant they share.
    remaining = set(db.scalars(
        select(UserPlantAssignment.user_id).where(UserPlantAssignment.plant_id == plant_a.id)
    ))
    assert remaining == {engineers["A1"].id, engineers["A2"].id}


def test_a_supervisor_cannot_change_plant_teams(client, db):
    _, (plant_a, _b, _c), (supervisor_a, _sb), _ = _matrix(client, db)
    _act_as(db, supervisor_a)
    assert client.get("/api/users/plant-teams").status_code == 403
    assert client.put("/api/users/plant-teams/" + str(plant_a.id), json={
        "supervisor_user_id": str(supervisor_a.id), "site_engineer_ids": [],
    }).status_code == 403
    assert client.get("/api/users").status_code == 403


# ── The register's account links and the assignment surface ─────────────────────────────────

def test_a_supervisor_and_a_site_engineer_cannot_reach_the_register_sync_surface(client, db):
    """Every endpoint added for the register/access link, asked for by the two roles that must
    never reach it. A list endpoint that filters correctly is not proof of isolation."""
    _, (plant_a, _b, _c), (supervisor_a, _sb), engineers = _matrix(client, db)
    engineer = engineers["A1"]

    for actor in (supervisor_a, engineer):
        _act_as(db, actor)
        assert client.get("/api/users/site-engineers").status_code == 403
        assert client.get("/api/users/plant-teams").status_code == 403
        assert client.post(
            "/api/users/" + str(engineer.id) + "/register-entries/restore"
        ).status_code == 403
        assert client.put("/api/users/plant-teams/" + str(plant_a.id), json={
            "supervisor_user_id": None, "site_engineer_ids": [],
        }).status_code == 403
        # The register write itself, which is where a user_id would be stored.
        assert client.patch("/api/plants/" + str(plant_a.id) + "/security-contacts", json={
            "site_engineers": [{"name": "Nobody", "mobile_no": "", "shift": "day",
                                "user_id": str(engineer.id)}],
            "guards": [],
        }).status_code == 403
        assert client.post("/api/plants/security/move", json={
            "from_site_code": plant_a.site_code, "to_site_code": _c.site_code,
            "kind": "engineer", "index": 0,
        }).status_code == 403


def test_the_register_and_its_account_links_stay_hidden_from_roles_that_may_not_read_it(client, db):
    """``visible_custom_fields`` drops the WHOLE ``security_contacts`` key for a role outside
    SECURITY_CONTACT_ROLES -- not just the mobile numbers -- so a Supervisor or Site Engineer
    never sees the register or who it is linked to. The portal's own plant list takes the
    narrower route and redacts mobile numbers while keeping the names."""
    from app.core.security import can_view_security_contacts, visible_custom_fields

    head, (plant_a, _b, _c), (supervisor_a, _sb), engineers = _matrix(client, db)
    engineer = engineers["A1"]
    plant_a.custom_fields = {"security_contacts": {"site_engineers": [
        {"name": "Matrix Engineer", "mobile_no": "9876543210", "shift": "day",
         "reporting_manager": "Boss", "user_id": str(engineer.id)},
    ], "guards": []}}
    db.add(plant_a)
    db.commit()

    assert can_view_security_contacts(head) is True
    for actor in (supervisor_a, engineer):
        assert can_view_security_contacts(actor) is False
        redacted = visible_custom_fields(plant_a.custom_fields, actor)
        assert "security_contacts" not in redacted
        # And over the wire, on the route each of them actually uses.
        _act_as(db, actor)
        body = client.get("/api/portal/plants").json()
        rows = body["plants"] if isinstance(body, dict) else body
        for row in rows:
            assert "security_contacts" not in (row.get("custom_fields") or {})
            for contact in row.get("site_engineer_contacts") or []:
                assert contact["mobile"] == "", "a mobile number reached a role that may not see it"

    # The O&M Head does see it, link and all -- otherwise this test would pass on a broken redactor.
    _act_as(db, head)
    head_body = client.get("/api/portal/plants").json()
    head_rows = head_body["plants"] if isinstance(head_body, dict) else head_body
    listed = next(row for row in head_rows if row["site_code"] == plant_a.site_code)
    stored = listed["custom_fields"]["security_contacts"]["site_engineers"][0]
    assert stored["user_id"] == str(engineer.id)
    assert stored["mobile_no"] == "9876543210"
