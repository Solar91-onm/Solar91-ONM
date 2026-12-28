"""The Overview dashboard's "Report" button: one workbook with Washing, PM and Site Issues sheets.

Each sheet's numbers are built in app/scheduled/washing_cycles.py, app/pmplan/sheets.py and
app/issues/importer.py; app/portal/daily_report.py only resolves plant scope and lays the sheets
side by side. These tests cover: PM portfolio aggregation (achieved/pending/overdue, and that the
portfolio percentage is computed from aggregate counts rather than averaged per-plant percentages),
Site Issues daily counts, the shared site-code filter (including the out-of-scope and empty-selection
cases), the washing sheet's preserved row colours, and the role gate on the download route.
"""
from __future__ import annotations

import io
from datetime import date, datetime, time, timezone

import pytest
from openpyxl import load_workbook

from app.core.models import Issue, IssueHistory, Plant
from app.issues.service import PLANT_TIMEZONE
from app.pmplan.tracking import PMTrackingActivity
from app.portal import daily_report
from app.scheduled import washing_cycles
from tests.conftest import login_user

openpyxl = pytest.importorskip("openpyxl")

GREEN = "C6EFCE"
YELLOW = "FFEB9C"
PINK = "FFCCCC"
RED = "FF9999"


def _kolkata(y, m, d, hh=12):
    return datetime(y, m, d, hh, tzinfo=PLANT_TIMEZONE)


def _seed_pm(db, plant_a, plant_b):
    db.add_all([
        # Plant A: 3 scheduled this period -> 1 achieved, 1 overdue, 1 due today (pending).
        PMTrackingActivity(plant_id=plant_a.id, equipment="Inverter", equipment_id="INV-01",
                           scheduled_on=date(2026, 12, 5), status="Approved"),
        PMTrackingActivity(plant_id=plant_a.id, equipment="Inverter", equipment_id="INV-02",
                           scheduled_on=date(2026, 12, 10), status="Scheduled"),
        PMTrackingActivity(plant_id=plant_a.id, equipment="Inverter", equipment_id="INV-03",
                           scheduled_on=date(2026, 12, 15), status="Scheduled"),
        # Plant B: 1 scheduled, fully achieved -- 100%, deliberately different from Plant A's mix
        # so a portfolio percentage averaged per-plant would read differently from the real one.
        PMTrackingActivity(plant_id=plant_b.id, equipment="ACCB", equipment_id="ACCB-01",
                           scheduled_on=date(2026, 12, 1), status="Approved"),
    ])
    db.commit()


def _seed_issues(db, plant_a):
    today = date(2026, 12, 15)
    raised_today = Issue(ticket_no="RPT-TODAY", plant_id=plant_a.id, description="Raised today",
                         severity="Medium", status="Open", vertical="Inverter",
                         created_at=_kolkata(2026, 12, 15, 9))
    solved_today = Issue(ticket_no="RPT-SOLVED", plant_id=plant_a.id, description="Solved today",
                         severity="Medium", status="Resolved", vertical="Inverter",
                         created_at=_kolkata(2026, 12, 10, 9))
    long_open = Issue(ticket_no="RPT-OLD", plant_id=plant_a.id, description="Still open",
                      severity="Medium", status="Assigned", vertical="Inverter",
                      created_at=_kolkata(2026, 11, 20, 9))
    critical_open = Issue(ticket_no="RPT-CRIT", plant_id=plant_a.id, description="Critical and open",
                          severity="Critical", status="Open", vertical="Inverter",
                          created_at=_kolkata(2026, 11, 25, 9))
    db.add_all([raised_today, solved_today, long_open, critical_open])
    db.flush()
    db.add(IssueHistory(issue_id=solved_today.id, action="status_change", status_from="Open",
                        status_to="Resolved", created_at=_kolkata(2026, 12, 15, 14)))
    db.commit()
    return today


@pytest.fixture
def plants(db):
    plant_a = Plant(site_code="RPT01", plant_name="Report Plant A", status="active")
    plant_b = Plant(site_code="RPT02", plant_name="Report Plant B", status="active")
    db.add_all([plant_a, plant_b])
    db.flush()
    db.commit()
    return plant_a, plant_b


# ── PM aggregation ────────────────────────────────────────────────────────

