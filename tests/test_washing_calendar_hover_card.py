"""The plant's Module Cleaning calendar shows a date on a card beside it, not in an overlay.

Clicking a date used to open a side drawer, and "View details" inside that drawer opened a second
overlay on top of it. Both are gone from this calendar: hovering (or tapping) a date shows a small
card anchored beside the day, carrying what was actually saved for it -- status and cycle, tables
cleaned, which tables, the reason a day was not done, the remark, who recorded it -- and the one
action the day has, "Record this date".

Nothing here may be invented: a section with no saved value is not drawn at all, and the card is
built from the month already loaded, so hovering never asks the server for anything.

Rendering is `assets/js/operations-calendar.js`, loaded in node with the browser globals stubbed,
the same harness `test_washing_extra_calendar_view.py` uses.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CALENDAR = ROOT / "assets" / "js" / "operations-calendar.js"
STYLES = ROOT / "assets" / "css" / "calendar.css"

EXPORTS = ("renderWashingHoverCard", "renderModal", "renderEventDetail", "isPlantWashingCalendar")
EXPORT_LINE = "  global.Solar91PortalCalendar = { render: render };"

TODAY = "2026-12-15"
CYCLES = [
    {"cycle_no": 1, "start_date": "2026-12-01", "due_date": "2026-12-10", "state": "Completed",
     "confirmed": 120, "pending": 0},
    {"cycle_no": 2, "start_date": "2026-12-11", "due_date": "2026-12-20", "state": "In progress",
     "confirmed": 56, "pending": 24},
    {"cycle_no": 3, "start_date": "2026-12-21", "due_date": "2026-12-31", "state": "Upcoming",
     "confirmed": 0, "pending": 0},
]


def _event(**over):
    """One saved washing day as loadLiveWashing builds it."""
    event = {
        "date": "2026-12-14", "title": "56 tables cleaned", "status": "Completed",
        "isExtra": False, "isPostCycle": False, "plantSiteCode": "ABH01", "plantName": "Abhaneri",
        "cycleNo": 2, "cycleCompleted": False, "tablesCleaned": 56, "tablesList": "101–156",
        "reviewStatus": "Confirmed", "jobStatus": "Done", "reportedBy": "Jp Saini",
        "remarks": "", "exceptionReason": "", "reportId": "r1", "canEdit": False,
        "canDelete": False, "source": "Saved daily report", "kind": "report",
    }
    event.update(over)
    return event


@pytest.fixture(scope="module")
def render():
    source = CALENDAR.read_text(encoding="utf-8")
    assert source.count(EXPORT_LINE) == 1, "the calendar module's export line moved"

    def call(events, date, *, role="O&M Head", month="2026-12", reviews=None):
        script = """
          global.window = global;
          global.document = { querySelector: () => null, querySelectorAll: () => [], addEventListener: () => {} };
          global.Solar91PortalFormat = { escape: (s) => String(s == null ? '' : s) };
          global.Solar91PortalAPI = { request: () => { throw new Error('the hover card must not fetch'); },
                                      can: () => true, currentUser: () => ({ role: ROLE }) };
          const fs = require('fs');
          eval(fs.readFileSync('./assets/js/extra-cleaning.js', 'utf8'));
          let src = fs.readFileSync('./assets/js/operations-calendar.js', 'utf8');
          src = src.replace(%s, '  global.__i = { %s };');
          eval(src);
          const I = global.__i;
          const input = JSON.parse(process.argv[1]);
          const context = { type: 'washing', plantCode: 'ABH01' };
          const state = {
            events: input.events, month: input.month, requestId: 1, liveWashing: true,
            washingDataToday: input.today, pinnedDate: '', modalDate: input.date,
            detailEventIndex: 0, modalSearch: '', modalPlant: '', modalStatus: 'all',
            modalEquipment: '',
            washingReports: input.reviews,
            extraDeleteConfirmId: '', extraDeleting: false, extraDeleteError: '',
            extraConverting: false, extraConvertError: '', extraReviewing: '',
            extraReviewError: '', extraRejectConfirmId: '',
            washingPlant: { site_code: 'ABH01', plant: 'Abhaneri', table_count: 120,
                            assignee_name: 'Jp Saini', cycles: input.cycles }
          };
          process.stdout.write(JSON.stringify({
            card: I.renderWashingHoverCard(state, input.date),
            drawer: I.renderModal(state, context),
            detail: I.renderEventDetail(state, context),
            isPlantWashing: I.isPlantWashingCalendar(state, context)
          }));
        """ % (json.dumps(EXPORT_LINE), ", ".join(EXPORTS))
        script = script.replace("ROLE", json.dumps(role))
        payload = {"events": events, "date": date, "today": TODAY, "cycles": CYCLES,
                   "month": month, "reviews": reviews or []}
        run = subprocess.run(
            ["node", "-e", script, json.dumps(payload)],
            cwd=ROOT, capture_output=True, text=True, encoding="utf-8", timeout=30,
        )
        assert run.returncode == 0, run.stderr or run.stdout
        return json.loads(run.stdout)

    return call


# ── what the card says ─────────────────────────────────────────────────────


def test_a_completed_day_shows_its_status_tables_range_remark_and_recorder(render):
    out = render([_event(remarks="Water pressure low in the afternoon")], "2026-12-14")
    card = out["card"]

    assert "Cycle 2" in card and "Completed" in card
    assert "Tables cleaned" in card and ">56<" in card
    assert "Table range" in card and "101–156" in card
    assert "Remark" in card and "Water pressure low in the afternoon" in card
    assert "Recorded by" in card and "Jp Saini" in card
    # the cycle line is the plant's own figures, not a repeat of the day
    assert "56 of 120 tables confirmed" in card and "24 awaiting review" in card


def test_only_the_om_head_and_assignee_see_the_days_figures(render):
    """Anyone else looking at the same plant calendar still sees the day's status, but not the
    breakdown that only the O&M Head and the plant's Assignee review and confirm against."""
    for role in ("Site Engineer", "Supervisor", "Administration", "Viewer"):
        card = render([_event(remarks="Water pressure low in the afternoon")], "2026-12-14", role=role)["card"]
        assert "Completed" in card, role
        assert "Tables cleaned" not in card, role
        assert "Table range" not in card, role
        assert "Remark" not in card, role
        assert "Recorded by" not in card, role
        assert "awaiting review" not in card, role
        assert "tables confirmed" not in card, role

    for role in ("O&M Head", "Assignee"):
        card = render([_event(remarks="Water pressure low in the afternoon")], "2026-12-14", role=role)["card"]
        assert "Tables cleaned" in card and "Remark" in card and "Recorded by" in card, role


