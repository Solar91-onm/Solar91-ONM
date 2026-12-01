"""The Overview trend must read as a trend: continuous compliance, and a steady x axis.

Compliance used to be computed per bucket, so a bucket with nothing due was null. Washing has three
cycle due dates a month and PM only as many as there are tasks due, which left those two series as a
handful of isolated points on a daily range while Active site issues drew a full line. These pin the
cumulative reading that replaced it, and the property that makes it trustworthy: the last bucket is
the compliance for the whole range, which is the number the tiles above the chart show.
"""
from __future__ import annotations

from datetime import timedelta
from uuid import UUID

from app.core.models import OMTask
from app.core.timeutil import business_today
from app.portal import service
from tests.conftest import login_user


def _plant(client, code="TR01"):
    created = client.post("/api/plants", json={"site_code": code, "plant_name": "Trend " + code, "address": "Trend test address"})
    assert created.status_code == 201, created.text
    return created.json()


def _series(payload, key):
    return next(item for item in payload["series"] if item["key"] == key)


def test_pm_compliance_is_continuous_from_the_first_due_task_to_the_end_of_the_range(client, db):
    login_user(client, db, role="O&M Head", name="Trend Head", email="trend-head@example.com")
    plant = _plant(client)
    today = business_today()
    start = today - timedelta(days=20)
    # Two tasks due early in the range, one done on time and one not. Nothing is due afterwards.
    db.add(OMTask(work_order_no="TR-1", plant_id=UUID(plant["id"]), task_name="On time",
                  task_type="Inverter", status="Completed", due_on=start + timedelta(days=2),
                  actual_completed_on=start + timedelta(days=2)))
    db.add(OMTask(work_order_no="TR-2", plant_id=UUID(plant["id"]), task_name="Late",
                  task_type="Inverter", status="Completed", due_on=start + timedelta(days=3),
                  actual_completed_on=start + timedelta(days=9)))
    db.commit()

    payload = service.portfolio_trend(db, [UUID(plant["id"])], start, today)
    values = _series(payload, "pm")["values"]

    # Before anything was due there is no verdict to give.
    assert values[0] is None and values[1] is None
    # From the first due date onward every bucket carries a reading - that is the line.
    tail = values[2:]
    assert all(value is not None for value in tail), tail
    # One of two tasks was on time, so the running figure settles at 50% and stays there
    # rather than dropping back to null once nothing more is due.
    assert values[2] == 100          # first task, on time
    assert values[3] == 50           # second task late: 1 of 2
    assert values[-1] == 50          # still 1 of 2 at the end of the range


def test_the_last_bucket_is_the_compliance_for_the_whole_range(client, db):
    login_user(client, db, role="O&M Head", name="Trend Head 2", email="trend-head2@example.com")
    plant = _plant(client, "TR02")
    today = business_today()
    start = today - timedelta(days=15)
    for index in range(4):
        on_time = index < 3            # 3 of 4 on time => 75%
        due = start + timedelta(days=index + 1)
        db.add(OMTask(work_order_no=f"TR2-{index}", plant_id=UUID(plant["id"]),
                      task_name=f"Task {index}", task_type="Inverter", status="Completed",
                      due_on=due, actual_completed_on=due if on_time else due + timedelta(days=4)))
    db.commit()

    payload = service.portfolio_trend(db, [UUID(plant["id"])], start, today)
    assert _series(payload, "pm")["values"][-1] == 75


def test_a_range_with_nothing_due_stays_null_rather_than_claiming_zero_percent(client, db):
    login_user(client, db, role="O&M Head", name="Trend Head 3", email="trend-head3@example.com")
    plant = _plant(client, "TR03")
    today = business_today()
    payload = service.portfolio_trend(db, [UUID(plant["id"])], today - timedelta(days=10), today)
    for key in ("pm", "washing"):
        values = _series(payload, key)["values"]
        assert all(value is None for value in values), (key, values)


