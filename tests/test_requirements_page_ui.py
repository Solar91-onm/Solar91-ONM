"""The Requirements page in a real browser, against a stubbed API.

The API stub answers only the routes the page is meant to call and fails on anything else, so a
stray or repeated request shows up as a failure. Server-side scope and validation are covered by
tests/test_requirement_catalogue.py; this file is about what each reader sees and sends.
"""
from pathlib import Path

import pytest

from tests.test_site_issue_responsibility_dialog import chromium  # noqa: F401  (fixture)


ROOT = Path(__file__).resolve().parents[1]

STUB = """([manage, plants]) => {
  const catalogue = [
    {id: 'i1', category: 'PV & Monitoring', equipment: 'Solar PV Module', specification: '545 Wp',
     makes: ['Renew', 'Premier', 'Saatvik'], unit: 'Nos', wholeOnly: true},
    {id: 'i2', category: 'PV & Monitoring', equipment: 'Solar PV Module', specification: '550 Wp',
     makes: ['Renew'], unit: 'Nos', wholeOnly: true},
    {id: 'i3', category: 'PV & Monitoring', equipment: 'String Inverter', specification: '100 kW',
     makes: ['Sungrow', 'Wattpower'], unit: 'Nos', wholeOnly: true},
    {id: 'i4', category: 'Cables', equipment: 'DC Cable', specification: '4 sqmm',
     makes: ['Polycab'], unit: 'Mtr', wholeOnly: false},
  ];
  const allPlants = [
    {id: 'p1', siteCode: 'LKT01', name: 'Lakhoti Plant', recorded: 2, pending: 1, statusItems: null},
    {id: 'p2', siteCode: 'CRI01', name: 'Chhapri Plant', recorded: 0, pending: 0, statusItems: null},
  ];
  window.calls = [];
  window.posts = [];
  window.releasePost = null;
  window.Solar91PortalFormat = {escape(v) {
    return String(v == null ? '' : v).replaceAll('&', '&amp;').replaceAll('<', '&lt;')
      .replaceAll('>', '&gt;').replaceAll('"', '&quot;');
  }};
  window.Solar91SidebarNotify = {refreshed: 0, refresh() { this.refreshed += 1; }};
  window.Solar91PortalAPI = {
    can: permission => manage ? true : ['requirements.view', 'requirements.create', 'inventory.view',
                                        'inventory.submit'].includes(permission),
    plants: () => Promise.resolve(plants.map(p => ({id: p.id, siteCode: p.siteCode,
      displayCode: p.siteCode, plantName: p.name}))),
    request: (url, options) => {
      window.calls.push(url);
      if (url === '/api/requirements/catalogue') return Promise.resolve({items: catalogue});
      if (url === '/api/requirements/overview') return Promise.resolve({
        plants: plants.length, equipment: 3, subParts: 4, pending: 1, olderTickets: 0,
        requests: {pending: 1, approved: 0, in_progress: 0, completed: 0, rejected: 0},
        coverage: {plantsWithQuantities: 1, plantsWithout: 1, recorded: 2, possible: 8}});
      if (url.startsWith('/api/requirements/plants?')) {
        const params = new URLSearchParams(url.split('?')[1]);
        const q = (params.get('q') || '').toLowerCase();
        const rows = allPlants.filter(p => plants.some(s => s.id === p.id))
          .filter(p => !q || (p.name + p.siteCode).toLowerCase().includes(q));
        return Promise.resolve({total: rows.length, plants: rows});
      }
      if (url === '/api/requirements/plants/p1/items') return Promise.resolve({
        plantId: 'p1', siteCode: 'LKT01', name: 'Lakhoti Plant',
        items: {i1: {quantity: 1200, make: 'Renew', source: 'bom', version: 0},
                i3: {quantity: 8, make: 'Sungrow', source: 'pm', version: 0}},
        requests: {i1: {pending: 1}}, unusedBomLines: 0});
      if (url === '/api/requirements/plants/p2/items') return Promise.resolve({
        plantId: 'p2', siteCode: 'CRI01', name: 'Chhapri Plant', items: {}, requests: {}, unusedBomLines: 3});
      if (url.startsWith('/api/requirements/requests?')) return Promise.resolve({requests: [], total: 0});
      if (url === '/api/requirements/requests' && options && options.method === 'POST') {
        window.posts.push(options.body);
        return new Promise(resolve => {
          window.releasePost = () => resolve({duplicate: false, requests: options.body.items.map(
            (item, n) => ({requestNo: 'REQ-2026-000' + (n + 1)}))});
        });
      }
      if (url.startsWith('/api/requirements?')) return Promise.resolve({items: [], total: 0});
      return Promise.reject(new Error('Unexpected request: ' + url));
    }
  };
}"""

