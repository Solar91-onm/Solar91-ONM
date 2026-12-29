"""Deleting an accidentally created login, and refusing to delete anybody else.

The portal's normal answer to "this person has gone" is a disabled login, which keeps every
record they ever touched readable. Removal is the narrow second answer, for an account that was
created by mistake and never used: it takes the row out of the database. These tests pin the
three gates that stand in front of it -- who may ask, which accounts may go, and the typed
confirmation -- and that the row really does leave.
"""
from __future__ import annotations

from sqlalchemy import func, select

import tests.conftest as conftest
from app.core.models import (AuditLog, Issue, Notification, NotificationPreference, Plant, User,
                             UserPlantAssignment)
from app.users.router import _removal_blocker
from tests.conftest import login_user


def _become(user):
    conftest._CURRENT_USER = user


def _still_there(db, user_id):
    """Ask the database, not the session: the row may have been deleted out from under it."""
    return bool(db.scalar(select(func.count()).select_from(User).where(User.id == user_id)))


def _person(db, *, name="Tempy Typo", email="typo@example.com", role="Viewer", active=True):
    row = User(auth_provider="supabase", external_subject="rm:" + email, email=email,
               display_name=name, role=role, is_active=active)
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _plant(db, code, engineers=None):
    row = Plant(site_code=code, plant_name="Plant " + code, custom_fields={
        "security_contacts": {"site_engineers": list(engineers or []), "guards": []},
    })
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _confirm(person, **over):
    body = {"confirm_name": person.display_name, "confirm_email": person.email,
            "understood": True}
    body.update(over)
    return body


# ── Gate one: who may ask ───────────────────────────────────────────────────────────────────

def test_the_permission_belongs_to_the_om_head_alone():
    """Deleting an account is the O&M Head's and nobody else's, by the permission map itself."""
    from app.core.security import ROLE_PERMISSIONS

    holders = {role for role, perms in ROLE_PERMISSIONS.items() if "users.purge" in perms}
    assert holders == {"O&M Head"}, holders
    # Managing accounts and deleting one are different powers.
    assert "users.manage" in ROLE_PERMISSIONS["O&M Head"]
    for role in ("Assignee", "Administration", "Supervisor", "Site Engineer", "Viewer"):
        assert "users.purge" not in ROLE_PERMISSIONS[role], role



def test_only_the_om_head_can_see_or_use_the_removal(client, db):
    head = login_user(client, db, role="O&M Head", email="rm-head@example.com")
    stray = _person(db, email="stray1@example.com")

    for role, email in (("Assignee", "rm-assignee@example.com"),
                        ("Administration", "rm-admin@example.com"),
                        ("Site Engineer", "rm-se@example.com")):
        _become(login_user(client, db, role=role, email=email))
        assert client.get(f"/api/users/{stray.id}/removal-check").status_code == 403
        assert client.request("DELETE", f"/api/users/{stray.id}",
                              json=_confirm(stray)).status_code == 403

    # Still there, for all of that.
    assert _still_there(db, stray.id)
    _become(head)
    assert client.get(f"/api/users/{stray.id}/removal-check").status_code == 200


def test_the_head_cannot_remove_their_own_account(client, db):
    head = login_user(client, db, role="O&M Head", email="rm-self@example.com")
    checked = client.get(f"/api/users/{head.id}/removal-check")
    assert checked.status_code == 200
    assert checked.json()["can_remove"] is False
    assert "your own account" in checked.json()["blocked_reason"]

    refused = client.request("DELETE", f"/api/users/{head.id}", json=_confirm(head))
    assert refused.status_code == 409
    assert "your own account" in refused.json()["detail"]
    assert _still_there(db, head.id)


def test_the_last_active_om_head_is_guarded(client, db):
    """The portal must never be left without a head, however the removal is reached.

    In the page this guard sits behind the self-check -- the only person who could be the last
    active head is whoever is holding the screen -- so it is pinned directly, the same way
    disabling and demoting the last head are.
    """
    head = login_user(client, db, role="O&M Head", email="rm-head2@example.com")
    stray = _person(db, email="stray2@example.com")
    assert _removal_blocker(db, stray, head) == ""
    assert "your own account" in _removal_blocker(db, head, head)

    deputy = _person(db, name="Second Head", email="rm-head3@example.com", role="O&M Head")
    assert _removal_blocker(db, deputy, head) == ""
    head.is_active = False
    db.commit()
    assert "O&M Head" in _removal_blocker(db, deputy, head)

    # A second active head and the last-head rule no longer applies to either of them.
    head.is_active = True
    db.commit()
    assert _removal_blocker(db, deputy, head) == ""


