"""The register's status chips and the Dashboard's "Open Site Issues" tile must agree.

The register reads its rows a page at a time and filters them again in the browser, so
counting the rows on screen under-reports any scope holding more issues than one page, and
any scope whose tickets fall outside the date range the register happens to be showing.
``GET /api/issues/status-counts`` is what both screens count instead.
"""
from datetime import datetime, timezone

from app.core.models import Plant
from tests.conftest import grant_assignee_plants, login_user


def make_plant(db, code='COUNT-QA'):
    plant = Plant(site_code=code, plant_name='Status Count Solar Plant ' + code)
    db.add(plant)
    db.commit()
    db.refresh(plant)
    return plant


def raise_issue(client, plant, description, occurred_at=None):
    payload = {'plant_id': str(plant.id), 'description': description,
               'severity': 'Medium', 'vertical': 'Inverter'}
    if occurred_at is not None:
        payload['occurred_at'] = occurred_at.isoformat()
    created = client.post('/api/issues', json=payload)
    assert created.status_code == 201, created.text
    return created.json()


def test_status_counts_match_the_dashboard_tile_and_ignore_paging(client, db):
    plant = make_plant(db)
    login_user(client, db, role='O&M Head', name='Count Head', email='count-head@example.com')
    for index in range(4):
        raise_issue(client, plant, f'Inverter fault {index}')

    # One page of one row still reports every ticket: the counts are a grouped query, not a tally
    # of whatever the browser managed to load.
    page = client.get('/api/issues?limit=1')
    assert page.status_code == 200 and len(page.json()) == 1

    counts = client.get('/api/issues/status-counts')
    assert counts.status_code == 200, counts.text
    body = counts.json()
    assert body['total'] == 4
    assert body['open'] == 4
    assert sum(body['byStatus'].values()) == 4

    # The same number the Dashboard tile shows.
    overview = client.get('/api/portal/overview')
    assert overview.status_code == 200, overview.text
    assert overview.json()['totals']['openIssues'] == body['open']


def test_status_counts_follow_the_registers_date_range(client, db):
    plant = make_plant(db, 'COUNT-QB')
    login_user(client, db, role='O&M Head', name='Count Head 2', email='count-head2@example.com')
    raise_issue(client, plant, 'Older fault', datetime(2024, 1, 15, 6, 0, tzinfo=timezone.utc))
    raise_issue(client, plant, 'Newer fault', datetime(2024, 3, 15, 6, 0, tzinfo=timezone.utc))

    march = client.get('/api/issues/status-counts'
                       '?occurred_from=2024-03-01T00:00:00Z&occurred_to=2024-03-31T23:59:59Z')
    assert march.status_code == 200, march.text
    assert march.json()['open'] == 1
    # No range at all is the whole backlog -- what the Dashboard tile counts.
    assert client.get('/api/issues/status-counts').json()['open'] == 2


def test_status_counts_group_a_closed_ticket_out_of_open(client, db):
    plant = make_plant(db, 'COUNT-QC')
    login_user(client, db, role='O&M Head', name='Count Head 3', email='count-head3@example.com')
    issue = raise_issue(client, plant, 'Fault to be resolved')
    raise_issue(client, plant, 'Fault left open')
    for step in ('acknowledge', 'start'):
        moved = client.post(f"/api/issues/{issue['id']}/{step}", json={})
        assert moved.status_code == 200, moved.text
    resolved = client.post(f"/api/issues/{issue['id']}/resolve",
                           json={'resolution': 'Replaced the fuse', 'resolved_on': '2024-03-20'})
    assert resolved.status_code == 200, resolved.text

    body = client.get('/api/issues/status-counts').json()
    assert body['total'] == 2
    assert body['open'] == 1
    assert body['byStatus'].get('Resolved') == 1


def test_status_counts_stay_inside_a_site_engineers_plant(client, db):
    mine = make_plant(db, 'COUNT-QD')
    other = make_plant(db, 'COUNT-QE')
    login_user(client, db, role='O&M Head', name='Count Head 4', email='count-head4@example.com')
    raise_issue(client, mine, 'Fault at my plant')
    raise_issue(client, other, 'Fault at another plant')

    engineer = login_user(client, db, role='Site Engineer', name='Count Engineer',
                          email='count-engineer@example.com')
    grant_assignee_plants(db, engineer.id, mine.id)
    body = client.get('/api/issues/status-counts').json()
    assert body['total'] == 1
    assert body['open'] == 1


# ── The Dashboard tile's drill-through ──────────────────────────────────────

from pathlib import Path  # noqa: E402

PORTAL_ASSETS = Path(__file__).resolve().parents[1] / "assets" / "js"


