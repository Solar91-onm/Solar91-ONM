"""A month's three cycles are its own, in the board's overview as much as in the cycle sheet.

Reported from the Module Cleaning board (all plants): with the status filter on "Extra cleaning",
plants whose three cycles had barely started were listed, every entry wearing the blue "After
cycles" badge. The overview sends about three months of reports in one read, and the post-cycle
flag was derived by running the cycle sequence over that whole window: once a month filled its
third cycle, every later day — in the NEXT month, and the one after — came back flagged as work
done after the three cycles.

The flag is derived per cycle month now, the same way `month_cycles` derives it for one plant.
"""
from __future__ import annotations

from datetime import timedelta

from app.core.timeutil import business_today
from tests.test_washing_cycles import BASE
from tests.test_washing_extra_mid_cycle import _picked, _team
from tests.test_washing_sheet import _sheet

TOTAL = 4  # _plant(db) configures 4 tables per cycle
ALL_TABLES = [1, 2, 3, 4]


def _overview_rows(client, plant, month):
    response = client.get("/api/scheduled/washing/overview", params={
        "month": month, "include_reports": "true", "report_days": 70,
    })
    assert response.status_code == 200, response.text
    return {row["report_date"]: row for row in response.json()["reports"]
            if row["plant_id"] == str(plant.id)}


def _cycles_rows(client, plant, month):
    response = client.get(f"{BASE}/plants/{plant.id}/cycles", params={"month": month})
    assert response.status_code == 200, response.text
    return {row["report_date"]: row for row in response.json()["reports"]}


def _previous_month_days(count):
    """`count` consecutive days ending on the last day of the previous month."""
    last = business_today().replace(day=1) - timedelta(days=1)
    return [last - timedelta(days=count - 1 - index) for index in range(count)]


def test_a_finished_month_does_not_make_the_next_months_days_post_cycle(client, db):
    plant, _head, _assignee = _team(client, db)
    p1, p2, p3 = _previous_month_days(3)
    this_month_day = business_today().replace(day=1)
    # Last month: all three cycles filled, four tables each.
    for day in (p1, p2, p3):
        assert _sheet(client, plant, [_picked(day, ALL_TABLES)]).status_code == 200
    # This month: the first ordinary day of a month whose Cycle 1 has only just begun.
    assert _sheet(client, plant, [_picked(this_month_day, ALL_TABLES)]).status_code == 200

    rows = _overview_rows(client, plant, business_today().strftime("%Y-%m"))
    today_row = rows[this_month_day.isoformat()]
    assert today_row["post_cycle"] is False, "this month's Cycle 1 day is not work after three cycles"
    assert today_row["is_extra"] is False
    # The per-plant cycle sheet has always said so; the board must agree with it.
    assert _cycles_rows(client, plant, this_month_day.strftime("%Y-%m"))[
        this_month_day.isoformat()]["post_cycle"] is False


def test_the_board_still_flags_a_day_that_really_did_fall_after_the_three_cycles(client, db):
    plant, _head, _assignee = _team(client, db)
    p1, p2, p3, p4 = _previous_month_days(4)
    for day in (p1, p2, p3, p4):
        assert _sheet(client, plant, [_picked(day, ALL_TABLES)]).status_code == 200

    rows = _overview_rows(client, plant, p1.strftime("%Y-%m"))
    assert rows[p4.isoformat()]["post_cycle"] is True, "the fourth day fell after all three cycles"
    for day in (p1, p2, p3):
        assert rows[day.isoformat()]["post_cycle"] is False, "a cycle's own days are not post-cycle"