def test_a_section_with_nothing_saved_is_not_drawn_at_all(render):
    out = render([_event()], "2026-12-14")
    card = out["card"]

    assert "Remark" not in card, "a day with no remark must not show an empty remark row"
    assert "Reason" not in card, "a completed day has no exception reason"
    assert "Table range" in card, "the values that ARE saved still show"


def test_a_day_that_was_not_done_shows_the_saved_reason_and_no_table_figures(render):
    out = render([_event(title="No module cleaning reported", status="Completed",
                         jobStatus="Not done", tablesCleaned=0, tablesList="",
                         exceptionReason="Rain", remarks="Heavy rain all day")], "2026-12-14")
    card = out["card"]

    assert "Not done" in card
    assert "Reason" in card and "Rain" in card
    assert "Remark" in card and "Heavy rain all day" in card
    assert "Tables cleaned" not in card and "Table range" not in card


def test_a_day_awaiting_review_says_so(render):
    out = render([_event(status="Awaiting confirmation", reviewStatus="Pending")], "2026-12-14")
    assert "Awaiting review" in out["card"]


def test_extra_and_post_cycle_days_keep_their_own_meaning(render):
    extra = render([_event(isExtra=True, title="10 tables re-cleaned (extra)",
                           tablesCleaned=10, tablesList="1–10")], "2026-12-14")["card"]
    after = render([_event(isPostCycle=True)], "2026-12-14")["card"]

    assert "During cycle 2" in extra and "never counted" in extra
    assert "After cycle 2" in after and "counts towards the month" in after


def test_a_past_date_with_no_record_reads_as_not_recorded_without_inventing_a_reason(render):
    out = render([], "2026-12-12")
    card = out["card"]

    assert "Not recorded" in card
    assert "No Module Cleaning report has been saved for this date." in card
    assert "Reason" not in card and "Remark" not in card


