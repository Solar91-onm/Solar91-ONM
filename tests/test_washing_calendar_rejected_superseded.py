"""A rejected Module Cleaning report that gets resubmitted leaves its old row in the database
(`_assert_single_sheet_report_date` only blocks a second Pending/Confirmed report for a date, not
a second Rejected one -- resubmission after rejection is a new row, not an edit of the old one).

The calendar used to turn every saved report into its own chip with no regard for this, so a
resubmitted-and-approved date kept showing its superseded Rejected chip (a red box) forever next
to the new Confirmed one (a green box), and the day's reported count looked doubled. This exercises
`dropSupersededRejectedEvents`, the function that now drops a Rejected report once a Pending or
Confirmed report exists for the same date, the same way the cycle-grade summary already treats a
Rejected report as superseded.

Loaded in node with the browser globals stubbed, the same harness `test_washing_sheet_rollover_ui.py`
and `test_washing_calendar_hover_card.py` use.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CALENDAR = ROOT / "assets" / "js" / "operations-calendar.js"

EXPORTS = ("dropSupersededRejectedEvents",)
EXPORT_LINE = "  global.Solar91PortalCalendar = { render: render };"


def _event(**over):
    event = {"date": "2026-12-09", "isExtra": False, "reviewStatus": "Confirmed", "reportId": "r1"}
    event.update(over)
    return event


def _run(events):
    source = CALENDAR.read_text(encoding="utf-8")
    assert source.count(EXPORT_LINE) == 1, "the calendar module's export line moved"
    script = """
      global.window = global;
      global.document = { querySelector: () => null, querySelectorAll: () => [], addEventListener: () => {} };
      global.Solar91PortalFormat = { escape: (s) => String(s == null ? '' : s) };
      global.Solar91PortalAPI = { request: () => Promise.resolve({}), can: () => true,
                                  currentUser: () => ({ role: 'O&M Head' }) };
      const fs = require('fs');
      eval(fs.readFileSync('./assets/js/extra-cleaning.js', 'utf8'));
      let src = fs.readFileSync('./assets/js/operations-calendar.js', 'utf8');
      src = src.replace(%s, '  global.__i = { %s };');
      eval(src);
      const events = JSON.parse(process.argv[1]);
      process.stdout.write(JSON.stringify(global.__i.dropSupersededRejectedEvents(events)));
    """ % (json.dumps(EXPORT_LINE), ", ".join(EXPORTS))
    run = subprocess.run(
        ["node", "-e", script, json.dumps(events)],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", timeout=30,
    )
    assert run.returncode == 0, run.stderr or run.stdout
    return json.loads(run.stdout)


def _ids(result):
    return sorted(event["reportId"] for event in result)


def test_a_rejected_report_is_dropped_once_the_same_date_has_a_confirmed_report():
    result = _run([
        _event(reportId="old-rejected", reviewStatus="Rejected"),
        _event(reportId="new-confirmed", reviewStatus="Confirmed"),
    ])
    assert _ids(result) == ["new-confirmed"]


def test_a_rejected_report_is_dropped_once_the_same_date_has_a_pending_report():
    result = _run([
        _event(reportId="old-rejected", reviewStatus="Rejected"),
        _event(reportId="new-pending", reviewStatus="Pending"),
    ])
    assert _ids(result) == ["new-pending"]


def test_a_rejected_report_with_no_later_report_on_its_date_still_shows():
    # Not every rejected day gets resubmitted; one with nothing else on its date must stay visible
    # so the rejection itself is not silently hidden from the calendar.
    result = _run([_event(reportId="only-rejected", reviewStatus="Rejected", date="2026-12-11")])
    assert _ids(result) == ["only-rejected"]


def test_a_rejected_report_on_a_different_date_is_unaffected():
    result = _run([
        _event(reportId="rejected-9th", reviewStatus="Rejected", date="2026-12-09"),
        _event(reportId="confirmed-10th", reviewStatus="Confirmed", date="2026-12-10"),
    ])
    assert set(_ids(result)) == {"rejected-9th", "confirmed-10th"}


def test_extra_cleaning_entries_are_never_dropped_even_when_rejected():
    # Several legitimate extra-cleaning entries can coexist on one date; a Rejected extra entry is
    # not "superseded" by an ordinary report the way a regular rejected-then-resubmitted row is.
    result = _run([
        _event(reportId="rejected-extra", reviewStatus="Rejected", isExtra=True),
        _event(reportId="confirmed-regular", reviewStatus="Confirmed", isExtra=False),
    ])
    assert set(_ids(result)) == {"rejected-extra", "confirmed-regular"}
