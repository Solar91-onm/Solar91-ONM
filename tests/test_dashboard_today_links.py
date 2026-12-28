"""The Dashboard's "Raised Today" and "Closed Today" figures must open the issues they counted.

Both numbers are clickable. A link is only honest if the list it opens holds exactly the tickets
the figure counted, and that is harder than it looks, because neither figure is a simple column:

* "Raised Today" counts ``Issue.created_at``, not ``Issue.occurred_at``. An issue that happened
  last week and was entered this morning is raised today. The issues API only filtered
  ``occurred_at`` before this, so the obvious link would have listed the wrong set.
* "Closed Today" counts a status *transition* recorded in ``IssueHistory``, not a column on the
  issue. A ticket resolved this morning and reopened this afternoon is still closed today, and
  neither ``Issue.status`` nor ``Issue.closed_on`` can find it.

Each test below asserts the tile's number and the list length agree, so the two cannot drift.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

import pytest

from app.core.models import Issue, IssueHistory, Plant
from tests.conftest import login_user
from tests.test_site_issue_responsibility_dialog import chromium  # noqa: F401  (pytest fixture)


def _tile(client, day):
    """The Dashboard tile's own totals for a single day, from the endpoint the tile reads."""
    stamp = day.date().isoformat()
    body = client.get(f"/api/portal/overview/range?start_date={stamp}&end_date={stamp}").json()
    return body["totals"]


def _get(client, **params):
    """GET /api/issues with the parameters properly URL-encoded.

    A raw `+00:00` offset in a query string decodes to a space and the endpoint answers 422, so
    the browser has to encode these too -- see buildIssuesQuery in assets/js/overview.js.
    """
    query = {k: (v.isoformat() if hasattr(v, "isoformat") else v) for k, v in params.items() if v}
    query["limit"] = 200
    body = client.get("/api/issues?" + urlencode(query)).json()
    return body if isinstance(body, list) else body.get("issues", [])


def _plant(db, code="LNK00001"):
    plant = Plant(site_code=code, plant_name="Link Test Plant", status="active")
    db.add(plant)
    db.commit()
    db.refresh(plant)
    return plant


def _issue(db, plant, *, ticket, created_at, occurred_at=None, status="Open"):
    issue = Issue(
        ticket_no=ticket, plant_id=plant.id, description="Synthetic", severity="Medium",
        status=status, occurred_at=occurred_at or created_at,
    )
    db.add(issue)
    db.commit()
    db.refresh(issue)
    # created_at is server-defaulted, so set it explicitly after the insert.
    issue.created_at = created_at
    db.commit()
    db.refresh(issue)
    return issue


def _closed(db, issue, when, status_to="Resolved"):
    entry = IssueHistory(issue_id=issue.id, action="issue.status", status_to=status_to)
    db.add(entry)
    db.commit()
    entry.created_at = when
    db.commit()
    return entry


IST = timezone(timedelta(hours=5, minutes=30))


@pytest.fixture()
def today_window():
    """Today's business day in plant time (IST), the window the tile counts in.

    This used to be UTC midnight to midnight, which is the assumption that hid a real bug: the
    link sent UTC bounds while the tile counted the IST day, so a ticket raised between 00:00
    and 05:30 IST was on the tile and missing from the list.
    """
    start = datetime.now(IST).replace(hour=0, minute=0, second=0, microsecond=0)
    return start, start + timedelta(days=1)


# ── Raised today ───────────────────────────────────────────────────────────────────────────

def test_raised_today_filters_on_entry_date_not_the_date_it_happened(client, db, today_window):
    """The distinguishing case: happened last week, entered this morning. It is raised today."""
    login_user(client, db)
    plant = _plant(db)
    start, end = today_window
    _issue(db, plant, ticket="LNK-1", created_at=start + timedelta(hours=9),
           occurred_at=start - timedelta(days=7))
    _issue(db, plant, ticket="LNK-2", created_at=start - timedelta(days=3),
           occurred_at=start + timedelta(hours=2))

    rows = _get(client, created_from=start, created_to=end, site_code=plant.site_code)
    tickets = {r["ticket_no"] for r in rows}
    assert tickets == {"LNK-1"}, "entered today should match; occurred today but entered earlier should not"