MANAGER_PLANTS = [{"id": "p1", "siteCode": "LKT01", "name": "Lakhoti Plant"},
                  {"id": "p2", "siteCode": "CRI01", "name": "Chhapri Plant"}]


def open_page(browser, width, manage, plants):
    page = browser.new_page(viewport={"width": width, "height": 900})
    page.set_default_timeout(5000)
    page.set_content('<main id="host" style="padding:16px"></main>')
    for css in ("tokens.css", "components.css", "site-issues.css", "requirements.css"):
        page.add_style_tag(path=str(ROOT / "assets" / "css" / css))
    page.evaluate(STUB, [manage, plants])
    page.add_script_tag(path=str(ROOT / "assets" / "js" / "requirements.js"))
    page.evaluate("Solar91PortalRequirements.show(document.getElementById('host'))")
    return page


def cat(page, name):
    return page.locator(".ep-rq-cat__head", has_text=name)


def eq(page, name):
    return page.locator(".ep-rq-eq__toggle", has_text=name)


def no_sideways_scroll(page):
    return page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")


def test_manager_sees_counts_plants_and_expands_one_plant_to_its_specifications(chromium):
    page = open_page(chromium, 1440, True, MANAGER_PLANTS)
    try:
        page.get_by_role("heading", name="Requirements", exact=True).wait_for()
        page.locator(".ep-rq-plant__toggle", has_text="Lakhoti Plant").wait_for()
        kpis = page.locator(".ep-rq-kpi b").all_inner_texts()
        assert kpis == ["2", "3", "4", "1"]
        assert page.locator(".ep-rq-plant").count() == 2
        assert page.locator('[data-rq-field="plantId"] option').first.inner_text() == "All Plants"
        # The analytics panel is there and clickable.
        assert page.locator(".ep-rq-donut").count() == 1
        assert page.get_by_text("Equipment Catalogue Coverage").count() == 1

        page.locator('[data-rq-act="toggle-plant"][data-rq-plant="p1"]').first.click()
        cat(page, "PV & Monitoring").wait_for()
        # Categories start closed: nothing below them is drawn yet.
        assert page.locator(".ep-rq-spec").count() == 0
        cat(page, "PV & Monitoring").click()
        eq(page, "Solar PV Module").click()
        module = page.locator(".ep-rq-eq", has_text="Solar PV Module")
        rows = module.locator(".ep-rq-spec:not(.ep-rq-spec--head)")
        assert rows.count() == 2
        first = rows.nth(0).inner_text()
        assert "545 Wp" in first and "Renew" in first and "1,200" in first and "From BOM" in first
        assert "Not recorded" in rows.nth(1).inner_text()
        # Other equipment stays closed until it is opened; the inverter shows its PM count.
        assert page.locator(".ep-rq-eq", has_text="String Inverter").locator(".ep-rq-spec").count() == 0
        eq(page, "String Inverter").click()
        inverter = page.locator(".ep-rq-eq", has_text="String Inverter")
        assert "8" in inverter.locator(".ep-rq-qty").inner_text()
        # Only the one plant's items were read.
        assert "/api/requirements/plants/p2/items" not in page.evaluate("window.calls")
        assert no_sideways_scroll(page)
    finally:
        page.close()