def test_pm_classification_counts_achieved_overdue_and_due_today_as_pending(db, plants):
    plant_a, plant_b = plants
    _seed_pm(db, plant_a, plant_b)
    user = login_user_stub("O&M Head")
    data = __import__("app.pmplan.sheets", fromlist=["pm_portfolio_report_data"]).pm_portfolio_report_data(
        db, user, plant_ids={plant_a.id}, today=date(2026, 12, 15))
    row = data["plants"][0]
    assert row["scheduled"] == 3
    assert row["achieved"] == 1
    assert row["overdue"] == 1
    assert row["pending"] == 1
    assert "INV 1/3" in row["equipment_summary"]
    assert "1 overdue" in row["equipment_summary"]


def test_pm_portfolio_percentage_is_from_aggregate_counts_not_averaged_per_plant(db, plants):
    plant_a, plant_b = plants
    _seed_pm(db, plant_a, plant_b)
    user = login_user_stub("O&M Head")
    from app.pmplan.sheets import pm_portfolio_report_data
    data = pm_portfolio_report_data(db, user, plant_ids={plant_a.id, plant_b.id}, today=date(2026, 12, 15))
    totals = data["totals"]
    assert totals["scheduled"] == 4
    assert totals["achieved"] == 2
    assert totals["overdue"] == 1
    assert totals["pending"] == 1
    # Aggregate: 2/4 = 50%. Averaging Plant A's 33% with Plant B's 100% would give ~67%.
    assert totals["achieved_pct"] == 50
    assert totals["overdue_pct"] == 25
    assert totals["pending_pct"] == 25


def test_pm_equipment_status_is_classified_done_pending_or_overdue(db, plants):
    plant_a, plant_b = plants
    _seed_pm(db, plant_a, plant_b)
    from app.pmplan.sheets import pm_portfolio_report_data
    data = pm_portfolio_report_data(db, login_user_stub("O&M Head"), plant_ids={plant_a.id}, today=date(2026, 12, 15))
    status = data["plants"][0]["equipment_status"]
    assert status == [{"code": "INV", "state": "overdue", "achieved": 1, "pending": 1, "overdue": 1, "total": 3}]


def test_pm_sheet_renders_a_dashboard_title_kpi_cards_and_equipment_dots(db, plants):
    plant_a, plant_b = plants
    _seed_pm(db, plant_a, plant_b)
    # A second equipment category on Plant A, so its row's "Equipment-wise PM Status" cell needs
    # more than one coloured dot -- the CellRichText path, not the single-equipment plain string.
    db.add(PMTrackingActivity(plant_id=plant_a.id, equipment="ACCB", equipment_id="ACCB-09",
                              scheduled_on=date(2026, 12, 1), status="Approved"))
    db.commit()
    from io import BytesIO
    from openpyxl import Workbook, load_workbook
    from app.pmplan.sheets import pm_portfolio_report_data, populate_pm_report_sheet
    data = pm_portfolio_report_data(db, login_user_stub("O&M Head"),
                                    plant_ids={plant_a.id, plant_b.id}, today=date(2026, 12, 15))
    wb = Workbook()
    ws = wb.active
    populate_pm_report_sheet(ws, data)
    assert "PREVENTIVE MAINTENANCE" in ws.cell(1, 1).value
    header_row = next(r for r in range(1, ws.max_row + 1) if ws.cell(r, 1).value == "S.No")
    assert [ws.cell(header_row, c).value for c in range(1, 11)] == [
        "S.No", "Site Code", "Plant Name", "Total Planned PM", "Achieved", "Achieved%",
        "Pending", "Pending%", "Overdue", "Overdue%",
    ]
    data_rows = {ws.cell(r, 2).value: r for r in range(header_row + 1, ws.max_row + 1)}
    assert set(data_rows) == {"RPT01", "RPT02"}
    ri = data_rows["RPT01"]
    eq_cell_text = str(ws.cell(ri, 11).value)
    assert "INV" in eq_cell_text and "AC" in eq_cell_text
    assert ws.cell(ri, 6).number_format == '0"%"'
    assert any(str(cf.sqref).startswith("F") for cf in ws.conditional_formatting)

    # The multi-equipment cell must be real, well-formed rich text, not a save-time crash waiting
    # to happen: round-trip it and check both equipment labels carry their own dot colour.
    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    reopened = load_workbook(buf, rich_text=True).active
    blocks = list(reopened.cell(ri, 11).value)
    texts = [str(getattr(block, "text", block)) for block in blocks]
    assert any("INV" in t for t in texts)
    assert any("AC" in t for t in texts)


