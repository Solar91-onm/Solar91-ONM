"""String Health: what counts as a failed string, and who may edit the table.

A string either produces or it does not. There is no "running with a fault" state for one,
so any open String ticket's units are counted as not working - deliberately wider than the
Inverter rule, where a recorded breakdown is required. Both the Dashboard tile and the
String Health overlay read the same endpoint, so the two can never disagree.
"""
from __future__ import annotations

from pathlib import Path

from app.core.models import Issue, Plant
from tests.conftest import login_user

ASSETS = Path(__file__).resolve().parents[1] / "assets" / "js"


def _plant(db, code: str) -> Plant:
    row = Plant(site_code=code, plant_name="String " + code)
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _ticket(db, plant, ticket_no, vertical, running, units, status="Open"):
    db.add(Issue(ticket_no=ticket_no, plant_id=plant.id, vertical=vertical,
                 description=ticket_no + " fault", severity="Medium", status=status,
                 equipment_running=running, unit_count=units))
    db.commit()


def _row(client, vertical, site_code):
    response = client.get("/api/issues/equipment-summary?vertical=" + vertical)
    assert response.status_code == 200, response.text
    return {r["site_code"]: r for r in response.json()["plants"]}.get(site_code), response.json()


def test_a_running_string_ticket_still_counts_its_units_as_not_working(client, db):
    login_user(client, db, role="O&M Head", name="String Head", email="string-head@example.com")
    plant = _plant(db, "SHR01")
    _ticket(db, plant, "SHR-RUNNING", "String", True, 4)

    row, body = _row(client, "String", "SHR01")
    assert row is not None, "a plant with an open string ticket must appear on the tile"
    assert row["units"] == 4
    assert row["open"] == 1
    assert body["units"] == 4 and body["plants_affected"] == 1


def test_an_unanswered_string_ticket_counts_too(client, db):
    login_user(client, db, role="O&M Head", name="String Head 2", email="string-head2@example.com")
    plant = _plant(db, "SHR02")
    _ticket(db, plant, "SHR-UNANSWERED", "String", None, 6)

    row, _ = _row(client, "String", "SHR02")
    assert row["units"] == 6


def test_a_string_ticket_with_no_unit_count_counts_as_one_string(client, db):
    login_user(client, db, role="O&M Head", name="String Head 3", email="string-head3@example.com")
    plant = _plant(db, "SHR03")
    _ticket(db, plant, "SHR-NOCOUNT", "String", None, None)

    row, _ = _row(client, "String", "SHR03")
    assert row["units"] == 1


def test_a_solved_string_ticket_stops_counting(client, db):
    login_user(client, db, role="O&M Head", name="String Head 4", email="string-head4@example.com")
    plant = _plant(db, "SHR04")
    _ticket(db, plant, "SHR-OPEN", "String", True, 2)
    _ticket(db, plant, "SHR-CLOSED", "String", False, 9, status="Closed")
    _ticket(db, plant, "SHR-RESOLVED", "String", False, 7, status="Resolved")

    row, _ = _row(client, "String", "SHR04")
    assert row["units"] == 2, "only open tickets lower the working count"
    assert row["open"] == 1


def test_the_string_rule_does_not_change_inverters(client, db):
    login_user(client, db, role="O&M Head", name="String Head 5", email="string-head5@example.com")
    plant = _plant(db, "SHR05")
    _ticket(db, plant, "SHR-INV-RUN", "Inverter", True, 5)
    _ticket(db, plant, "SHR-INV-DOWN", "Inverter", False, 2)

    row, _ = _row(client, "Inverter", "SHR05")
    assert row["units"] == 2, "an inverter can keep running with an open fault"
    assert row["open"] == 2


def test_a_site_engineer_sees_only_their_own_plants_strings(client, db):
    from app.core.models import User, UserPlantAssignment
    from tests import conftest

    login_user(client, db, role="O&M Head", name="String Head 6", email="string-head6@example.com")
    mine, other = _plant(db, "SHR06"), _plant(db, "SHR07")
    _ticket(db, mine, "SHR-MINE", "String", True, 3)
    _ticket(db, other, "SHR-OTHER", "String", True, 8)

    engineer = User(auth_provider="supabase", external_subject="test:string-engineer",
                    email="string-engineer@example.com", display_name="String Engineer",
                    role="Site Engineer", is_active=True)
    db.add(engineer)
    db.commit()
    db.refresh(engineer)
    db.add(UserPlantAssignment(user_id=engineer.id, plant_id=mine.id,
                               assignment_role="Site Engineer"))
    db.commit()
    conftest._CURRENT_USER = db.get(User, engineer.id)

    _, body = _row(client, "String", "SHR06")
    assert body["units"] == 3 and body["plants_affected"] == 1
    assert all(row["site_code"] != "SHR07" for row in body["plants"])


# ── The String Health table stays editable for the O&M Head ─────────────────

def test_om_head_can_edit_the_string_health_table():
    """The overlay's unit configuration and per-ticket Edit are the O&M Head's controls.

    Pinned here because the table is otherwise read-only for every other role, and a role
    check quietly narrowing would leave the Head unable to correct a plant's string count.
    """
    panel = (ASSETS / "inverter-health.js").read_text(encoding="utf-8")
    assert 'panelState.canEdit = role === "O&M Head" || role === "Assignee";' in panel
    # Editable per-plant configuration cells, and a Save/Add control beside them.
    assert 'data-ih-${attr}="${fmt.escape(plant.siteCode)}"' in panel
    assert 'panelState.canEdit ? "" : " readonly"' in panel
    assert 'data-ih-save="${fmt.escape(plant.siteCode)}"' in panel
    assert '`${savedConfig ? "Save" : "Add"}`' in panel or '${savedConfig ? "Save" : "Add"}' in panel
    # And the per-ticket Edit button that opens the register's drawer.
    assert 'data-ih-edit="${fmt.escape(ticket.ticket_no || "")}"' in panel
    assert 'Unit configuration is read-only for your role.' in panel


def test_string_unit_configuration_writes_stay_head_and_assignee_only():
    router = (Path(__file__).resolve().parents[1] / "app" / "pmplan" / "router.py").read_text(encoding="utf-8")
    assert router.count(
        '_require(user, {"O&M Head", "Assignee"}, '
        '"Only the O&M Head or an Assignee can edit plant unit configuration")'
    ) == 2