def test_raise_form_is_prefilled_validates_and_submits_once(chromium):
    page = open_page(chromium, 1440, True, MANAGER_PLANTS)
    try:
        page.locator(".ep-rq-plant__toggle", has_text="Lakhoti Plant").wait_for()
        page.locator('[data-rq-act="toggle-plant"][data-rq-plant="p1"]').first.click()
        cat(page, "PV & Monitoring").click()
        eq(page, "Solar PV Module").click()
        page.locator('[data-rq-act="raise-item"][data-rq-item="i1"]').click()

        drawer = page.get_by_role("dialog", name="Raise Requirement")
        drawer.wait_for()
        fixed = drawer.locator(".ep-rq-fixed").inner_text()
        assert "Lakhoti Plant" in fixed and "LKT01" in fixed
        assert "PV & Monitoring" in fixed and "Solar PV Module" in fixed
        assert drawer.locator(".ep-rq-readonly").inner_text() == "545 Wp"
        makes = drawer.locator('[data-rq-line-field="make"] option').all_inner_texts()
        assert makes == ["Select make", "Renew", "Premier", "Saatvik"]

        # Nothing is sent until the form is valid.
        drawer.get_by_role("button", name="Submit Requirement").click()
        drawer.get_by_role("alert").wait_for()
        drawer.locator('[data-rq-line-field="quantity"]').fill("0")
        drawer.get_by_role("button", name="Submit Requirement").click()
        assert "greater than zero" in drawer.get_by_role("alert").inner_text()
        drawer.locator('[data-rq-line-field="quantity"]').fill("2.5")
        drawer.get_by_role("button", name="Submit Requirement").click()
        assert "whole number" in drawer.get_by_role("alert").inner_text()
        drawer.locator('[data-rq-line-field="quantity"]').fill("12")
        drawer.get_by_role("button", name="Submit Requirement").click()
        assert "select a make" in drawer.get_by_role("alert").inner_text()
        assert page.evaluate("window.posts.length") == 0

        drawer.locator('[data-rq-line-field="make"]').select_option("Premier")
        drawer.locator('[data-rq-field="raiseRemark"]').fill("Two broken in row 4")
        drawer.get_by_role("button", name="Submit Requirement").click()
        page.get_by_role("button", name="Submitting…").wait_for()
        assert page.get_by_role("button", name="Submitting…").is_disabled()
        # A second press while the first is in flight sends nothing more.
        page.evaluate("document.querySelector('[data-rq-form=raise]').requestSubmit()")
        posts = page.evaluate("window.posts")
        assert len(posts) == 1
        body = posts[0]
        assert body["plant_id"] == "p1" and body["remark"] == "Two broken in row 4"
        assert body["items"] == [{"item_id": "i1", "quantity": "12", "make": "Premier"}]
        assert len(body["submission_id"]) == 36

        page.evaluate("window.releasePost()")
        page.get_by_text("Requirement submitted for approval: REQ-2026-0001").wait_for()
        assert page.get_by_role("dialog").count() == 0
        assert page.evaluate("window.Solar91SidebarNotify.refreshed") >= 1
    finally:
        page.close()


def test_raise_for_a_whole_equipment_sends_only_the_filled_specifications(chromium):
    page = open_page(chromium, 1440, True, MANAGER_PLANTS)
    try:
        page.locator(".ep-rq-plant__toggle", has_text="Lakhoti Plant").wait_for()
        page.locator('[data-rq-act="toggle-plant"][data-rq-plant="p1"]').first.click()
        cat(page, "PV & Monitoring").click()
        page.get_by_role("button", name="+ Raise for equipment").click()
        drawer = page.get_by_role("dialog", name="Raise Requirement")
        assert drawer.locator("fieldset").count() == 2
        drawer.locator('[data-rq-line="1"][data-rq-line-field="quantity"]').fill("4")
        drawer.get_by_role("button", name="Submit Requirement").click()
        page.wait_for_function("window.posts.length === 1")
        body = page.evaluate("window.posts[0]")
        # The one make offered is chosen for the reader; the empty line is left out.
        assert body["items"] == [{"item_id": "i2", "quantity": "4", "make": "Renew"}]
    finally:
        page.close()


