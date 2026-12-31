"""The requirements module's two views in a real browser, against a stubbed API.

The module is mounted twice in the portal: the Requirements page (raising a requirement and the
tickets) and Spare Parts > All Plants (the numbers per plant). Each test opens the one it is
about, with open_page or open_catalogue; the Spare Parts page's own tabs are covered in
tests/test_spare_parts_page_ui.py.

The API stub answers only the routes the page is meant to call and fails on anything else, so a
stray or repeated request shows up as a failure. Server-side scope and validation are covered by
tests/test_requirement_catalogue.py; this file is about what each reader sees and sends.
"""
from pathlib import Path

import pytest

from tests.test_site_issue_responsibility_dialog import chromium  # noqa: F401  (fixture)


ROOT = Path(__file__).resolve().parents[1]

STUB = """([manage, submit, plants]) => {
  const catalogue = [
    {id: 'i1', category: 'PV & Monitoring', equipment: 'Solar PV Module', specification: '545 Wp',
     makes: ['Renew', 'Premier', 'Saatvik'], unit: 'Nos', wholeOnly: true},
    {id: 'i2', category: 'PV & Monitoring', equipment: 'Solar PV Module', specification: '550 Wp',
     makes: ['Renew'], unit: 'Nos', wholeOnly: true},
    {id: 'i3', category: 'PV & Monitoring', equipment: 'String Inverter', specification: '100 kW',
     makes: ['Sungrow', 'Wattpower'], unit: 'Nos', wholeOnly: true},
    {id: 'i5', category: 'Structure & Civil', equipment: 'Switchyard Fencing', specification: 'GI Chain Link',
     makes: ['Vendor'], unit: 'Mtr', wholeOnly: false},
    {id: 'i6', category: 'Structure & Civil', equipment: 'Switchyard Fencing', specification: 'Gate 1 m',
     makes: ['Vendor'], unit: 'Nos', wholeOnly: true},
    {id: 'i4', category: 'Cables', equipment: 'DC Cable', specification: '4 sqmm',
     makes: ['Polycab'], unit: 'Mtr', wholeOnly: false},
  ];
  const items = {
    p1: {i1: {quantity: 1200, make: 'Renew', source: 'manual', version: 2},
         i3: {quantity: 8, make: 'Sungrow', source: 'pm', version: 0},
         i5: {quantity: 140, make: null, source: 'manual', version: 1},
         i6: {quantity: 2, make: null, source: 'manual', version: 1}},
    p2: {i4: {quantity: 7180.5, make: 'Polycab', source: 'manual', version: 1}},
    p3: {},
  };
  const requests = {p1: {i1: {pending: 1}}, p2: {}, p3: {}};
  const allPlants = [
    {id: 'p1', siteCode: 'LKT01', name: 'Lakhoti Plant', recorded: 4, pending: 1, statusItems: null},
    {id: 'p2', siteCode: 'CRI01', name: 'Chhapri Plant', recorded: 1, pending: 0, statusItems: null},
    {id: 'p3', siteCode: 'BHT01', name: 'Bhatinda Plant', recorded: 0, pending: 0, statusItems: null},
  ];
  const detail = id => ({items: items[id], requests: requests[id],
                          changes: (window.pendingChanges || {})[id] || {}});
  window.calls = [];
  window.posts = [];
  window.changePosts = [];
  window.puts = [];
  window.reviews = [];
  window.releasePost = null;
  window.Solar91PortalFormat = {escape(v) {
    return String(v == null ? '' : v).replaceAll('&', '&amp;').replaceAll('<', '&lt;')
      .replaceAll('>', '&gt;').replaceAll('"', '&quot;');
  }};
  window.Solar91SidebarNotify = {refreshed: 0, refresh() { this.refreshed += 1; }};
  window.Solar91PortalAPI = {
    can: permission => manage ? true : (['requirements.view', 'inventory.view'].includes(permission) ||
      (submit && ['requirements.create', 'inventory.submit'].includes(permission))),
    plants: () => Promise.resolve(plants.map(p => ({id: p.id, siteCode: p.siteCode,
      displayCode: p.siteCode, plantName: p.name}))),
    request: (url, options) => {
      window.calls.push(url);
      if (url === '/api/requirements/catalogue') return Promise.resolve({items: catalogue});
      if (url === '/api/requirements/overview') return Promise.resolve({
        plants: plants.length, equipment: 4, subParts: 6, pending: 1, olderTickets: 0,
        requests: {pending: 1, approved: 0, in_progress: 0, completed: 0, rejected: 0},
        coverage: {plantsWithQuantities: 2, plantsWithout: 0, recorded: 5, possible: 12}});
      if (url.startsWith('/api/requirements/plants?')) {
        const params = new URLSearchParams(url.split('?')[1]);
        const q = (params.get('q') || '').toLowerCase();
        const rows = allPlants.filter(p => plants.some(s => s.id === p.id))
          .filter(p => !q || (p.name + p.siteCode).toLowerCase().includes(q))
          .filter(p => !params.get('plant_id') || p.id === params.get('plant_id'))
          .map(p => params.get('detail') === '1' ? Object.assign({}, p, detail(p.id)) : p);
        return Promise.resolve({total: rows.length, plants: rows});
      }
      const one = url.match(/^\\/api\\/requirements\\/plants\\/(p[123])\\/items$/);
      if (one) return Promise.resolve(Object.assign({plantId: one[1]}, detail(one[1])));
      if (url.startsWith('/api/requirements/requests?')) return Promise.resolve({requests: [], total: 0});
      if (url === '/api/requirements/requests' && options && options.method === 'POST') {
        window.posts.push(options.body);
        return new Promise(resolve => {
          window.releasePost = () => resolve({duplicate: false, requests: options.body.items.map(
            (item, n) => ({requestNo: 'REQ-2026-000' + (n + 1)}))});
        });
      }
      if (url.startsWith('/api/requirements?')) return Promise.resolve({items: [], total: 0});
      const put = url.match(/^\\/api\\/requirements\\/plants\\/(p[123])\\/items\\/(i\\d)$/);
      if (put && options && options.method === 'PUT') {
        window.puts.push({plant: put[1], item: put[2], body: options.body});
        items[put[1]][put[2]] = {quantity: Number(options.body.quantity), make: options.body.make,
                                 source: 'manual', version: 1};
        return Promise.resolve(Object.assign({plantId: put[1]}, detail(put[1])));
      }
      const propose = url.match(/^\\/api\\/requirements\\/plants\\/(p[123])\\/items\\/(i\\d)\\/changes$/);
      if (propose && options && options.method === 'POST') {
        window.changePosts.push({plant: propose[1], item: propose[2], body: options.body});
        const known = items[propose[1]][propose[2]];
        // As the server does (migration 077): a first entry -- nothing entered by hand yet -- is
        // saved at once and answered with the plant's own numbers. Only a change waits.
        if (!known || known.source !== 'manual') {
          items[propose[1]][propose[2]] = {quantity: Number(options.body.quantity),
                                           make: options.body.make, source: 'manual', version: 1};
          return Promise.resolve(Object.assign({saved: true, plantId: propose[1]}, detail(propose[1])));
        }
        return Promise.resolve({change: {id: 'c-new', status: 'Pending'}});
      }
      if (url.startsWith('/api/requirements/changes?')) {
        const rows = window.changeRows || [];
        return Promise.resolve({changes: rows, total: rows.length});
      }
      if (url.startsWith('/api/requirements/quantity-history')) {
        const rows = window.historyRows || [];
        const q = new URLSearchParams(url.split('?')[1] || '');
        const kept = rows.filter(r =>
          (!q.get('plant_id') || r.plantId === q.get('plant_id')) &&
          (!q.get('status') || r.status === q.get('status')) &&
          (!q.get('decided_by') || r.decidedById === q.get('decided_by')));
        return Promise.resolve({total: kept.length, offset: 0, limit: 20, entries: kept,
          approvers: window.historyApprovers || []});
      }
      const review = url.match(/^\\/api\\/requirements\\/changes\\/([\\w-]+)\\/(review|withdraw)$/);
      if (review && options && options.method === 'PATCH') {
        window.reviews.push({id: review[1], action: review[2], body: options.body});
        return Promise.resolve({change: {id: review[1]}});
      }
      return Promise.reject(new Error('Unexpected request: ' + url));
    }
  };
}"""

