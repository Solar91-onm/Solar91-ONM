"""Editing a day whose work finishes its cycle and carries on into the next one.

The sheet rolls a new day over on its own: when the tables an engineer types include some the
running cycle already holds, and the rest exactly finish that cycle, the day is saved as two
ordinary entries on the same date -- the cycle work, then the start of the next cycle.

An engineer's way to correct a day is to edit it until it is approved, so the edit path performs
the same roll-over. This is narrower than the split after all three cycles are full (see
tests/test_washing_edit_after_three_cycles.py): here the fresh tables must finish the cycle
EXACTLY. A repeat with tables still to be cleaned is re-cleaning, and stays refused.
"""
from tests.test_washing_cycles import BASE
from tests.test_washing_extra_mid_cycle import _picked, _rows, _team
from tests.test_washing_sheet import _days, _sheet

TOTAL = 4  # the cycle setup in _team configures four tables


def _cycles(client, plant, month):
    return client.get(f"{BASE}/plants/{plant.id}/cycles", params={"month": month}).json()


def _on(db, plant, day):
    return [row for row in _rows(db, plant) if row.report_date == day]


def _running_cycle(client, db, plant, days):
    """Cycle 1 three tables deep: tables 1-2 on day one, table 3 on day two (the day to edit)."""
    assert _sheet(client, plant, [_picked(days[0], [1, 2])]).status_code == 200
    assert _sheet(client, plant, [_picked(days[1], [3])]).status_code == 200
    assert _cycles(client, plant, days[0].strftime("%Y-%m"))["summary"]["cycles_completed"] == 0
    return _on(db, plant, days[1])[0]


def test_an_edit_that_finishes_the_cycle_rolls_its_repeats_into_the_next_one(client, db):
    plant, _head, _assignee = _team(client, db)
    days = _days(4, back=30)
    report = _running_cycle(client, db, plant, days)

    # The whole day as the crew worked it: table 4 finished cycle 1, then they started again.
    patched = client.patch(f"{BASE}/daily-reports/{report.id}",
                           json={"tables_cleaned": 4, "table_numbers": [3, 4, 1, 2]})
    assert patched.status_code == 200, patched.text

    same_day = _on(db, plant, days[1])
    assert len(same_day) == 2, "the day holds the end of cycle 1 and the start of cycle 2"
    kept, rolled = same_day
    assert kept.id == report.id
    assert kept.cleaned_table_codes == ["Table 003", "Table 004"]
    assert kept.tables_cleaned == 2
    assert rolled.cleaned_table_codes == ["Table 001", "Table 002"]
    assert rolled.tables_cleaned == 2
    # An ordinary entry, not "+ Extra cleaning": the month is credited for it.
    assert rolled.is_extra is False
    assert kept.cycle_no == 1
    assert rolled.cycle_no == 2, "the repeats begin the next cycle on the same date"

    month = days[0].strftime("%Y-%m")
    assert _cycles(client, plant, month)["summary"]["cycles_completed"] == 1


def test_the_rolled_over_work_counts_towards_the_next_cycle(client, db):
    plant, _head, _assignee = _team(client, db)
    days = _days(4, back=30)
    report = _running_cycle(client, db, plant, days)
    assert client.patch(f"{BASE}/daily-reports/{report.id}",
                        json={"tables_cleaned": 4, "table_numbers": [3, 4, 1, 2]}).status_code == 200

    # Cycle 2 already holds tables 1-2 from the roll-over, so the next day finishes it.
    assert _sheet(client, plant, [_picked(days[2], [3, 4])]).status_code == 200
    month = days[0].strftime("%Y-%m")
    assert _cycles(client, plant, month)["summary"]["cycles_completed"] == 2
    assert _on(db, plant, days[2])[0].cycle_no == 2


def test_an_edit_that_leaves_tables_uncleaned_is_refused_whole(client, db):
    """One fresh table where the cycle needs two: this is re-cleaning, and counting it would make
    cycle 1 look finished with table 4 still dirty."""
    plant, _head, _assignee = _team(client, db)
    days = _days(4, back=30)
    report = _running_cycle(client, db, plant, days)

    refused = client.patch(f"{BASE}/daily-reports/{report.id}",
                           json={"tables_cleaned": 2, "table_numbers": [3, 1]})
    assert refused.status_code == 409, refused.text
    assert "only once per cycle" in refused.json()["detail"]
    assert len(_on(db, plant, days[1])) == 1, "a refused edit writes nothing"
    assert _on(db, plant, days[1])[0].cleaned_table_codes == ["Table 003"]


def test_a_single_table_finish_still_rolls_the_repeats_over(client, db):
    """The smallest roll-over there is: one table closes cycle 1 and the rest of the day opens
    cycle 2. Only one of the three monthly cycles is complete here, so the split is granted by
    the exact-finish rule and not by the after-three-cycles one."""
    plant, _head, _assignee = _team(client, db)
    days = _days(4, back=30)
    assert _sheet(client, plant, [_picked(days[0], [1, 2, 3])]).status_code == 200
    assert _sheet(client, plant, [_picked(days[1], [4])]).status_code == 200
    month = days[0].strftime("%Y-%m")
    assert _cycles(client, plant, month)["summary"]["cycles_completed"] == 1

    report = _on(db, plant, days[1])[0]
    patched = client.patch(f"{BASE}/daily-reports/{report.id}",
                           json={"tables_cleaned": 3, "table_numbers": [4, 1, 2]})
    assert patched.status_code == 200, patched.text
    kept, rolled = _on(db, plant, days[1])
    assert kept.cleaned_table_codes == ["Table 004"]
    assert rolled.cleaned_table_codes == ["Table 001", "Table 002"]
    assert rolled.cycle_no == 2
