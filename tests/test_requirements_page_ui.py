"""The Requirements page in a real browser, against a stubbed API.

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
    p1: {i1: {quantity: 1200, make: 'Renew', source: 'bom', version: 0},
         i3: {quantity: 8, make: 'Sungrow', source: 'pm', version: 0},
         i5: {quantity: 140, make: null, source: 'bom', version: 0},
         i6: {quantity: 2, make: null, source: 'manual', version: 1}},
    p2: {i4: {quantity: 7180.5, make: 'Polycab', source: 'bom', version: 0}},
  };
  const requests = {p1: {i1: {pending: 1}}, p2: {}};
  const allPlants = [
    {id: 'p1', siteCode: 'LKT01', name: 'Lakhoti Plant', recorded: 4, pending: 1, statusItems: null},
    {id: 'p2', siteCode: 'CRI01', name: 'Chhapri Plant', recorded: 1, pending: 0, statusItems: null},
  ];
  const detail = id => ({items: items[id], requests: requests[id], unusedBomLines: id === 'p2' ? 3 : 0});
  window.calls = [];
  window.posts = [];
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
      const one = url.match(/^\\/api\\/requirements\\/plants\\/(p[12])\\/items$/);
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
      return Promise.reject(new Error('Unexpected request: ' + url));
    }
  };
}"""

MANAGER_PLANTS = [{"id": "p1", "siteCode": "LKT01", "name": "Lakhoti Plant"},
                  {"id": "p2", "siteCode": "CRI01", "name": "Chhapri Plant"}]


def open_page(browser, width, manage, plants, submit=True):
    page = browser.new_page(viewport={"width": width, "height": 900})
    page.set_default_timeout(5000)
    page.set_content('<main id="host" style="padding:16px"></main>')
    for css in ("tokens.css", "components.css", "site-issues.css", "requirements.css"):
        page.add_style_tag(path=str(ROOT / "assets" / "css" / css))
    page.evaluate(STUB, [manage, submit, plants])
    page.add_script_tag(path=str(ROOT / "assets" / "js" / "requirements.js"))
    page.evaluate("Solar91PortalRequirements.show(document.getElementById('host'))")
    return page


def ready(page):
    page.locator(".ep-rq-mx tbody .ep-rq-mx__plant", has_text="Lakhoti Plant").wait_for()


def cell(page, plant, equipment):
    return page.locator(f'.ep-rq-mx__cell button[data-rq-plant="{plant}"][data-rq-eq="{equipment}"]')


def columns(page):
    return [t.split("\n")[0] for t in page.locator(".ep-rq-mx__eq").all_inner_texts()]


def no_sideways_scroll(page):
    return page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")


def test_manager_matrix_shows_each_plants_own_numbers_by_equipment(chromium):
    page = open_page(chromium, 1440, True, MANAGER_PLANTS)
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
        # One Raise Requirement button, in the header beside Catalogue / Requests.
        assert page.locator('[data-rq-act="raise"]').count() == 1
        assert page.locator('.ep-rq-hero__actions [data-rq-act="raise"]').count() == 1
        assert page.locator(".ep-rq-hero__actions .ep-rq-tabs").count() == 1
        assert page.locator(".ep-rq-mx").get_by_text("Raise").count() == 0
        assert no_sideways_scroll(page)
    finally:
        page.close()


def test_category_chips_switch_columns_and_mixed_units_are_never_added_up(chromium):
    page = open_page(chromium, 1440, True, MANAGER_PLANTS)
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
        assert page.locator(".ep-rq-mx__cat").all_inner_texts() == ["PV & Monitoring", "Structure & Civil", "Cables"]
        assert len(columns(page)) == 4
    finally:
        page.close()


def test_a_search_shows_matching_equipment_from_every_category(chromium):
    page = open_page(chromium, 1440, True, MANAGER_PLANTS)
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
    page = open_page(chromium, 1440, True, MANAGER_PLANTS)
    try:
        ready(page)
        cell(page, "p1", "Solar PV Module").click()
        drawer = page.get_by_role("dialog", name="Solar PV Module")
        drawer.wait_for()
        assert "Lakhoti Plant" in drawer.inner_text() and "LKT01" in drawer.inner_text()
        rows = drawer.locator(".ep-rq-spec:not(.ep-rq-spec--head)")
        assert rows.count() == 2
        first = rows.nth(0).inner_text()
        assert "545 Wp" in first and "Renew" in first and "1,200" in first and "From BOM" in first and "1 open" in first
        assert "Not recorded" in rows.nth(1).inner_text()
        assert drawer.get_by_text("Raise").count() == 0
        # The numbers came with the matrix: opening a cell reads nothing more.
        assert not any(c.endswith("/items") for c in page.evaluate("window.calls"))
        page.keyboard.press("Escape")
        assert page.get_by_role("dialog").count() == 0
    finally:
        page.close()