MANAGER_PLANTS = [{"id": "p1", "siteCode": "LKT01", "name": "Lakhoti Plant"},
                  {"id": "p2", "siteCode": "CRI01", "name": "Chhapri Plant"}]
THREE_PLANTS = MANAGER_PLANTS + [{"id": "p3", "siteCode": "BHT01", "name": "Bhatinda Plant"}]


def mount(browser, width, manage, plants, submit=True, setup=None, view="tickets"):
    """Open one of the module's two mounts: the Requirements page, or Spare Parts > All Plants."""
    page = browser.new_page(viewport={"width": width, "height": 900})
    page.set_default_timeout(5000)
    page.set_content('<main id="host" style="padding:16px"></main>')
    for css in ("tokens.css", "components.css", "site-issues.css", "requirements.css"):
        page.add_style_tag(path=str(ROOT / "assets" / "css" / css))
    page.evaluate(STUB, [manage, submit, plants])
    if setup:
        page.evaluate(setup)
    page.add_script_tag(path=str(ROOT / "assets" / "js" / "requirements.js"))
    entry = "show" if view == "tickets" else "showCatalogue"
    page.evaluate(f"Solar91PortalRequirements.{entry}(document.getElementById('host'))")
    return page


def open_page(browser, width, manage, plants, submit=True, setup=None):
    """The Requirements page: raising a requirement and the tickets raised."""
    return mount(browser, width, manage, plants, submit=submit, setup=setup, view="tickets")


def open_catalogue(browser, width, manage, plants, submit=True, setup=None):
    """Spare Parts > All Plants: the numbers themselves."""
    return mount(browser, width, manage, plants, submit=submit, setup=setup, view="catalogue")


def ready(page):
    page.locator(".ep-rq-mx tbody .ep-rq-mx__plant", has_text="Lakhoti Plant").wait_for()


def tickets_ready(page):
    page.locator(".ep-rq-reqsec").wait_for()


def cell(page, plant, equipment):
    return page.locator(f'.ep-rq-mx__cell button[data-rq-plant="{plant}"][data-rq-eq="{equipment}"]')


def columns(page):
    return [t.split("\n")[0] for t in page.locator(".ep-rq-mx__eq").all_inner_texts()]


def no_sideways_scroll(page):
    return page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")


def test_manager_matrix_shows_each_plants_own_numbers_by_equipment(chromium):
    page = open_catalogue(chromium, 1440, True, MANAGER_PLANTS)
    try:
        ready(page)
        assert page.locator(".ep-rq-kpi b").all_inner_texts() == ["2", "4", "6", "1"]
        assert page.locator(".ep-rq-mx tbody tr").count() == 2
        # The first category is on screen to start with, its equipment as columns.
        assert page.locator(".ep-rq-mx__cat").all_inner_texts() == ["PV & Monitoring"]
        assert columns(page) == ["Solar PV Module", "String Inverter"]
        module = cell(page, "p1", "Solar PV Module").inner_text()
        assert "1,200" in module and "Nos" in module and "1 of 2 sub-parts" in module and "1 open" in module
        assert "Not recorded" in cell(page, "p2", "Solar PV Module").inner_text()
        assert "8" in cell(page, "p1", "String Inverter").inner_text()
        # The whole page of plants came in one request, quantities included.
        calls = page.evaluate("window.calls")
        assert [c for c in calls if c.startswith("/api/requirements/plants")] == \
            ["/api/requirements/plants?detail=1&offset=0&limit=20"]
        # Raising a requirement belongs to the Requirements page; nothing here raises one.
        assert page.locator('[data-rq-act="raise"]').count() == 0
        assert page.locator(".ep-rq-mx").get_by_text("Raise").count() == 0
        # Nor does anything here read from, mention or link out to a plant's BOM page.
        assert page.locator(".ep-rq-bomlink").count() == 0
        assert "BOM" not in page.locator("#host").inner_text()
        assert no_sideways_scroll(page)
    finally:
        page.close()


def test_category_chips_switch_columns_and_mixed_units_are_never_added_up(chromium):
    page = open_catalogue(chromium, 1440, True, MANAGER_PLANTS)
    try:
        ready(page)
        page.locator('.ep-rq-matrix [data-rq-act="category"][data-rq-cat="Cables"]').click()
        assert columns(page) == ["DC Cable"]
        assert "7,180.5" in cell(page, "p2", "DC Cable").inner_text()
        page.locator('.ep-rq-matrix [data-rq-act="category"][data-rq-cat="Structure & Civil"]').click()
        # 140 m of fencing and 2 gates are two figures, not 142 of anything.
        fencing = cell(page, "p1", "Switchyard Fencing").inner_text()
        assert "142" not in fencing and "2 of 2" in fencing
        page.locator('.ep-rq-matrix [data-rq-act="category"][data-rq-cat=""]').click()
        heads = [t.split("\n")[0].replace("\u00ad", "") for t in page.locator(".ep-rq-mx__cat").all_inner_texts()]
        assert heads == ["PV & Monitoring", "Structure & Civil", "Cables"]
        assert columns(page) == []
    finally:
        page.close()


def shut(page):
    # Long names carry soft hyphens so they break cleanly in a narrow column.
    return [t.split("\n")[0].replace("\u00ad", "") for t in page.locator(".ep-rq-mx__cat--shut").all_inner_texts()]


