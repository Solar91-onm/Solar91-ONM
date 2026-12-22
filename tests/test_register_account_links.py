"""The register's optional account link: validation, the pickers, and who may reach them.

``plants.custom_fields.security_contacts.site_engineers[].user_id`` links one register entry to
the Site Engineer account it describes. It is OPTIONAL -- the register holds ~90 hand-typed rows
against ~86 accounts, so some people genuinely have no login and their entry is still valid.
"""
from __future__ import annotations

import pytest

from app.core.models import Plant, User, UserPlantAssignment
from app.imports.schemas import validate_custom_fields as imports_validate
from app.plants.schemas import validate_custom_fields as plants_validate
from tests.conftest import login_user

UID = "0f1c7d2e-0000-4000-8000-000000000001"
OTHER_UID = "0f1c7d2e-0000-4000-8000-000000000002"


def _contacts(engineers=None, guards=None):
    return {"security_contacts": {"site_engineers": list(engineers or []),
                                  "guards": list(guards or [])}}


@pytest.mark.parametrize("validate", [plants_validate, imports_validate],
                         ids=["plants", "imports"])
class TestValidator:
    """Run against BOTH import paths. They used to hold byte-identical copies of this validator
    that had to be edited in lockstep; they now share one module, and this proves it."""

    def test_the_two_import_paths_share_one_validator(self, validate):
        assert plants_validate is imports_validate

    def test_a_valid_uuid_is_accepted_and_canonicalised(self, validate):
        out = validate(_contacts([{"name": "Asha", "user_id": "  " + UID.upper() + "  "}]))
        assert out["security_contacts"]["site_engineers"][0]["user_id"] == UID

    @pytest.mark.parametrize("value", [None, ""])
    def test_null_or_empty_stores_no_key_at_all(self, validate, value):
        """Absent, not an explicit null: an entry that never had a link keeps exactly the four
        keys it has always had, so nothing downstream sees a new field appear."""
        out = validate(_contacts([{"name": "Asha", "user_id": value}]))
        assert "user_id" not in out["security_contacts"]["site_engineers"][0]

    def test_an_omitted_key_stays_omitted(self, validate):
        out = validate(_contacts([{"name": "Asha", "mobile_no": "9876543210", "shift": "day"}]))
        assert out["security_contacts"]["site_engineers"][0] == {
            "name": "Asha", "mobile_no": "9876543210", "shift": "day", "reporting_manager": "",
        }

    @pytest.mark.parametrize("value", ["nope", "123", 7, [], {}, "0f1c7d2e-0000-4000-8000"])
    def test_anything_that_is_not_a_uuid_is_refused(self, validate, value):
        with pytest.raises(ValueError):
            validate(_contacts([{"name": "Asha", "user_id": value}]))

    def test_one_account_cannot_be_listed_twice_on_a_plant(self, validate):
        with pytest.raises(ValueError, match="twice"):
            validate(_contacts([{"name": "Asha", "user_id": UID},
                                {"name": "Asha Again", "user_id": UID}]))

    def test_two_different_accounts_on_one_plant_are_fine(self, validate):
        out = validate(_contacts([{"name": "Asha", "user_id": UID},
                                  {"name": "Bina", "user_id": OTHER_UID}]))
        assert [p["user_id"] for p in out["security_contacts"]["site_engineers"]] == [UID, OTHER_UID]

    def test_a_guard_cannot_be_linked_to_an_account(self, validate):
        """Guards hold no portal account, so a link on a guard means a caller wrote to the wrong
        list. Dropping the key silently would hide that."""
        with pytest.raises(ValueError, match="cannot be linked"):
            validate(_contacts(guards=[{"name": "Gopal", "mobile_no": "9000000002",
                                        "shift": "day", "user_id": UID}]))

    def test_a_guard_without_a_link_is_unchanged(self, validate):
        out = validate(_contacts(guards=[{"name": "Gopal", "mobile_no": "9000000002", "shift": "day"}]))
        assert out["security_contacts"]["guards"] == [
            {"name": "Gopal", "mobile_no": "9000000002", "shift": "day"}
        ]

    def test_the_validator_touches_no_database(self, validate):
        """It is a pure function and several call sites depend on that -- the Plant field
        validators run with no session in scope. Account existence is checked in the router."""
        out = validate(_contacts([{"name": "Ghost", "user_id": UID}]))
        assert out["security_contacts"]["site_engineers"][0]["user_id"] == UID


# ── the register write endpoint ─────────────────────────────────────────────────────────────

def _plant(db, code="LNK01"):
    row = Plant(site_code=code, plant_name="Register " + code, custom_fields={
        "design_link": "https://example.test/" + code,
        "security_contacts": {"site_engineers": [], "guards": []},
    })
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _engineer(db, name, email):
    row = User(auth_provider="supabase", external_subject="lnk:" + email, email=email,
               display_name=name, role="Site Engineer", is_active=True)
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def test_the_register_write_stores_and_returns_the_link(client, db):
    login_user(client, db, email="link-head@example.com")
    plant = _plant(db)
    asha = _engineer(db, "Asha", "asha-link@example.com")

    response = client.patch(f"/api/plants/{plant.id}/security-contacts", json={
        "site_engineers": [{"name": "Asha", "mobile_no": "9876543210", "shift": "day",
                            "reporting_manager": "R. Mehta", "user_id": str(asha.id)}],
        "guards": [],
    })
    assert response.status_code == 200, response.text
    stored = response.json()["custom_fields"]["security_contacts"]["site_engineers"][0]
    assert stored["user_id"] == str(asha.id)
    # The narrow write still touches nothing else.
    assert response.json()["custom_fields"]["design_link"] == "https://example.test/LNK01"