def test_pm_report_handles_a_plant_with_no_pm_tasks(db, plants):
    plant_a, plant_b = plants
    from app.pmplan.sheets import pm_portfolio_report_data
    data = pm_portfolio_report_data(db, login_user_stub("O&M Head"), plant_ids={plant_a.id}, today=date(2026, 12, 15))
    row = data["plants"][0]
    assert row == {
        "site_code": "RPT01", "plant_name": "Report Plant A",
        "scheduled": 0, "achieved": 0, "pending": 0, "overdue": 0,
        "achieved_pct": None, "pending_pct": None, "overdue_pct": None,
        "equipment_summary": "", "equipment_status": [],
    }
    assert data["totals"]["achieved_pct"] == 0


# ── Site Issues daily counts ─────────────────────────────────────────────

def test_site_issues_counts_use_the_reports_own_today_not_a_dashboard_range(db, plants):
    plant_a, _ = plants
    today = _seed_issues(db, plant_a)
    from app.issues.importer import issues_report_data
    data = issues_report_data(db, login_user_stub("O&M Head"), plant_ids={plant_a.id}, today=today)
    assert data["raised_today"] == 1
    assert data["solved_today"] == 1
    # RPT-TODAY (Open), RPT-OLD (Assigned), RPT-CRIT (Open) are all still open; RPT-SOLVED is Resolved.
    assert data["current_open"] == 3
    tickets = {row["ticket_no"] for row in data["register"]}
    assert tickets == {"RPT-TODAY", "RPT-SOLVED", "RPT-OLD", "RPT-CRIT"}


def test_site_issues_priority_column_reuses_severity(db, plants):
    plant_a, _ = plants
    today = _seed_issues(db, plant_a)
    from app.issues.importer import issues_report_data
    data = issues_report_data(db, login_user_stub("O&M Head"), plant_ids={plant_a.id}, today=today)
    by_ticket = {row["ticket_no"]: row for row in data["register"]}
    assert by_ticket["RPT-CRIT"]["severity"] == "Critical"
    assert by_ticket["RPT-TODAY"]["severity"] == "Medium"


def test_site_issues_severity_breakdowns_have_exactly_the_three_real_tiers(db, plants):
    """One bucket per level, always present, including the levels nothing landed in.

    A breakdown that omits an empty tier reads as "no Low tickets exist" rather than "none
    today", and the row silently changes shape from day to day. Low became a tier of its own on
    2026-12-28; before that it was an alias for Medium and there were two.
    """
    plant_a, _ = plants
    today = _seed_issues(db, plant_a)
    from app.issues.importer import issues_report_data
    data = issues_report_data(db, login_user_stub("O&M Head"), plant_ids={plant_a.id}, today=today)
    # RPT-TODAY (Open, Medium), RPT-OLD (Assigned, Medium), RPT-CRIT (Open, Critical) are open.
    assert data["current_open_by_severity"] == {"Critical": 1, "Medium": 2, "Low": 0}
    assert data["raised_today_by_severity"] == {"Critical": 0, "Medium": 1, "Low": 0}
    assert data["solved_today_by_severity"] == {"Critical": 0, "Medium": 1, "Low": 0}


