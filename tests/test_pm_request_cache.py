"""The plant PM page and its calendar ask the API once, not twice.

Measured on the running portal before this was fixed: opening the calendar from a plant's PM
page fetched `GET /api/pm-plan/tracking?month=...&site_code=...&compact=true` a second time,
byte-identical to the request the page had made three seconds earlier. The module does cache
the payload, but it keyed the cache by screen state -- plant code, month, view, selected date,
compliance -- while the request URL for a plant-scoped page depends only on month and plant
code. Overview and calendar were therefore two keys for one request.

The cache is now keyed by the request URL itself, so the key cannot drift from the request
again. These tests drive the real module in a browser and count the requests it makes.
"""
from pathlib import Path

from tests.test_site_issue_responsibility_dialog import chromium  # noqa: F401  (fixture)

ROOT = Path(__file__).resolve().parents[1]

# One plant, one activity, nothing to poll: enough for the module to render either screen.
STUBS = """
() => {
  window.__requests = [];
  window.Solar91PortalFormat = {escape: v => String(v ?? '')
    .replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')};
  window.__navState = {activeView: 'plant-sub', selectedPlant: 'P1', selectedSubPage: 'pm',
                       pmCalendarOpen: false};
  window.Solar91PortalNav = {getState: () => window.__navState};
  window.Solar91PortalToast = {success: () => {}, error: () => {}, info: () => {}};
  const activity = {id: 'a1', plant_id: 'p1', equipment: 'Inverter', equipment_id: 'INV 1',
    date: '2026-12-01', status: 'Scheduled', label: 'Scheduled', can_submit: false,
    photo_count: 0, permission: 'None', checklist: [], checks: [], checklistItemIds: [],
    photo_slots: []};
  window.__body = {month: '2026-12', today: '2026-12-03', role: 'O&M Head',
    plants: [{id: 'p1', site_code: 'P1', name: 'Test plant', configured: true}],
    activities: [activity], templates: {}, legacy: [], categories: ['Inverter'],
    covered: ['Inverter']};
  window.Solar91PortalAPI = {request: url => {
    window.__requests.push(url);
    return Promise.resolve(window.__body);
  }};
}
"""


def _portal(browser):
    page = browser.new_page(viewport={"width": 1200, "height": 900})
    page.set_content('<main id="host"></main>')
    for css in ("tokens.css", "pm-tracking.css"):
        page.add_style_tag(path=str(ROOT / "assets/css" / css))
    page.evaluate(STUBS)
    page.add_script_tag(path=str(ROOT / "assets/js/pm-tracking.js"))
    return page


def _show(page, **options):
    page.evaluate(
        "options => Solar91PMTracking.show(document.getElementById('host'), options)", options)
    page.wait_for_timeout(400)


def test_opening_a_plants_pm_calendar_reuses_the_payload_the_page_just_loaded(chromium):
    page = _portal(chromium)
    try:
        _show(page, siteCode="P1", initialMonth="2026-12")
        page.wait_for_function("window.__requests.length === 1")
        first = page.evaluate("window.__requests[0]")
        assert "site_code=P1" in first and "compact=true" in first, first

        page.evaluate("() => { window.__navState.pmCalendarOpen = true; }")
        _show(page, siteCode="P1", initialMonth="2026-12", calendar=True)
        page.wait_for_timeout(600)
        requests = page.evaluate("window.__requests")
        assert requests == [first], (
            "opening the calendar must reuse the cached payload, not refetch it; "
            f"requests were {requests}")
    finally:
        page.close()


def test_the_cache_key_is_the_request_itself(chromium):
    """A key that is not the URL can drift from it again; this pins them together."""
    page = _portal(chromium)
    try:
        _show(page, siteCode="P1", initialMonth="2026-12")
        page.wait_for_function("window.__requests.length === 1")
        # A different month is a different request, so it must not be served from the cache.
        _show(page, siteCode="P1", initialMonth="2026-11")
        page.wait_for_function("window.__requests.length === 2")
        months = page.evaluate("window.__requests")
        assert "month=2026-12" in months[0] and "month=2026-11" in months[1], months
        # Returning to the first month is the first request again: cached, no third call.
        _show(page, siteCode="P1", initialMonth="2026-12")
        page.wait_for_timeout(600)
        assert page.evaluate("window.__requests.length") == 2, page.evaluate("window.__requests")
    finally:
        page.close()


def test_the_portfolio_and_a_plant_never_share_a_cached_payload(chromium):
    """The portfolio asks for a summary across every plant; a plant asks for its own compact
    record. Those are different requests and must stay different cache entries -- a shared one
    would show one plant's PM record under the portfolio heading, or the reverse."""
    page = _portal(chromium)
    try:
        page.evaluate("""() => { window.__navState = {activeView: 'view-sub',
            selectedViewPage: 'pm', pmCalendarOpen: false}; }""")
        _show(page, initialMonth="2026-12")
        page.wait_for_function("window.__requests.length === 1")

        page.evaluate("""() => { window.__navState = {activeView: 'plant-sub',
            selectedPlant: 'P1', selectedSubPage: 'pm', pmCalendarOpen: false}; }""")
        _show(page, siteCode="P1", initialMonth="2026-12")
        page.wait_for_function("window.__requests.length === 2")

        portfolio, plant = page.evaluate("window.__requests")
        assert "summary=true" in portfolio and "site_code" not in portfolio, portfolio
        assert "site_code=P1" in plant and "compact=true" in plant, plant

        # An unfiltered portfolio overview and its calendar ask the identical question, so the
        # calendar is served from the cache. That is the behaviour this fix relies on.
        page.evaluate("""() => { window.__navState = {activeView: 'view-sub',
            selectedViewPage: 'pm', pmCalendarOpen: true}; }""")
        _show(page, initialMonth="2026-12", calendar=True)
        page.wait_for_timeout(600)
        assert page.evaluate("window.__requests.length") == 2, page.evaluate("window.__requests")
    finally:
        page.close()
