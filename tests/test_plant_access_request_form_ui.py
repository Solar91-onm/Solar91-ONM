"""The plant access request drawer, in a browser: transfer vs add.

An engineer who has MOVED and one who needs a SECOND plant are two different facts, and before
this the form could only express the second. These pin that the choice changes the shape of the
form and that the review step spells out the consequence in full before anything is sent -- the
one place where "you will lose access to ALN01" has to be legible.

Chromium is required: python -m playwright install chromium
"""
from __future__ import annotations

from pathlib import Path

from tests.test_site_issue_responsibility_dialog import chromium  # noqa: F401  (pytest fixture)

ROOT = Path(__file__).resolve().parents[1]

PAGE = """
<main>
  <div data-overview-metrics></div>
  <button type="button" data-request-relocation>Request plant access</button>
  <div data-relocation-request-host></div>
</main>
"""

STUB = """([role, plants]) => {
  // Only enough of the data adapter for init() to get as far as wiring the Request button;
  // this test is about the request form, not the overview's tiles.
  // businessDate and the resolved range matter: the Request button is wired in
  // populateFilterOptions, which the portfolio load reaches only once the date controls resolve.
  const empty = {rows: [], totals: {}, businessDate: '2026-12-22', dataVersion: 1,
                 startDate: '2026-12-01', endDate: '2026-12-22'};
  window.Solar91PortalData = {
    fetchPortfolioPeriod(){ return Promise.resolve(empty); },
    fetchPortfolioRange(){ return Promise.resolve(empty); },
    fetchGeneration(){ return Promise.resolve({plants: [], series: []}); },
    fetchOverviewVersion(){ return Promise.resolve(1); },
    aggregatePortfolio(){ return {}; },
    invalidate(){}
  };
  window.Solar91PortalNav = {selectView(){}, selectPlantPage(){}};
  window.calls = [];
  window.Solar91PortalAPI = {
    can: () => false,
    currentUser: () => ({role: role, display_name: 'Ajay Singh'}),
    plants: () => Promise.resolve([]),
    request: (path, options) => {
      calls.push({path: path, method: (options && options.method) || 'GET',
                  body: options && options.body});
      if (path === '/api/relocation-requests/plant-options') {
        return Promise.resolve(plants.map((code) => ({site_code: code, plant_name: code + ' PLANT'})));
      }
      if (path === '/api/relocation-requests' && options && options.method === 'POST') {
        return Promise.resolve({id: 'r1', requestKind: (options.body || {}).request_kind});
      }
      return Promise.resolve([]);
    }
  };
}"""


def _drawer(browser, role="Site Engineer", plants=("ABH01", "ALN01", "BHT01")):
    page = browser.new_page(viewport={"width": 1280, "height": 1000})
    page.set_default_timeout(5000)
    page.set_content(PAGE)
    for css in ("tokens.css", "components.css"):
        page.add_style_tag(path=str(ROOT / "assets/css" / css))
    # The real formatter, not a stand-in: overview.js escapes every site code through it.
    page.add_script_tag(path=str(ROOT / "assets/js/format.js"))
    page.evaluate(STUB, [role, list(plants)])
    page.add_script_tag(path=str(ROOT / "assets/js/overview.js"))
    page.evaluate("Solar91PortalOverview.init()")
    page.locator("[data-request-relocation]").click()
    page.locator("[data-relocation-action='close']").first.wait_for()
    # The plant list loads before the selects are usable.
    page.wait_for_function("document.querySelectorAll('[data-relocation-request-host] option').length > 1")
    return page


def _host(page):
    return page.locator("[data-relocation-request-host]")


def _choose(page, kind):
    page.locator(f"input[name='requestKind'][value='{kind}']").check()


def _selects(page):
    return page.locator("[data-relocation-request-host] select[name^='toCode']")


def _set_to(page, index, code):
    page.select_option(f"[data-relocation-request-host] select[name='toCode{index + 1}']", code)


# ── the two-option choice ───────────────────────────────────────────────────────────────────