def test_the_register_write_refuses_one_account_on_two_rows_of_a_plant(client, db):
    login_user(client, db, email="link-head2@example.com")
    plant = _plant(db, "LNK02")
    asha = _engineer(db, "Asha", "asha-dup@example.com")

    response = client.patch(f"/api/plants/{plant.id}/security-contacts", json={
        "site_engineers": [
            {"name": "Asha", "mobile_no": "9876543210", "shift": "day", "user_id": str(asha.id)},
            {"name": "Asha (night)", "mobile_no": "9876543211", "shift": "night",
             "user_id": str(asha.id)},
        ],
        "guards": [],
    })
    assert response.status_code == 422, response.text


def test_the_register_write_refuses_a_malformed_link(client, db):
    login_user(client, db, email="link-head3@example.com")
    plant = _plant(db, "LNK03")
    response = client.patch(f"/api/plants/{plant.id}/security-contacts", json={
        "site_engineers": [{"name": "Asha", "mobile_no": "", "shift": "day", "user_id": "nope"}],
        "guards": [],
    })
    assert response.status_code == 422, response.text


# ── the account directory the pickers read ──────────────────────────────────────────────────

def test_the_account_list_reports_how_many_plants_each_engineer_covers(client, db):
    login_user(client, db, email="dir-head@example.com")
    first, second = _plant(db, "DIR01"), _plant(db, "DIR02")
    asha = _engineer(db, "Asha", "asha-dir@example.com")
    db.add_all([
        UserPlantAssignment(user_id=asha.id, plant_id=first.id, assignment_role="Site Engineer"),
        UserPlantAssignment(user_id=asha.id, plant_id=second.id, assignment_role="Site Engineer"),
    ])
    db.commit()

    response = client.get("/api/users/site-engineers")
    assert response.status_code == 200, response.text
    row = next(item for item in response.json() if item["id"] == str(asha.id))
    # The count is the point: handing a sixth plant to someone already on five is a decision.
    assert row["plant_count"] == 2
    assert sorted(row["plant_codes"]) == ["DIR01", "DIR02"]
    # No mobile numbers here. Those live on the register, which is redacted by role.
    assert "mobile_no" not in row


def test_an_assignee_can_read_the_account_list_but_a_site_engineer_cannot(client, db):
    """The register is edited by the O&M Head and Assignees, so BOTH need the picker -- which is
    why this is not gated on plants.assign (an O&M Head / Administration permission)."""
    _engineer(db, "Asha", "asha-roles@example.com")

    login_user(client, db, role="Assignee", email="dir-assignee@example.com")
    assert client.get("/api/users/site-engineers").status_code == 200

    login_user(client, db, role="Administration", email="dir-admin@example.com")
    assert client.get("/api/users/site-engineers").status_code == 200

    login_user(client, db, role="Supervisor", email="dir-supervisor@example.com")
    assert client.get("/api/users/site-engineers").status_code == 403

    login_user(client, db, role="Site Engineer", email="dir-engineer@example.com")
    assert client.get("/api/users/site-engineers").status_code == 403

    login_user(client, db, role="Viewer", email="dir-viewer@example.com")
    assert client.get("/api/users/site-engineers").status_code == 403


# ── the coverage strip's numbers ────────────────────────────────────────────────────────────

def test_plant_teams_reports_coverage_and_register_rows(client, db):
    login_user(client, db, email="cov-head@example.com")
    covered = _plant(db, "COV01")
    bare = _plant(db, "COV02")
    asha = _engineer(db, "Asha", "asha-cov@example.com")
    _engineer(db, "Unassigned Person", "nobody-cov@example.com")
    db.add(UserPlantAssignment(user_id=asha.id, plant_id=covered.id,
                               assignment_role="Site Engineer"))
    covered.custom_fields = {"security_contacts": {"site_engineers": [
        {"name": "Asha", "mobile_no": "9876543210", "shift": "day", "reporting_manager": "R",
         "user_id": str(asha.id)},
        {"name": "No Login Person", "mobile_no": "9111111111", "shift": "night",
         "reporting_manager": ""},
    ], "guards": []}}
    db.add(covered)
    db.commit()

    body = client.get("/api/users/plant-teams").json()
    coverage = body["coverage"]
    assert coverage["plants_without_engineer"] == 1          # COV02
    assert coverage["engineers_without_plant"] == 1          # "Unassigned Person"
    assert coverage["unlinked_register_rows"] == 1           # "No Login Person"
    assert coverage["pending_requests"] == 0

    by_code = {plant["site_code"]: plant for plant in body["plants"]}
    register = by_code["COV01"]["register"]
    assert [row["user_id"] for row in register] == [str(asha.id), None]
    assert register[0]["mobile_no"] == "9876543210"
    assert by_code["COV02"]["register"] == []

    accounts = {row["name"]: row for row in body["engineer_accounts"]}
    assert accounts["Asha"]["plant_count"] == 1
    assert accounts["Asha"]["register"]["mobile_no"] == "9876543210"
    assert accounts["Unassigned Person"]["plant_count"] == 0
    assert accounts["Unassigned Person"]["register"] is None
    assert bare.site_code == "COV02"