def test_open_site_issues_tile_opens_the_register_on_every_date():
    """The tile counts the whole open backlog, so the register it opens must not be
    date-filtered to the Dashboard's range -- a ticket raised before the range is still open."""
    overview = (PORTAL_ASSETS / "overview.js").read_text(encoding="utf-8")
    assert 'title: "Open Site Issues"' in overview and 'destination: "health"' in overview
    assert 'if (destination === "health") {' in overview
    # The tile also clears any stale register filters on the way in, so the prefill carries
    # both flags; allDates is what keeps the register off the Dashboard's range.
    assert "global.Solar91IssuesPrefill = { filtered: true, allDates: true };" in overview

    issues = (PORTAL_ASSETS / "site-issues.js").read_text(encoding="utf-8")
    assert "var prefill = global.Solar91IssuesPrefill;" in issues
    assert "var allDates = !!(prefill && prefill.allDates);" in issues
    # Consumed once, like the washing board's prefill.
    assert "global.Solar91IssuesPrefill = null;" in issues
    # All dates wins over the context range AND over an already-rendered month.
    assert "if (allDates || !active || previousScope !== nextScope || previousRange !== nextRange) {" in issues
    assert 'state.issueDatePeriod = "all";' in issues
    assert 'state.statusFilter = "Active";' in issues


def test_register_refetches_when_the_date_range_changes():
    """`occurred_from`/`occurred_to` are server-side filters, so a widened range is a different
    read, not a wider view of the rows already loaded."""
    issues = (PORTAL_ASSETS / "site-issues.js").read_text(encoding="utf-8")
    assert 'var wantedRange = state.issueDateStart + ":" + state.issueDateEnd;' in issues
    assert "state.scope !== nextScope || state.loadedRange !== wantedRange" in issues
    assert 'state.loadedRange = state.issueDateStart + ":" + state.issueDateEnd;' in issues


def test_status_chips_count_the_database_not_the_loaded_page():
    issues = (PORTAL_ASSETS / "site-issues.js").read_text(encoding="utf-8")
    assert '"/api/issues/status-counts"' in issues
    assert "state.statusCounts = result.counts && result.counts.byStatus ? result.counts.byStatus : null;" in issues
    # A failed count must leave the register working on the rows it has.
    assert "api.request(countsUrl()).catch(function () { return null; })" in issues
    # Filters the server was never told about fall back to counting the rows on screen.
    assert "if (state.search.trim() || state.plantFilter || state.equipmentFilter) return null;" in issues
    # The status chips were removed from the register; the database-wide count now feeds the
    # section heading instead, so that is where the "not the loaded page" rule must hold.
    assert 'totalForStatus(headingTotals, state.statusFilter)' in issues
    assert 'data-issue-status=' not in issues


# ── The register in a browser ───────────────────────────────────────────────

from tests.test_site_issue_responsibility_dialog import chromium  # noqa: E402,F401

ASSETS = Path(__file__).resolve().parents[1] / "assets"

# Three loaded rows standing in for a page that is far shorter than the backlog behind it.
REGISTER_STUB = '''() => {
  window.Solar91PortalFormat = {escape: v => String(v == null ? '' : v)
    .replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;')};
  const user = {id: 'a', name: 'Head', role: 'O&M Head'};
  const day = new Date().toISOString();
  const rows = ['ISS-0001','ISS-0002','ISS-0003'].map((ticket, i) => ({
    id: 'i' + i, ticket_no: ticket, plant_id: 'p', vertical: 'Inverter', description: 'Fault ' + i,
    status: 'Open', created_at: day, occurred_at: day}));
  window.calls = [];
  window.Solar91PortalAPI = {
    currentUser: () => user,
    session: () => Promise.resolve({user}),
    plants: () => Promise.resolve([{dbId: 'p', siteCode: 'COR01', plantName: 'Plant'}]),
    isPortalRoute: () => true,
    request: (url) => {
      calls.push(url);
      if (url.startsWith('/api/issues/status-counts')) {
        return Promise.resolve({total: 412, open: 170,
          byStatus: {Open: 162, 'In Progress': 8, Closed: 242}});
      }
      if (url.startsWith('/api/issues?')) return Promise.resolve(rows);
      if (url.startsWith('/api/photos')) return Promise.resolve([]);
      return Promise.reject(new Error(url));
    }
  };
}'''