def test_the_raised_today_link_returns_exactly_the_number_the_tile_shows(client, db, today_window):
    login_user(client, db)
    plant = _plant(db)
    start, end = today_window
    for n in range(5):
        _issue(db, plant, ticket=f"LNK-T{n}", created_at=start + timedelta(hours=1 + n))
    for n in range(3):
        _issue(db, plant, ticket=f"LNK-Y{n}", created_at=start - timedelta(days=1, hours=n))

    # These two figures live on the range endpoint, not /api/portal/overview: they are anchored
    # to the selected reporting date, which is the range end.
    tile = _tile(client, start)
    counted = tile["issuesRaisedToday"]

    rows = _get(client, created_from=start, created_to=end, site_code=plant.site_code)
    assert counted == 5
    assert len(rows) == counted, "the list must hold exactly what the figure counted"


def test_created_to_is_exclusive_so_midnight_lands_on_one_day_only(client, db, today_window):
    """An issue entered at exactly 00:00:00 belongs to the day starting then, not the one ending."""
    login_user(client, db)
    plant = _plant(db)
    start, end = today_window
    _issue(db, plant, ticket="LNK-MID", created_at=end)  # exactly tomorrow 00:00

    rows = _get(client, created_from=start, created_to=end, site_code=plant.site_code)
    assert [r["ticket_no"] for r in rows] == []


# ── Closed today ───────────────────────────────────────────────────────────────────────────

def test_closed_today_finds_a_ticket_that_was_resolved_and_then_reopened(client, db, today_window):
    """The case a status column cannot answer. It was closed today; it is open now. Both true."""
    login_user(client, db)
    plant = _plant(db)
    start, end = today_window
    issue = _issue(db, plant, ticket="LNK-REOPEN", created_at=start - timedelta(days=4), status="Open")
    _closed(db, issue, start + timedelta(hours=10))

    rows = _get(client, solved_from=start, solved_to=end, site_code=plant.site_code)
    assert [r["ticket_no"] for r in rows] == ["LNK-REOPEN"]
    assert rows[0]["status"] == "Open", "still open, and still closed today -- both are true"


def test_a_ticket_closed_twice_in_one_day_is_listed_once(client, db, today_window):
    """EXISTS, not a join: two closing transitions in the window must not duplicate the row."""
    login_user(client, db)
    plant = _plant(db)
    start, end = today_window
    issue = _issue(db, plant, ticket="LNK-TWICE", created_at=start - timedelta(days=2))
    _closed(db, issue, start + timedelta(hours=9))
    _closed(db, issue, start + timedelta(hours=15), status_to="Closed")

    rows = _get(client, solved_from=start, solved_to=end, site_code=plant.site_code)
    assert [r["ticket_no"] for r in rows] == ["LNK-TWICE"]


def test_the_closed_today_link_returns_exactly_the_number_the_tile_shows(client, db, today_window):
    login_user(client, db)
    plant = _plant(db)
    start, end = today_window
    for n in range(4):
        issue = _issue(db, plant, ticket=f"LNK-C{n}", created_at=start - timedelta(days=5))
        _closed(db, issue, start + timedelta(hours=2 + n))
    older = _issue(db, plant, ticket="LNK-COLD", created_at=start - timedelta(days=9))
    _closed(db, older, start - timedelta(days=1))

    tile = _tile(client, start)
    counted = tile["issuesSolvedToday"]

    rows = _get(client, solved_from=start, solved_to=end, site_code=plant.site_code)
    assert counted == 4
    assert len(rows) == counted


def test_a_ticket_raised_just_after_ist_midnight_is_on_the_tile_and_in_the_list(client, db, today_window):
    """00:30 IST is 19:00 UTC the day before. The tile counts it as today; so must the link."""
    login_user(client, db)
    plant = _plant(db)
    start, end = today_window
    _issue(db, plant, ticket="LNK-EARLY", created_at=(start + timedelta(minutes=30)).astimezone(timezone.utc))
    _issue(db, plant, ticket="LNK-NOON", created_at=(start + timedelta(hours=12)).astimezone(timezone.utc))
    _issue(db, plant, ticket="LNK-EVE", created_at=(start - timedelta(minutes=30)).astimezone(timezone.utc))

    counted = _tile(client, start)["issuesRaisedToday"]
    rows = _get(client, created_from=start, created_to=end, site_code=plant.site_code)
    assert counted == 2
    assert {r["ticket_no"] for r in rows} == {"LNK-EARLY", "LNK-NOON"}


