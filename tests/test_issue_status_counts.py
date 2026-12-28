"""The register's Status menu and the Dashboard's "Open Site Issues" tile stay data-backed.

The register reads its rows a page at a time and filters them again in the browser, so
counting the rows on screen under-reports any scope holding more issues than one page, and
any scope whose tickets fall outside the date range the register happens to be showing.
``GET /api/issues/status-counts`` is what both screens count instead.
"""
from datetime import datetime, timezone
from uuid import UUID

import pytest
from app.core.models import Issue, Plant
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


def test_closed_status_filter_returns_only_resolved_and_closed_tickets(client, db):
    plant = make_plant(db, 'COUNT-CLOSED')
    login_user(client, db, role='O&M Head', name='Closed Issues Head',
               email='closed-issues-head@example.com')
    tickets = [
        raise_issue(client, plant, 'Resolved fault'),
        raise_issue(client, plant, 'Closed fault'),
        raise_issue(client, plant, 'Open fault'),
    ]
    for ticket, status in zip(tickets, ('Resolved', 'Closed', 'Open')):
        db.get(Issue, UUID(ticket['id'])).status = status
    db.commit()

    direct_assignment = client.post(
        f"/api/issues/{tickets[2]['id']}/status", json={'status': 'Assigned'})
    assert direct_assignment.status_code == 409
    response = client.get('/api/issues?status=closed&limit=10')
    assert response.status_code == 200, response.text
    assert {row['status'] for row in response.json()} == {'Resolved', 'Closed'}


def test_status_counts_stay_inside_a_site_engineers_plant(client, db):
    mine = make_plant(db, 'COUNT-QD')
    other = make_plant(db, 'COUNT-QE')
    login_user(client, db, role='O&M Head', name='Count Head 4', email='count-head4@example.com')
    raise_issue(client, mine, 'Fault at my plant')
    raise_issue(client, other, 'Fault at another plant')

    engineer = login_user(client, db, role='Site Engineer', name='Count Engineer',
                          email='count-engineer@example.com')
    grant_assignee_plants(db, engineer.id, mine.id)
    assert client.get('/api/issues/status-counts').status_code == 403
    assert client.get('/api/issues').status_code == 403
    body = client.get('/api/issues/status-counts?site_code=COUNT-QD').json()
    assert body['total'] == 1
    assert body['open'] == 1
    rows = client.get('/api/issues?site_code=COUNT-QD').json()
    assert len(rows) == 1


@pytest.mark.parametrize(
    'role,allowed',
    [
        ('O&M Head', True),
        ('Assignee', True),
        ('Supervisor', True),
        ('Administration', False),
        ('Site Engineer', False),
    ],
)
def test_portfolio_issue_register_is_role_limited(client, db, role, allowed):
    plant = make_plant(db, 'COUNT-ROLE')
    user = login_user(client, db, role=role, name='Portfolio role test',
                      email=f'portfolio-{role.lower().replace("&", "and").replace(" ", "-")}@example.com')
    if role == 'Supervisor':
        plant.supervisor_user_id = user.id
        db.commit()
    elif role == 'Site Engineer':
        grant_assignee_plants(db, user.id, plant.id)

    expected = 200 if allowed else 403
    assert client.get('/api/issues').status_code == expected
    assert client.get('/api/issues/status-counts').status_code == expected
    assert client.get('/api/issues/export').status_code == expected
    assert client.get(f'/api/issues?site_code={plant.site_code}').status_code == 200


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
    assert 'filters.plant === "__all" ? null : filters.plant' in overview
    assert 'global.Solar91PortalNav.selectView(' in overview

    issues = (PORTAL_ASSETS / "site-issues.js").read_text(encoding="utf-8")
    assert "var prefill = global.Solar91IssuesPrefill;" in issues
    assert "var allDates = !!(prefill && prefill.allDates);" in issues
    # Consumed once, like the washing board's prefill.
    assert "global.Solar91IssuesPrefill = null;" in issues
    # All dates wins over the context range AND over an already-rendered month.
    assert "if (allDates || !active || previousScope !== nextScope) {" in issues
    assert 'state.issueDatePeriod = "all";' in issues
    assert 'state.statusFilter = "Active";' in issues