def open_register(browser, prefill_all_dates):
    page = browser.new_page(viewport={'width': 1600, 'height': 900})
    page.set_content('<main id="host"></main>')
    page.evaluate(REGISTER_STUB)
    for css in ('tokens.css', 'site-issues.css'):
        page.add_style_tag(path=str(ASSETS / 'css' / css))
    for js in ('table-sort.js', 'table-column-filter.js', 'photo-evidence.js', 'site-issues.js'):
        page.add_script_tag(path=str(ASSETS / 'js' / js))
    if prefill_all_dates:
        page.evaluate("window.Solar91IssuesPrefill = {allDates: true}")
    # The Dashboard hands the register its own range; the tile's figure is not filtered by it.
    page.evaluate("Solar91PortalIssues.render(document.getElementById('host'),"
                  " {startDate: '2026-12-01', endDate: '2026-12-01'})")
    if prefill_all_dates:
        page.locator('[data-issue-open="ISS-0001"]').wait_for(timeout=5000)
    else:
        # The Dashboard's one-day range filters the stub's tickets out, so no row is expected:
        # wait for the register to have asked the server instead.
        page.wait_for_function(
            "() => calls.some(u => u.startsWith('/api/issues'))", timeout=5000)
    return page


def test_tile_prefill_opens_the_register_on_every_date(chromium):
    page = open_register(chromium, prefill_all_dates=True)
    try:
        urls = page.evaluate("calls.filter(u => u.startsWith('/api/issues'))")
        assert urls, urls
        # No occurrence window at all: the whole open backlog, as the tile counted it.
        assert not any('occurred_from' in url or 'occurred_to' in url for url in urls), urls
        assert any(url.startswith('/api/issues/status-counts') for url in urls), urls
    finally:
        page.close()


def test_without_the_prefill_the_dashboard_range_still_applies(chromium):
    # Without the tile's prefill the register honours the Dashboard's range, which is the
    # whole point of the allDates flag the test above covers.
    page = open_register(chromium, prefill_all_dates=False)
    try:
        urls = page.evaluate("calls.filter(u => u.startsWith('/api/issues'))")
        assert all('occurred_from=2026-12-01' in url for url in urls), urls
    finally:
        page.close()


def test_the_heading_shows_the_backlog_not_the_three_rows_on_screen(chromium):
    """The register loads a page of rows but must report the whole Open + In Progress backlog.

    This used to be shown on the status chips. They were removed from the register, so the
    section heading is now the one place the database-wide figure appears.
    """
    page = open_register(chromium, prefill_all_dates=True)
    try:
        heading = page.locator('.ep-issues__section-head h2')
        assert '170' in heading.inner_text(), heading.inner_text()
        # The removed chips must not come back without this test being reconsidered, but the
        # applied-filters strip stays, showing nothing applied over the default view.
        assert page.locator('[data-issue-status]').count() == 0
        assert page.locator('.ep-issues__active-filters').count() == 1
        assert page.locator('.ep-issues__applied-chip').count() == 0
        assert 'No filters applied' in page.locator('.ep-issues__active-filters').inner_text()
        # A filter only the browser knows about falls back to the rows it holds.
        page.locator('[data-issue-filter="search"]').fill('Fault 1')
        page.wait_for_function(
            "sel => document.querySelector(sel).textContent.indexOf('1') !== -1 "
            "&& document.querySelector(sel).textContent.indexOf('170') === -1",
            arg='.ep-issues__section-head h2')
    finally:
        page.close()


def test_health_register_has_no_duplicate_filter_row_and_column_menus_cover_all_fields(chromium):
    page = open_register(chromium, prefill_all_dates=True)
    try:
        assert page.locator(".ep-issues__toolbar-grid").count() == 0
        # Every table column that can be filtered exposes its own header menu instead.
        assert page.locator("[data-issue-column-filter-toggle]").count() == 12
        # Tracking was removed from the register, so it must not have a column menu either.
        assert page.locator('[data-issue-column-filter-toggle="tracking"]').count() == 0
        assert page.locator('[data-issue-column-filter-toggle="current"]').count() == 1
        assert page.locator('[data-issue-column-filter-toggle="id"]').count() == 1
        assert page.locator('[data-issue-column-filter-toggle="action"]').count() == 1

        # Deadline-state choices live in the Est. completion header menu, not a duplicate toolbar.
        page.locator('[data-issue-column-filter-toggle="etc"]').click()
        deadline_option = page.locator(
            '[data-issue-column-filter-option="etc"][data-issue-column-filter-value="Deadline: No deadline"]')
        assert deadline_option.count() == 1
        deadline_option.click()
        # The applied-filters strip tracks it. All three stub rows have no deadline, so all
        # three still match.
        assert page.locator(".ep-issues__applied-chip").filter(
            has_text="Deadline: No deadline").count() == 1
        assert page.locator(".ep-issues__row").count() == 3

        # Clear all filters drops it and returns to the Open + In Progress default.
        page.locator('[data-issue-action="clear"]').click()
        assert page.locator(".ep-issues__applied-chip").count() == 0
        assert page.locator(".ep-issues__row").count() == 3
        assert 'Open Issues' in page.locator('.ep-issues__section-head h2').inner_text()
    finally:
        page.close()
