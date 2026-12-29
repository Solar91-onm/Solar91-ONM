"""Handing one Assignee's responsibilities to another in a single step.

When an Assignee leaves, five separate things have to be pointed at somebody else, plus
whatever is still open in their name. These tests pin that one operation moves all of it, that
it refuses to collapse two people into one, that it leaves finished work alone, and that the
preview tells the truth about what the apply will do.
"""
from __future__ import annotations

from datetime import date

from sqlalchemy import select

import tests.conftest as conftest
from app.core.models import (AppSetting, AuditLog, EquipmentResponsibility, Issue, Notification,
                             OMTask, Plant, PlantResponsibility, User, WashingConfig)
from app.equipment.issue_routing import SETTING_KEY
from tests.conftest import login_user


def _become(user):
    conftest._CURRENT_USER = user


def _assignee(db, name, email, *, active=True, role="Assignee"):
    row = User(auth_provider="supabase", external_subject="ho:" + email, email=email,
               display_name=name, role=role, is_active=active)
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _plant(db, code):
    row = Plant(site_code=code, plant_name="Plant " + code, status="Active")
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _rules(db, value):
    row = db.get(AppSetting, SETTING_KEY)
    if row is None:
        db.add(AppSetting(setting_key=SETTING_KEY, setting_value=value))
    else:
        row.setting_value = value
    db.commit()


def _live_rules(db):
    db.expire_all()
    return db.get(AppSetting, SETTING_KEY, populate_existing=True).setting_value


ALL_SCOPES = ["site_issues", "equipment", "pm", "health", "washing", "open_work"]


def _body(frm, to, scopes=None):
    return {"from_user_id": str(frm.id), "to_user_id": str(to.id),
            "scopes": scopes or ALL_SCOPES}


def _group(report, scope):
    return next(g for g in report["groups"] if g["scope"] == scope)


# ── Who may ask, and about whom ─────────────────────────────────────────────────────────────

def test_only_the_om_head_can_hand_responsibilities_over(client, db):
    head = login_user(client, db, role="O&M Head", email="ho-head@example.com")
    leaver = _assignee(db, "Leaver", "ho-leaver1@example.com")
    taker = _assignee(db, "Taker", "ho-taker1@example.com")

    for role, email in (("Assignee", "ho-a@example.com"), ("Administration", "ho-adm@example.com"),
                        ("Site Engineer", "ho-se@example.com")):
        _become(login_user(client, db, role=role, email=email))
        assert client.post("/api/responsibility-handover/preview",
                           json=_body(leaver, taker)).status_code == 403
        assert client.post("/api/responsibility-handover/apply",
                           json=_body(leaver, taker)).status_code == 403

    _become(head)
    assert client.post("/api/responsibility-handover/preview",
                       json=_body(leaver, taker)).status_code == 200


def test_both_people_must_be_assignees_and_the_new_one_must_be_able_to_sign_in(client, db):
    login_user(client, db, role="O&M Head", email="ho-head2@example.com")
    leaver = _assignee(db, "Leaver", "ho-leaver2@example.com")
    engineer = _assignee(db, "An Engineer", "ho-eng@example.com", role="Site Engineer")
    disabled = _assignee(db, "Gone Too", "ho-off@example.com", active=False)

    wrong_role = client.post("/api/responsibility-handover/preview", json=_body(leaver, engineer))
    assert wrong_role.status_code == 422
    assert "between Assignees" in wrong_role.json()["detail"]

    inactive = client.post("/api/responsibility-handover/preview", json=_body(leaver, disabled))
    assert inactive.status_code == 422
    assert "active login" in inactive.json()["detail"]

    # The person leaving may already be switched off -- that is the usual case.
    assert client.post("/api/responsibility-handover/preview",
                       json=_body(disabled, leaver)).status_code == 200

    same = client.post("/api/responsibility-handover/preview", json=_body(leaver, leaver))
    assert same.status_code == 422
    assert "two different people" in same.json()["detail"]


# ── What moves ──────────────────────────────────────────────────────────────────────────────