def test_a_ticket_closed_just_after_ist_midnight_is_on_the_tile_and_in_the_list(client, db, today_window):
    login_user(client, db)
    plant = _plant(db)
    start, end = today_window
    early = _issue(db, plant, ticket="LNK-CEARLY", created_at=start - timedelta(days=3))
    _closed(db, early, (start + timedelta(minutes=20)).astimezone(timezone.utc))
    late = _issue(db, plant, ticket="LNK-CPREV", created_at=start - timedelta(days=3))
    _closed(db, late, (start - timedelta(minutes=20)).astimezone(timezone.utc))

    counted = _tile(client, start)["issuesSolvedToday"]
    rows = _get(client, solved_from=start, solved_to=end, site_code=plant.site_code)
    assert counted == 1
    assert [r["ticket_no"] for r in rows] == ["LNK-CEARLY"]


def test_a_non_closing_transition_is_not_counted_as_closed(client, db, today_window):
    """Moving a ticket to In Progress today is not closing it today."""
    login_user(client, db)
    plant = _plant(db)
    start, end = today_window
    issue = _issue(db, plant, ticket="LNK-PROG", created_at=start - timedelta(days=1))
    _closed(db, issue, start + timedelta(hours=4), status_to="In Progress")

    rows = _get(client, solved_from=start, solved_to=end, site_code=plant.site_code)
    assert rows == []


def test_the_two_filters_are_independent(client, db, today_window):
    """Raised today and closed today are different sets; neither link may leak into the other."""
    login_user(client, db)
    plant = _plant(db)
    start, end = today_window
    _issue(db, plant, ticket="LNK-RAISED", created_at=start + timedelta(hours=3))
    closed = _issue(db, plant, ticket="LNK-CLOSED", created_at=start - timedelta(days=6))
    _closed(db, closed, start + timedelta(hours=7))

    raised = _get(client, created_from=start, created_to=end, site_code=plant.site_code)
    solved = _get(client, solved_from=start, solved_to=end, site_code=plant.site_code)
    assert [r["ticket_no"] for r in raised] == ["LNK-RAISED"]
    assert [r["ticket_no"] for r in solved] == ["LNK-CLOSED"]


def test_the_new_filters_respect_plant_scope(client, db, today_window):
    """A Site Engineer must not see another plant's tickets through a dashboard link."""
    from app.core.models import UserPlantAssignment
    start, end = today_window
    mine = _plant(db, "LNKMINE1")
    theirs = _plant(db, "LNKTHEM1")
    _issue(db, mine, ticket="LNK-MINE", created_at=start + timedelta(hours=1))
    _issue(db, theirs, ticket="LNK-THEIRS", created_at=start + timedelta(hours=1))
    engineer = login_user(client, db, role="Site Engineer", name="Scoped Eng",
                          email="scoped@example.com")
    db.add(UserPlantAssignment(user_id=engineer.id, plant_id=mine.id))
    db.commit()

    rows = _get(client, created_from=start, created_to=end)
    tickets = {r["ticket_no"] for r in rows}
    assert "LNK-THEIRS" not in tickets


# ── The wiring that turns those figures into links ─────────────────────────────────────────

from pathlib import Path  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
OVERVIEW_JS = (ROOT / "assets/js/overview.js").read_text(encoding="utf-8")
ISSUES_JS = (ROOT / "assets/js/site-issues.js").read_text(encoding="utf-8")
COMPONENTS_CSS = (ROOT / "assets/css/components.css").read_text(encoding="utf-8")


def test_both_figures_are_marked_as_links():
    for metric in ('metric: "issues_raised_today", link: true',
                   'metric: "issues_solved_today", link: true'):
        assert metric in OVERVIEW_JS


def test_a_link_figure_is_reachable_and_announced():
    assert 'ep-metric__stat--link' in OVERVIEW_JS
    assert 'role="button" tabindex="0"' in OVERVIEW_JS
    assert "show these issues" in OVERVIEW_JS
    assert ".ep-metric__stat--link" in COMPONENTS_CSS


def test_enter_and_space_activate_a_link_figure():
    """They are spans inside the tile's own <button>, so the key has to be replayed as a click."""
    assert '.ep-metric__stat--link[data-overview-metric]' in OVERVIEW_JS
    assert "linkStat.click()" in OVERVIEW_JS


def test_the_two_figures_route_to_a_day_filter_not_the_generic_backlog():
    assert 'key === "issues_raised_today" || key === "issues_solved_today"' in OVERVIEW_JS
    assert 'kind: key === "issues_solved_today" ? "solved" : "raised"' in OVERVIEW_JS
    # The date must be the tile's reporting date, not "today" recomputed in the browser.
    assert "date: state.rangeEnd" in OVERVIEW_JS


