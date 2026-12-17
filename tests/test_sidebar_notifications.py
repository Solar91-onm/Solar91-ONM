"""The sidebar's notification dots: GET /api/notifications/sidebar.

Covers what the endpoint promises each dot:

* Module Cleaning and PM count DISTINCT PLANTS awaiting approval, never report/activity rows --
  two pending reports on one plant is still one dot.
* Module Cleaning counts only TODAY's plants still awaiting an Assignee/O&M Head decision --
  not entries submitted, and not an older unreviewed backlog.
* Requirements counts individual open tickets, not plants -- the opposite rule, by design.
* Site Issues, Inverter breakdowns and String breakdowns are three separate, non-overlapping
  figures: an Inverter- or String-vertical ticket is never double-counted into the general figure.
* The general Site Issues figure counts every open ticket, however old.
* A plant with nothing pending is absent from the per-plant map entirely (no zero entries).
* Every count is scoped exactly like the page it links to -- a plant or record outside the
  caller's role/assignment is never counted, mirroring the existing Action Required tests.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from app.core.models import (Issue, Plant, PlantResponsibility, RequirementTicket,
                             UserPlantAssignment, WashingConfig, WashingDailyReport)
from app.core.timeutil import business_today
from app.pmplan.tracking import PMTrackingActivity
from pathlib import Path

from tests.conftest import login_user

BASE = "/api/notifications/sidebar"
ROOT = Path(__file__).resolve().parents[1]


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
        # The Module Cleaning badge counts today's unapproved plants, so a report meant to be
        # counted has to be dated today. Tests about older entries pass report_date explicitly.
        report_date=report_date or business_today(), job_status="Done", tables_cleaned=1,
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


def test_module_cleaning_counts_only_todays_plants_still_awaiting_a_decision(client, db):
    """The badge answers "how many plants am I holding up today?", not "how many entries came in"."""
    login_user(client, db, role="O&M Head", email="sidebar-head1d@example.com")
    today = business_today()

    waiting = _plant(db, "SB01D")
    _washing(db, waiting, review_status="Pending", report_date=today)

    # Decided today by an Assignee or O&M Head: no longer waiting on anyone.
    approved = _plant(db, "SB01E")
    _washing(db, approved, review_status="Confirmed", report_date=today)
    rejected = _plant(db, "SB01F")
    _washing(db, rejected, review_status="Rejected", report_date=today)

    # Still unreviewed, but from earlier days: backlog for the washing board, not a dot about today.
    stale = _plant(db, "SB01G")
    _washing(db, stale, review_status="Pending", report_date=today - timedelta(days=1))
    _washing(db, stale, review_status="Pending", report_date=today - timedelta(days=30))

    body = client.get(BASE).json()
    assert body["overview"]["washing_pending_plants"] == 1
    assert body["plants"]["by_site_code"]["SB01D"]["washing"] == 1
    for absent in ("SB01E", "SB01F", "SB01G"):
        assert absent not in body["plants"]["by_site_code"]


def test_module_cleaning_counts_a_plant_once_even_with_several_pending_entries_today(client, db):
    """Several entries filed today for one plant is still one plant waiting on a decision."""
    login_user(client, db, role="O&M Head", email="sidebar-head1h@example.com")
    today = business_today()
    plant = _plant(db, "SB01H")
    _washing(db, plant, review_status="Pending", cycle_no=1, report_date=today)
    _washing(db, plant, review_status="Pending", cycle_no=2, report_date=today)
    _washing(db, plant, review_status="Pending", cycle_no=3, report_date=today)

    body = client.get(BASE).json()
    assert body["overview"]["washing_pending_plants"] == 1
    assert body["plants"]["by_site_code"]["SB01H"]["washing"] == 3


def _spare(db, location, name, part, quantity, minimum):
    from app.core.models import InventoryCatalogue, InventoryItem
    from decimal import Decimal
    catalogue = InventoryCatalogue(item_code=f"ITM-{part}", item_name=name, part_number=part,
                                   category="Electrical", unit="pcs")
    db.add(catalogue)
    db.commit()
    db.refresh(catalogue)
    db.add(InventoryItem(legacy_id=f"INV-{part}", location_id=location.id,
                         plant_id=location.plant_id, catalogue_id=catalogue.id,
                         item_name=name, unit="pcs", quantity=Decimal(quantity),
                         reserved_quantity=Decimal("0"), damaged_quantity=Decimal("0"),
                         minimum_quantity=Decimal(minimum), payload={}))
    db.commit()


def _store(db, plant=None):
    from app.core.models import InventoryLocation
    row = InventoryLocation(kind="Plant" if plant else "Warehouse",
                            plant_id=plant.id if plant else None,
                            name=plant.plant_name if plant else "Central Warehouse")
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def test_spare_parts_dots_count_low_and_out_of_stock_items_separately(client, db):
    login_user(client, db, role="O&M Head", email="sidebar-inv1@example.com")
    store = _store(db, _plant(db, "SB90"))
    _spare(db, store, "Healthy", "H-90", "10", "3")
    _spare(db, store, "Low", "L-90", "3", "3")       # at the threshold is low, not out
    _spare(db, store, "Empty", "E-90", "0", "3")

    overview = client.get(BASE).json()["overview"]
    assert overview["spare_parts_low"] == 1
    assert overview["spare_parts_out"] == 1


def test_a_site_engineer_never_sees_warehouse_or_other_plant_stock_in_their_dots(client, db):
    engineer = login_user(client, db, role="Site Engineer", email="sidebar-inv2@example.com")
    mine, theirs = _plant(db, "SB91"), _plant(db, "SB92")
    db.add(UserPlantAssignment(user_id=engineer.id, plant_id=mine.id))
    db.commit()
    _spare(db, _store(db, mine), "Mine", "M-91", "0", "3")        # counts
    _spare(db, _store(db, theirs), "Theirs", "T-92", "0", "3")    # another plant: never
    _spare(db, _store(db), "Warehouse", "W-93", "0", "3")         # warehouse: never

    overview = client.get(BASE).json()["overview"]
    assert overview["spare_parts_out"] == 1
    assert overview["spare_parts_low"] == 0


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


def test_site_issues_counts_every_open_ticket_however_old(client, db):
    login_user(client, db, role="O&M Head", email="sidebar-head2b@example.com")
    plant = _plant(db, "SB02B")
    old = datetime.now(timezone.utc) - timedelta(days=30)
    _issue(db, plant, "SB02B-NEW", vertical=None)
    _issue(db, plant, "SB02B-OLD", vertical=None, created_at=old)
    _issue(db, plant, "SB02B-ACKED", vertical=None, status="Acknowledged")
    _issue(db, plant, "SB02B-DONE", vertical=None, status="Resolved")

    body = client.get(BASE).json()
    assert body["overview"]["open_site_issues"] == 3
    assert body["plants"]["by_site_code"]["SB02B"]["issues"] == 3


def test_a_missing_inventory_table_does_not_hide_the_other_dots(client, db):
    from sqlalchemy import text
    login_user(client, db, role="O&M Head", email="sidebar-head2c@example.com")
    _issue(db, _plant(db, "SB02C"), "SB02C-GEN", vertical=None)
    db.execute(text("DROP TABLE inventory_items"))
    db.commit()

    response = client.get(BASE)
    assert response.status_code == 200
    assert response.json()["overview"]["open_site_issues"] == 1
    assert response.json()["overview"]["spare_parts_low"] == 0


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


def test_health_shows_breakdowns_only_and_not_the_open_issue_backlog():
    """Health carries one dot: inverter + string breakdowns.

    The open-site-issue total was removed from beside Health on request. It is a standing
    backlog figure, not something that just happened, so as a badge it sat in the hundreds and
    never cleared -- an alarm that is always on is read as no alarm. The endpoint still returns
    `open_site_issues`, and the per-plant entries still carry their own `issues` count for the
    plant-list dots, which is where the number is actionable; it is only the portfolio-wide
    badge beside Health that is gone.
    """
    page = (ROOT / "frontend" / "templates" / "index.html").read_text(encoding="utf-8")
    health = page[page.index('data-nav="view:details:health"'):]
    health = health[:health.index("</button>")]

    assert 'data-nav-notify="health_breakdowns"' in health
    assert 'data-nav-notify="health_issues"' not in health, "the open-backlog dot is back on Health"

    script = (ROOT / "assets" / "js" / "sidebar-notifications.js").read_text(encoding="utf-8")
    assert 'data-nav-notify="health_issues"' not in script, "nothing may write that badge"
    assert 'data-nav-notify="health_breakdowns"' in script


def test_a_plants_info_and_health_dot_counts_breakdowns_only():
    """Same rule as the sidebar's Health dot, applied per plant in the Plants tab.

    `plantNotifyHTML` used to add the plant's open-ticket count into this badge, so a plant
    carrying a normal backlog wore a permanent amber number next to Info & Health. Only
    breakdowns are drawn now, and a dot that appears is always red, so it means something is
    down rather than something is outstanding.
    """
    nav = (ROOT / "assets" / "js" / "navigation.js").read_text(encoding="utf-8")
    block = nav[nav.index("function plantNotifyHTML"):]
    block = block[:block.index('} else if (pageId === "pm")')]

    assert "entry.inverter" in block and "entry.string" in block
    assert "entry.issues" not in block, "the open-ticket backlog is back in the plant dot"
    # An empty count renders nothing at all, so a plant with no breakdown shows no badge.
    assert "if (!count) return \"\";" in nav