def test_one_call_moves_all_five_responsibilities_and_the_open_work(client, db):
    head = login_user(client, db, role="O&M Head", email="ho-head3@example.com")
    leaver = _assignee(db, "Leaver", "ho-leaver3@example.com")
    taker = _assignee(db, "Taker", "ho-taker3@example.com")
    plant = _plant(db, "HO01")

    _rules(db, {f"{plant.id}:cat_inverter": {"primary_user_id": str(leaver.id),
                                             "backup_user_id": None},
                "*:*": {"primary_user_id": None, "backup_user_id": str(leaver.id)}})
    db.add(EquipmentResponsibility(equipment_key="cat_inverter", equipment_label="Inverter", user_id=leaver.id,
                                   position="primary", active=True))
    db.add(PlantResponsibility(plant_id=plant.id, area="pm", assigned_user_id=leaver.id))
    db.add(PlantResponsibility(plant_id=plant.id, area="health", assigned_user_id=leaver.id))
    db.add(WashingConfig(plant_id=plant.id, assigned_user_id=leaver.id))
    db.add(Issue(ticket_no="HO-1", plant_id=plant.id, description="Live one", severity="Medium",
                 status="In Progress", assigned_to=leaver.id, assignee_text="Leaver"))
    db.add(OMTask(work_order_no="WO-1", plant_id=plant.id, task_name="Monthly check",
                  status="Scheduled", due_on=date(2027, 1, 10), assignee_user_id=leaver.id,
                  assignee_text="Leaver"))
    db.commit()

    seen = client.post("/api/responsibility-handover/preview", json=_body(leaver, taker))
    assert seen.status_code == 200, seen.text
    report = seen.json()
    assert report["applied"] is False
    assert report["total_moves"] == 8   # 2 rules + 1 equipment + pm + health + washing + issue + task
    assert report["total_skipped"] == 0
    assert _group(report, "pm")["moves"] == 1
    assert "HO01" in _group(report, "washing")["items"][0]["what"]
    # Nothing has moved yet.
    db.expire_all()
    assert db.get(Issue, db.scalar(select(Issue.id))).assigned_to == leaver.id

    done = client.post("/api/responsibility-handover/apply", json=_body(leaver, taker))
    assert done.status_code == 200, done.text
    assert done.json()["applied"] is True
    assert done.json()["total_moves"] == 8

    db.expire_all()
    rules = _live_rules(db)
    assert rules[f"{plant.id}:cat_inverter"]["primary_user_id"] == str(taker.id)
    assert rules["*:*"]["backup_user_id"] == str(taker.id)
    assert db.scalar(select(EquipmentResponsibility.user_id)) == taker.id
    assert set(db.scalars(select(PlantResponsibility.assigned_user_id))) == {taker.id}
    assert db.scalar(select(WashingConfig.assigned_user_id)) == taker.id
    issue = db.scalars(select(Issue)).one()
    assert issue.assigned_to == taker.id and issue.assignee_text == "Taker"
    task = db.scalars(select(OMTask)).one()
    assert task.assignee_user_id == taker.id and task.assignee_text == "Taker"

    # One audit row, naming both people and what moved.
    entry = db.scalars(select(AuditLog).where(AuditLog.action == "Handed over responsibilities")).one()
    assert entry.user_id == head.id
    assert entry.before_state["holder_id"] == str(leaver.id)
    assert entry.after_state["holder_id"] == str(taker.id)
    assert entry.after_state["moved"]["open_work"] == 2
    assert entry.metadata_json["to_email"] == "ho-taker3@example.com"

    # The person taking it on is told.
    note = db.scalars(select(Notification).where(Notification.user_id == taker.id)).one()
    assert note.event_type == "responsibility_handover"
    assert "8 items" in (note.message or "")


def test_only_the_ticked_responsibilities_move(client, db):
    login_user(client, db, role="O&M Head", email="ho-head4@example.com")
    leaver = _assignee(db, "Leaver", "ho-leaver4@example.com")
    taker = _assignee(db, "Taker", "ho-taker4@example.com")
    plant = _plant(db, "HO02")
    db.add(PlantResponsibility(plant_id=plant.id, area="pm", assigned_user_id=leaver.id))
    db.add(PlantResponsibility(plant_id=plant.id, area="health", assigned_user_id=leaver.id))
    db.add(WashingConfig(plant_id=plant.id, assigned_user_id=leaver.id))
    db.commit()

    report = client.post("/api/responsibility-handover/apply",
                         json=_body(leaver, taker, ["pm"])).json()
    assert report["total_moves"] == 1
    assert [g["scope"] for g in report["groups"]] == ["pm"]

    db.expire_all()
    held = {(r.area, r.assigned_user_id) for r in db.scalars(select(PlantResponsibility))}
    assert held == {("pm", taker.id), ("health", leaver.id)}
    assert db.scalar(select(WashingConfig.assigned_user_id)) == leaver.id


def test_finished_work_keeps_the_name_of_whoever_did_it(client, db):
    """History is not rewritten: only what is still live changes hands."""
    login_user(client, db, role="O&M Head", email="ho-head5@example.com")
    leaver = _assignee(db, "Leaver", "ho-leaver5@example.com")
    taker = _assignee(db, "Taker", "ho-taker5@example.com")
    plant = _plant(db, "HO03")
    for n, status in enumerate(("Closed", "Resolved", "Pending Closure", "Open", "Acknowledged")):
        db.add(Issue(ticket_no=f"HO-S{n}", plant_id=plant.id, description=status,
                     severity="Medium", status=status, assigned_to=leaver.id))
    db.add(OMTask(work_order_no="WO-done", plant_id=plant.id, task_name="Done",
                  status="Completed", assignee_user_id=leaver.id))
    db.add(OMTask(work_order_no="WO-cancelled", plant_id=plant.id, task_name="Cancelled",
                  status="Cancelled", assignee_user_id=leaver.id))
    db.add(OMTask(work_order_no="WO-live", plant_id=plant.id, task_name="Live",
                  status="In Progress", assignee_user_id=leaver.id))
    db.commit()

    report = client.post("/api/responsibility-handover/apply",
                         json=_body(leaver, taker, ["open_work"])).json()
    assert report["total_moves"] == 3   # Open, Acknowledged, and the In Progress task

    db.expire_all()
    moved = {row.status for row in db.scalars(select(Issue)) if row.assigned_to == taker.id}
    assert moved == {"Open", "Acknowledged"}
    stayed = {row.status for row in db.scalars(select(Issue)) if row.assigned_to == leaver.id}
    assert stayed == {"Closed", "Resolved", "Pending Closure"}
    tasks = {row.work_order_no: row.assignee_user_id for row in db.scalars(select(OMTask))}
    assert tasks == {"WO-done": leaver.id, "WO-cancelled": leaver.id, "WO-live": taker.id}


