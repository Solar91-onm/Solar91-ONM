"""The Module Cleaning summary export groups plants by their status colour.

The board colours every plant: green when the month's cycles are done, yellow while it is on
track, pink when it is behind and red when it is late. The export used to list plants in the
board's order, so those colours were scattered through the sheet and the plants needing attention
had to be hunted for. They are now ordered green -> yellow -> behind -> late, which puts
everything that needs chasing together at the bottom.

Within one colour the board's own order is kept, so the export is stable between downloads.
"""
from __future__ import annotations

import io

import pytest

from app.scheduled import washing_cycles

openpyxl = pytest.importorskip("openpyxl")

GREEN = "C6EFCE"
YELLOW = "FFEB9C"
PINK = "FFCCCC"
RED = "FF9999"


def _plant(code, *, cycles=0, bucket="on_track", days=0):
    return {
        "site_code": code,
        "plant": code,
        "table_count": 100,
        "cycles_this_month": cycles,
        "overdue_bucket": bucket,
        "overdue_days": days,
        "monthly_compliance_percent": 50,
        "cycle_grades": [],
    }


@pytest.fixture
def sheet(monkeypatch):
    """Build the workbook from a known mix of statuses, deliberately out of colour order."""
    rows = [
        _plant("LATE01", bucket="7d", days=9),
        _plant("OK01"),
        _plant("DONE01", cycles=washing_cycles.MONTHLY_CYCLE_TARGET),
        _plant("BEHIND01", bucket="3d", days=3),
        _plant("OK02"),
        _plant("DONE02", cycles=washing_cycles.MONTHLY_CYCLE_TARGET),
    ]
    monkeypatch.setattr(washing_cycles, "get_overview",
                        lambda *args, **kwargs: {"plants": rows})
    payload = washing_cycles.export_summary_bytes(None, None, month="2026-11")
    book = openpyxl.load_workbook(io.BytesIO(payload))
    return book.active


def _codes(sheet):
    return [sheet.cell(r, 2).value for r in range(2, sheet.max_row + 1)]


def _fill(sheet, row):
    return (sheet.cell(row, 2).fill.fgColor.rgb or "")[-6:].upper()


def test_rows_are_grouped_green_then_yellow_then_behind_then_late(sheet):
    assert _codes(sheet) == ["DONE01", "DONE02", "OK01", "OK02", "BEHIND01", "LATE01"]


def test_each_group_carries_its_own_colour(sheet):
    assert [_fill(sheet, r) for r in range(2, 8)] == [GREEN, GREEN, YELLOW, YELLOW, PINK, RED]


def test_an_on_track_plant_is_yellow_rather_than_unfilled(sheet):
    # White was indistinguishable from an unstyled row, so "on track" read as "no data".
    on_track = _codes(sheet).index("OK01") + 2
    assert _fill(sheet, on_track) == YELLOW


def test_plants_sharing_a_colour_keep_the_boards_order(sheet):
    codes = _codes(sheet)
    assert codes.index("DONE01") < codes.index("DONE02")
    assert codes.index("OK01") < codes.index("OK02")


def test_the_sheet_still_has_its_headings_and_one_row_per_plant(sheet):
    assert sheet.cell(1, 1).value == "S.No"
    assert sheet.cell(1, 2).value == "Site code"
    assert sheet.max_row == 7          # one heading row plus six plants
    # The serial column is renumbered down the sorted sheet, not carried from the old order.
    assert [sheet.cell(r, 1).value for r in range(2, 8)] == [1, 2, 3, 4, 5, 6]