def test_an_unknown_account_is_a_404(client, db):
    login_user(client, db, role="O&M Head", email="rm-head4@example.com")
    missing = "11111111-1111-1111-1111-111111111111"
    assert client.get(f"/api/users/{missing}/removal-check").status_code == 404
    assert client.request("DELETE", f"/api/users/{missing}", json={
        "confirm_name": "x", "confirm_email": "x@example.com", "understood": True,
    }).status_code == 404


# ── Gate two: which accounts may go ─────────────────────────────────────────────────────────

def test_an_account_with_recorded_work_is_refused_and_says_what_it_holds(client, db):
    login_user(client, db, role="O&M Head", email="rm-head5@example.com")
    plant = _plant(db, "RM01")
    worker = _person(db, name="Did Things", email="worker@example.com", role="Site Engineer")
    db.add(Issue(ticket_no="RM-ISSUE-1", plant_id=plant.id, description="A real issue",
                 severity="Medium", status="Open", created_by=worker.id))
    db.commit()

    checked = client.get(f"/api/users/{worker.id}/removal-check").json()
    assert checked["can_remove"] is False
    assert "recorded work" in checked["blocked_reason"]
    assert "Disable the login instead" in checked["blocked_reason"]
    assert {"issues"} == {row["table"] for row in checked["traces"]}
    assert checked["traces"][0]["count"] == 1
    assert checked["traces"][0]["label"] == "site issues"

    refused = client.request("DELETE", f"/api/users/{worker.id}", json=_confirm(worker))
    assert refused.status_code == 409
    assert "Nothing was changed" in refused.json()["detail"]["message"]
    assert refused.json()["detail"]["traces"][0]["table"] == "issues"
    assert _still_there(db, worker.id)


def test_an_audit_entry_of_their_own_counts_as_work(client, db):
    """Anything they did, however small, keeps the account: the history must stay readable."""
    login_user(client, db, role="O&M Head", email="rm-head6@example.com")
    acted = _person(db, name="Clicked Once", email="clicked@example.com")
    db.add(AuditLog(user_id=acted.id, actor_name=acted.display_name, action="Did one thing",
                    module="Users", entity_type="user", entity_id=str(acted.id)))
    db.commit()

    checked = client.get(f"/api/users/{acted.id}/removal-check").json()
    assert checked["can_remove"] is False
    assert [row["label"] for row in checked["traces"]] == ["audit history entries"]
    assert client.request("DELETE", f"/api/users/{acted.id}",
                          json=_confirm(acted)).status_code == 409


def test_being_invited_and_assigned_is_not_work(client, db):
    """The accidental account this exists for: a login, some plants, and nothing done."""
    login_user(client, db, role="O&M Head", email="rm-head7@example.com")
    plant = _plant(db, "RM02")
    stray = _person(db, name="Never Used", email="never@example.com", role="Site Engineer")
    db.add(UserPlantAssignment(user_id=stray.id, plant_id=plant.id,
                               assignment_role="Site Engineer"))
    db.add(NotificationPreference(user_id=stray.id, module="issues"))
    db.add(Notification(user_id=stray.id, title="Welcome", message="Hello"))
    db.commit()

    checked = client.get(f"/api/users/{stray.id}/removal-check").json()
    assert checked["traces"] == []
    assert checked["can_remove"] is True
    assert checked["blocked_reason"] == ""


# ── Gate three: the typed confirmation ──────────────────────────────────────────────────────

def test_the_name_and_email_must_both_be_retyped_correctly(client, db):
    login_user(client, db, role="O&M Head", email="rm-head8@example.com")
    stray = _person(db, name="Tempy Typo", email="typo2@example.com")

    for body in (_confirm(stray, confirm_name="Tempy Typoo"),
                 _confirm(stray, confirm_email="typo2@example.org"),
                 _confirm(stray, confirm_name=""),
                 _confirm(stray, confirm_email="")):
        wrong = client.request("DELETE", f"/api/users/{stray.id}", json=body)
        assert wrong.status_code == 422, wrong.text
        assert "do not match" in wrong.json()["detail"]
    assert _still_there(db, stray.id)

    # Case and surrounding space are not the point; the words are.
    ok = client.request("DELETE", f"/api/users/{stray.id}",
                        json=_confirm(stray, confirm_name="  tempy typo ",
                                      confirm_email="TYPO2@EXAMPLE.COM"))
    assert ok.status_code == 200, ok.text
    assert not _still_there(db, stray.id)