def test_all_categories_shows_one_column_per_category_and_opens_one_at_a_time(chromium):
    page = open_catalogue(chromium, 1440, True, MANAGER_PLANTS)
    try:
        ready(page)
        page.locator('.ep-rq-matrix [data-rq-act="category"][data-rq-cat=""]').click()
        assert shut(page) == ["PV & Monitoring", "Structure & Civil", "Cables"] and columns(page) == []
        p1 = page.locator("tbody tr", has_text="LKT01")
        pv = p1.locator('.ep-rq-mx__cell--cat [data-rq-cat="PV & Monitoring"]')
        # Units differ inside a category, so the cell counts equipment, never adds numbers up.
        assert pv.inner_text().split() == ["2/2", "1"]
        assert pv.get_attribute("aria-label") == ("Lakhoti Plant, PV & Monitoring: 2 of 2 equipment recorded, "
                                                  "1 open request. Show its equipment")
        cables = p1.locator('.ep-rq-mx__cell--cat [data-rq-cat="Cables"]')
        assert cables.inner_text().strip() == "—" and "nothing recorded" in cables.get_attribute("aria-label")
        # Names are written across; rows carry only the site code, the name stays in the tooltip.
        assert page.locator(".ep-rq-mx__cat--shut button").first.evaluate("el => getComputedStyle(el).writingMode") == "horizontal-tb"
        row_head = p1.locator(".ep-rq-mx__plant")
        assert row_head.locator("strong").inner_text() == "LKT01" and row_head.locator("small").count() == 0
        assert "Lakhoti Plant" in row_head.get_attribute("title")
        assert row_head.locator(".ep-rq-sr").evaluate("el => el.getBoundingClientRect().width") <= 1
        widths = page.evaluate("""(() => ['.ep-rq-mx thead .ep-rq-mx__plant', '.ep-rq-mx thead .ep-rq-mx__pending',
            '.ep-rq-mx__cat--shut'].map(s => Math.round(document.querySelector(s).getBoundingClientRect().width)))()""")
        assert widths[0] <= 90 and widths[1] <= 72 and widths[2] > widths[1], widths
        assert page.evaluate("(() => { const w = document.querySelector('.ep-rq-mxwrap');"
                             " return w.scrollWidth <= w.clientWidth; })()")
        page.locator('.ep-rq-mx thead [data-rq-act="expand-cat"][data-rq-cat="PV & Monitoring"]').click()
        assert columns(page) == ["Solar PV Module", "String Inverter"]
        assert shut(page) == ["Structure & Civil", "Cables"]
        assert page.locator('.ep-rq-mx thead [data-rq-cat="PV & Monitoring"]').get_attribute("aria-expanded") == "true"
        assert "1,200" in cell(page, "p1", "Solar PV Module").inner_text()
        # Opening another category, here from a plant's cell, folds the first one away.
        p1.locator('.ep-rq-mx__cell--cat [data-rq-cat="Structure & Civil"]').click()
        assert columns(page) == ["Switchyard Fencing"]
        assert shut(page) == ["PV & Monitoring", "Cables"]
        page.locator('.ep-rq-mx thead [data-rq-act="expand-cat"][data-rq-cat="Structure & Civil"]').click()
        assert columns(page) == [] and len(shut(page)) == 3
        # A category chip still shows that category's columns straight away.
        page.locator('.ep-rq-matrix [data-rq-act="category"][data-rq-cat="Cables"]').click()
        assert columns(page) == ["DC Cable"] and shut(page) == []
    finally:
        page.close()


def test_a_search_shows_matching_equipment_from_every_category(chromium):
    page = open_catalogue(chromium, 1440, True, MANAGER_PLANTS)
    try:
        ready(page)
        page.locator('.ep-rq-matrix [data-rq-act="category"][data-rq-cat="Cables"]').click()
        page.locator('[data-rq-field="specQ"]').fill("550")
        page.locator(".ep-rq-mx__eq", has_text="Solar PV Module").wait_for()
        assert columns(page) == ["Solar PV Module"]
        # Only the matching sub-part counts in the cell: this plant has no 550 Wp recorded.
        assert "Not recorded" in cell(page, "p1", "Solar PV Module").inner_text()
        assert page.evaluate("document.activeElement.getAttribute('data-rq-field')") == "specQ"
        page.locator('[data-rq-field="specQ"]').fill("")
        page.locator('[data-rq-field="makeQ"]').fill("polycab")
        page.locator(".ep-rq-mx__eq", has_text="DC Cable").wait_for()
        assert columns(page) == ["DC Cable"]
    finally:
        page.close()


def test_a_cell_opens_every_sub_part_with_its_make_and_number_and_no_raise_button(chromium):
    page = open_catalogue(chromium, 1440, True, MANAGER_PLANTS)
    try:
        ready(page)
        cell(page, "p1", "Solar PV Module").click()
        drawer = page.get_by_role("dialog", name="Solar PV Module")
        drawer.wait_for()
        assert "Lakhoti Plant" in drawer.inner_text() and "LKT01" in drawer.inner_text()
        rows = drawer.locator(".ep-rq-spec:not(.ep-rq-spec--head)")
        assert rows.count() == 2
        first = rows.nth(0).inner_text()
        assert "545 Wp" in first and "Renew" in first and "1,200" in first and "Entered" in first and "1 open" in first
        assert "Not recorded" in rows.nth(1).inner_text()
        assert drawer.get_by_text("Raise").count() == 0
        # The numbers came with the matrix: opening a cell reads nothing more.
        assert not any(c.endswith("/items") for c in page.evaluate("window.calls"))
        page.keyboard.press("Escape")
        assert page.get_by_role("dialog").count() == 0
    finally:
        page.close()


def test_the_plant_column_and_headings_stay_put_while_the_matrix_scrolls(chromium):
    page = open_catalogue(chromium, 1024, True, MANAGER_PLANTS)
    try:
        ready(page)
        page.locator('.ep-rq-matrix [data-rq-act="category"][data-rq-cat=""]').click()
        # An opened category beside the folded ones is wider than this narrowed box.
        page.locator('.ep-rq-mx thead [data-rq-act="expand-cat"][data-rq-cat="PV & Monitoring"]').click()
        page.evaluate("document.querySelector('.ep-rq-mxwrap').style.maxWidth = '420px'")
        moved = page.evaluate("""() => {
          const wrap = document.querySelector('.ep-rq-mxwrap');
          const plant = document.querySelector('.ep-rq-mx tbody .ep-rq-mx__plant');
          wrap.scrollLeft = 0;
          const before = plant.getBoundingClientRect().left;
          wrap.scrollLeft = 300;
          return {scrolled: wrap.scrollLeft, before, after: plant.getBoundingClientRect().left,
                  pageWide: document.documentElement.scrollWidth > innerWidth + 1};
        }""")
        assert moved["scrolled"] > 0 and abs(moved["after"] - moved["before"]) < 1 and not moved["pageWide"]
    finally:
        page.close()


