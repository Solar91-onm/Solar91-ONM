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
    # The whole portfolio's tables (10 + 6 + 20), not just the two plants that reported
    # yesterday: the unreported plant's 20 tables still count towards the denominator, because
    # the percentage answers "how much of everything did we get to", not "of what reported".
    assert totals["totalPvTables"] == 36
    assert totals["pvTablesCleaned"] == 3
    assert totals["pvTablesCleanedPercent"] == 8.3
    assert totals["productivityActual"] == 1.5
    assert totals["productivityUnit"] == "tables/person/day"
    assert totals["issuesRaisedToday"] == 1
    assert totals["issuesSolvedToday"] == 1


def test_pv_tables_percent_compares_against_target_and_the_day_before(client, db):
    """The Dashboard tile's two arrows: yesterday's share of the portfolio against the daily
    target, and against the day before it. Both numbers ride on the same request the tile
    already makes, and both can be missing (no target ever set, no report two days back)."""
    user = login_user(client, db, role="O&M Head")
    today = business_today()
    cleaning_day = today - timedelta(days=1)
    day_before_that = cleaning_day - timedelta(days=1)
    plant = Plant(site_code="TREND01", plant_name="Trend test plant")
    db.add(plant)
    db.flush()
    db.add(WashingConfig(plant_id=plant.id, tables_per_cycle=100))
    db.add(WashingDailyReport(
        plant_id=plant.id, cycle_month=today.strftime("%Y-%m"), cycle_no=1,
        report_date=cleaning_day, job_status="Done", tables_cleaned=4,
        cleaned_table_codes=[f"T-{i}" for i in range(4)], reported_by="Worker A",
        review_status="Confirmed",
    ))
    db.commit()

    response = client.get(
        "/api/portal/overview/range",
        params={"start_date": today.isoformat(), "end_date": today.isoformat()},
    )
    totals = response.json()["totals"]
    assert totals["pvTablesCleanedPercent"] == 4.0
    # No one has ever set a target, so the built-in default (3.35%) is what the tile compares
    # against, and 4.0 > 3.35 is an "up" (the frontend computes the arrow; this just pins the
    # number the arrow is computed from).
    assert totals["pvTablesCleanedPercentTarget"] == 3.35
    # Nothing was reported two days back at all -- not a confirmed zero -- so there is nothing
    # to compare yesterday against, and the frontend shows no arrow rather than invent one.
    assert totals["pvTablesCleanedPercentPrevious"] is None

    db.add(WashingDailyReport(
        plant_id=plant.id, cycle_month=today.strftime("%Y-%m"), cycle_no=1,
        report_date=day_before_that, job_status="Done", tables_cleaned=2,
        cleaned_table_codes=["T-90", "T-91"], reported_by="Worker A",
        review_status="Confirmed",
    ))
    db.commit()
    totals = client.get(
        "/api/portal/overview/range",
        params={"start_date": today.isoformat(), "end_date": today.isoformat()},
    ).json()["totals"]
    # Two days back cleaned 2 of the same 100 tables: 2.0%, now a real number to compare against.
    assert totals["pvTablesCleanedPercentPrevious"] == 2.0


def test_an_om_head_can_change_the_daily_cleaning_target(client, db):
    user = login_user(client, db, role="O&M Head")
    today = business_today()
    # A portfolio with zero plants takes an early-exit path that skips every washing total, the
    # target included -- so this needs at least one plant with a washing config to reach them.
    plant = Plant(site_code="TARGET01", plant_name="Target test plant")
    db.add(plant)
    db.flush()
    db.add(WashingConfig(plant_id=plant.id, tables_per_cycle=10))
    db.commit()

    changed = client.put("/api/scheduled/washing/daily-target", json={"percent": 4.2})
    assert changed.status_code == 200, changed.text
    assert changed.json()["percent"] == 4.2

    read_back = client.get("/api/scheduled/washing/daily-target")
    assert read_back.json()["percent"] == 4.2

    # The Dashboard tile reads the same stored value on its next request.
    overview = client.get(
        "/api/portal/overview/range",
        params={"start_date": today.isoformat(), "end_date": today.isoformat()},
    ).json()
    assert overview["totals"]["pvTablesCleanedPercentTarget"] == 4.2


def test_only_an_om_head_can_change_the_daily_cleaning_target(client, db):
    login_user(client, db, role="Site Engineer")
    response = client.put("/api/scheduled/washing/daily-target", json={"percent": 5})
    assert response.status_code == 403


def test_the_daily_cleaning_target_rejects_an_unreasonable_value(client, db):
    login_user(client, db, role="O&M Head")
    assert client.put("/api/scheduled/washing/daily-target", json={"percent": 0}).status_code == 422
    assert client.put("/api/scheduled/washing/daily-target", json={"percent": 75}).status_code == 422