"""A Site Engineer reports progress on a ticket; the Assignee acknowledges it.

A Site Engineer may raise a ticket but not work it (`issues.create` without `issues.progress`), so
until now the register gave them no way to say what they had seen or done on site. The ticket
conversation (`POST /{id}/comments`, `issues.view` + plant scope) already carried a message and
photos and already notified the Assignee and the O&M Heads -- it simply had no caller.

What is added here is the acknowledgement half, on the columns migration 021 already provides
(`issue_history.review_state`, `reviewed_by`, `reviewed_at`, `next_step`), so there is no schema
change:

* an update from someone who cannot work the ticket is recorded **immediately** -- never hidden --
  and marked ``Pending``;
* an update from the Assignee or an O&M Head needs no acknowledgement and is left unmarked;
* acknowledging is a receipt on the existing row, optionally carrying the next step, and the
  person who reported is notified. It cannot edit or remove what they recorded.
"""
from __future__ import annotations

from uuid import UUID

from app.core.models import IssueHistory, Notification, User, UserPlantAssignment
from tests.conftest import login_user


def _ticket(client, db):
    """An O&M Head's plant and ticket, an Assignee on it, and a Site Engineer assigned to it."""
    assignee = User(auth_provider="test", external_subject="se-assignee", email="se-a@example.com",
                    display_name="Ravi Assignee", role="Assignee", is_active=True)
    db.add(assignee); db.commit(); db.refresh(assignee)
    head = login_user(client, db, role="O&M Head", name="Head", email="se-head@example.com")
    plant = client.post("/api/plants", json={"site_code": "SE01", "plant_name": "Site Engineer Plant",
                                             "address": "Site engineer test address"}).json()
    issue = client.post("/api/issues", json={"plant_id": plant["id"], "vertical": "Inverter",
                                             "description": "Inverter tripping", "severity": "High",
                                             "assigned_to": str(assignee.id)}).json()
    engineer = User(auth_provider="test", external_subject="se-eng", email="se-e@example.com",
                    display_name="Nikhil Engineer", role="Site Engineer", is_active=True)
    db.add(engineer); db.commit(); db.refresh(engineer)
    db.add(UserPlantAssignment(user_id=engineer.id, plant_id=UUID(plant["id"])))
    db.commit()
    return head, assignee, engineer, issue


def _be(db, user):
    from tests import conftest
    conftest._CURRENT_USER = db.get(User, user.id)


def _entry(db, issue_id):
    return db.query(IssueHistory).filter(
        IssueHistory.issue_id == UUID(str(issue_id)), IssueHistory.action == "issue.message").one()


def test_a_site_engineers_update_is_recorded_at_once_and_marked_for_acknowledgement(client, db):
    _, _, engineer, issue = _ticket(client, db)
    _be(db, engineer)
    posted = client.post(f"/api/issues/{issue['id']}/comments",
                         json={"message": "Checked LV-2, oil seeping from the gasket"})
    assert posted.status_code == 200, posted.text

    row = _entry(db, issue["id"])
    assert row.note == "Checked LV-2, oil seeping from the gasket"
    assert row.actor_name == "Nikhil Engineer"
    # Recorded immediately and visible; Pending describes who still has to look, not whether it counts.
    assert row.review_state == "Pending"
    assert row.reviewed_at is None


def test_the_assignee_and_heads_hear_about_it_when_it_is_posted(client, db):
    head, assignee, engineer, issue = _ticket(client, db)
    db.query(Notification).delete(); db.commit()
    _be(db, engineer)
    client.post(f"/api/issues/{issue['id']}/comments", json={"message": "Oil leak confirmed"})

    told = {row.user_id for row in db.query(Notification).filter(Notification.event_type == "issue_message")}
    assert assignee.id in told, "the ticket's Assignee must be told"
    assert head.id in told, "the O&M Head must be told"