def test_raise_form_walks_plant_category_equipment_sub_part_make_and_submits_once(chromium):
    page = open_page(chromium, 1440, True, MANAGER_PLANTS)
    try:
        tickets_ready(page)
        page.locator('[data-rq-act="raise"]').click()
        form = page.get_by_role("dialog", name="Raise Requirement")
        form.wait_for()
        plant = form.locator('[data-rq-field="raisePlant"]')
        assert plant.locator("option").all_inner_texts() == ["Select plant", "LKT01 · Lakhoti Plant", "CRI01 · Chhapri Plant"]
        # It opens on the category the matrix was showing.
        assert form.locator('[data-rq-field="raiseCategory"]').input_value() == "PV & Monitoring"
        assert form.locator('[data-rq-field="raiseSpec"]').is_disabled()
        plant.select_option("p1")
        form.locator('[data-rq-field="raiseEquipment"]').select_option("Solar PV Module")
        specs = form.locator('[data-rq-field="raiseSpec"] option').all_inner_texts()
        assert specs == ["Select sub-part", "Complete equipment — all sub-parts", "545 Wp", "550 Wp"]
        form.locator('[data-rq-field="raiseSpec"]').select_option("i1")
        labels = [t.split("\n")[0] for t in form.locator(".ep-rq-form > .ep-rq-field > span").all_inner_texts()]
        assert labels == ["Plant", "Category", "Equipment", "Sub-part / Specification", "Make",
                          "Number of Items Required (Nos)", "Remark (optional)"]
        assert form.locator('[data-rq-field="raiseMake"] option').all_inner_texts() == ["Select make", "Renew", "Premier", "Saatvik"]
        assert "At this plant: 1,200 Nos" in form.inner_text()

        submit = form.get_by_role("button", name="Submit Requirement")
        submit.click()
        assert "Enter the number of items required" in form.get_by_role("alert").inner_text()
        form.locator('[data-rq-field="raiseQty"]').fill("0")
        submit.click()
        assert "greater than zero" in form.get_by_role("alert").inner_text()
        form.locator('[data-rq-field="raiseQty"]').fill("2.5")
        submit.click()
        assert "whole number" in form.get_by_role("alert").inner_text()
        form.locator('[data-rq-field="raiseQty"]').fill("12")
        submit.click()
        assert "select a make" in form.get_by_role("alert").inner_text()
        assert page.evaluate("window.posts.length") == 0

        form.locator('[data-rq-field="raiseMake"]').select_option("Premier")
        form.locator('[data-rq-field="raiseRemark"]').fill("Two broken in row 4")
        submit.click()
        page.get_by_role("button", name="Submitting…").wait_for()
        page.evaluate("document.querySelector('[data-rq-form=raise]').requestSubmit()")
        posts = page.evaluate("window.posts")
        assert len(posts) == 1
        assert posts[0]["plant_id"] == "p1" and posts[0]["remark"] == "Two broken in row 4"
        assert posts[0]["items"] == [{"item_id": "i1", "quantity": "12", "make": "Premier"}]
        assert len(posts[0]["submission_id"]) == 36

        before = len(page.evaluate("window.calls"))
        page.evaluate("window.releasePost()")
        page.get_by_text("Requirement submitted for approval: REQ-2026-0001").wait_for()
        assert page.get_by_role("dialog").count() == 0
        assert page.evaluate("window.Solar91SidebarNotify.refreshed") >= 1
        after = page.evaluate("window.calls")[before:]
        assert "/api/requirements/overview" in after
        assert any(c.startswith("/api/requirements/requests?") for c in after)
        # The matrix is not on this page, so only the plant the form used is read again.
        assert "/api/requirements/plants/p1/items" in after
        assert not any(c.startswith("/api/requirements/plants?") for c in after)
    finally:
        page.close()


def test_changing_a_choice_clears_what_depended_on_it(chromium):
    page = open_page(chromium, 1440, True, MANAGER_PLANTS)
    try:
        tickets_ready(page)
        page.locator('[data-rq-act="raise"]').click()
        form = page.get_by_role("dialog", name="Raise Requirement")
        form.locator('[data-rq-field="raiseEquipment"]').select_option("String Inverter")
        # One sub-part: chosen for the reader, and the make is still theirs to pick.
        assert form.locator('[data-rq-field="raiseSpec"]').input_value() == "i3"
        assert form.locator('[data-rq-field="raiseMake"] option').all_inner_texts() == ["Select make", "Sungrow", "Wattpower"]
        form.locator('[data-rq-field="raiseCategory"]').select_option("Cables")
        assert form.locator('[data-rq-field="raiseEquipment"]').input_value() == ""
        assert form.locator('[data-rq-field="raiseSpec"]').is_disabled()
        assert form.locator('[data-rq-field="raiseMake"]').count() == 0
        assert form.locator('[data-rq-field="raiseEquipment"] option').all_inner_texts() == ["Select equipment", "DC Cable"]
    finally:
        page.close()


def test_complete_equipment_sends_only_the_sub_parts_given_a_number(chromium):
    page = open_page(chromium, 1440, True, MANAGER_PLANTS)
    try:
        tickets_ready(page)
        page.locator('[data-rq-act="raise"]').click()
        form = page.get_by_role("dialog", name="Raise Requirement")
        form.locator('[data-rq-field="raisePlant"]').select_option("p2")
        form.locator('[data-rq-field="raiseEquipment"]').select_option("Solar PV Module")
        form.locator('[data-rq-field="raiseSpec"]').select_option("__all")
        assert form.locator("fieldset").count() == 2
        form.locator('[data-rq-line="1"][data-rq-line-field="quantity"]').fill("4")
        form.get_by_role("button", name="Submit Requirement").click()
        page.wait_for_function("window.posts.length === 1")
        body = page.evaluate("window.posts[0]")
        assert body["plant_id"] == "p2"
        # The one make offered is chosen for the reader; the empty line is left out.
        assert body["items"] == [{"item_id": "i2", "quantity": "4", "make": "Renew"}]
    finally:
        page.close()


def test_an_engineer_with_two_plants_gets_those_two_and_no_portfolio_view(chromium):
    """Their plants are whatever the server returned for them: there is no all-plants view here."""
    page = open_catalogue(chromium, 1440, False, MANAGER_PLANTS)
    try:
        page.get_by_role("heading", name="Lakhoti Plant").wait_for()
        assert page.locator(".ep-rq-mx").count() == 0
        picker = page.locator('[data-rq-field="singlePlant"]')
        assert picker.locator("option").all_inner_texts() == ["LKT01 · Lakhoti Plant", "CRI01 · Chhapri Plant"]
        # One plant at a time, and never the portfolio list that pages every plant.
        calls = page.evaluate("window.calls")
        assert not any(c.startswith("/api/requirements/plants?") for c in calls)
        assert "/api/requirements/plants/p1/items" in calls
        assert "/api/requirements/plants/p2/items" not in calls

        picker.select_option("p2")
        page.get_by_role("heading", name="Chhapri Plant").wait_for()
        assert "/api/requirements/plants/p2/items" in page.evaluate("window.calls")
        assert page.locator(".ep-rq-mx").count() == 0
    finally:
        page.close()