def test_the_register_sends_the_day_filter_to_the_server():
    assert "function dayFilterParams()" in ISSUES_JS
    assert '"&" + prefix + "_from="' in ISSUES_JS
    assert 'day.kind === "solved" ? "solved" : "created"' in ISSUES_JS


def test_the_day_link_asks_for_the_business_day_not_the_utc_day():
    """The tile counts the IST day; UTC bounds would drop tickets raised 00:00-05:30 IST."""
    assert 'day.date + "T00:00:00+05:30"' in ISSUES_JS
    assert 'endExclusive + "T00:00:00+05:30"' in ISSUES_JS
    assert 'encodeURIComponent(day.date + "T00:00:00Z")' not in ISSUES_JS


def test_the_local_occurred_filter_steps_aside_for_a_day_filter():
    """Otherwise it discards the very rows the server was asked for."""
    assert "if (!state.dayFilter && (state.issueDateStart || state.issueDateEnd) &&" in ISSUES_JS


def test_the_status_chips_count_the_same_rows_the_day_filter_lists():
    assert "params.push(dayFilterParams().slice(1));" in ISSUES_JS


def test_a_day_filter_shows_as_a_removable_chip_and_clears_with_the_rest():
    assert 'add("day", state.dayFilter.kind === "solved" ? "Closed on" : "Raised on"' in ISSUES_JS
    assert 'if (key === "day") { clearDayFilter(); load(); return; }' in ISSUES_JS
    assert "state.dayFilter = null;  // \"Clear all filters\" means all of them" in ISSUES_JS


def test_changing_the_day_filter_refetches():
    """It is a different set of rows on the server, not a narrower view of the ones held."""
    assert 'state.dayFilter.kind + ":" + state.dayFilter.date' in ISSUES_JS


def test_a_day_link_shows_every_status():
    """A ticket raised today may already be closed; one closed today is not open."""
    assert 'state.statusFilter = "All";' in ISSUES_JS


# ── The link itself, in a browser ──────────────────────────────────────────────────────────
# The checks above read source text and call the API directly, and all of them passed while
# "Closed Today" opened an EMPTY list: a later line in render() put the status back to Active, so
# the register asked for tickets closed today that are still open. Only following the link and
# looking at what is requested catches that.

@pytest.mark.parametrize("role", ["O&M Head", "Assignee"])
@pytest.mark.parametrize("kind,prefix", [("solved", "solved"), ("raised", "created")])
def test_following_a_day_link_asks_for_every_status_and_every_owner(chromium, role, kind, prefix):
    from tests.test_issue_status_counts import ASSETS, REGISTER_STUB
    page = chromium.new_page(viewport={"width": 1600, "height": 900})
    try:
        page.set_content('<main id="host"></main>')
        page.evaluate(REGISTER_STUB)
        page.evaluate("(role) => { const user={id:'test-user',name:role,role}; "
                      "Solar91PortalAPI.currentUser=()=>user; "
                      "Solar91PortalAPI.session=()=>Promise.resolve({user}); }", role)
        for js in ("table-sort.js", "table-column-filter.js", "photo-evidence.js", "site-issues.js"):
            page.add_script_tag(path=str(ASSETS / "js" / js))
        page.evaluate("(kind) => { window.Solar91IssuesPrefill = {filtered: true, plant: null, "
                      "dayFilter: {kind, date: '2026-12-28'}}; "
                      "Solar91PortalIssues.render(document.getElementById('host'), "
                      "{startDate: '2026-12-01', endDate: '2026-12-28'}); }", kind)
        page.wait_for_function("calls.some(u => u.startsWith('/api/issues?'))")
        page.wait_for_selector('[data-issue-remove-filter="day"]')
        urls = [u for u in page.evaluate("calls") if u.startswith("/api/issues?")]
        assert len(urls) == 1, urls
        assert f"{prefix}_from=2026-12-28T00%3A00%3A00%2B05%3A30" in urls[0]
        assert "status=" not in urls[0], "a ticket closed today is not open"
        assert "mine=true" not in urls[0], "the figure counts everyone's tickets"

        # Removing the chip goes back to the ordinary open list.
        page.evaluate("calls.length = 0")
        page.locator('[data-issue-remove-filter="day"]').click()
        page.wait_for_function("calls.some(u => u.startsWith('/api/issues?'))")
        url = [u for u in page.evaluate("calls") if u.startswith("/api/issues?")][0]
        assert "status=open" in url and "_from=" not in url
    finally:
        page.close()