def test_filters_narrow_an_open_plant_and_category_chart_filters(chromium):
    page = open_page(chromium, 1440, True, MANAGER_PLANTS)
    try:
        page.locator(".ep-rq-plant__toggle", has_text="Lakhoti Plant").wait_for()
        page.locator('[data-rq-act="toggle-plant"][data-rq-plant="p1"]').first.click()
        cat(page, "PV & Monitoring").wait_for()
        page.locator('[data-rq-field="specQ"]').fill("550")
        page.wait_for_function("document.querySelectorAll('.ep-rq-spec:not(.ep-rq-spec--head)').length === 1")
        assert "550 Wp" in page.locator(".ep-rq-spec:not(.ep-rq-spec--head)").inner_text()
        # Focus stays in the search box while the page redraws around it.
        assert page.evaluate("document.activeElement.getAttribute('data-rq-field')") == "specQ"
        page.get_by_role("button", name="Clear filters").click()
        page.locator('.ep-rq-dist [data-rq-cat="Cables"]').click()
        page.wait_for_function("document.querySelectorAll('.ep-rq-tree .ep-rq-cat').length === 1")
        assert page.locator(".ep-rq-tree .ep-rq-cat").count() == 1
        assert "Cables" in page.locator(".ep-rq-tree .ep-rq-cat").inner_text()
    finally:
        page.close()


def test_site_engineer_gets_their_plant_as_cards_on_a_phone(chromium):
    page = open_page(chromium, 390, False, MANAGER_PLANTS[:1])
    try:
        page.get_by_role("heading", name="Lakhoti Plant").wait_for()
        assert page.get_by_text("LKT01").count() >= 1
        # No portfolio parts: no All Plants list, no plant table, no KPI row, no view tabs.
        assert page.locator("text=All Plants").count() == 0
        assert page.locator(".ep-rq-table:not(.ep-req-legacy-table)").count() == 0
        assert page.locator(".ep-rq-kpis").count() == 0
        assert page.locator(".ep-rq-tabs").count() == 0
        cat(page, "PV & Monitoring").click()
        eq(page, "Solar PV Module").click()
        card = page.locator(".ep-rq-spec:not(.ep-rq-spec--head)").first
        text = card.inner_text()
        assert "No. of Items" in text and "Make" in text and "1,200" in text
        # No quantity editing for a reader who cannot manage requirements.
        assert page.locator('[data-rq-act="edit-qty"]').count() == 0
        assert card.get_by_role("button", name="+ Raise Requirement").is_visible()
        assert no_sideways_scroll(page)
        card.get_by_role("button", name="+ Raise Requirement").click()
        page.get_by_role("dialog", name="Raise Requirement").wait_for()
        assert no_sideways_scroll(page)
        # Every plant-wide read went to the reader's own plant only.
        calls = page.evaluate("window.calls")
        assert not any(c.startswith("/api/requirements/plants?") for c in calls)
        assert "/api/requirements/plants/p2/items" not in calls
    finally:
        page.close()


@pytest.mark.parametrize("width", [390, 768, 1024, 1280])
def test_manager_page_never_scrolls_sideways(chromium, width):
    page = open_page(chromium, width, True, MANAGER_PLANTS)
    try:
        page.locator(".ep-rq-plant__toggle", has_text="Lakhoti Plant").wait_for()
        page.locator('[data-rq-act="toggle-plant"][data-rq-plant="p1"]').first.click()
        cat(page, "PV & Monitoring").click()
        eq(page, "Solar PV Module").click()
        page.locator(".ep-rq-spec:not(.ep-rq-spec--head)").first.wait_for()
        assert no_sideways_scroll(page), page.evaluate("document.documentElement.scrollWidth")
        small = page.evaluate("""() => [...document.querySelectorAll('.ep-rq *')]
          .filter(el => el.childNodes.length && [...el.childNodes].some(n => n.nodeType === 3 && n.textContent.trim()))
          .filter(el => el.offsetParent !== null)
          .map(el => parseFloat(getComputedStyle(el).fontSize)).filter(size => size < 11)""")
        assert small == []
    finally:
        page.close()