def test_the_form_opens_on_the_case_that_could_not_be_reported_before(chromium):
    page = _drawer(chromium)
    try:
        text = _host(page).inner_text()
        # The plainer wording, not the words "transfer" and "add" on their own.
        assert "I\u2019ve moved to a new plant" in text
        assert "I need access to another plant too" in text
        assert page.locator("input[name='requestKind'][value='transfer']").is_checked()
        assert page.locator("input[name='requestKind'][value='add']").is_checked() is False
        # Both options carry an accessible name.
        for value in ("transfer", "add"):
            option = page.locator(f"input[name='requestKind'][value='{value}']")
            assert option.evaluate("el => el.labels.length") >= 1
    finally:
        page.close()


def test_transfer_asks_for_one_destination_and_add_asks_for_three(chromium):
    """A Site Engineer can cover three nearby sites, so "another plant too" asks for three in one
    request. A move still goes to exactly one place; asking for three would describe nothing real."""
    page = _drawer(chromium)
    try:
        assert _selects(page).count() == 1
        assert "move" in _host(page).inner_text().lower()

        _choose(page, "add")
        page.wait_for_function(
            "document.querySelectorAll(\"[data-relocation-request-host] select[name^='toCode']\").length === 3")
        assert _selects(page).count() == 3
        # Only the first is required; the other two are marked optional and can be left empty.
        labels = _host(page).inner_text()
        assert "New plant 1" in labels and "New plant 2 (optional)" in labels
        assert "New plant 3 (optional)" in labels
        assert page.locator("select[name='toCode1']").get_attribute("required") is not None
        assert page.locator("select[name='toCode2']").get_attribute("required") is None
        assert page.locator("select[name='toCode3']").get_attribute("required") is None

        _choose(page, "transfer")
        page.wait_for_function(
            "document.querySelectorAll(\"[data-relocation-request-host] select[name^='toCode']\").length === 1")
        assert _selects(page).count() == 1
    finally:
        page.close()


def test_a_plant_chosen_in_one_slot_is_not_offered_in_the_others(chromium):
    """The same plant cannot be requested twice, and the form says so by not offering it rather
    than by letting the engineer reach the review step and bounce off a server error."""
    page = _drawer(chromium)
    try:
        page.select_option("[data-relocation-request-host] select[name='fromCode']", "ALN01")
        _choose(page, "add")
        page.wait_for_function(
            "document.querySelectorAll(\"[data-relocation-request-host] select[name^='toCode']\").length === 3")
        _set_to(page, 0, "ABH01")

        def values(name):
            return page.eval_on_selector_all(
                f"[data-relocation-request-host] select[name='{name}'] option",
                "els => els.map(e => e.value).filter(Boolean)")

        # The plant being left is in no destination list, and ABH01 is gone from slots 2 and 3.
        assert "ALN01" not in values("toCode1")
        assert values("toCode2") == ["BHT01"]
        assert values("toCode3") == ["BHT01"]
        # ...but the slot that holds it still lists it, or its own selection would vanish.
        assert "ABH01" in values("toCode1")
    finally:
        page.close()


def test_picking_a_plant_already_held_below_clears_that_lower_slot(chromium):
    page = _drawer(chromium)
    try:
        page.select_option("[data-relocation-request-host] select[name='fromCode']", "ALN01")
        _choose(page, "add")
        page.wait_for_function(
            "document.querySelectorAll(\"[data-relocation-request-host] select[name^='toCode']\").length === 3")
        _set_to(page, 1, "BHT01")
        assert page.locator("select[name='toCode2']").input_value() == "BHT01"
        # Choosing BHT01 higher up gives it up below rather than sending it twice.
        _set_to(page, 0, "BHT01")
        page.wait_for_function(
            "document.querySelector(\"[data-relocation-request-host] select[name='toCode2']\").value === ''")
        assert page.locator("select[name='toCode1']").input_value() == "BHT01"
    finally:
        page.close()


def test_the_destination_a_transfer_already_holds_is_kept_when_the_kind_changes(chromium):
    page = _drawer(chromium)
    try:
        page.select_option("[data-relocation-request-host] select[name='fromCode']", "ALN01")
        _set_to(page, 0, "ABH01")
        _choose(page, "add")
        page.wait_for_function(
            "document.querySelectorAll(\"[data-relocation-request-host] select[name^='toCode']\").length === 3")
        # Switching the kind must not silently throw away what was already typed.
        assert page.input_value("[data-relocation-request-host] select[name='fromCode']") == "ALN01"
        assert page.input_value("[data-relocation-request-host] select[name='toCode1']") == "ABH01"
    finally:
        page.close()