def test_site_engineer_gets_their_own_plant_as_cards_with_the_same_summary_panels(chromium):
    page = open_catalogue(chromium, 390, False, MANAGER_PLANTS[:1])
    try:
        page.get_by_role("heading", name="Lakhoti Plant").wait_for()
        assert page.locator(".ep-rq-mx").count() == 0
        assert page.locator(".ep-rq").get_by_text("All Plants").count() == 0
        # The counts and the panels are theirs too, for their own plant.
        assert page.locator(".ep-rq-kpis").count() == 1
        page.locator(".ep-rq-side h2", has_text="Category Distribution").wait_for()
        # Raising a requirement is the Requirements page's job, not this one's.
        assert page.locator('[data-rq-act="raise"]').count() == 0
        page.locator(".ep-rq-cat__head", has_text="PV & Monitoring").click()
        page.locator(".ep-rq-eq__toggle", has_text="Solar PV Module").click()
        card = page.locator(".ep-rq-spec:not(.ep-rq-spec--head)").first
        text = card.inner_text()
        assert "No. of Items" in text and "Make" in text and "1,200" in text
        # They fill in their own plant's numbers by proposing them; they never write directly.
        assert page.locator('[data-rq-act="edit-qty"]').count() == 0
        assert page.locator('[data-rq-act="propose-qty"]').count() > 0
        assert no_sideways_scroll(page)
        calls = page.evaluate("window.calls")
        assert not any(c.startswith("/api/requirements/plants?") for c in calls)
        assert "/api/requirements/plants/p2/items" not in calls
    finally:
        page.close()


def test_a_site_engineers_raise_form_is_locked_to_their_own_plant(chromium):
    page = open_page(chromium, 390, False, MANAGER_PLANTS[:1])
    try:
        tickets_ready(page)
        assert page.locator(".ep-rq-mx").count() == 0 and page.locator(".ep-rq-kpis").count() == 0
        page.locator('[data-rq-act="raise"]').click()
        form = page.get_by_role("dialog", name="Raise Requirement")
        form.wait_for()
        assert form.locator('[data-rq-field="raisePlant"]').count() == 0
        assert "Lakhoti Plant" in form.locator("[data-rq-locked-plant]").inner_text()
        assert no_sideways_scroll(page)
        assert not any(c.startswith("/api/requirements/plants?") for c in page.evaluate("window.calls"))
    finally:
        page.close()


def test_a_site_engineer_with_several_plants_picks_which_one_the_requirement_is_for(chromium):
    """Three sites means three choices: a fixed plant filed the requirement against the wrong one."""
    page = open_page(chromium, 1440, False, THREE_PLANTS)
    try:
        tickets_ready(page)
        page.locator('[data-rq-act="raise"]').click()
        form = page.get_by_role("dialog", name="Raise Requirement")
        form.wait_for()
        assert form.locator("[data-rq-locked-plant]").count() == 0
        picker = form.locator('[data-rq-field="raisePlant"]')
        assert picker.locator("option").all_inner_texts() == [
            "Select plant", "LKT01 \u00b7 Lakhoti Plant", "CRI01 \u00b7 Chhapri Plant",
            "BHT01 \u00b7 Bhatinda Plant"]
        # The plant they are looking at is the default, so the usual case is still one click.
        assert picker.input_value() == "p1"
        picker.select_option("p3")
        form.locator('[data-rq-field="raiseCategory"]').select_option("Cables")
        form.locator('[data-rq-field="raiseEquipment"]').select_option("DC Cable")
        form.locator('[data-rq-field="raiseSpec"]').select_option("i4")
        form.locator('[data-rq-field="raiseQty"]').fill("25")
        form.get_by_role("button", name="Submit Requirement").click()
        page.wait_for_function("window.posts.length === 1")
        assert page.evaluate("window.posts[0]")["plant_id"] == "p3"
        assert no_sideways_scroll(page)
    finally:
        page.close()


def test_a_reader_who_cannot_raise_sees_no_raise_button(chromium):
    page = open_page(chromium, 1280, False, MANAGER_PLANTS[:1], submit=False)
    try:
        tickets_ready(page)
        assert page.locator('[data-rq-act="raise"]').count() == 0
    finally:
        page.close()


@pytest.mark.parametrize("width", [390, 768, 1024, 1280, 1440])
def test_the_all_plants_view_never_scrolls_sideways_and_keeps_text_readable(chromium, width):
    page = open_catalogue(chromium, width, True, MANAGER_PLANTS)
    try:
        ready(page)
        page.locator('.ep-rq-matrix [data-rq-act="category"][data-rq-cat=""]').click()
        assert no_sideways_scroll(page), page.evaluate("document.documentElement.scrollWidth")
        small = page.evaluate("""() => [...document.querySelectorAll('.ep-rq *')]
          .filter(el => [...el.childNodes].some(n => n.nodeType === 3 && n.textContent.trim()))
          .filter(el => el.offsetParent !== null)
          .map(el => parseFloat(getComputedStyle(el).fontSize)).filter(size => size < 11)""")
        assert small == []
        # Back to one category, and open a cell: the drawer fits this width too.
        page.locator('.ep-rq-matrix [data-rq-act="category"][data-rq-cat="PV & Monitoring"]').click()
        cell(page, "p1", "Solar PV Module").click()
        page.get_by_role("dialog", name="Solar PV Module").wait_for()
        assert no_sideways_scroll(page)
    finally:
        page.close()


@pytest.mark.parametrize("width", [390, 768, 1280])
def test_the_requirements_page_never_scrolls_sideways(chromium, width):
    page = open_page(chromium, width, True, MANAGER_PLANTS)
    try:
        tickets_ready(page)
        assert no_sideways_scroll(page), page.evaluate("document.documentElement.scrollWidth")
        page.locator('[data-rq-act="raise"]').click()
        page.get_by_role("dialog", name="Raise Requirement").wait_for()
        assert no_sideways_scroll(page)
    finally:
        page.close()


# ── Layout and the changes that wait for approval ────────────────────────────────────────────

PENDING = """window.pendingChanges = {p1: {i1: {id: 'c1', quantity: 1196, make: 'Renew',
  note: '4 broken', requestedBy: 'Site Engineer A', isMine: false}}};
window.changeRows = [{id: 'c1', status: 'Pending', plantId: 'p1', siteCode: 'LKT01', plantName: 'Lakhoti Plant',
  itemId: 'i1', category: 'PV & Monitoring', equipment: 'Solar PV Module', specification: '545 Wp', unit: 'Nos',
  quantity: 1196, make: 'Renew', note: '4 broken', previous: {quantity: 1200, make: 'Renew', source: 'manual'},
  current: {quantity: 1200, make: 'Renew', source: 'manual'}, requestedBy: 'Site Engineer A',
  createdAt: '2026-12-28T10:00:00Z', reviewedBy: null, isMine: false}];"""


