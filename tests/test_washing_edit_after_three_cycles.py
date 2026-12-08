"""Editing a day's entry after the three cycles are complete.

Once cycle 3 is full the plant keeps cleaning, and a day's work can include tables the cycle
already holds. The engineer types the whole day in one list, as they always have. That used to
be refused outright -- "a table can be cleaned only once per cycle" -- which left the work with
nowhere to go but "+ Extra cleaning", which the month is never credited for.

The cycle work now stays on the entry being edited and the re-cleaned tables are saved as their
own ordinary entry on the same date, which is what the sheet already does for a new day.
"""
from tests.test_washing_cycles import BASE
from tests.test_washing_extra_mid_cycle import _picked, _rows, _team
from tests.test_washing_sheet import _days, _sheet


def _cycles(client, plant, month):
    return client.get(f"{BASE}/plants/{plant.id}/cycles", params={"month": month}).json()


def _fill(client, plant, days):
    """Cycles 1 and 2 full in a day each; cycle 3 split over the last two days."""
    d1, d2, d3, d4 = days
    assert _sheet(client, plant, [_picked(d1, [1, 2, 3, 4])]).status_code == 200
    assert _sheet(client, plant, [_picked(d2, [1, 2, 3, 4])]).status_code == 200
    assert _sheet(client, plant, [_picked(d3, [1, 2])]).status_code == 200
    assert _sheet(client, plant, [_picked(d4, [3, 4])]).status_code == 200


def test_a_days_re_clean_is_saved_beside_the_cycle_work_on_the_same_date(client, db):
    plant, _head, _assignee = _team(client, db)
    days = _days(4, back=30)
    _fill(client, plant, days)
    month = days[0].strftime("%Y-%m")
    assert _cycles(client, plant, month)["summary"]["cycles_completed"] == 3

    last = [row for row in _rows(db, plant) if row.report_date == days[3]][0]
    # The whole day as the engineer worked it: the tables that finish cycle 3, then a re-clean.
    patched = client.patch(f"{BASE}/daily-reports/{last.id}",
                           json={"tables_cleaned": 4, "table_numbers": [3, 4, 1, 2]})
    assert patched.status_code == 200, patched.text

    same_day = [row for row in _rows(db, plant) if row.report_date == days[3]]
    assert len(same_day) == 2, "the day holds its cycle work and the round that followed it"
    kept, surplus = same_day
    assert kept.id == last.id
    assert kept.cleaned_table_codes == ["Table 003", "Table 004"]
    assert kept.tables_cleaned == 2
    assert surplus.cleaned_table_codes == ["Table 001", "Table 002"]
    assert surplus.tables_cleaned == 2
    # Not re-cleaning in the "+ Extra cleaning" sense: the month is credited for this.
    assert surplus.is_extra is False
    # The three cycles stand; the extra round did not invent a fourth.
    assert _cycles(client, plant, month)["summary"]["cycles_completed"] == 3


def test_the_surplus_entry_is_reported_as_work_after_the_cycles(client, db):
    plant, _head, _assignee = _team(client, db)
    days = _days(4, back=30)
    _fill(client, plant, days)
    last = [row for row in _rows(db, plant) if row.report_date == days[3]][0]
    assert client.patch(f"{BASE}/daily-reports/{last.id}",
                        json={"tables_cleaned": 4, "table_numbers": [3, 4, 1, 2]}).status_code == 200

    month = days[0].strftime("%Y-%m")
    reports = _cycles(client, plant, month)["reports"]
    on_day = [row for row in reports if row["report_date"] == days[3].isoformat()]
    assert len(on_day) == 2
    assert [row["is_extra"] for row in on_day] == [False, False]
    assert any(row["post_cycle"] for row in on_day), "the round reads as work after the cycles"


def test_a_repeat_while_a_cycle_is_still_running_is_still_refused(client, db):
    """The split is for work after the plan is met. Inside a running cycle a repeated table is a
    real mistake: counting it twice would make the cycle look finished with tables left dirty."""
    plant, _head, _assignee = _team(client, db)
    d1, d2, d3, d4 = _days(4, back=30)
    assert _sheet(client, plant, [_picked(d1, [1, 2, 3, 4])]).status_code == 200
    assert _sheet(client, plant, [_picked(d2, [1, 2])]).status_code == 200
    assert _sheet(client, plant, [_picked(d3, [3])]).status_code == 200

    month = d1.strftime("%Y-%m")
    assert _cycles(client, plant, month)["summary"]["cycles_completed"] == 1

    running = [row for row in _rows(db, plant) if row.report_date == d3][0]
    refused = client.patch(f"{BASE}/daily-reports/{running.id}",
                           json={"tables_cleaned": 2, "table_numbers": [3, 1]})
    assert refused.status_code == 409, refused.text
    assert "only once per cycle" in refused.json()["detail"]
    assert len([row for row in _rows(db, plant) if row.report_date == d3]) == 1, \
        "a refused edit writes nothing"


def test_an_edit_with_no_repeat_still_saves_as_one_entry(client, db):
    plant, _head, _assignee = _team(client, db)
    days = _days(4, back=30)
    _fill(client, plant, days)
    last = [row for row in _rows(db, plant) if row.report_date == days[3]][0]
    assert client.patch(f"{BASE}/daily-reports/{last.id}",
                        json={"tables_cleaned": 2, "table_numbers": [3, 4]}).status_code == 200
    assert len([row for row in _rows(db, plant) if row.report_date == days[3]]) == 1