def test_the_consequence_must_be_acknowledged(client, db):
    login_user(client, db, role="O&M Head", email="rm-head9@example.com")
    stray = _person(db, email="typo3@example.com")

    refused = client.request("DELETE", f"/api/users/{stray.id}",
                             json=_confirm(stray, understood=False))
    assert refused.status_code == 422
    assert "cannot be undone" in refused.json()["detail"]
    assert _still_there(db, stray.id)


# ── What the removal actually does ──────────────────────────────────────────────────────────

def test_the_row_goes_with_everything_the_account_owned(client, db):
    head = login_user(client, db, role="O&M Head", email="rm-head10@example.com")
    plant = _plant(db, "RM03")
    stray = _person(db, name="Never Used", email="never2@example.com", role="Site Engineer")
    db.add(UserPlantAssignment(user_id=stray.id, plant_id=plant.id,
                               assignment_role="Site Engineer"))
    db.add(NotificationPreference(user_id=stray.id, module="issues"))
    db.add(Notification(user_id=stray.id, title="Welcome", message="Hello"))
    db.commit()

    done = client.request("DELETE", f"/api/users/{stray.id}", json=_confirm(stray))
    assert done.status_code == 200, done.text
    assert "removed from the portal and the database" in done.json()["message"]
    assert done.json()["removed"]["email"] == "never2@example.com"

    assert not _still_there(db, stray.id)
    assert db.scalars(select(UserPlantAssignment)
                      .where(UserPlantAssignment.user_id == stray.id)).all() == []
    assert db.scalars(select(Notification)
                      .where(Notification.user_id == stray.id)).all() == []
    assert db.scalars(select(NotificationPreference)
                      .where(NotificationPreference.user_id == stray.id)).all() == []
    # It is gone from Login access too, not merely marked.
    _become(head)
    assert "never2@example.com" not in [row["email"] for row in client.get("/api/users").json()]


def test_the_removal_clears_the_plant_register_and_leaves_an_audit_trail(client, db):
    head = login_user(client, db, role="O&M Head", email="rm-head11@example.com")
    plant = _plant(db, "RM04")
    stray = _person(db, name="Listed Once", email="listed@example.com", role="Site Engineer")
    db.add(UserPlantAssignment(user_id=stray.id, plant_id=plant.id,
                               assignment_role="Site Engineer"))
    fields = dict(plant.custom_fields)
    contacts = dict(fields["security_contacts"])
    contacts["site_engineers"] = [{"name": "Listed Once", "mobile_no": "9000000001",
                                   "user_id": str(stray.id)}]
    fields["security_contacts"] = contacts
    plant.custom_fields = fields
    db.commit()

    stray_id = stray.id
    checked = client.get(f"/api/users/{stray.id}/removal-check").json()
    assert [row["site_code"] for row in checked["register_plants"]] == ["RM04"]
    assert checked["can_remove"] is True

    done = client.request("DELETE", f"/api/users/{stray.id}", json=_confirm(stray))
    assert done.status_code == 200, done.text
    assert done.json()["removed"]["register_plants"] == ["RM04"]

    db.expire_all()
    assert not _still_there(db, stray_id)
    register = (db.get(Plant, plant.id).custom_fields or {}) \
        .get("security_contacts", {}).get("site_engineers", [])
    assert register == []

    # The record that the account existed, and who removed it, outlives the row.
    entry = db.scalars(select(AuditLog).where(AuditLog.action == "Removed user account")).one()
    assert entry.user_id == head.id
    assert entry.entity_id == str(stray_id)
    assert entry.before_state["email"] == "listed@example.com"
    assert entry.before_state["name"] == "Listed Once"
    assert entry.before_state["role"] == "Site Engineer"
    assert entry.metadata_json["target_email"] == "listed@example.com"


def test_one_record_counts_once_however_many_ways_it_names_them(client, db):
    """An issue someone raised AND was assigned is one issue, not two."""
    login_user(client, db, role="O&M Head", email="rm-head12@example.com")
    plant = _plant(db, "RM05")
    worker = _person(db, name="Both Ways", email="both@example.com", role="Site Engineer")
    db.add(Issue(ticket_no="RM-ISSUE-2", plant_id=plant.id, description="Raised and assigned",
                 severity="Medium", status="Open", created_by=worker.id, assigned_to=worker.id))
    db.commit()

    traces = client.get(f"/api/users/{worker.id}/removal-check").json()["traces"]
    assert [(row["table"], row["count"]) for row in traces] == [("issues", 1)]