def test_the_overview_sits_in_a_column_beside_the_matrix_on_a_wide_screen(chromium):
    page = open_catalogue(chromium, 1440, True, MANAGER_PLANTS)
    try:
        ready(page)
        page.locator(".ep-rq-side h2", has_text="Category Distribution").wait_for()
        matrix = page.locator(".ep-rq-matrix").bounding_box()
        side = page.locator(".ep-rq-side").bounding_box()
        assert side["x"] >= matrix["x"] + matrix["width"], (matrix, side)
        assert abs(side["y"] - matrix["y"]) < 4
        panels = page.locator(".ep-rq-side > .ep-rq-panel")
        assert panels.count() == 4
        boxes = [panels.nth(i).bounding_box() for i in range(4)]
        assert all(b["x"] == boxes[0]["x"] for b in boxes)                       # one above another
        assert all(boxes[i + 1]["y"] > boxes[i]["y"] for i in range(3))
        assert no_sideways_scroll(page)
    finally:
        page.close()


def test_below_1200px_the_overview_goes_back_under_the_matrix(chromium):
    page = open_catalogue(chromium, 1024, True, MANAGER_PLANTS)
    try:
        ready(page)
        page.locator(".ep-rq-side h2", has_text="Category Distribution").wait_for()
        matrix = page.locator(".ep-rq-matrix").bounding_box()
        side = page.locator(".ep-rq-side").bounding_box()
        assert side["y"] >= matrix["y"] + matrix["height"]
        assert no_sideways_scroll(page)
    finally:
        page.close()


def test_a_site_engineer_fills_in_a_number_that_was_never_recorded(chromium):
    """At the plant, the usual case is a blank: the engineer enters it and it is saved there.

    Migration 077. Nothing has been entered for the item, so there is nothing to overwrite and
    nobody to ask. No Reason field either: there is no change to give a reason for.
    """
    page = open_catalogue(chromium, 390, False, MANAGER_PLANTS[:1])
    try:
        page.get_by_role("heading", name="Lakhoti Plant").wait_for()
        page.locator(".ep-rq-cat__head", has_text="PV & Monitoring").click()
        page.locator(".ep-rq-eq__toggle", has_text="Solar PV Module").click()
        blank = page.locator(".ep-rq-spec", has_text="550 Wp")
        assert "Not recorded" in blank.inner_text()
        blank.locator('[data-rq-act="propose-qty"][data-rq-focus="quantity"]').click()
        form = page.locator('[data-rq-form="qty"]')
        assert form.locator('input[name="quantity"]').input_value() == ""
        assert "saved as it is" in form.inner_text()
        assert form.locator('input[name="note"]').count() == 0
        form.locator('input[name="quantity"]').fill("40")
        form.locator('input[name="make"]').fill("Renew")
        form.get_by_role("button", name="Save").click()
        page.locator(".ep-rq-notice", has_text="Saved the number of items").wait_for()
        assert page.evaluate("window.changePosts") == [
            {"plant": "p1", "item": "i2", "body": {"quantity": "40", "make": "Renew", "note": None}}]
        # The number is theirs to enter, so it is on the page at once.
        assert "40" in page.locator(".ep-rq-spec", has_text="550 Wp").inner_text()
        # Still never the manager's route: a Site Engineer cannot write the figure directly.
        assert page.evaluate("window.puts") == []
    finally:
        page.close()


def test_a_site_engineers_second_entry_is_the_one_that_waits(chromium):
    """The first entry is saved, and changing that same number afterwards needs approval."""
    page = open_catalogue(chromium, 390, False, MANAGER_PLANTS[:1])
    try:
        page.get_by_role("heading", name="Lakhoti Plant").wait_for()
        page.locator(".ep-rq-cat__head", has_text="PV & Monitoring").click()
        page.locator(".ep-rq-eq__toggle", has_text="Solar PV Module").click()
        blank = page.locator(".ep-rq-spec", has_text="550 Wp")
        blank.locator('[data-rq-act="propose-qty"][data-rq-focus="quantity"]').click()
        form = page.locator('[data-rq-form="qty"]')
        form.locator('input[name="quantity"]').fill("40")
        form.get_by_role("button", name="Save").click()
        page.locator(".ep-rq-notice", has_text="Saved the number of items").wait_for()

        # Now it is an entered number, so the pencil asks for approval instead.
        row = page.locator(".ep-rq-spec", has_text="550 Wp")
        pencil = row.locator('[data-rq-act="propose-qty"][data-rq-focus="quantity"]')
        assert pencil.get_attribute("title") == "Propose a change (needs approval)"
        pencil.click()
        form = page.locator('[data-rq-form="qty"]')
        assert "approve" in form.inner_text()
        assert form.locator('input[name="note"]').count() == 1
        form.locator('input[name="quantity"]').fill("38")
        form.get_by_role("button", name="Send for approval").click()
        page.locator(".ep-rq-notice", has_text="sent for approval").wait_for()
        assert page.evaluate("window.changePosts")[-1]["body"]["quantity"] == "38"
    finally:
        page.close()


def test_a_site_engineer_proposes_a_change_that_waits_for_approval(chromium):
    """Item i6 already has an entered number, so changing it is the case that needs approval."""
    page = open_catalogue(chromium, 390, False, MANAGER_PLANTS[:1])
    try:
        page.get_by_role("heading", name="Lakhoti Plant").wait_for()
        page.locator(".ep-rq-cat__head", has_text="Structure & Civil").click()
        page.locator(".ep-rq-eq__toggle", has_text="Switchyard Fencing").click()
        assert page.locator('[data-rq-act="edit-qty"]').count() == 0
        page.locator('[data-rq-act="propose-qty"][data-rq-focus="quantity"][data-rq-item="i6"]').click()
        form = page.locator('[data-rq-form="qty"]')
        assert "approve" in form.inner_text()
        assert form.locator('input[name="quantity"]').input_value() == "2"
        form.locator('input[name="quantity"]').fill("2.5")
        form.get_by_role("button", name="Send for approval").click()
        # Counted in Nos: the browser refuses a half item before anything is sent.
        assert form.locator('input[name="quantity"]').evaluate("el => el.validity.stepMismatch")
        assert page.evaluate("window.changePosts") == []
        form.locator('input[name="quantity"]').fill("3")
        form.locator('input[name="note"]').fill("one more gate fitted")
        form.get_by_role("button", name="Send for approval").click()
        page.locator(".ep-rq-notice", has_text="sent for approval").wait_for()
        posts = page.evaluate("window.changePosts")
        assert posts == [{"plant": "p1", "item": "i6",
                          "body": {"quantity": "3", "make": None, "note": "one more gate fitted"}}]
        # The figure itself is never written by a Site Engineer.
        assert not [c for c in page.evaluate("window.calls") if c.endswith("/items/i6")]
        assert no_sideways_scroll(page)
    finally:
        page.close()