def test_mttr_and_sla_met_are_derived_from_created_etc_and_resolution_timestamps(db, plants):
    plant_a, _ = plants
    from app.issues.importer import issues_report_data

    on_time = Issue(ticket_no="RPT-MTTR-OK", plant_id=plant_a.id, description="Resolved inside its deadline",
                   severity="Medium", status="Resolved", vertical="Inverter",
                   created_at=_kolkata(2026, 12, 14, 10), etc_at=_kolkata(2026, 12, 16, 10))
    late = Issue(ticket_no="RPT-MTTR-LATE", plant_id=plant_a.id, description="Resolved past its deadline",
                severity="Medium", status="Resolved", vertical="Inverter",
                created_at=_kolkata(2026, 12, 10, 0), etc_at=_kolkata(2026, 12, 11, 0))
    db.add_all([on_time, late])
    db.flush()
    db.add_all([
        IssueHistory(issue_id=on_time.id, action="status_change", status_from="Open", status_to="Resolved",
                    created_at=_kolkata(2026, 12, 15, 8)),
        IssueHistory(issue_id=late.id, action="status_change", status_from="Open", status_to="Resolved",
                    created_at=_kolkata(2026, 12, 15, 12)),
    ])
    db.commit()

    data = issues_report_data(db, login_user_stub("O&M Head"), plant_ids={plant_a.id}, today=date(2026, 12, 15))
    # on_time: 12-14 10:00 -> 12-15 08:00 = 22h, met (resolved before 12-16 10:00).
    # late: 12-10 00:00 -> 12-15 12:00 = 132h, missed (deadline was 12-11 00:00).
    assert data["mttr_avg_hours"] == round((22 + 132) / 2, 1)
    assert data["sla_met_percent"] == 50


def test_site_issues_sheet_renders_a_dashboard_title_and_kpi_cards(db, plants):
    plant_a, _ = plants
    today = _seed_issues(db, plant_a)
    from openpyxl import Workbook
    from app.issues.importer import issues_report_data, populate_issues_report_sheet
    data = issues_report_data(db, login_user_stub("O&M Head"), plant_ids={plant_a.id}, today=today)
    wb = Workbook()
    ws = wb.active
    populate_issues_report_sheet(ws, data)
    assert "SITE ISSUES REGISTER" in ws.cell(1, 1).value
    header_row = next(r for r in range(1, ws.max_row + 1) if ws.cell(r, 1).value == "Site Code")
    assert [ws.cell(header_row, c).value for c in range(1, 8)] == [
        "Site Code", "Plant Name", "Issue ID", "Issue Category", "Issue Title", "Status", "Priority",
    ]
    tickets = {ws.cell(r, 3).value: r for r in range(header_row + 1, ws.max_row + 1)}
    assert "RPT-CRIT" in tickets
    assert "Critical" in str(ws.cell(tickets["RPT-CRIT"], 7).value)
    assert "Open" in str(ws.cell(tickets["RPT-CRIT"], 6).value)


# ── Combined workbook / plant scope ──────────────────────────────────────

def _monkeypatch_washing(monkeypatch, plant_a, plant_b):
    rows = [
        {"site_code": plant_a.site_code, "plant": plant_a.plant_name, "table_count": 100,
         "cycles_this_month": washing_cycles.MONTHLY_CYCLE_TARGET, "overdue_bucket": "on_track",
         "overdue_days": 0, "monthly_compliance_percent": 100, "cycle_grades": []},
        {"site_code": plant_b.site_code, "plant": plant_b.plant_name, "table_count": 80,
         "cycles_this_month": 0, "overdue_bucket": "7d", "overdue_days": 9,
         "monthly_compliance_percent": 10, "cycle_grades": []},
    ]

    def _fake_get_overview(db, user, *args, plant_ids=None, **kwargs):
        wanted = {plant_a.site_code, plant_b.site_code} if plant_ids is None else {
            plant_a.site_code if pid == plant_a.id else plant_b.site_code for pid in plant_ids
        }
        return {"plants": [row for row in rows if row["site_code"] in wanted]}

    monkeypatch.setattr(washing_cycles, "get_overview", _fake_get_overview)


def test_workbook_has_exactly_the_three_named_sheets(db, plants, monkeypatch):
    plant_a, plant_b = plants
    _monkeypatch_washing(monkeypatch, plant_a, plant_b)
    _seed_pm(db, plant_a, plant_b)
    _seed_issues(db, plant_a)
    content = daily_report.build_daily_report_bytes(db, login_user_stub("O&M Head"))
    book = load_workbook(io.BytesIO(content))
    assert book.sheetnames == ["Washing", "PM", "Site Issues"]


def test_washing_sheet_carries_its_own_compact_legend(db, plants, monkeypatch):
    plant_a, plant_b = plants
    _monkeypatch_washing(monkeypatch, plant_a, plant_b)
    content = daily_report.build_daily_report_bytes(db, login_user_stub("O&M Head"))
    sheet = book_sheet(content, "Washing")
    assert sheet.cell(1, 12).value == "Legend"
    labels = {sheet.cell(r, 13).value for r in range(2, 6)}
    assert labels == {"All cycles done", "On track", "Behind", "Late"}