def test_register_refetches_when_the_date_range_changes():
    """`occurred_from`/`occurred_to` are server-side filters, so a widened range is a different
    read, not a wider view of the rows already loaded."""
    issues = (PORTAL_ASSETS / "site-issues.js").read_text(encoding="utf-8")
    assert "var wantedRange = serverReadKey();" in issues
    assert "state.scope !== nextScope || state.loadedRange !== wantedRange" in issues
    # A Dashboard day link is also a server-side filter, on a different column again, so it has
    # to take part in the same key or switching between the two reuses the wrong rows.
    assert 'state.dayFilter.kind + ":" + state.dayFilter.date' in issues
    # One definition, used by the comparison and by both places that record it. Three hand-kept
    # copies meant every render saw a mismatch and the register fetched /api/issues twice.
    assert issues.count("state.loadedRange = serverReadKey();") == 2
    assert issues.count("function serverReadKey()") == 1
    # The key is built inside serverReadKey now, so the dates must not be re-inlined anywhere.
    assert 'state.loadedRange = state.issueDateStart + ":" + state.issueDateEnd;' not in issues


def test_status_counts_are_database_backed_not_page_limited():
    issues = (PORTAL_ASSETS / "site-issues.js").read_text(encoding="utf-8")
    assert '"/api/issues/status-counts"' in issues
    assert "state.statusCounts = result.counts && result.counts.byStatus ? result.counts.byStatus : null;" in issues
    # A failed count must leave the register working on the rows it has.
    assert "api.request(countsUrl()).catch(function () { return null; })" in issues
    # Filters the server was never told about fall back to counting the rows on screen.
    assert "if (state.search.trim() || state.plantFilter || state.equipmentFilter) return null;" in issues
    # Database counts feed the heading and the Status menu; they must not be limited to one page.
    assert 'totalForStatus(headingTotals, statusView, showingAllClosed)' in issues
    assert 'data-issue-status=' not in issues


# ── The register in a browser ───────────────────────────────────────────────

from tests.test_site_issue_responsibility_dialog import chromium  # noqa: E402,F401

ASSETS = Path(__file__).resolve().parents[1] / "assets"

# Four loaded rows, including resolved and closed tickets, standing in for a short page.
REGISTER_STUB = '''() => {
  window.Solar91PortalFormat = {escape: v => String(v == null ? '' : v)
    .replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;')};
  const user = {id: 'a', name: 'Head', role: 'O&M Head'};
  const day = new Date().toISOString();
  const statuses = ['Open', 'In Progress', 'Resolved', 'Closed'];
  const rows = statuses.map((status, i) => ({
    ticket_no: 'ISS-000' + (i + 1),
    id: 'i' + i, plant_id: 'p', vertical: i % 2 ? 'Modules cleaning' : 'Inverter', description: 'Fault ' + i,
    status, created_at: day, occurred_at: '2026-12-0' + (i + 1)}));
  window.calls = [];
  window.Solar91PortalAPI = {
    currentUser: () => user,
    session: () => Promise.resolve({user}),
    plants: () => Promise.resolve([{dbId: 'p', siteCode: 'COR01', plantName: 'Plant'}]),
    isPortalRoute: () => true,
    request: (url) => {
      calls.push(url);
      if (url === '/api/categories') return Promise.resolve({categories: [
        {name: 'Modules cleaning', sort_order: 1, issue_group: 'Generation Loss'},
        {name: 'Inverter', sort_order: 2, issue_group: 'Future Generation Loss'}
      ]});
      if (url.startsWith('/api/issues/status-counts')) {
        return Promise.resolve({total: 412, open: 170,
          byStatus: {Open: 162, 'In Progress': 8, Resolved: 120, Closed: 122}});
      }
      if (url.startsWith('/api/issues?')) {
        const status = new URLSearchParams(url.split('?')[1]).get('status');
        if (status === 'open') return Promise.resolve(rows.filter(issue =>
          issue.status !== 'Resolved' && issue.status !== 'Closed'));
        if (status === 'closed') return Promise.resolve(rows.filter(issue =>
          issue.status === 'Resolved' || issue.status === 'Closed'));
        if (status) return Promise.resolve(rows.filter(issue => issue.status === status));
        return Promise.resolve(rows);
      }
      if (url.startsWith('/api/photos')) return Promise.resolve([]);
      return Promise.reject(new Error(url));
    }
  };
}'''