def _raise_issue(client, db, plant, occurred_days_ago, status="Open", fixed_days_ago=None, note="Trend issue"):
    from datetime import datetime, time
    from app.core.models import Issue
    from app.portal.service import BUSINESS_TZ
    raised = client.post("/api/issues", json={"plant_id": plant["id"], "description": note,
                                              "vertical": "Inverter", "severity": "Medium"})
    assert raised.status_code == 201, raised.text
    today = business_today()
    issue = db.query(Issue).filter(Issue.ticket_no == raised.json()["ticket_no"]).one()
    # The trend counts issues by the day the fault occurred, so give it a date inside the range.
    issue.occurred_at = datetime.combine(today - timedelta(days=occurred_days_ago), time(9, 0), tzinfo=BUSINESS_TZ)
    issue.status = status
    if fixed_days_ago is not None:
        issue.fixed_on = today - timedelta(days=fixed_days_ago)
    db.commit()


def test_an_open_issue_stays_active_on_every_bucket_until_today(client, db):
    """Active issues is a level: raised two days ago and still open, it shows on today too (not 0)."""
    login_user(client, db, role="O&M Head", name="Trend Head 4", email="trend-head4@example.com")
    plant = _plant(client, "TR04")
    _raise_issue(client, db, plant, occurred_days_ago=2)
    today = business_today()
    values = _series(service.portfolio_trend(db, [UUID(plant["id"])], today - timedelta(days=5), today),
                     "issues")["values"]
    assert values == [0, 0, 0, 1, 1, 1], values


def test_a_resolved_issue_drops_out_of_active_on_the_day_it_was_fixed(client, db):
    login_user(client, db, role="O&M Head", name="Trend Head 5", email="trend-head5@example.com")
    plant = _plant(client, "TR05")
    _raise_issue(client, db, plant, occurred_days_ago=3, status="Resolved", fixed_days_ago=1)
    today = business_today()
    values = _series(service.portfolio_trend(db, [UUID(plant["id"])], today - timedelta(days=5), today),
                     "issues")["values"]
    assert values == [0, 0, 1, 1, 0, 0], values
    # Viewed as of an earlier end date, the fix had not happened yet, so it is still active.
    earlier = _series(service.portfolio_trend(db, [UUID(plant["id"])], today - timedelta(days=5), today - timedelta(days=2)),
                      "issues")["values"]
    assert earlier[-1] == 1, earlier


def test_open_issue_counts_split_into_unsolved_and_in_progress(client, db):
    from datetime import datetime, timezone
    from app.core.models import Issue
    login_user(client, db, role="O&M Head", name="Trend Head 6", email="trend-head6@example.com")
    plant = _plant(client, "TR06")
    for status in ("Open", "Assigned", "In Progress", "Pending Vendor", "Resolved"):
        _raise_issue(client, db, plant, occurred_days_ago=1, status=status, note="Trend issue " + status)
    _raise_issue(client, db, plant, occurred_days_ago=1, status="Open", note="Archived issue")
    archived_issue = db.query(Issue).filter(Issue.description == "Archived issue").one()
    archived_issue.deleted_at = datetime.now(timezone.utc)
    db.commit()

    counts = service._issue_counts(db, [UUID(plant["id"])])[UUID(plant["id"])]
    assert counts["unsolvedIssues"] == 2 and counts["inProgressIssues"] == 2, counts
    assert counts["openIssues"] == 4 and counts["closedIssues"] == 1, counts
    assert counts["total"] == 5, counts
    overview = client.get("/api/portal/overview")
    assert overview.status_code == 200, overview.text
    assert overview.json()["totals"]["openIssues"] == 4
    assert overview.json()["totals"]["unsolvedIssues"] == 2
    assert overview.json()["totals"]["inProgressIssues"] == 2


def test_solved_line_adds_up_the_issues_fixed_so_far_and_mirrors_the_active_drop(client, db):
    """Solved is a running total: it rises on the day an issue is fixed, the day Active falls."""
    login_user(client, db, role="O&M Head", name="Trend Head 7", email="trend-head7@example.com")
    plant = _plant(client, "TR07")
    _raise_issue(client, db, plant, occurred_days_ago=4, status="Resolved", fixed_days_ago=2, note="Solved one")
    _raise_issue(client, db, plant, occurred_days_ago=3, status="Open", note="Still open")
    today = business_today()
    payload = service.portfolio_trend(db, [UUID(plant["id"])], today - timedelta(days=5), today)
    assert _series(payload, "issues")["values"] == [0, 1, 2, 1, 1, 1]
    assert _series(payload, "solved")["values"] == [0, 0, 0, 1, 1, 1]