# ── the review step ─────────────────────────────────────────────────────────────────────────

def _review(page, kind, from_code="ALN01", to_codes=("ABH01",)):
    _choose(page, kind)
    page.wait_for_function(
        "document.querySelectorAll(\"[data-relocation-request-host] select[name^='toCode']\").length === "
        + ("1" if kind == "transfer" else "3"))
    page.select_option("[data-relocation-request-host] select[name='fromCode']", from_code)
    for index, code in enumerate(to_codes):
        _set_to(page, index, code)
    page.locator("[data-relocation-form] button[type='submit']").click()
    page.locator(".ep-relocation__consequence").wait_for()
    return _host(page).inner_text()


def test_the_review_step_spells_out_what_a_transfer_costs(chromium):
    page = _drawer(chromium)
    try:
        text = _review(page, "transfer")
        # Losing access is the part someone would not expect, so it is said in full.
        assert "You will lose access to ALN01" in text
        assert "ABH01" in text
        assert "move with you" in text or "move with" in text
        assert "register entry" in text.lower()
    finally:
        page.close()


def test_the_review_step_says_an_added_plant_costs_nothing(chromium):
    page = _drawer(chromium)
    try:
        text = _review(page, "add", to_codes=("ABH01", "BHT01"))
        assert "You will keep access to ALN01" in text
        assert "ABH01" in text and "BHT01" in text
        assert "lose access" not in text
    finally:
        page.close()


def test_submitting_sends_the_kind_the_engineer_chose(chromium):
    page = _drawer(chromium)
    try:
        _review(page, "transfer")
        page.locator("[data-relocation-action='submit']").click()
        page.wait_for_function("calls.some(c => c.method === 'POST')")
        sent = page.evaluate("calls.find(c => c.method === 'POST')")
        assert sent["path"] == "/api/relocation-requests"
        assert sent["body"]["request_kind"] == "transfer"
        assert sent["body"]["from_site_code"] == "ALN01"
        assert sent["body"]["to_site_codes"] == ["ABH01"]
    finally:
        page.close()


def test_submitting_an_additional_plant_request_sends_every_destination(chromium):
    page = _drawer(chromium)
    try:
        _review(page, "add", to_codes=("ABH01", "BHT01"))
        page.locator("[data-relocation-action='submit']").click()
        page.wait_for_function("calls.some(c => c.method === 'POST')")
        sent = page.evaluate("calls.find(c => c.method === 'POST')")
        assert sent["body"]["request_kind"] == "add"
        assert sorted(sent["body"]["to_site_codes"]) == ["ABH01", "BHT01"]
    finally:
        page.close()


def test_a_request_can_name_three_plants_in_one_go(chromium):
    """The whole point of the third slot: one request, three independently reviewable plants."""
    page = _drawer(chromium, plants=("ABH01", "ALN01", "BHT01", "CHR01"))
    try:
        _review(page, "add", to_codes=("ABH01", "BHT01", "CHR01"))
        assert "ABH01, BHT01, CHR01" in _host(page).inner_text()
        page.locator("[data-relocation-action='submit']").click()
        page.wait_for_function("calls.some(c => c.method === 'POST')")
        sent = page.evaluate("calls.find(c => c.method === 'POST')")
        assert sorted(sent["body"]["to_site_codes"]) == ["ABH01", "BHT01", "CHR01"]
        assert sent["body"]["from_site_code"] == "ALN01"
    finally:
        page.close()


# ── everyone else ───────────────────────────────────────────────────────────────────────────

def test_another_role_sees_what_the_form_asks_for_but_cannot_send_it(chromium):
    """Read-only rendering for non-Site-Engineer roles predates this work and still holds: an
    O&M Head opening it is reading the form, not filing a request on someone's behalf."""
    page = _drawer(chromium, role="O&M Head")
    try:
        assert page.locator("[data-relocation-form] button[type='submit']").count() == 0
        assert page.locator("[data-relocation-action='submit']").count() == 0
        for select in page.locator("[data-relocation-request-host] select").all():
            assert select.is_disabled()
        for option in page.locator("input[name='requestKind']").all():
            assert option.is_disabled()
    finally:
        page.close()