def open_register(browser, prefill_all_dates, use_dashboard_range=True, plant_code=None, role='O&M Head'):
    page = browser.new_page(viewport={'width': 1600, 'height': 900})
    page.set_content('<main id="host"></main>')
    page.evaluate(REGISTER_STUB)
    page.evaluate(
        "(role) => { const user={id:'test-user',name:role,role}; "
        "Solar91PortalAPI.currentUser=()=>user; "
        "Solar91PortalAPI.session=()=>Promise.resolve({user}); }",
        role,
    )
    for css in ('tokens.css', 'site-issues.css'):
        page.add_style_tag(path=str(ASSETS / 'css' / css))
    for js in ('table-sort.js', 'table-column-filter.js', 'photo-evidence.js', 'site-issues.js'):
        page.add_script_tag(path=str(ASSETS / 'js' / js))
    if prefill_all_dates:
        page.evaluate("window.Solar91IssuesPrefill = {filtered: true, allDates: true}")
    # The Dashboard hands the register its own range; the tile's figure is not filtered by it.
    context = "{"
    if use_dashboard_range:
        context += "startDate: '2026-12-01', endDate: '2026-12-01'"
    if plant_code:
        if use_dashboard_range:
            context += ", "
        context += "plantCode: '" + plant_code + "'"
    context += "}"
    page.evaluate("Solar91PortalIssues.render(document.getElementById('host'), " + context + ")")
    if not plant_code and role not in {'O&M Head', 'Assignee', 'Supervisor'}:
        page.get_by_text(
            "Portfolio-wide issues are available to O&M Heads, Assignees, and Supervisors. Select a plant to view its issues."
        ).wait_for(timeout=5000)
    elif prefill_all_dates:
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


def test_health_view_uses_the_selected_plant_as_server_scope(chromium):
    page = open_register(chromium, prefill_all_dates=True, use_dashboard_range=False, plant_code="COR01")
    try:
        urls = page.evaluate("calls.filter(u => u.startsWith('/api/issues'))")
        assert any('site_code=COR01' in url for url in urls), urls
        assert not any('occurred_from' in url or 'occurred_to' in url for url in urls), urls
    finally:
        page.close()


def test_dashboard_issue_metric_opens_all_open_issues_for_assignee(chromium):
    page = open_register(chromium, prefill_all_dates=True, role='Assignee')
    try:
        urls = page.evaluate("calls.filter(u => u.startsWith('/api/issues'))")
        list_url = next(url for url in urls if url.startswith('/api/issues?'))
        assert 'status=open' in list_url
        assert 'occurred_from' not in list_url and 'occurred_to' not in list_url
        assert 'mine=true' not in list_url
        assert page.locator('[data-issue-owner-view]').input_value() == 'all'
    finally:
        page.close()


@pytest.mark.parametrize('role', ['Administration', 'Site Engineer', 'Viewer'])
def test_portfolio_health_register_is_not_rendered_for_other_roles(chromium, role):
    page = open_register(chromium, prefill_all_dates=True, role=role)
    try:
        issue_urls = page.evaluate("calls.filter(u => u.startsWith('/api/issues?') || u.startsWith('/api/issues/status-counts'))")
        assert issue_urls == []
        assert page.locator('[data-issue-open]').count() == 0
    finally:
        page.close()


def test_site_engineer_can_open_health_for_a_selected_plant(chromium):
    page = open_register(
        chromium, prefill_all_dates=True, use_dashboard_range=False,
        plant_code='COR01', role='Site Engineer',
    )
    try:
        urls = page.evaluate("calls.filter(u => u.startsWith('/api/issues'))")
        assert any('site_code=COR01' in url for url in urls), urls
        assert not any('occurred_from' in url or 'occurred_to' in url for url in urls), urls
    finally:
        page.close()


def test_issue_column_sort_overrides_default_category_grouping(chromium):
    page = open_register(chromium, prefill_all_dates=True, use_dashboard_range=False)
    try:
        page.locator('[data-issue-filter="category"]').wait_for(timeout=5000)
        sort = page.locator('[data-issue-sort="occurred"]')
        sort.click()
        assert page.locator('[data-issue-open]').all_text_contents() == ['ISS-0001', 'ISS-0002']
        sort = page.locator('[data-issue-sort="occurred"]')
        sort.click()
        assert page.locator('[data-issue-open]').all_text_contents() == ['ISS-0002', 'ISS-0001']
    finally:
        page.close()


def test_health_register_ignores_dashboard_range_by_default(chromium):
    # Health is an actionable backlog, not a report of issues raised during the Dashboard's
    # selected range. A user can still choose an occurrence date in the register itself.
    page = open_register(chromium, prefill_all_dates=False)
    try:
        urls = page.evaluate("calls.filter(u => u.startsWith('/api/issues'))")
        assert urls
        assert not any('occurred_from' in url or 'occurred_to' in url for url in urls), urls
        assert any('status=open' in url for url in urls), urls
        assert page.locator('[data-issue-date-period]').input_value() == 'all'
        assert page.locator('.ep-issues__applied-chip').count() == 0
    finally:
        page.close()