def test_a_date_still_ahead_is_not_called_not_recorded(render):
    card = render([], "2026-12-28")["card"]
    assert "Not recorded" not in card
    assert "This date has not arrived yet." in card


def test_the_card_carries_record_this_date_only_where_the_sheet_accepts_one(render):
    missing = render([], "2026-12-12")["card"]
    recorded = render([_event(date="2026-12-12")], "2026-12-12")["card"]
    ahead = render([], "2026-12-28")["card"]

    assert 'data-calendar-action="record-selected-day"' in missing and "2026-12-12" in missing
    assert "record-selected-day" not in recorded, "the day already has a report"
    assert "record-selected-day" not in ahead, "the date has not arrived"


def test_a_supervisor_is_offered_no_recording_action(render):
    card = render([], "2026-12-12", role="Supervisor")["card"]
    assert "record-selected-day" not in card


# ── the overlays are gone from this calendar ───────────────────────────────


def test_clicking_a_date_on_this_calendar_opens_no_drawer_and_no_nested_overlay(render):
    out = render([_event()], "2026-12-14")

    assert out["isPlantWashing"] is True
    assert out["drawer"] == "", "the date drawer must not be drawn on the plant cleaning calendar"
    assert out["detail"] == "", "the nested View details overlay must not be drawn either"


def test_the_date_click_pins_the_card_instead_of_opening_the_drawer():
    source = CALENDAR.read_text(encoding="utf-8")
    assert "if (isPlantWashingCalendar(state, context)) {" in source
    assert "showCalendarHoverCard(host, state, context, action, true)" in source
    # the hover is no longer switched off for this calendar
    assert "if (state.liveWashing && state.washingPlant) return;" not in source


def test_the_card_is_built_from_the_month_already_loaded(render):
    """The API stub throws if it is called: hovering a date must not fetch anything."""
    out = render([_event()], "2026-12-14")
    assert "Cycle 2" in out["card"]


def test_the_card_keeps_the_pointer_and_is_styled_as_a_card_not_an_overlay():
    styles = STYLES.read_text(encoding="utf-8")
    source = CALENDAR.read_text(encoding="utf-8")

    assert ".ep-calendar__wash-hover-card--day" in styles
    assert "pointer-events: auto" in styles, "the card must stay usable when the pointer moves onto it"
    assert "if (hoverCardPinned(host)) return;" in source, "a pinned card does not close on pointer-out"
    assert "positionWashingTooltip(host, day)" in source, "the card is repositioned near the edges"
    assert "ep-calendar__modal--drawer" not in source.split("function renderWashingHoverCard")[1][:4000]


# ── the day's actions moved onto the card with it ──────────────────────────


def test_a_day_awaiting_a_decision_carries_approve_and_reject_on_the_card(render):
    """The removed overlay was the calendar's only path to a review. The card carries it now,
    with extra-cleaning.js's own buttons, so the board and the card cannot drift apart."""
    out = render([_event(status="Awaiting confirmation", reviewStatus="Pending")], "2026-12-14",
                 reviews=[{"id": "r1", "can_review": True, "review_status": "Pending"}])
    card = out["card"]

    assert "Approve" in card and "Reject" in card
    assert 'data-report-id="r1"' in card


def test_a_viewer_the_server_did_not_clear_is_offered_no_decision(render):
    out = render([_event(status="Awaiting confirmation", reviewStatus="Pending")], "2026-12-14",
                 reviews=[{"id": "r1", "can_review": False, "review_status": "Pending"}])
    assert "Approve" not in out["card"]


def test_extra_cleaning_keeps_its_three_actions_where_the_server_allows_them(render):
    out = render([_event(isExtra=True, reportId="x1", canEdit=True, canDelete=True)], "2026-12-14")
    card = out["card"]

    assert "Edit extra cleaning" in card
    assert "Count as cleaning (not extra)" in card
    assert "Remove extra cleaning" in card


def test_extra_cleaning_shows_no_actions_to_a_viewer_who_may_not_change_it(render):
    card = render([_event(isExtra=True, reportId="x1", canEdit=False)], "2026-12-14")["card"]
    assert "Edit extra cleaning" not in card and "Remove extra cleaning" not in card
