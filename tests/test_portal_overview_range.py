from __future__ import annotations

from calendar import monthrange
from datetime import date, datetime, time, timedelta

from app.core.models import Issue, IssueHistory, Plant, WashingConfig, WashingDailyReport, WashingTable
from app.core.timeutil import BUSINESS_TZ, business_today
from tests.conftest import login_user


def test_overview_range_includes_confirmed_washing_cycles_in_selected_month(client, db):
    login_user(client, db)
    current_month = business_today().replace(day=1)
    last_month = current_month - timedelta(days=1)
    start = last_month.replace(day=1)
    end = last_month.replace(day=monthrange(last_month.year, last_month.month)[1])
    plant = Plant(site_code="RANGE01", plant_name="Range test plant")
    db.add(plant)
    db.flush()
    db.add(WashingConfig(plant_id=plant.id, tables_per_cycle=8))
    db.add(WashingDailyReport(
        plant_id=plant.id,
        cycle_month=start.strftime("%Y-%m"),
        cycle_no=1,
        report_date=date(start.year, start.month, 10),
        job_status="Done",
        tables_cleaned=8,
        cleaned_table_codes=[],
        reported_by="Test Assignee",
        review_status="Confirmed",
        cycle_completed=True,
    ))
    db.commit()

    response = client.get(
        "/api/portal/overview/range",
        params={"start_date": start.isoformat(), "end_date": end.isoformat()},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    row = next(item for item in body["rows"] if item["plant"]["site_code"] == plant.site_code)
    assert row["profile"]["washing"]["completed"] == 1
    assert body["totals"]["washingCompleted"] >= 1


def test_overview_range_keeps_current_open_issues_independent_of_selected_month(client, db):
    login_user(client, db)
    current_month = business_today().replace(day=1)
    previous_month = current_month - timedelta(days=1)
    plant = Plant(site_code="ISSUE-RANGE", plant_name="Issue range test plant")
    db.add(plant)
    db.flush()
    old_date = datetime.combine(previous_month, time(10), tzinfo=BUSINESS_TZ)
    db.add_all([
        Issue(
            ticket_no="ISSUE-RANGE-OPEN",
            plant_id=plant.id,
            description="Older unresolved issue",
            severity="Critical",
            status="Open",
            occurred_at=old_date,
        ),
        Issue(
            ticket_no="ISSUE-RANGE-PROGRESS",
            plant_id=plant.id,
            description="Older issue in progress",
            severity="Medium",
            status="In Progress",
            occurred_at=old_date,
        ),
        Issue(
            ticket_no="ISSUE-RANGE-DELETED",
            plant_id=plant.id,
            description="Deleted issue",
            severity="Critical",
            status="Open",
            occurred_at=old_date,
            deleted_at=old_date,
        ),
        Issue(
            ticket_no="ISSUE-RANGE-CLOSED",
            plant_id=plant.id,
            description="Issue closed in selected month",
            severity="Medium",
            status="Resolved",
            occurred_at=datetime.combine(current_month, time(10), tzinfo=BUSINESS_TZ),
        ),
    ])
    db.commit()

    response = client.get(
        "/api/portal/overview/range",
        params={
            "start_date": current_month.isoformat(),
            "end_date": business_today().isoformat(),
        },
    )

    assert response.status_code == 200, response.text
    row = next(item for item in response.json()["rows"] if item["plant"]["site_code"] == plant.site_code)
    assert row["profile"]["openIssues"] == 2
    assert row["profile"]["unsolvedIssues"] == 1
    assert row["profile"]["inProgressIssues"] == 1
    assert row["profile"]["criticalIssues"] == 1
    assert row["profile"]["closedIssues"] == 1


def test_overview_range_daily_cleaning_and_issue_metrics(client, db):
    """Cleaning counts report the day before the range ends; issue counts report its last day.

    The Module Cleaning tile reads the settled previous day rather than the day in progress, so
    these reports are filed against ``cleaning_day`` while the issues stay on ``today``.
    """
    login_user(client, db)
    today = business_today()
    cleaning_day = today - timedelta(days=1)
    plant = Plant(site_code="DAILY01", plant_name="Daily metrics test plant")
    db.add(plant)
    db.flush()
    db.add(WashingConfig(plant_id=plant.id, tables_per_cycle=10))
    db.add_all([
        WashingTable(plant_id=plant.id, legacy_id="DAILY-T01", table_code="T-01"),
        WashingTable(plant_id=plant.id, legacy_id="DAILY-T02", table_code="T-02"),
    ])
    second_reported_plant = Plant(site_code="DAILY02", plant_name="Second daily metrics plant")
    unreported_plant = Plant(site_code="DAILY03", plant_name="Unreported daily metrics plant")
    db.add_all([second_reported_plant, unreported_plant])
    db.flush()
    db.add_all([
        WashingConfig(plant_id=second_reported_plant.id, tables_per_cycle=6),
        WashingConfig(plant_id=unreported_plant.id, tables_per_cycle=20),
        WashingDailyReport(
            plant_id=second_reported_plant.id, cycle_month=today.strftime("%Y-%m"), cycle_no=1,
            report_date=cleaning_day, job_status="Done", tables_cleaned=1,
            cleaned_table_codes=["T-01"], reported_by="Worker B",
            review_status="Confirmed",
        ),
    ])
    db.add_all([
        WashingDailyReport(
            plant_id=plant.id, cycle_month=today.strftime("%Y-%m"), cycle_no=1,
            report_date=cleaning_day, job_status="Done", tables_cleaned=2,
            cleaned_table_codes=["T-01", "T-02"], reported_by="Worker A",
            review_status="Confirmed",
        ),
        WashingDailyReport(
            plant_id=plant.id, cycle_month=today.strftime("%Y-%m"), cycle_no=1,
            report_date=cleaning_day, job_status="Done", tables_cleaned=2,
            cleaned_table_codes=["T-01", "T-02"], reported_by="Worker A",
            review_status="Confirmed",
        ),
        # Today's own cleaning, on the unreported plant and with its own worker and tables: none
        # of it may reach the tile, which reports the settled previous day.
        WashingDailyReport(
            plant_id=unreported_plant.id, cycle_month=today.strftime("%Y-%m"), cycle_no=1,
            report_date=today, job_status="Done", tables_cleaned=7,
            cleaned_table_codes=["T-07", "T-08"], reported_by="Worker C",
            review_status="Confirmed",
        ),
    ])
    raised = Issue(
        ticket_no="DAILY-RAISED", plant_id=plant.id, description="Raised today",
        severity="Medium", status="Open", created_at=datetime.combine(today, time(10), tzinfo=BUSINESS_TZ),
    )
    solved = Issue(
        ticket_no="DAILY-SOLVED", plant_id=plant.id, description="Solved today",
        severity="Medium", status="Resolved",
        created_at=datetime.combine(today - timedelta(days=1), time(10), tzinfo=BUSINESS_TZ),
    )
    db.add_all([raised, solved])
    db.flush()
    db.add(IssueHistory(
        issue_id=solved.id, action="issue.closed", status_from="In Progress",
        status_to="Resolved", created_at=datetime.combine(today, time(11), tzinfo=BUSINESS_TZ),
    ))
    db.commit()

    response = client.get(
        "/api/portal/overview/range",
        params={"start_date": today.isoformat(), "end_date": today.isoformat()},
    )

    assert response.status_code == 200, response.text
    totals = response.json()["totals"]
    assert totals["plantsCleanedToday"] == 2
    assert totals["totalPvTables"] == 16
    assert totals["pvTablesCleaned"] == 3
    assert totals["pvTablesCleanedPercent"] == 18.8
    assert totals["productivityActual"] == 1.5
    assert totals["productivityUnit"] == "tables/person/day"
    assert totals["issuesRaisedToday"] == 1
    assert totals["issuesSolvedToday"] == 1