def test_the_heading_shows_the_backlog_not_the_loaded_rows(chromium):
    """The dashboard shortcut reports the whole Open + In Progress backlog.

    The figure is database-wide even though only one page of rows is loaded.
    """
    page = open_register(chromium, prefill_all_dates=True)
    try:
        heading = page.locator('.ep-issues__section-head h2')
        assert '170' in heading.inner_text(), heading.inner_text()
        # The status dropdown stays in the table; the applied-filters strip shows no user filter.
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


def test_status_column_fetches_resolved_and_closed_from_database(chromium):
    page = open_register(chromium, prefill_all_dates=True)
    try:
        assert page.locator('.ep-issues__row').count() == 2
        page.locator('[data-issue-column-filter-toggle="status"]').click()
        page.locator(
            '[data-issue-column-filter-option="status"][data-issue-column-filter-value="Closed"]'
        ).click()
        page.wait_for_function('''() =>
          calls.some(url => url.startsWith('/api/issues?') &&
            new URLSearchParams(url.split('?')[1]).get('status') === 'Closed') &&
          document.querySelector('.ep-issues__row td[data-label="Status"]')?.textContent.includes('Closed')
        ''')
        assert 'Closed Issues: 122' in page.locator('.ep-issues__section-head h2').inner_text()

        page.locator('[data-issue-column-filter-toggle="status"]').click()
        page.locator(
            '[data-issue-column-filter-option="status"][data-issue-column-filter-value="Resolved"]'
        ).click()
        page.wait_for_function('''() =>
          calls.some(url => url.startsWith('/api/issues?') &&
            new URLSearchParams(url.split('?')[1]).get('status') === 'Resolved') &&
          document.querySelector('.ep-issues__row td[data-label="Status"]')?.textContent.includes('Resolved')
        ''')
        assert 'Resolved Issues: 120' in page.locator('.ep-issues__section-head h2').inner_text()
        page.locator('[data-issue-column-filter-toggle="status"]').click()
        page.locator(
            '[data-issue-column-filter-option="status"][data-issue-column-filter-value=""]'
        ).click()
        page.wait_for_function('''() =>
          calls.some(url => url.startsWith('/api/issues?') &&
            new URLSearchParams(url.split('?')[1]).get('status') === 'open') &&
          document.querySelectorAll('.ep-issues__row').length === 2
        ''')
        page.locator('[data-issue-filter="sort"]').select_option('closed')
        page.wait_for_function('''() =>
          calls.some(url => url.startsWith('/api/issues?') &&
            new URLSearchParams(url.split('?')[1]).get('status') === 'closed') &&
          document.querySelectorAll('.ep-issues__row').length === 2
        ''')
        assert set(page.locator('.ep-issues__row td[data-label="Status"]').all_text_contents()) == {
            'Resolved', 'Closed'
        }
        assert 'All closed issues' in page.locator('[data-issue-filter="sort"]').text_content()
        assert 'Closed + resolved' in page.locator('.ep-issues__section-head').inner_text()
    finally:
        page.close()


def test_health_register_has_no_duplicate_filter_row_and_column_menus_cover_all_fields(chromium):
    page = open_register(chromium, prefill_all_dates=True)
    try:
        assert page.locator(".ep-issues__toolbar-grid").count() == 0
        # 12 since the Type column (Critical / Medium / Low) sits between Action Log and Issue ID.
        assert page.locator(".ep-issues__table th").count() == 12
        assert page.locator(".ep-issues__table th").filter(has_text="Est. completion").count() == 0
        assert page.locator(".ep-issues__row").first.locator("td").count() == 12
        assert page.locator('.ep-issues__row td[data-label="Est. completion"]').count() == 0
        # Every remaining filterable table column exposes its own header menu.
        assert page.locator("[data-issue-column-filter-toggle]").count() == 12
        assert page.locator('[data-issue-column-filter-toggle="etc"]').count() == 0
        # Tracking is not a displayed register column, so it has no column menu either.
        assert page.locator('[data-issue-column-filter-toggle="tracking"]').count() == 0
        assert page.locator('[data-issue-column-filter-toggle="current"]').count() == 1
        assert page.locator('[data-issue-column-filter-toggle="type"]').count() == 1
        assert page.locator('[data-issue-column-filter-toggle="id"]').count() == 1
        toggles = page.locator("[data-issue-column-filter-toggle]").evaluate_all(
            "els => els.map(e => e.dataset.issueColumnFilterToggle)")
        assert toggles.index("type") == toggles.index("current") + 1 == toggles.index("id") - 1
        assert page.locator('[data-issue-column-filter-toggle="action"]').count() == 1
        assert page.locator(".ep-issues__row").count() == 2
    finally:
        page.close()
