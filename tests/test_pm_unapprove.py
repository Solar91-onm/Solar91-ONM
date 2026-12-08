"""An approval given by mistake can be taken back, without touching what was recorded.

Approving a PM counts it as completed and moves the month's sequence on, and until now there was
no way back from it: a mis-click was permanent. The Assignee and the O&M Head can now withdraw an
approval. It returns to the approval queue with the checklist, its readings and its photographs
exactly as the engineer left them -- withdrawing an approval is a review decision, not a reason to
make somebody walk the plant again.
"""
from sqlalchemy import select

from app.core.models import AuditLog, SitePhoto
from app.pmplan.tracking import PMTrackingActivity
from tests.conftest import login_user
from tests.test_pm_tracking import act, engineer, seed_pm_photos, setup_rows, state, submit


def _approved_activity(client, db, monkeypatch, approver_role="O&M Head"):
    """A checklist recorded by the site engineer and approved, ready to be taken back."""
    plant, _other, rows = setup_rows(db, monkeypatch)
    row = rows[1]
    engineer(client, db, plant)
    seed_pm_photos(db, row)
    assert submit(client, row).status_code == 200
    login_user(client, db, role=approver_role, email=f"{approver_role.replace(' ', '')}@example.com")
    assert act(client, row, "approve", "Looks complete").status_code == 200
    assert state(client)["INV-02"]["status"] == "Approved"
    return plant, row


def test_the_head_withdraws_an_approval_and_the_record_survives_intact(client, db, monkeypatch):
    _plant, row = _approved_activity(client, db, monkeypatch)
    db.expire_all()
    before_checklist = db.get(PMTrackingActivity, row.id).checklist
    photos_before = db.scalar(select(SitePhoto.id).where(SitePhoto.link_id == str(row.id)).limit(1))

    taken_back = act(client, row, "unapprove", "Approved the wrong inverter")
    assert taken_back.status_code == 200, taken_back.text
    assert taken_back.json()["status"] == "Pending approval"

    db.expire_all()
    current = db.get(PMTrackingActivity, row.id)
    assert current.status == "Pending approval"
    assert current.checklist == before_checklist, "the recorded answers must not change"
    assert current.submitted_name, "the engineer who recorded it is still named"
    assert current.reviewed_at is None and current.reviewed_name is None, "the approval stamp is gone"
    assert current.review_note == "Approved the wrong inverter"
    assert db.scalar(select(SitePhoto.id).where(SitePhoto.link_id == str(row.id)).limit(1)) == photos_before


def test_it_goes_back_into_the_approval_queue_and_can_be_approved_again(client, db, monkeypatch):
    _plant, row = _approved_activity(client, db, monkeypatch)
    assert act(client, row, "unapprove", "Clicked approve by mistake").status_code == 200
    again = state(client)["INV-02"]
    assert again["status"] == "Pending approval"
    assert again["can_review"], "the head can decide it again"
    assert not again["can_unapprove"], "nothing to withdraw while it waits for approval"
    assert act(client, row, "approve", "Checked properly this time").status_code == 200
    assert state(client)["INV-02"]["status"] == "Approved"


def test_the_assignee_can_withdraw_their_own_automatic_approval(client, db, monkeypatch):
    """An Assignee's recording is approved the instant it is submitted, so they need this most."""
    plant, _other, rows = setup_rows(db, monkeypatch)
    row = rows[1]
    login_user(client, db, role="Assignee", email="assignee@example.com")
    seed_pm_photos(db, row)
    assert submit(client, row).status_code == 200
    assert state(client)["INV-02"]["status"] == "Approved"
    assert state(client)["INV-02"]["can_unapprove"]

    assert act(client, row, "unapprove", "Recorded against the wrong unit").status_code == 200
    db.expire_all()
    assert db.get(PMTrackingActivity, row.id).status == "Pending approval"


def test_a_reason_is_required_and_a_site_engineer_may_not_withdraw(client, db, monkeypatch):
    plant, row = _approved_activity(client, db, monkeypatch)
    assert act(client, row, "unapprove", "").status_code == 422, "an unexplained withdrawal is refused"
    db.expire_all()
    assert db.get(PMTrackingActivity, row.id).status == "Approved"

    engineer(client, db, plant, email="se2@example.com")
    assert state(client)["INV-02"]["can_unapprove"] is False
    refused = act(client, row, "unapprove", "I want it back")
    assert refused.status_code == 409
    db.expire_all()
    assert db.get(PMTrackingActivity, row.id).status == "Approved"


def test_only_an_approved_activity_can_be_withdrawn(client, db, monkeypatch):
    plant, _other, rows = setup_rows(db, monkeypatch)
    row = rows[1]
    engineer(client, db, plant)
    seed_pm_photos(db, row)
    assert submit(client, row).status_code == 200          # Pending approval, never approved
    login_user(client, db, role="O&M Head", email="head2@example.com")
    assert state(client)["INV-02"]["can_unapprove"] is False
    assert act(client, row, "unapprove", "Not approved yet").status_code == 409


def test_the_withdrawal_is_written_to_the_audit_log(client, db, monkeypatch):
    _plant, row = _approved_activity(client, db, monkeypatch)
    assert act(client, row, "unapprove", "Approved the wrong inverter").status_code == 200
    entry = db.scalar(select(AuditLog).where(AuditLog.action == "PM tracking: unapprove"))
    assert entry is not None, "withdrawing an approval must leave a trace"
    assert entry.before_state["status"] == "Approved"
    assert entry.after_state["status"] == "Pending approval"
    assert entry.after_state["review_note"] == "Approved the wrong inverter"
    assert entry.entity_id == str(row.id)