def test_a_waiting_change_shows_beside_the_number_and_its_proposer_can_withdraw_it(chromium):
    setup = PENDING.replace("isMine: false}}}", "isMine: true}}}")
    page = open_catalogue(chromium, 390, False, MANAGER_PLANTS[:1], setup=setup)
    try:
        page.get_by_role("heading", name="Lakhoti Plant").wait_for()
        page.locator(".ep-rq-cat__head", has_text="PV & Monitoring").click()
        page.locator(".ep-rq-eq__toggle", has_text="Solar PV Module").click()
        note = page.locator(".ep-rq-change")
        assert "1,196" in note.inner_text() and "awaiting approval" in note.inner_text()
        assert note.get_by_role("button", name="Approve").count() == 0
        assert page.locator('[data-rq-act="propose-qty"][data-rq-item="i1"]').count() == 0
        page.once("dialog", lambda dialog: dialog.accept())
        note.get_by_role("button", name="Withdraw").click()
        page.locator(".ep-rq-notice", has_text="withdrawn").wait_for()
        assert page.evaluate("window.reviews") == [{"id": "c1", "action": "withdraw", "body": {}}]
    finally:
        page.close()


def test_an_approver_approves_a_change_from_the_cell_and_from_the_requests_view(chromium):
    page = open_catalogue(chromium, 1440, True, MANAGER_PLANTS, setup=PENDING)
    try:
        ready(page)
        cell(page, "p1", "Solar PV Module").click()
        drawer = page.get_by_role("dialog", name="Solar PV Module")
        note = drawer.locator(".ep-rq-change")
        assert "1,196" in note.inner_text() and "Site Engineer A" in note.inner_text()
        note.get_by_role("button", name="Approve").click()
        page.locator(".ep-rq-notice", has_text="approved").wait_for()
        assert page.evaluate("window.reviews")[0] == {"id": "c1", "action": "review",
                                                       "body": {"decision": "approve", "note": None}}
        drawer.locator(".ep-issues__drawer-x").click()
        page.locator('[data-rq-act="show-changes"]').click()
        card = page.locator(".ep-rq-chg").first
        card.wait_for()
        text = card.inner_text()
        assert "1,200 Nos" in text and "1,196 Nos" in text and "Awaiting approval" in text
        page.once("dialog", lambda dialog: dialog.accept("Count again"))
        card.get_by_role("button", name="Reject").click()
        page.locator(".ep-rq-notice", has_text="rejected").wait_for()
        assert page.evaluate("window.reviews")[1]["body"] == {"decision": "reject", "note": "Count again"}
    finally:
        page.close()


def test_a_manager_edits_the_make_from_the_make_column(chromium):
    page = open_catalogue(chromium, 1440, True, MANAGER_PLANTS)
    try:
        ready(page)
        cell(page, "p1", "Solar PV Module").click()
        drawer = page.get_by_role("dialog", name="Solar PV Module")
        row = drawer.locator(".ep-rq-spec", has_text="545 Wp")
        row.locator('.ep-rq-spec__make [data-rq-act="edit-qty"]').click()
        form = drawer.locator('[data-rq-form="qty"]')
        # The make field is focused, and the number already entered is filled in so the make
        # alone can change. Nothing reads a figure out of the plant's BOM, so there is no note.
        assert form.locator('input[name="make"]').evaluate("el => el === document.activeElement")
        assert form.locator('input[name="quantity"]').input_value() == "1200"
        assert form.locator(".ep-rq-note").count() == 0
        form.locator('input[name="make"]').fill("Waaree")
        form.get_by_role("button", name="Save").click()
        page.locator(".ep-rq-notice", has_text="Saved").wait_for()
        assert page.evaluate("window.puts") == [{"plant": "p1", "item": "i1",
                                                 "body": {"version": 2, "quantity": "1200", "make": "Waaree"}}]
        assert "Waaree" in drawer.locator(".ep-rq-spec", has_text="545 Wp").locator(".ep-rq-spec__make").inner_text()
    finally:
        page.close()


def test_a_site_engineer_proposes_a_different_make(chromium):
    page = open_catalogue(chromium, 390, False, MANAGER_PLANTS[:1])
    try:
        page.get_by_role("heading", name="Lakhoti Plant").wait_for()
        page.locator(".ep-rq-cat__head", has_text="Structure & Civil").click()
        page.locator(".ep-rq-eq__toggle", has_text="Switchyard Fencing").click()
        page.locator('.ep-rq-spec__make [data-rq-act="propose-qty"][data-rq-item="i6"]').click()
        form = page.locator('[data-rq-form="qty"]')
        assert form.locator('input[name="make"]').evaluate("el => el === document.activeElement")
        form.locator('input[name="make"]').fill("Waaree")
        form.get_by_role("button", name="Send for approval").click()
        page.locator(".ep-rq-notice", has_text="sent for approval").wait_for()
        assert page.evaluate("window.changePosts")[0]["body"] == {"quantity": "2", "make": "Waaree", "note": None}
        assert page.evaluate("window.puts") == []
        assert no_sideways_scroll(page)
    finally:
        page.close()


def test_a_first_entry_over_a_pm_unit_count_is_saved_without_approval(chromium):
    """A number read from PM units is not an entry: nobody typed it, so there is nothing to protect.

    The pencil says Save rather than Send for approval, and the clearing button a manager sees is
    not shown to someone who has no such button.
    """
    page = open_catalogue(chromium, 390, False, MANAGER_PLANTS[:1])
    try:
        page.get_by_role("heading", name="Lakhoti Plant").wait_for()
        page.locator(".ep-rq-cat__head", has_text="PV & Monitoring").click()
        page.locator(".ep-rq-eq__toggle", has_text="String Inverter").click()
        pencil = page.locator('[data-rq-act="propose-qty"][data-rq-focus="quantity"][data-rq-item="i3"]')
        assert pencil.get_attribute("title") == "Edit number and make"
        pencil.click()
        form = page.locator('[data-rq-form="qty"]')
        assert form.locator('input[name="quantity"]').input_value() == "8"
        assert "saved as it is" in form.inner_text()
        assert form.get_by_role("button", name="Clear the number").count() == 0
        form.locator('input[name="quantity"]').fill("7")
        form.get_by_role("button", name="Save").click()
        page.locator(".ep-rq-notice", has_text="Saved the number of items").wait_for()
        assert page.evaluate("window.changePosts")[0]["body"]["quantity"] == "7"
        assert page.evaluate("window.puts") == []
    finally:
        page.close()


