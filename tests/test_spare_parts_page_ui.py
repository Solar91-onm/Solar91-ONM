"""The Spare Parts page in a real browser, against a stubbed API.

Two tabs: Stock, the live register, and All Plants (My Plant for a single-plant reader), the
equipment catalogue the requirements module renders. This file is about the page's own tabs and
what each one fetches; the catalogue's own behaviour is covered in
tests/test_requirements_page_ui.py.
"""
from pathlib import Path

from tests.test_site_issue_responsibility_dialog import chromium  # noqa: F401  (fixture)


ROOT = Path(__file__).resolve().parents[1]

STUB = """(manage) => {
  window.calls = [];
  window.Solar91PortalFormat = {escape(v) {
    return String(v == null ? '' : v).replaceAll('&', '&amp;').replaceAll('<', '&lt;')
      .replaceAll('>', '&gt;').replaceAll('"', '&quot;');
  }};
  window.Solar91SidebarNotify = {refresh() {}};
  const catalogue = [{id: 'i1', category: 'PV & Monitoring', equipment: 'Solar PV Module',
    specification: '545 Wp', makes: ['Renew'], unit: 'Nos', wholeOnly: true}];
  window.Solar91PortalAPI = {
    can: permission => manage
      ? true
      : ['requirements.view', 'inventory.view', 'requirements.create', 'inventory.submit'].includes(permission),
    plants: () => Promise.resolve([{id: 'p1', siteCode: 'LKT01', displayCode: 'LKT01', plantName: 'Lakhoti Plant'}]),
    request: url => {
      window.calls.push(url);
      if (url.startsWith('/api/inventory/locations')) {
        return Promise.resolve([{id: 'loc1', kind: 'Warehouse', name: 'Central Warehouse'}]);
      }
      if (url.startsWith('/api/inventory/catalogue/categories')) return Promise.resolve(['PV & Monitoring']);
      if (url.startsWith('/api/inventory/catalogue')) return Promise.resolve({items: []});
      if (url.startsWith('/api/inventory/transactions')) return Promise.resolve({items: []});
      if (url.startsWith('/api/inventory/stock')) {
        return Promise.resolve({items: [{item_name: 'Fuse 32A', part_number: 'F32', category: 'PV & Monitoring',
          equipment_compatibility: null, specification: null, unit: 'Nos', available_quantity: '12',
          reserved_quantity: '0', minimum_quantity: '4', stock_status: 'In Stock', storage_location: 'A1',
          location_name: 'Central Warehouse'}],
          summary: {total_items: 1, total_available: '12', low_stock: 0, out_of_stock: 0}});
      }
      if (url === '/api/requirements/catalogue') return Promise.resolve({items: catalogue});
      if (url === '/api/requirements/overview') return Promise.resolve({
        plants: 1, equipment: 1, subParts: 1, pending: 0, olderTickets: 0, pendingChanges: 0,
        requests: {pending: 0, approved: 0, in_progress: 0, completed: 0, rejected: 0},
        coverage: {plantsWithQuantities: 1, plantsWithout: 0, recorded: 1, possible: 1}});
      if (url.startsWith('/api/requirements/plants?')) {
        return Promise.resolve({total: 1, plants: [{id: 'p1', siteCode: 'LKT01', name: 'Lakhoti Plant',
          recorded: 1, pending: 0, items: {i1: {quantity: 1200, make: 'Renew', source: 'bom', version: 0}},
          requests: {}, changes: {}, unusedBomLines: 0}]});
      }
      if (url === '/api/requirements/plants/p1/items') {
        return Promise.resolve({plantId: 'p1', items: {i1: {quantity: 1200, make: 'Renew', source: 'bom', version: 0}},
          requests: {}, changes: {}, unusedBomLines: 0});
      }
      if (url.startsWith('/api/requirements/changes?')) return Promise.resolve({changes: [], total: 0});
      return Promise.reject(new Error('Unexpected request: ' + url));
    }
  };
}"""


def open_page(browser, manage, width=1440):
    page = browser.new_page(viewport={"width": width, "height": 900})
    page.set_default_timeout(5000)
    page.set_content('<main id="host" style="padding:16px"></main>')
    for css in ("tokens.css", "components.css", "site-issues.css", "requirements.css", "spare-parts.css"):
        page.add_style_tag(path=str(ROOT / "assets" / "css" / css))
    page.evaluate(STUB, manage)
    page.add_script_tag(path=str(ROOT / "assets" / "js" / "requirements.js"))
    page.add_script_tag(path=str(ROOT / "assets" / "js" / "spare-parts.js"))
    page.evaluate("Solar91PortalSpareParts.show(document.getElementById('host'))")
    return page


def test_a_manager_lands_on_stock_and_opens_all_plants_from_the_tab(chromium):
    page = open_page(chromium, True)
    try:
        page.locator(".ep-sp-table").wait_for()
        assert page.get_by_role("tab", name="Stock").get_attribute("aria-selected") == "true"
        assert "Fuse 32A" in page.locator(".ep-sp-table").inner_text()
        # The catalogue is not fetched until its tab is opened.
        assert not any(c.startswith("/api/requirements/") for c in page.evaluate("window.calls"))

        page.get_by_role("tab", name="All Plants").click()
        page.locator(".ep-rq-mx tbody .ep-rq-mx__plant", has_text="Lakhoti Plant").wait_for()
        assert page.locator(".ep-sp-table").count() == 0
        assert "1,200" in page.locator(".ep-rq-mx tbody").inner_text()
        assert page.locator(".ep-rq-side h2", has_text="Category Distribution").count() == 1
        assert page.locator(".ep-rq-kpis").count() == 1
        # Raising a requirement stays on the Requirements page.
        assert page.locator('[data-rq-act="raise"]').count() == 0

        page.get_by_role("tab", name="Stock").click()
        page.locator(".ep-sp-table").wait_for()
        assert page.locator(".ep-rq-mx").count() == 0
    finally:
        page.close()


def test_a_single_plant_reader_lands_on_their_own_plants_items(chromium):
    page = open_page(chromium, False, width=390)
    try:
        page.get_by_role("heading", name="Lakhoti Plant").wait_for()
        assert page.get_by_role("tab", name="My Plant").get_attribute("aria-selected") == "true"
        assert page.locator(".ep-rq-mx").count() == 0
        # Their own summary panels, and no stock request until they open that tab.
        assert page.locator(".ep-rq-side h2", has_text="Category Distribution").count() == 1
        assert not any(c.startswith("/api/inventory/") for c in page.evaluate("window.calls"))

        page.get_by_role("tab", name="Stock").click()
        page.locator(".ep-sp-table").wait_for()
        assert any(c.startswith("/api/inventory/stock") for c in page.evaluate("window.calls"))
    finally:
        page.close()