def test_dashboard_filter_narrows_every_sheet_to_the_selected_plant(db, plants, monkeypatch):
    plant_a, plant_b = plants
    _monkeypatch_washing(monkeypatch, plant_a, plant_b)
    _seed_pm(db, plant_a, plant_b)
    _seed_issues(db, plant_a)
    content = daily_report.build_daily_report_bytes(db, login_user_stub("O&M Head"), site_codes=["RPT01"])
    book = load_workbook(io.BytesIO(content))
    # max_row now also spans the legend block in columns L/M (see _washing_legend), so this
    # reads only the populated plant rows in column B, not every row the sheet happens to touch.
    washing_codes = [v for v in (book["Washing"].cell(r, 2).value for r in range(2, book["Washing"].max_row + 1))
                     if v is not None]
    assert washing_codes == ["RPT01"]


def test_an_out_of_scope_site_code_is_rejected(db, plants, monkeypatch):
    plant_a, plant_b = plants
    _monkeypatch_washing(monkeypatch, plant_a, plant_b)
    with pytest.raises(ValueError):
        daily_report.build_daily_report_bytes(db, login_user_stub("O&M Head"), site_codes=["NOT-A-PLANT"])


def test_filtering_to_no_plants_still_produces_a_workbook(db, plants, monkeypatch):
    plant_a, plant_b = plants
    _monkeypatch_washing(monkeypatch, plant_a, plant_b)
    content = daily_report.build_daily_report_bytes(db, login_user_stub("O&M Head"), site_codes=[])
    book = load_workbook(io.BytesIO(content))
    washing_codes = [v for v in (book["Washing"].cell(r, 2).value for r in range(2, book["Washing"].max_row + 1))
                     if v is not None]
    assert washing_codes == []  # no plant rows, just the header and the sheet's own legend
    assert book["PM"] is not None
    assert book["Site Issues"] is not None


def test_washing_sheet_keeps_the_boards_row_colours(db, plants, monkeypatch):
    plant_a, plant_b = plants
    _monkeypatch_washing(monkeypatch, plant_a, plant_b)
    content = daily_report.build_daily_report_bytes(db, login_user_stub("O&M Head"))
    sheet = book_sheet(content, "Washing")
    fills = {
        sheet.cell(r, 2).value: (sheet.cell(r, 2).fill.fgColor.rgb or "")[-6:].upper()
        for r in range(2, sheet.max_row + 1)
    }
    assert fills[plant_a.site_code] == GREEN
    assert fills[plant_b.site_code] == RED


def book_sheet(content, name):
    return load_workbook(io.BytesIO(content))[name]


# ── Role gate (HTTP) ──────────────────────────────────────────────────────

def test_only_portfolio_roles_may_download_the_report(client, db):
    plant = Plant(site_code="RPT09", plant_name="Role Gate Plant", status="active")
    db.add(plant); db.commit()
    login_user(client, db, role="Site Engineer", email="rpt-se@example.com")
    response = client.get("/api/portal/daily-report")
    assert response.status_code == 403


def test_an_om_head_can_download_the_report(client, db, monkeypatch):
    plant_a = Plant(site_code="RPT10", plant_name="Head Report Plant", status="active")
    plant_b = Plant(site_code="RPT11", plant_name="Head Report Plant 2", status="active")
    db.add_all([plant_a, plant_b]); db.flush(); db.commit()
    _monkeypatch_washing(monkeypatch, plant_a, plant_b)
    login_user(client, db, role="O&M Head", email="rpt-head@example.com")
    response = client.get("/api/portal/daily-report")
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith(
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    assert "Solar91_Daily_Portfolio_Report_" in response.headers["content-disposition"]
    book = load_workbook(io.BytesIO(response.content))
    assert book.sheetnames == ["Washing", "PM", "Site Issues"]


def login_user_stub(role):
    """A lightweight stand-in for a signed-in user, for calling the data functions directly
    without a request -- only `.id` and `.role` are read by the functions under test here."""
    import uuid
    from types import SimpleNamespace
    return SimpleNamespace(id=uuid.uuid4(), role=role)