# ── What it refuses to do ───────────────────────────────────────────────────────────────────

def test_it_will_not_make_one_person_their_own_backup(client, db):
    login_user(client, db, role="O&M Head", email="ho-head6@example.com")
    leaver = _assignee(db, "Leaver", "ho-leaver6@example.com")
    taker = _assignee(db, "Taker", "ho-taker6@example.com")
    plant = _plant(db, "HO04")
    # The leaver backs up a rule the new person already runs, and runs one they already back up.
    _rules(db, {
        f"{plant.id}:cat_inverter": {"primary_user_id": str(taker.id),
                                     "backup_user_id": str(leaver.id)},
        f"{plant.id}:cat_transformer": {"primary_user_id": str(leaver.id),
                                        "backup_user_id": str(taker.id)},
        "*:*": {"primary_user_id": str(leaver.id), "backup_user_id": None},
    })

    report = client.post("/api/responsibility-handover/preview",
                         json=_body(leaver, taker, ["site_issues"])).json()
    assert report["total_moves"] == 1
    assert report["total_skipped"] == 2
    reasons = [s["reason"] for s in _group(report, "site_issues")["skips"]]
    assert all("cannot be both" in reason for reason in reasons)
    assert all("Taker" in reason for reason in reasons)

    client.post("/api/responsibility-handover/apply", json=_body(leaver, taker, ["site_issues"]))
    rules = _live_rules(db)
    # Only the portfolio default moved; the two clashing rules are untouched.
    assert rules["*:*"]["primary_user_id"] == str(taker.id)
    assert rules[f"{plant.id}:cat_inverter"]["backup_user_id"] == str(leaver.id)
    assert rules[f"{plant.id}:cat_transformer"]["primary_user_id"] == str(leaver.id)


def test_equipment_the_new_person_already_holds_is_left_alone(client, db):
    login_user(client, db, role="O&M Head", email="ho-head7@example.com")
    leaver = _assignee(db, "Leaver", "ho-leaver7@example.com")
    taker = _assignee(db, "Taker", "ho-taker7@example.com")
    # Same category, same position: there is nothing to move and the unique index would refuse.
    db.add(EquipmentResponsibility(equipment_key="cat_inverter", equipment_label="Inverter", user_id=leaver.id,
                                   position="backup", active=True))
    db.add(EquipmentResponsibility(equipment_key="cat_inverter", equipment_label="Inverter", user_id=taker.id,
                                   position="primary", active=True))
    db.add(EquipmentResponsibility(equipment_key="cat_transformer", equipment_label="Transformer", user_id=leaver.id,
                                   position="primary", active=True))
    db.commit()

    report = client.post("/api/responsibility-handover/apply",
                         json=_body(leaver, taker, ["equipment"])).json()
    assert report["total_moves"] == 1
    assert report["total_skipped"] == 1
    assert "already the primary" in _group(report, "equipment")["skips"][0]["reason"]

    db.expire_all()
    held = {(r.equipment_key, r.position, r.user_id) for r in db.scalars(select(EquipmentResponsibility))}
    assert ("cat_transformer", "primary", taker.id) in held
    assert ("cat_inverter", "backup", leaver.id) in held


def test_a_handover_with_nothing_to_move_changes_nothing_and_says_so(client, db):
    login_user(client, db, role="O&M Head", email="ho-head8@example.com")
    leaver = _assignee(db, "Leaver", "ho-leaver8@example.com")
    taker = _assignee(db, "Taker", "ho-taker8@example.com")

    report = client.post("/api/responsibility-handover/apply", json=_body(leaver, taker)).json()
    assert report["total_moves"] == 0 and report["applied"] is True
    assert db.scalars(select(AuditLog).where(
        AuditLog.action == "Handed over responsibilities")).all() == []
    assert db.scalars(select(Notification)).all() == []


def test_an_unknown_responsibility_name_is_refused(client, db):
    login_user(client, db, role="O&M Head", email="ho-head9@example.com")
    leaver = _assignee(db, "Leaver", "ho-leaver9@example.com")
    taker = _assignee(db, "Taker", "ho-taker9@example.com")
    bad = client.post("/api/responsibility-handover/preview",
                      json=_body(leaver, taker, ["pm", "payroll"]))
    assert bad.status_code == 422
    assert "payroll" in bad.json()["detail"]
