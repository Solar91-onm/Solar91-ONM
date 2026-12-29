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
  window.posts = [];
  window.Solar91PortalFormat = {escape(v) {
    return String(v == null ? '' : v).replaceAll('&', '&amp;').replaceAll('<', '&lt;')
      .replaceAll('>', '&gt;').replaceAll('"', '&quot;');
  }};
  window.Solar91SidebarNotify = {refresh() {}};
  const catalogue = [{id: 'i1', category: 'PV & Monitoring', equipment: 'Solar PV Module',
    specification: '545 Wp', makes: ['Renew'], unit: 'Nos', wholeOnly: true}];
  // What the plant's store holds and what the catalogue offers: one sub part is in stock there,
  // one is recorded at the plant but not in the store, and one has neither.
  const pickList = [
    {id: 'i1', category: 'PV & Monitoring', equipment: 'Solar PV Module', specification: '545 Wp',
     makes: ['Renew', 'Waaree'], unit: 'Nos', available: '6', atPlant: '1200', plantMake: 'Renew'},
    {id: 'i2', category: 'PV & Monitoring', equipment: 'Solar PV Module', specification: '450 Wp',
     makes: ['Adani'], unit: 'Nos', available: '0', atPlant: '40', plantMake: null},
    {id: 'i3', category: 'Protection', equipment: 'DC Fuse', specification: '1000V 16A',
     makes: [], unit: 'Nos', available: '0', atPlant: null, plantMake: null}
  ];
  const locations = manage
    ? [{id: 'loc1', kind: 'Warehouse', name: 'Central Warehouse'},
       {id: 'loc2', kind: 'Plant', name: 'Lakhoti Plant'}]
    : [{id: 'loc2', kind: 'Plant', name: 'Lakhoti Plant'}];
  window.Solar91PortalAPI = {
    can: permission => manage
      ? true
      : ['requirements.view', 'inventory.view', 'requirements.create', 'inventory.submit'].includes(permission),
    plants: () => Promise.resolve([{id: 'p1', siteCode: 'LKT01', displayCode: 'LKT01', plantName: 'Lakhoti Plant'}]),
    request: (url, options) => {
      window.calls.push(url);
      if (options && options.method === 'POST') {
        window.posts.push({url: url, body: options.body});
        return Promise.resolve({id: 't1'});
      }
      if (url.startsWith('/api/inventory/locations')) return Promise.resolve(locations);
      if (url.startsWith('/api/inventory/catalogue/categories')) return Promise.resolve(['PV & Monitoring']);
      if (url.startsWith('/api/inventory/catalogue/for-location')) {
        return Promise.resolve({locationId: 'loc2', locationName: 'Lakhoti Plant',
          locationKind: 'Plant', items: pickList});
      }
      if (url.startsWith('/api/inventory/transactions')) {
        return Promise.resolve({items: manage ? [{id: 't0', txn_no: 'TXN-1', location_name: 'Lakhoti Plant',
          operation: 'Stock Out', item_name: 'Solar PV Module - 545 Wp', make: 'Renew',
          quantity: '2', unit: 'Nos', submitted_by: 'A Engineer', status: 'Pending Approval'}] : []});
      }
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


# ---------------------------------------------------------------------------
# The Stock Operation form
# ---------------------------------------------------------------------------
# An item is named the way the rest of the portal names one: category, item, sub part, make,
# read from the equipment catalogue at the chosen location. Before this, the form offered a flat
# list from a second item table that is filled only when a requirement is raised -- which is why
# a plant that had never requested anything saw an empty "Select item".
def field(page, name):
    return page.locator('[data-sp-operation-form] [name="' + name + '"]')


def open_operation(page, location="Lakhoti Plant"):
    page.get_by_role("button", name="New Stock Operation").click()
    page.locator("[data-sp-operation-form]").wait_for()
    if field(page, "location_id").input_value() != "loc2":
        field(page, "location_id").select_option(label=location)
    field(page, "category").wait_for()


def options_of(page, name):
    return page.evaluate(
        "n => Array.from(document.querySelectorAll('[data-sp-operation-form] [name=\"' + n + '\"] option'))"
        ".map(o => o.textContent)", name)


def test_an_operation_names_its_item_by_category_then_item_then_sub_part_and_make(chromium):
    page = open_page(chromium, True)
    try:
        page.locator(".ep-sp-table").wait_for()
        open_operation(page)
        assert any("for-location?location_id=loc2" in c for c in page.evaluate("window.calls"))
        assert options_of(page, "category") == ["Select category", "PV & Monitoring", "Protection"]
        # Nothing further can be picked until its parent is chosen.
        assert field(page, "equipment").is_disabled()

        field(page, "category").select_option(label="PV & Monitoring")
        assert options_of(page, "equipment") == ["Select item", "Solar PV Module"]
        field(page, "equipment").select_option(label="Solar PV Module")
        assert options_of(page, "item_id") == [
            "Select sub part", "545 Wp · at this plant: 1200", "450 Wp · at this plant: 40"]

        field(page, "item_id").select_option("i1")
        # The make the plant is recorded as holding is offered first choice, and the figures that
        # matter while choosing are on screen.
        assert field(page, "make").input_value() == "Renew"
        detail = page.locator(".ep-sp-pick-detail").inner_text()
        assert "Unit: Nos" in detail
        assert "At this location: 6" in detail
        assert "Recorded at this plant: 1200" in detail

        field(page, "quantity").fill("2")
        field(page, "reason").fill("Delivery received")
        page.get_by_role("button", name="Submit for Approval").click()
        page.wait_for_function("window.posts.length === 1")
        posted = page.evaluate("window.posts[0]")
        assert posted["url"] == "/api/inventory/transactions"
        assert posted["body"]["requirement_item_id"] == "i1"
        assert posted["body"]["make"] == "Renew"
        assert posted["body"]["location_id"] == "loc2"
        assert posted["body"]["quantity"] == "2"
        assert "catalogue_id" not in posted["body"]
    finally:
        page.close()


def test_taking_stock_out_offers_only_what_that_location_actually_holds(chromium):
    page = open_page(chromium, True)
    try:
        page.locator(".ep-sp-table").wait_for()
        open_operation(page)
        field(page, "category").select_option(label="PV & Monitoring")
        field(page, "equipment").select_option(label="Solar PV Module")
        field(page, "item_id").select_option("i2")      # recorded at the plant, none in the store

        field(page, "operation").select_option("Stock Out")
        # The sub part with no stock here is gone, and so is the choice that was made of it.
        assert options_of(page, "item_id") == ["Select sub part", "545 Wp · at this plant: 1200"]
        assert field(page, "item_id").input_value() == ""
        assert options_of(page, "category") == ["Select category", "PV & Monitoring"]
        assert page.locator(".ep-sp-pick-detail").count() == 0

        # A receipt may still name anything in the catalogue, stock here or not.
        field(page, "operation").select_option("Stock Receipt")
        assert options_of(page, "category") == ["Select category", "PV & Monitoring", "Protection"]
    finally:
        page.close()


def test_each_operation_asks_for_the_details_only_it_needs(chromium):
    page = open_page(chromium, True)
    try:
        page.locator(".ep-sp-table").wait_for()
        open_operation(page)
        assert field(page, "destination_location_id").count() == 0
        assert field(page, "counted_quantity").count() == 0
        assert field(page, "condition").count() == 0

        field(page, "operation").select_option("Stock Transfer")
        # Transfers name where the stock is going, and never the location it is leaving.
        assert options_of(page, "destination_location_id") == ["Select destination", "Central Warehouse"]

        field(page, "operation").select_option("Stock Adjustment")
        assert field(page, "counted_quantity").count() == 1
        assert field(page, "destination_location_id").count() == 0

        field(page, "operation").select_option("Material Return")
        assert options_of(page, "condition") == ["Select condition", "Usable", "Damaged", "Unusable"]
        assert field(page, "counted_quantity").count() == 0
    finally:
        page.close()


def test_a_site_engineer_picks_from_their_own_plants_store_without_choosing_it(chromium):
    """One location in scope is no choice at all: it is pinned, and the list is read for it."""
    page = open_page(chromium, False, width=390)
    try:
        page.get_by_role("tab", name="Stock").click()
        page.locator(".ep-sp-table").wait_for()
        page.get_by_role("button", name="New Stock Operation").click()
        field(page, "category").wait_for()
        assert field(page, "location_id").input_value() == "loc2"
        assert any("for-location?location_id=loc2" in c for c in page.evaluate("window.calls"))
        assert options_of(page, "category") == ["Select category", "PV & Monitoring", "Protection"]
    finally:
        page.close()


def test_a_sub_part_the_catalogue_lists_no_makes_for_is_not_asked_for_one(chromium):
    page = open_page(chromium, True)
    try:
        page.locator(".ep-sp-table").wait_for()
        open_operation(page)
        field(page, "category").select_option(label="Protection")
        field(page, "equipment").select_option(label="DC Fuse")
        field(page, "item_id").select_option("i3")

        assert field(page, "make").count() == 0
        detail = page.locator(".ep-sp-pick-detail").inner_text()
        assert "At this location: 0" in detail
        # Never held and never recorded here, so there is no plant figure to show.
        assert "Recorded at this plant" not in detail
    finally:
        page.close()


def test_an_approver_sees_which_make_is_being_moved(chromium):
    """Which brand left the store is the point of recording it, so it is on the approval line."""
    page = open_page(chromium, True)
    try:
        page.locator(".ep-sp-approvals").wait_for()
        row = page.locator(".ep-sp-approvals tbody tr").inner_text()
        assert "Solar PV Module - 545 Wp" in row
        assert "Renew" in row
    finally:
        page.close()


def test_what_was_typed_survives_the_next_choice(chromium):
    """Choosing a category redraws the form; a half-filled reason must not be thrown away."""
    page = open_page(chromium, True)
    try:
        page.locator(".ep-sp-table").wait_for()
        open_operation(page)
        field(page, "quantity").fill("3")
        field(page, "reason").fill("Replacing a failed string")
        field(page, "category").select_option(label="PV & Monitoring")
        field(page, "equipment").select_option(label="Solar PV Module")

        assert field(page, "quantity").input_value() == "3"
        assert field(page, "reason").input_value() == "Replacing a failed string"
    finally:
        page.close()