def test_nothing_on_all_plants_mentions_or_links_to_that_plants_bom(chromium):
    """A plant's BOM has no part in these numbers, and no way out to that page from here."""
    setup = """window.Solar91PortalNav = {opened: [], openPlantDetail(code, section) {
      this.opened.push([code, section]); return true; }};"""
    page = open_catalogue(chromium, 1440, True, MANAGER_PLANTS, setup=setup)
    try:
        ready(page)
        assert "BOM" not in page.locator("#host").inner_text()
        cell(page, "p1", "Solar PV Module").click()
        drawer = page.get_by_role("dialog", name="Solar PV Module")
        drawer.wait_for()
        assert "BOM" not in drawer.inner_text()
        assert "Entered" in drawer.inner_text()
        assert drawer.get_by_role("button", name="Open this plant's BOM").count() == 0
        assert page.locator(".ep-rq-bomlink").count() == 0
        assert page.evaluate("window.Solar91PortalNav.opened") == []
    finally:
        page.close()


def test_a_count_of_open_requests_opens_the_requirements_page_on_that_status(chromium):
    """The tickets live on their own page now, so All Plants sends the reader there."""
    setup = "window.Solar91PortalNav = {opened: 0, openRequirements() { this.opened += 1; return true; }};"
    page = open_catalogue(chromium, 1440, True, MANAGER_PLANTS, setup=setup)
    try:
        ready(page)
        page.locator('[data-rq-act="show-requests"][data-rq-group="pending"]').first.click()
        page.wait_for_function("window.Solar91PortalNav.opened === 1")
        # The list is not read here: the page that owns it reads it as it opens, on that status.
        assert not any(c.startswith("/api/requirements/requests?") for c in page.evaluate("window.calls"))
        page.evaluate("""() => {
          const host = document.createElement('div');
          document.body.append(host);
          Solar91PortalRequirements.show(host);
        }""")
        page.wait_for_function(
            "window.calls.some(c => c.includes('/api/requirements/requests?') && c.includes('status_group=pending'))")
    finally:
        page.close()


# ── The history of every entry (migration 077) ──────────────────────────────────────────────

HISTORY = """window.historyApprovers = [{id: 'u-head', name: 'Ops Head'}, {id: 'u-asg', name: 'Plant Assignee'}];
window.historyRows = [
  {id: 'h1', status: 'Approved', plantId: 'p1', siteCode: 'LKT01', plantName: 'Lakhoti Plant',
   itemId: 'i1', category: 'PV & Monitoring', equipment: 'Solar PV Module', specification: '545 Wp',
   unit: 'Nos', quantity: 1196, make: 'Renew', note: '4 broken',
   previous: {quantity: 1200, make: 'Renew', source: 'manual'},
   enteredBy: 'Site Engineer A', enteredAt: '2026-12-20T05:00:00Z',
   decidedBy: 'Ops Head', decidedById: 'u-head', decidedAt: '2026-12-21T05:00:00Z',
   decisionNote: 'Matches the store book'},
  {id: 'h2', status: 'Saved', plantId: 'p1', siteCode: 'LKT01', plantName: 'Lakhoti Plant',
   itemId: 'i1', category: 'PV & Monitoring', equipment: 'Solar PV Module', specification: '545 Wp',
   unit: 'Nos', quantity: 1200, make: 'Renew', note: null,
   previous: {quantity: null, make: null, source: null},
   enteredBy: 'Site Engineer A', enteredAt: '2026-12-19T05:00:00Z',
   decidedBy: null, decidedById: null, decidedAt: null, decisionNote: null},
  {id: 'h3', status: 'Pending', plantId: 'p2', siteCode: 'CRI01', plantName: 'Chhapri Plant',
   itemId: 'i4', category: 'Cables', equipment: 'DC Cable', specification: '4 sqmm',
   unit: 'Mtr', quantity: 7200, make: 'Polycab', note: null,
   previous: {quantity: 7180.5, make: 'Polycab', source: 'manual'},
   enteredBy: 'Site Engineer B', enteredAt: '2026-12-22T05:00:00Z',
   decidedBy: null, decidedById: null, decidedAt: null, decisionNote: null}
];"""


def history(page):
    return page.locator("section", has=page.locator("#rq-hist-title"))


def test_a_manager_sees_the_history_of_every_entry_and_what_became_of_it(chromium):
    page = open_catalogue(chromium, 1440, True, MANAGER_PLANTS, setup=HISTORY)
    try:
        ready(page)
        rows = page.locator(".ep-rq-hist__row")
        rows.first.wait_for()
        assert rows.count() == 3
        approved = rows.nth(0).inner_text()
        assert "1,200" in approved and "1,196" in approved          # what it was, and what it became
        assert "Approved by Ops Head" in approved
        assert "Matches the store book" in approved
        assert "Entered by Site Engineer A" in approved
        # An entry nobody had to approve says so rather than leaving a gap.
        saved = rows.nth(1).inner_text()
        assert "Saved as entered" in saved and "No approval needed" in saved
        assert "Not recorded" in saved
        # And one still waiting is marked as waiting.
        assert "Awaiting approval" in rows.nth(2).inner_text()
        assert "Not yet decided" in rows.nth(2).inner_text()
    finally:
        page.close()


def test_the_history_filters_by_plant_by_approver_and_by_status(chromium):
    page = open_catalogue(chromium, 1440, True, MANAGER_PLANTS, setup=HISTORY)
    try:
        ready(page)
        page.locator(".ep-rq-hist__row").first.wait_for()
        box = history(page)

        box.locator('[data-rq-hist="plantId"]').select_option("p2")
        page.wait_for_function("document.querySelectorAll('.ep-rq-hist__row').length === 1")
        assert "CRI01" in page.locator(".ep-rq-hist__row").inner_text()
        assert any("plant_id=p2" in c for c in page.evaluate("window.calls"))

        box.locator('[data-rq-act="history-clear"]').click()
        page.wait_for_function("document.querySelectorAll('.ep-rq-hist__row').length === 3")

        box.locator('[data-rq-hist="status"]').select_option("Saved")
        page.wait_for_function("document.querySelectorAll('.ep-rq-hist__row').length === 1")
        assert "Saved as entered" in page.locator(".ep-rq-hist__row").inner_text()

        box.locator('[data-rq-act="history-clear"]').click()
        page.wait_for_function("document.querySelectorAll('.ep-rq-hist__row').length === 3")
        box.locator('[data-rq-hist="decidedBy"]').select_option("u-head")
        page.wait_for_function("document.querySelectorAll('.ep-rq-hist__row').length === 1")
        assert "Approved by Ops Head" in page.locator(".ep-rq-hist__row").inner_text()
    finally:
        page.close()


def test_a_site_engineer_gets_no_history_box_and_never_asks_for_one(chromium):
    """It is for the roles that manage these numbers; the route refuses anyone else anyway."""
    page = open_catalogue(chromium, 390, False, MANAGER_PLANTS[:1], setup=HISTORY)
    try:
        page.get_by_role("heading", name="Lakhoti Plant").wait_for()
        assert page.locator("#rq-hist-title").count() == 0
        assert not [c for c in page.evaluate("window.calls") if "quantity-history" in c]
    finally:
        page.close()