def test_the_plant_column_and_headings_stay_put_while_the_matrix_scrolls(chromium):
    page = open_page(chromium, 1024, True, MANAGER_PLANTS)
    try:
        ready(page)
        page.locator('.ep-rq-matrix [data-rq-act="category"][data-rq-cat=""]').click()
        page.evaluate("document.querySelector('.ep-rq-mxwrap').style.maxWidth = '420px'")
        moved = page.evaluate("""() => {
          const wrap = document.querySelector('.ep-rq-mxwrap');
          const plant = document.querySelector('.ep-rq-mx tbody .ep-rq-mx__plant');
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
        ready(page)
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
        assert any(c.startswith("/api/requirements/plants?detail=1") for c in after)
    finally:
        page.close()


def test_changing_a_choice_clears_what_depended_on_it(chromium):
    page = open_page(chromium, 1440, True, MANAGER_PLANTS)
    try:
        ready(page)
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
        ready(page)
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


def test_site_engineer_gets_their_plant_as_cards_and_a_locked_plant_in_the_form(chromium):
    page = open_page(chromium, 390, False, MANAGER_PLANTS[:1])
    try:
        page.get_by_role("heading", name="Lakhoti Plant").wait_for()
        assert page.locator(".ep-rq-mx").count() == 0 and page.locator(".ep-rq-kpis").count() == 0
        assert page.locator(".ep-rq").get_by_text("All Plants").count() == 0
        assert page.locator(".ep-rq-hero__actions .ep-rq-tabs").count() == 1
        assert page.locator('[data-rq-act="raise"]').count() == 1
        page.locator(".ep-rq-cat__head", has_text="PV & Monitoring").click()
        page.locator(".ep-rq-eq__toggle", has_text="Solar PV Module").click()
        card = page.locator(".ep-rq-spec:not(.ep-rq-spec--head)").first
        text = card.inner_text()
        assert "No. of Items" in text and "Make" in text and "1,200" in text
        assert page.locator(".ep-rq-tree").get_by_text("Raise").count() == 0
        assert page.locator('[data-rq-act="edit-qty"]').count() == 0
        assert no_sideways_scroll(page)

        page.locator('[data-rq-act="raise"]').click()
        form = page.get_by_role("dialog", name="Raise Requirement")
        form.wait_for()
        assert form.locator('[data-rq-field="raisePlant"]').count() == 0
        assert "Lakhoti Plant" in form.locator("[data-rq-locked-plant]").inner_text()
        assert no_sideways_scroll(page)
        calls = page.evaluate("window.calls")
        assert not any(c.startswith("/api/requirements/plants?") for c in calls)
        assert "/api/requirements/plants/p2/items" not in calls
    finally:
        page.close()


def test_a_reader_who_cannot_raise_sees_no_raise_button(chromium):
    page = open_page(chromium, 1280, False, MANAGER_PLANTS[:1], submit=False)
    try:
        page.get_by_role("heading", name="Lakhoti Plant").wait_for()
        assert page.locator('[data-rq-act="raise"]').count() == 0
        assert page.locator(".ep-rq-tabs").count() == 1
    finally:
        page.close()


@pytest.mark.parametrize("width", [390, 768, 1024, 1280, 1440])
def test_manager_page_never_scrolls_sideways_and_keeps_text_readable(chromium, width):
    page = open_page(chromium, width, True, MANAGER_PLANTS)
    try:
        ready(page)
        page.locator('.ep-rq-matrix [data-rq-act="category"][data-rq-cat=""]').click()
        assert no_sideways_scroll(page), page.evaluate("document.documentElement.scrollWidth")
        small = page.evaluate("""() => [...document.querySelectorAll('.ep-rq *')]
          .filter(el => [...el.childNodes].some(n => n.nodeType === 3 && n.textContent.trim()))
          .filter(el => el.offsetParent !== null)
          .map(el => parseFloat(getComputedStyle(el).fontSize)).filter(size => size < 11)""")
        assert small == []
        page.locator('[data-rq-act="raise"]').click()
        page.get_by_role("dialog", name="Raise Requirement").wait_for()
        assert no_sideways_scroll(page)
    finally:
        page.close()
