"""The sidebar's notification dots: GET /api/notifications/sidebar.

Covers what the endpoint promises each dot:

* Module Cleaning and PM count DISTINCT PLANTS awaiting approval, never report/activity rows --
  two pending reports on one plant is still one dot.
* Requirements counts individual open tickets, not plants -- the opposite rule, by design.
* Site Issues, Inverter breakdowns and String breakdowns are three separate, non-overlapping
  figures: an Inverter- or String-vertical ticket is never double-counted into the general figure.
* The general Site Issues figure is deliberately not the whole open backlog: it is tickets still
  at the raw "Open" state (nobody has acknowledged them yet) raised in the last 24 hours -- a
  notification for something new, not a standing count of every long-open ticket.
* A plant with nothing pending is absent from the per-plant map entirely (no zero entries).
* Every count is scoped exactly like the page it links to -- a plant or record outside the
  caller's role/assignment is never counted, mirroring the existing Action Required tests.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from app.core.models import (Issue, Plant, PlantResponsibility, RequirementTicket,
                             UserPlantAssignment, WashingConfig, WashingDailyReport)
from app.pmplan.tracking import PMTrackingActivity
from tests.conftest import login_user

BASE = "/api/notifications/sidebar"


def _plant(db, code: str, name: str | None = None) -> Plant:
    row = Plant(site_code=code, plant_name=name or f"Plant {code}", status="active")
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _washing(db, plant, review_status="Pending", cycle_no=1, report_date=None, reported_by="Worker",
             is_extra=False):
    row = WashingDailyReport(
        plant_id=plant.id, cycle_month="2026-12", cycle_no=cycle_no,
        report_date=report_date or date(2026, 12, 10), job_status="Done", tables_cleaned=1,
        cleaned_table_codes=["T-01"], reported_by=reported_by, review_status=review_status,
        is_extra=is_extra,
    )
    db.add(row)
    db.commit()
    return row


def _pm(db, plant, status="Pending approval", unit="INV-01"):
    row = PMTrackingActivity(plant_id=plant.id, equipment="Inverter", equipment_id=unit,
                             scheduled_on=date(2026, 12, 1), status=status)
    db.add(row)
    db.commit()
    return row


def _issue(db, plant, ticket_no, status="Open", vertical=None, equipment_running=None,
           assigned_to=None, created_at=None):
    row = Issue(ticket_no=ticket_no, plant_id=plant.id, description="desc", severity="Medium",
                status=status, vertical=vertical, equipment_running=equipment_running,
                assigned_to=assigned_to)
    db.add(row)
    db.commit()
    if created_at is not None:
        db.query(Issue).filter(Issue.id == row.id).update({"created_at": created_at})
        db.commit()
        db.refresh(row)
    return row


def _requirement(db, plant, ticket_no, status="Open"):
    row = RequirementTicket(ticket_no=ticket_no, plant_id=plant.id, site_code=plant.site_code,
                            description="need something", demand_count=1, status=status)
    db.add(row)
    db.commit()
    return row


def test_module_cleaning_and_pm_count_distinct_plants_not_rows(client, db):
    login_user(client, db, role="O&M Head", email="sidebar-head1@example.com")
    plant = _plant(db, "SB01")
    _washing(db, plant, review_status="Pending", cycle_no=1)
    _washing(db, plant, review_status="Pending", cycle_no=2)       # same plant, second report
    _washing(db, plant, review_status="Confirmed", cycle_no=3)     # decided: never counted
    _pm(db, plant, status="Pending approval", unit="INV-01")
    _pm(db, plant, status="Pending approval", unit="INV-02")       # same plant, second activity
    _pm(db, plant, status="Scheduled", unit="INV-03")              # not submitted: never counted
    _pm(db, plant, status="Returned", unit="INV-04")                # sent back: never counted

    body = client.get(BASE).json()
    assert body["overview"]["washing_pending_plants"] == 1
    assert body["overview"]["pm_pending_plants"] == 1
    assert body["plants"]["by_site_code"]["SB01"]["washing"] == 2
    assert body["plants"]["by_site_code"]["SB01"]["pm"] == 2


def test_a_plant_whose_only_pending_report_is_extra_cleaning_shows_no_module_cleaning_dot(client, db):
    login_user(client, db, role="O&M Head", email="sidebar-head1b@example.com")
    extra_only = _plant(db, "SB01B")
    _washing(db, extra_only, review_status="Pending", is_extra=True)   # re-cleaning: its own review surface
    both = _plant(db, "SB01C")
    _washing(db, both, review_status="Pending", cycle_no=1)            # ordinary: counts
    _washing(db, both, review_status="Pending", cycle_no=1, is_extra=True)  # plus extra: still counts once

    body = client.get(BASE).json()
    assert body["overview"]["washing_pending_plants"] == 1
    assert "SB01B" not in body["plants"]["by_site_code"]
    assert body["plants"]["by_site_code"]["SB01C"]["washing"] == 1


def test_site_issues_inverter_and_string_are_three_separate_non_overlapping_counts(client, db):
    login_user(client, db, role="O&M Head", email="sidebar-head2@example.com")
    plant = _plant(db, "SB02")
    _issue(db, plant, "SB02-GEN", vertical=None)                                    # general
    _issue(db, plant, "SB02-INV-DOWN", vertical="Inverter", equipment_running=False)  # breakdown
    _issue(db, plant, "SB02-INV-RUN", vertical="Inverter", equipment_running=True)    # not a breakdown
    _issue(db, plant, "SB02-STR", vertical="String")                                 # every open string counts
    _issue(db, plant, "SB02-CLOSED", status="Resolved", vertical=None)               # closed: excluded

    body = client.get(BASE).json()["overview"]
    assert body["open_site_issues"] == 1, "Inverter/String tickets must not inflate the general figure"
    assert body["inverter_breakdowns"] == 1, "a running inverter fault is not a breakdown"
    assert body["string_breakdowns"] == 1


def test_site_issues_only_counts_new_unacknowledged_tickets_not_the_whole_backlog(client, db):
    login_user(client, db, role="O&M Head", email="sidebar-head2b@example.com")
    plant = _plant(db, "SB02B")
    old_cutoff = datetime.now(timezone.utc) - timedelta(hours=25)
    _issue(db, plant, "SB02B-NEW", vertical=None)                                  # just raised: counts
    _issue(db, plant, "SB02B-OLD", vertical=None, created_at=old_cutoff)           # raised yesterday: excluded
    _issue(db, plant, "SB02B-ACKED", vertical=None, status="Acknowledged")         # already looked at: excluded

    body = client.get(BASE).json()
    assert body["overview"]["open_site_issues"] == 1
    assert body["plants"]["by_site_code"]["SB02B"]["issues"] == 1


def test_requirements_counts_tickets_not_plants(client, db):
    login_user(client, db, role="O&M Head", email="sidebar-head3@example.com")
    plant = _plant(db, "SB03")
    _requirement(db, plant, "REQ-SB-1", status="Open")
    _requirement(db, plant, "REQ-SB-2", status="Open")      # same plant: both still count
    _requirement(db, plant, "REQ-SB-3", status="Completed")  # terminal: excluded

    assert client.get(BASE).json()["overview"]["requirements_open"] == 2


def test_a_plant_with_nothing_pending_is_absent_not_zero(client, db):
    login_user(client, db, role="O&M Head", email="sidebar-head4@example.com")
    quiet = _plant(db, "SB04")
    _washing(db, quiet, review_status="Confirmed")

    body = client.get(BASE).json()
    assert "SB04" not in body["plants"]["by_site_code"]
    assert body["plants"]["attention_count"] == 0


def test_site_engineer_never_sees_a_plant_outside_their_assignment(client, db):
    mine = _plant(db, "SB05")
    theirs = _plant(db, "SB06")
    engineer = login_user(client, db, role="Site Engineer", name="Field Person",
                           email="sidebar-engineer@example.com")
    db.add(UserPlantAssignment(user_id=engineer.id, plant_id=mine.id, assignment_role="Site Engineer"))
    db.commit()
    _washing(db, mine, review_status="Pending")
    _washing(db, theirs, review_status="Pending")
    _issue(db, theirs, "SB06-ISSUE", vertical=None)

    body = client.get(BASE).json()
    assert body["overview"]["washing_pending_plants"] == 1
    assert "SB06" not in body["plants"]["by_site_code"]
    assert body["overview"]["open_site_issues"] == 0


def test_supervisor_is_scoped_to_their_own_plants_only(client, db):
    mine = _plant(db, "SB07")
    other = _plant(db, "SB08")
    supervisor = login_user(client, db, role="Supervisor", name="Plant Supervisor",
                             email="sidebar-supervisor@example.com")
    mine.supervisor_user_id = supervisor.id
    db.commit()
    _pm(db, mine, status="Pending approval")
    _pm(db, other, status="Pending approval")

    body = client.get(BASE).json()
    assert body["overview"]["pm_pending_plants"] == 1
    assert "SB08" not in body["plants"]["by_site_code"]


def test_assignee_sees_only_records_assigned_or_owned_by_them(client, db):
    owned = _plant(db, "SB09")
    other = _plant(db, "SB10")
    assignee = login_user(client, db, role="Assignee", name="Area Assignee",
                           email="sidebar-assignee@example.com")
    db.add(WashingConfig(plant_id=owned.id, assigned_user_id=assignee.id))
    db.add(PlantResponsibility(plant_id=owned.id, area="pm", assigned_user_id=assignee.id))
    db.commit()
    _washing(db, owned, review_status="Pending")
    _washing(db, other, review_status="Pending")              # not their plant: excluded
    _pm(db, owned, status="Pending approval")
    _pm(db, other, status="Pending approval")                 # not their plant: excluded
    _issue(db, owned, "SB09-MINE", vertical=None, assigned_to=assignee.id)
    _issue(db, other, "SB10-NOT-MINE", vertical=None, assigned_to=None)

    body = client.get(BASE).json()
    assert body["overview"]["washing_pending_plants"] == 1
    assert body["overview"]["pm_pending_plants"] == 1
    assert body["overview"]["open_site_issues"] == 1
    assert "SB10" not in body["plants"]["by_site_code"]