def test_an_assignees_own_update_needs_no_acknowledgement(client, db):
    _, assignee, _, issue = _ticket(client, db)
    _be(db, assignee)
    assert client.post(f"/api/issues/{issue['id']}/comments",
                       json={"message": "Parts ordered"}).status_code == 200
    assert _entry(db, issue["id"]).review_state is None


def test_the_assignee_acknowledges_the_update_and_can_give_the_next_step(client, db):
    _, assignee, engineer, issue = _ticket(client, db)
    _be(db, engineer)
    client.post(f"/api/issues/{issue['id']}/comments", json={"message": "Oil seeping from LV-2"})
    entry_id = _entry(db, issue["id"]).id
    db.query(Notification).delete(); db.commit()

    _be(db, assignee)
    done = client.post(f"/api/issues/{issue['id']}/comments/{entry_id}/review",
                       json={"next_step": "Tighten the gasket and send a photo tomorrow"})
    assert done.status_code == 200, done.text
    assert done.json()["review_state"] == "Acknowledged"

    db.expire_all()
    row = _entry(db, issue["id"])
    assert row.review_state == "Acknowledged"
    assert row.reviewed_by == assignee.id and row.reviewed_by_name == "Ravi Assignee"
    assert row.reviewed_at is not None
    assert row.next_step == "Tighten the gasket and send a photo tomorrow"
    # The note the engineer wrote is untouched: acknowledging is a receipt, not an edit.
    assert row.note == "Oil seeping from LV-2"

    # The engineer who reported it hears back, and the next step is what they are told.
    told = db.query(Notification).filter(Notification.user_id == engineer.id).all()
    assert told, "the engineer who reported it must be told it was seen"
    assert any("Tighten the gasket" in (row.message or "") for row in told)


def test_an_update_cannot_be_acknowledged_twice(client, db):
    _, assignee, engineer, issue = _ticket(client, db)
    _be(db, engineer)
    client.post(f"/api/issues/{issue['id']}/comments", json={"message": "Oil seeping"})
    entry_id = _entry(db, issue["id"]).id
    _be(db, assignee)
    assert client.post(f"/api/issues/{issue['id']}/comments/{entry_id}/review", json={}).status_code == 200
    again = client.post(f"/api/issues/{issue['id']}/comments/{entry_id}/review", json={})
    assert again.status_code == 409


def test_a_site_engineer_cannot_acknowledge_their_own_update(client, db):
    _, _, engineer, issue = _ticket(client, db)
    _be(db, engineer)
    client.post(f"/api/issues/{issue['id']}/comments", json={"message": "Oil seeping"})
    entry_id = _entry(db, issue["id"]).id
    # Acknowledgement is `issues.progress`, which a Site Engineer does not have: the approval
    # cannot be self-granted by the person reporting.
    assert client.post(f"/api/issues/{issue['id']}/comments/{entry_id}/review",
                       json={}).status_code == 403
    assert _entry(db, issue["id"]).review_state == "Pending"


def test_the_ticket_history_reports_the_acknowledgement_to_the_portal(client, db):
    _, assignee, engineer, issue = _ticket(client, db)
    _be(db, engineer)
    client.post(f"/api/issues/{issue['id']}/comments", json={"message": "Oil seeping"})
    entry_id = _entry(db, issue["id"]).id
    _be(db, assignee)
    client.post(f"/api/issues/{issue['id']}/comments/{entry_id}/review",
                json={"next_step": "Tighten the gasket"})

    activity = client.get(f"/api/issues/{issue['id']}/activity")
    assert activity.status_code == 200, activity.text
    body = activity.json()
    rows = body["activity"] if isinstance(body, dict) else body
    message = next(row for row in rows if row["action"] == "issue.message")
    assert message["review_state"] == "Acknowledged"
    assert message["reviewed_by_name"] == "Ravi Assignee"
    assert message["next_step"] == "Tighten the gasket"
