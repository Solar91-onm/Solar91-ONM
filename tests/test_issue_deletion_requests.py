from uuid import UUID

from app.core.models import Issue, IssueHistory, Plant, User
from tests import conftest
from tests.conftest import login_user


def _assigned_issue(client, db, code):
    head = login_user(
        client, db, role="O&M Head", name="Deletion Head",
        email=f"deletion-head-{code}@example.com",
    )
    assignee = User(
        auth_provider="test",
        external_subject=f"deletion-assignee-{code}",
        email=f"deletion-assignee-{code}@example.com",
        display_name="Deletion Assignee",
        role="Assignee",
        is_active=True,
    )
    plant = Plant(site_code=code, plant_name=f"Deletion Plant {code}")
    db.add_all([assignee, plant])
    db.commit()
    db.refresh(assignee)
    db.refresh(plant)
    issue = client.post("/api/issues", json={
        "plant_id": str(plant.id),
        "vertical": "Inverter",
        "description": "Raised accidentally",
        "severity": "Medium",
    })
    assert issue.status_code == 201, issue.text
    issue = issue.json()
    assigned = client.post(f"/api/issues/{issue['id']}/assign", json={
        "assigned_to": str(assignee.id),
    })
    assert assigned.status_code == 200, assigned.text
    return head, assignee, issue


def test_assignee_requests_deletion_and_head_approval_archives_ticket(client, db):
    head, assignee, issue = _assigned_issue(client, db, "DEL01")
    conftest._CURRENT_USER = db.get(User, assignee.id)

    assert client.post(f"/api/issues/{issue['id']}/deletion-request", json={
        "reason": "short",
        "confirm_ticket": issue["ticket_no"],
    }).status_code == 422
    assert client.post(f"/api/issues/{issue['id']}/deletion-request", json={
        "reason": "This issue was raised accidentally",
        "confirm_ticket": "ISS-9999",
    }).status_code == 422
    requested = client.post(f"/api/issues/{issue['id']}/deletion-request", json={
        "reason": "This issue was raised accidentally",
        "confirm_ticket": issue["ticket_no"],
    })
    assert requested.status_code == 200, requested.text
    assert requested.json()["review_state"] == "Pending"
    assert client.request("DELETE", f"/api/issues/{issue['id']}", json={
        "reason": "Bypass approval attempt",
        "confirm_ticket": issue["ticket_no"],
    }).status_code == 403
    assert client.post(f"/api/issues/{issue['id']}/deletion-request", json={
        "reason": "Duplicate pending request",
        "confirm_ticket": issue["ticket_no"],
    }).status_code == 409

    conftest._CURRENT_USER = head
    approved = client.post(
        f"/api/issues/{issue['id']}/deletion-requests/{requested.json()['id']}/review",
        json={"approved": True, "reason": ""},
    )
    assert approved.status_code == 200, approved.text
    assert approved.json()["deleted"] is True
    db.expire_all()
    stored = db.get(Issue, UUID(issue["id"]))
    assert stored.deleted_at is not None
    assert stored.deletion_reason == "This issue was raised accidentally"
    assert client.get("/api/issues").json() == []
    assert [row["ticket_no"] for row in client.get("/api/issues/deleted").json()] == [issue["ticket_no"]]

    request_history = db.query(IssueHistory).filter_by(
        issue_id=UUID(issue["id"]), action="issue.deletion_requested",
    ).one()
    assert request_history.review_state == "Approved"
    assert request_history.reviewed_by == head.id


def test_only_head_can_review_and_rejected_request_keeps_issue_active(client, db):
    head, assignee, issue = _assigned_issue(client, db, "DEL02")
    conftest._CURRENT_USER = db.get(User, assignee.id)
    requested = client.post(f"/api/issues/{issue['id']}/deletion-request", json={
        "reason": "Created against the wrong equipment",
        "confirm_ticket": issue["ticket_no"],
    })
    assert requested.status_code == 200, requested.text
    request_id = requested.json()["id"]

    denied = client.post(
        f"/api/issues/{issue['id']}/deletion-requests/{request_id}/review",
        json={"approved": True, "reason": ""},
    )
    assert denied.status_code == 403

    conftest._CURRENT_USER = head
    rejected = client.post(
        f"/api/issues/{issue['id']}/deletion-requests/{request_id}/review",
        json={"approved": False, "reason": "The ticket is valid"},
    )
    assert rejected.status_code == 200, rejected.text
    assert rejected.json()["deleted"] is False
    db.expire_all()
    assert db.get(Issue, UUID(issue["id"])).deleted_at is None
    assert len(client.get("/api/issues").json()) == 1
    history = db.query(IssueHistory).filter_by(
        issue_id=UUID(issue["id"]), action="issue.deletion_requested",
    ).one()
    assert history.review_state == "Rejected"
    assert history.review_note == "The ticket is valid"
