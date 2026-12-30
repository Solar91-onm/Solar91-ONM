"""The "Plant & engineer assignments" panel and the plant access request form, in a browser.

These pin the behaviour a stylesheet read as text cannot show: that the view toggle swaps WHICH
cards exist while keeping the active filter, that each coverage chip filters and clears, that the
transfer/add choice changes the shape of the request form and the words on the review step, and
that the Undo on a register-removal toast actually calls the restore endpoint.

Chromium is required: python -m playwright install chromium
"""
from __future__ import annotations

from pathlib import Path

from tests.test_site_issue_responsibility_dialog import chromium  # noqa: F401  (pytest fixture)

ROOT = Path(__file__).resolve().parents[1]

PANEL = ".ep-settings__plant-teams"
CHIP = "[data-settings-chip]"
VIEW = "[data-settings-view]"

# Three plants, two of them covered; three engineer accounts, one with no plant at all; one
# register row with no account link. Those are exactly the four numbers the strip reports.
SETTINGS_STUB = """() => {
  window.Solar91PortalFormat = {escape(v){ return String(v == null ? '' : v)
    .replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;'); }};
  window.confirm = () => true;
  window.calls = [];
  window.Solar91PortalToast = {
    shown: [],
    show(opts){ this.shown.push(opts); window.lastToast = opts; },
    success(t, m){ this.shown.push({title: t, message: m, tone: 'success'}); },
    info(){}, error(t, m){ this.shown.push({title: t, message: m, tone: 'error'}); },
    alert(){}, dismissAll(){}
  };
  window.teams = {
    plants: [
      {id: 'p1', site_code: 'ABH01', plant_name: 'ABHANERI 01', status: 'active',
       supervisor_user_id: 's1',
       site_engineers: [{id: 'e1', name: 'Ajay Singh', active: true}],
       register: [{index: 0, name: 'Ajay Singh', mobile_no: '9799468857', shift: 'day',
                   reporting_manager: 'Vikash Buhadiya', user_id: 'e1'}]},
      {id: 'p2', site_code: 'ALN01', plant_name: 'ALANIYA 01', status: 'active',
       supervisor_user_id: null,
       site_engineers: [{id: 'e2', name: 'Bina Rao', active: true}],
       register: [{index: 0, name: 'Bina Rao', mobile_no: '', shift: 'day',
                   reporting_manager: '', user_id: 'e2'},
                  {index: 1, name: 'No Login Person', mobile_no: '9111111111', shift: 'night',
                   reporting_manager: '', user_id: null}]},
      {id: 'p3', site_code: 'BHT01', plant_name: 'BHATPURA 01', status: 'active',
       supervisor_user_id: null, site_engineers: [], register: []}
    ],
    supervisors: [{id: 's1', name: 'Supervisor One'}],
    site_engineers: [
      {id: 'e1', name: 'Ajay Singh', plant_code: 'ABH01', plant_codes: ['ABH01']},
      {id: 'e2', name: 'Bina Rao', plant_code: 'ALN01', plant_codes: ['ALN01']}
    ],
    engineer_accounts: [
      {id: 'e1', name: 'Ajay Singh', email: 'ajay@example.com', active: true, invited: false,
       plant_codes: ['ABH01'], plant_count: 1,
       register: {name: 'Ajay Singh', mobile_no: '9799468857', shift: 'day',
                  reporting_manager: 'Vikash Buhadiya', user_id: 'e1', site_code: 'ABH01'}},
      {id: 'e2', name: 'Bina Rao', email: 'bina@example.com', active: true, invited: false,
       plant_codes: ['ALN01'], plant_count: 1,
       register: {name: 'Bina Rao', mobile_no: '', shift: 'day', reporting_manager: '',
                  user_id: 'e2', site_code: 'ALN01'}},
      {id: 'e3', name: 'Chandan Spare', email: 'chandan@example.com', active: true,
       invited: true, plant_codes: [], plant_count: 0, register: null}
    ],
    coverage: {plants_without_engineer: 1, engineers_without_plant: 1,
               unlinked_register_rows: 1, pending_requests: 2}
  };
  window.Solar91PortalAPI = {
    can: (perm) => perm === 'plants.assign',
    currentUser: () => ({role: 'Administration', display_name: 'Admin'}),
    plants: () => Promise.resolve([]),
    request: (path, options) => {
      calls.push({path: path, method: (options && options.method) || 'GET',
                  body: options && options.body});
      if (path === '/api/users/plant-teams') return Promise.resolve(window.teams);
      if (path === '/api/users') return Promise.resolve([]);
      if (path.indexOf('/api/users/plant-teams/') === 0) {
        return Promise.resolve({plant_id: 'p1', supervisor_user_id: null,
                                site_engineer_ids: [],
                                register_changes: [{name: 'Ajay Singh',
                                                    summary: 'Register entry added at BHT01.',
                                                    added: [{site_code: 'BHT01'}], moved: [],
                                                    removed: []}]});
      }
      if (path.indexOf('/register-entries/restore') !== -1) {
        return Promise.resolve({restored: [{site_code: 'ABH01'}], site_codes: ['ABH01'],
                                message: 'Ajay Singh are back on the register at ABH01.'});
      }
      return Promise.resolve({});
    }
  };
}"""


def _panel(browser, width=1440, tweak=None):
    page = browser.new_page(viewport={"width": width, "height": 1100})
    page.set_default_timeout(5000)
    page.set_content('<main id="host"></main>')
    for css in ("tokens.css", "settings.css"):
        page.add_style_tag(path=str(ROOT / "assets/css" / css))
    page.evaluate(SETTINGS_STUB)
    if tweak:
        page.evaluate(tweak)
    page.add_script_tag(path=str(ROOT / "assets/js/settings.js"))
    page.evaluate("Solar91PortalSettings.render(document.getElementById('host'))")
    page.locator(PANEL).wait_for()
    page.locator(".ep-settings__plant-card").first.wait_for()
    return page


def _codes(page):
    return page.locator(".ep-settings__plant-card-head h3").all_inner_texts()


def _names(page):
    return page.locator(".ep-settings__eng-card-head strong").all_inner_texts()


# ── the view toggle ─────────────────────────────────────────────────────────────────────────

def test_the_panel_opens_by_plant_with_a_card_for_every_plant(chromium):
    page = _panel(chromium)
    try:
        assert "Plant & engineer assignments" in page.locator(PANEL).inner_text()
        assert page.locator(".ep-settings__plant-card").count() == 3
        # No <details> rows left: the 44 collapsed summaries are what this replaced.
        assert page.locator(f"{PANEL} details").count() == 0
        # The bare plant is called out, not just left empty.
        assert "No Site Engineer assigned" in page.locator(PANEL).inner_text()
        # Each engineer chip carries the register's mobile number beside the name.
        assert "9799468857" in page.locator('[data-plant-team="p1"]').inner_text()
    finally:
        page.close()


def test_the_toggle_switches_views_and_keeps_the_filter(chromium):
    page = _panel(chromium)
    try:
        page.locator(f'{CHIP}[data-settings-chip="unlinked"]').click()
        assert page.locator(f'{CHIP}[data-settings-chip="unlinked"]').get_attribute("aria-pressed") == "true"
        # By plant, the filter narrows to the plant holding the unlinked row.
        assert [code.split(" \u00b7 ")[0] for code in _codes(page)] == ["ALN01"]

        page.locator(f'{VIEW}[data-settings-view="engineer"]').click()
        page.locator(".ep-settings__eng-card").first.wait_for()
        # The filter survived the toggle -- it is usually WHY someone switches view.
        assert page.locator(f'{CHIP}[data-settings-chip="unlinked"]').get_attribute("aria-pressed") == "true"
        assert page.locator(f'{VIEW}[data-settings-view="engineer"]').get_attribute("aria-pressed") == "true"
        assert page.locator(f'{VIEW}[data-settings-view="plant"]').get_attribute("aria-pressed") == "false"

        page.locator(f'{CHIP}[data-settings-chip="unlinked"]').click()   # clears it
        assert sorted(_names(page)) == ["Ajay Singh", "Bina Rao", "Chandan Spare"]
    finally:
        page.close()


def test_the_engineer_view_shows_login_status_details_and_a_transfer_action(chromium):
    page = _panel(chromium)
    try:
        page.locator(f'{VIEW}[data-settings-view="engineer"]').click()
        page.locator(".ep-settings__eng-card").first.wait_for()
        ajay = page.locator('[data-engineer-card="e1"]')
        assert "ajay@example.com" in ajay.inner_text()
        assert "Enabled" in ajay.inner_text()
        assert "9799468857" in ajay.inner_text()
        assert "Vikash Buhadiya" in ajay.inner_text()
        assert ajay.locator("[data-settings-transfer]").is_enabled()

        # Someone with no plants cannot be transferred anywhere, and is prompted for details.
        spare = page.locator('[data-engineer-card="e3"]')
        assert "Not signed in yet" in spare.inner_text()
        assert "No plants assigned" in spare.inner_text()
        assert spare.locator("[data-settings-transfer]").is_disabled()
        assert spare.locator("[data-settings-add-details]").count() == 2
    finally:
        page.close()


# ── the coverage strip ──────────────────────────────────────────────────────────────────────

def test_every_coverage_chip_reports_its_count_with_an_accessible_name(chromium):
    page = _panel(chromium)
    try:
        strip = page.locator(".ep-settings__coverage")
        text = strip.inner_text()
        assert "1" in text
        assert "plant with no Site Engineer" in text
        assert "engineer with no plant" in text
        assert "register row not linked to an account" in text
        assert "2" in text and "pending requests" in text
        # Real buttons with aria-pressed, not decorations.
        for chip in page.locator(CHIP).all():
            assert chip.evaluate("el => el.tagName") == "BUTTON"
            assert chip.get_attribute("aria-pressed") in ("true", "false")
        # The pending chip is a link to the page that can act on them.
        assert page.locator('.ep-settings__chip--accent').get_attribute("href") == "#/security"
    finally:
        page.close()


def test_the_no_engineer_chip_filters_to_the_uncovered_plant_and_clears(chromium):
    page = _panel(chromium)
    try:
        page.locator(f'{CHIP}[data-settings-chip="no-engineer"]').click()
        assert [code.split(" \u00b7 ")[0] for code in _codes(page)] == ["BHT01"]
        assert page.locator(".ep-settings__chip-clear").is_visible()
        # Clicking the active chip again clears it.
        page.locator(f'{CHIP}[data-settings-chip="no-engineer"]').click()
        assert len(_codes(page)) == 3
        assert page.locator(".ep-settings__chip-clear").count() == 0
    finally:
        page.close()


def test_the_no_plant_chip_takes_you_to_the_view_that_can_answer_it(chromium):
    """"Engineers with no plant" is a statement about accounts. Answering it in the plant view
    would mean an empty grid, so the chip switches view rather than showing nothing."""
    page = _panel(chromium)
    try:
        page.locator(f'{CHIP}[data-settings-chip="no-plant"]').click()
        page.locator(".ep-settings__eng-card").first.wait_for()
        assert _names(page) == ["Chandan Spare"]
        assert page.locator(f'{VIEW}[data-settings-view="engineer"]').get_attribute("aria-pressed") == "true"
    finally:
        page.close()


def test_the_clear_filter_control_resets_the_view(chromium):
    page = _panel(chromium)
    try:
        page.locator(f'{CHIP}[data-settings-chip="no-engineer"]').click()
        assert len(_codes(page)) == 1
        page.locator(".ep-settings__chip-clear").click()
        assert len(_codes(page)) == 3
    finally:
        page.close()


# ── assigning, and the explicit save ────────────────────────────────────────────────────────

def test_the_picker_is_searchable_and_shows_how_stretched_each_candidate_is(chromium):
    page = _panel(chromium)
    try:
        card = page.locator('[data-plant-team="p3"]')
        card.locator("[data-settings-assign-open]").click()
        picker = page.locator("[data-settings-assign-panel]")
        picker.wait_for()
        # A combobox, not a 90-row <select multiple>.
        search = picker.locator("[data-settings-assign-search]")
        assert search.get_attribute("role") == "combobox"
        assert search.get_attribute("aria-expanded") == "true"
        assert picker.locator("[role=listbox]").count() == 1
        # The plant count is on screen, so "already on five sites" is visible before a sixth.
        assert "1 plant (ABH01)" in picker.inner_text()
        assert "no plants yet" in picker.inner_text()

        search.fill("chandan")
        page.locator("[data-settings-assign-pick]").first.wait_for()
        assert page.locator("[data-settings-assign-pick]").count() == 1
        page.locator("[data-settings-assign-pick]").click()

        # Added to the draft only -- nothing has been sent.
        assert "Chandan Spare" in page.locator('[data-plant-team="p3"]').inner_text()
        assert "Unsaved" in page.locator('[data-plant-team="p3"]').inner_text()
        saved = page.evaluate("calls.filter(c => c.method === 'PUT').length")
        assert saved == 0, "assigning must not auto-save"
    finally:
        page.close()


def test_saving_a_card_sends_the_draft_and_reports_the_register_change(chromium):
    page = _panel(chromium)
    try:
        card = page.locator('[data-plant-team="p3"]')
        assert card.locator("[data-settings-save-plant]").is_disabled()
        card.locator("[data-settings-assign-open]").click()
        page.locator("[data-settings-assign-pick]").first.wait_for()
        page.locator("[data-settings-assign-pick]").first.click()
        page.locator('[data-plant-team="p3"] [data-settings-save-plant]').click()
        page.wait_for_function("calls.some(c => c.method === 'PUT')")
        sent = page.evaluate("calls.find(c => c.method === 'PUT')")
        assert sent["path"] == "/api/users/plant-teams/p3"
        assert len(sent["body"]["site_engineer_ids"]) == 1
        # The register change is reported, not left invisible.
        page.wait_for_function("Solar91PortalToast.shown.length > 0")
        titles = page.evaluate("Solar91PortalToast.shown.map(t => (t.title || '') + ' ' + (t.message || ''))")
        assert any("BHT01" in text for text in titles)
    finally:
        page.close()


def test_discard_throws_the_draft_away(chromium):
    page = _panel(chromium)
    try:
        card = page.locator('[data-plant-team="p3"]')
        card.locator("[data-settings-assign-open]").click()
        page.locator("[data-settings-assign-pick]").first.wait_for()
        page.locator("[data-settings-assign-pick]").first.click()
        page.locator('[data-plant-team="p3"] [data-settings-discard-plant]').click()
        assert "No Site Engineer assigned" in page.locator('[data-plant-team="p3"]').inner_text()
        assert page.evaluate("calls.filter(c => c.method === 'PUT').length") == 0
    finally:
        page.close()


def test_no_fix_register_valve_when_access_and_the_register_agree(chromium):
    page = _panel(chromium)
    try:
        page.locator(f'{VIEW}[data-settings-view="engineer"]').click()
        page.locator(".ep-settings__eng-card").first.wait_for()
        # Every account in the stub is listed at exactly the plants it has access to.
        assert page.locator("[data-settings-fix-register]").count() == 0
        assert page.locator(".ep-settings__eng-warning").count() == 0
    finally:
        page.close()


def test_the_fix_register_valve_appears_when_the_two_records_disagree(chromium):
    """The sync covers every path now, but a hand-edited register can still drift. When it does,
    the operator gets one button, not a support ticket."""
    # Bina keeps her ALN01 login, but her register row there loses its account link.
    tweak = """() => { window.teams.plants[1].register[0].user_id = null; }"""
    page = _panel(chromium, tweak=tweak)
    try:
        page.locator(f'{VIEW}[data-settings-view="engineer"]').click()
        page.locator(".ep-settings__eng-card").first.wait_for()
        bina = page.locator('[data-engineer-card="e2"]')
        warning = bina.locator(".ep-settings__eng-warning")
        assert warning.count() == 1
        text = warning.inner_text()
        assert "access says ALN01" in text
        assert "the register lists no plants" in text
        # Only the drifted account gets the valve.
        assert page.locator("[data-settings-fix-register]").count() == 1

        bina.locator("[data-settings-fix-register]").click()
        page.wait_for_function("calls.some(c => c.method === 'PUT')")
        sent = page.evaluate("calls.find(c => c.method === 'PUT')")
        # It re-saves the plant through the same endpoint every other path uses, so there is no
        # second reconciliation code path that can disagree with the server's.
        assert sent["path"] == "/api/users/plant-teams/p2"
        assert sent["body"]["site_engineer_ids"] == ["e2"]
    finally:
        page.close()


# ── the Undo toast ──────────────────────────────────────────────────────────────────────────

UNDO_STUB = """() => {
  window.Solar91PortalFormat = {escape(v){ return String(v == null ? '' : v)
    .replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;'); }};
  window.confirm = () => true;
  window.calls = [];
  window.Solar91PortalToast = {
    shown: [],
    show(opts){ this.shown.push(opts); window.lastToast = opts; },
    success(t, m){ this.shown.push({title: t, message: m, tone: 'success'}); },
    info(){}, error(t, m){ this.shown.push({title: t, message: m, tone: 'error'}); },
    alert(){}, dismissAll(){}
  };
  window.Solar91PortalAPI = {
    can: (perm) => perm === 'users.manage',
    currentUser: () => ({role: 'O&M Head', display_name: 'Head'}),
    plants: () => Promise.resolve([]),
    request: (path, options) => {
      calls.push({path: path, method: (options && options.method) || 'GET',
                  body: options && options.body});
      if (path === '/api/users') return Promise.resolve([
        {id: 'e1', name: 'Ajay Singh', email: 'ajay@example.com', role: 'Site Engineer',
         active: true, provider: 'supabase', invited: false, plants: [], is_self: false,
         washing_plant_ids: [], pm_plant_ids: [], health_plant_ids: []}
      ]);
      if (path.indexOf('/active') !== -1) {
        return Promise.resolve({id: 'e1', name: 'Ajay Singh', role: 'Site Engineer',
          active: false, register_changes: {added: [], moved: [], removed: [
            {plant_id: 'p1', site_code: 'ALN01', entry: {name: 'Ajay Singh'}},
            {plant_id: 'p2', site_code: 'ALN02', entry: {name: 'Ajay Singh'}},
            {plant_id: 'p3', site_code: 'ALN03', entry: {name: 'Ajay Singh'}}]}});
      }
      if (path.indexOf('/register-entries/restore') !== -1) {
        return Promise.resolve({restored: [{site_code: 'ALN01'}], site_codes: ['ALN01'],
                                message: 'Ajay Singh are back on the register at ALN01.'});
      }
      return Promise.resolve({});
    }
  };
}"""


def test_disabling_an_engineer_raises_an_undo_toast_that_names_the_plants(chromium):
    page = chromium.new_page(viewport={"width": 1280, "height": 1000})
    page.set_default_timeout(5000)
    page.set_content('<main id="host"></main>')
    for css in ("tokens.css", "settings.css"):
        page.add_style_tag(path=str(ROOT / "assets/css" / css))
    page.evaluate(UNDO_STUB)
    page.add_script_tag(path=str(ROOT / "assets/js/settings.js"))
    page.evaluate("Solar91PortalSettings.render(document.getElementById('host'))")
    try:
        page.locator('[data-settings-action="toggle-active"]').first.wait_for()
        page.locator('[data-settings-action="toggle-active"]').first.click()
        page.wait_for_function("window.lastToast")
        toast = page.evaluate("window.lastToast")
        # It NAMES the plants: "removed from the register" with no list is not actionable.
        assert "ALN01, ALN02, ALN03" in toast["title"]
        assert "Ajay Singh" in toast["title"]
        # And it stays until dismissed -- a 5-second toast is not long enough for this decision.
        assert toast["ms"] == 0
        assert toast["action"]["label"] == "Undo"

        page.evaluate("window.lastToast.action.run()")
        page.wait_for_function("calls.some(c => c.path.indexOf('/register-entries/restore') !== -1)")
        restore = page.evaluate("calls.find(c => c.path.indexOf('/register-entries/restore') !== -1)")
        assert restore["method"] == "POST"
        assert restore["path"] == "/api/users/e1/register-entries/restore"
    finally:
        page.close()


# ── adding a plant from the By engineer side ────────────────────────────────────────────────

def _engineer_card(page, name):
    return page.locator(".ep-settings__eng-card").filter(has_text=name)


def test_an_engineer_card_can_add_a_plant_without_switching_views(chromium):
    """The panel answers the same question from both sides, but only the plant side could ADD:
    from By engineer you could take a plant off and nothing else."""
    page = _panel(chromium)
    try:
        page.locator(f'{VIEW}[data-settings-view="engineer"]').click()
        card = _engineer_card(page, "Chandan Spare")
        card.locator("[data-settings-add-plant]").click()
        picker = card.locator("[data-settings-assign-panel]")
        picker.wait_for()
        # Every plant is offered -- this engineer is on none of them -- each saying who is on it.
        options = picker.locator("[data-settings-plant-pick]").all_inner_texts()
        assert len(options) == 3
        assert any("BHT01" in text and "nobody on it yet" in text for text in options)
        assert any("ABH01" in text and "1 engineer already" in text for text in options)
    finally:
        page.close()


def test_the_plant_picker_searches_and_hides_plants_already_covered(chromium):
    page = _panel(chromium)
    try:
        page.locator(f'{VIEW}[data-settings-view="engineer"]').click()
        card = _engineer_card(page, "Ajay Singh")
        card.locator("[data-settings-add-plant]").click()
        picker = card.locator("[data-settings-assign-panel]")
        picker.wait_for()
        # ABH01 is theirs already, so it is not on offer.
        offered = picker.locator("[data-settings-plant-pick]").all_inner_texts()
        assert not any("ABH01" in text for text in offered)
        assert len(offered) == 2

        picker.locator("[data-settings-plant-search]").fill("bhat")
        page.wait_for_function(
            "document.querySelectorAll('[data-settings-plant-pick]').length === 1")
        assert "BHT01" in page.locator("[data-settings-plant-pick]").inner_text()
        # Typing does not cost the caret: the panel redraws on its own, the page does not.
        assert page.evaluate(
            "document.activeElement.hasAttribute('data-settings-plant-search')") is True
    finally:
        page.close()


def test_picking_a_plant_saves_that_plant_with_the_engineer_added(chromium):
    """One save path for both sides: the chosen plant is written with its own engineers plus
    this one, so the register follows exactly as it does from the By plant card."""
    page = _panel(chromium)
    try:
        page.locator(f'{VIEW}[data-settings-view="engineer"]').click()
        card = _engineer_card(page, "Chandan Spare")
        card.locator("[data-settings-add-plant]").click()
        card.locator('[data-settings-plant-pick="p3"]').click()
        page.wait_for_function(
            "window.calls.some(c => c.path === '/api/users/plant-teams/p3' && c.method === 'PUT')")
        sent = page.evaluate(
            "window.calls.find(c => c.path === '/api/users/plant-teams/p3' && c.method === 'PUT').body")
        assert sent["site_engineer_ids"] == ["e3"]
        assert sent["supervisor_user_id"] is None
    finally:
        page.close()


def test_adding_a_plant_to_an_engineer_who_already_covers_one_keeps_the_rest(chromium):
    """The plant's OWN engineers are kept -- adding Ajay to ALN01 must not displace Bina."""
    page = _panel(chromium)
    try:
        page.locator(f'{VIEW}[data-settings-view="engineer"]').click()
        card = _engineer_card(page, "Ajay Singh")
        card.locator("[data-settings-add-plant]").click()
        card.locator('[data-settings-plant-pick="p2"]').click()
        page.wait_for_function(
            "window.calls.some(c => c.path === '/api/users/plant-teams/p2' && c.method === 'PUT')")
        sent = page.evaluate(
            "window.calls.find(c => c.path === '/api/users/plant-teams/p2' && c.method === 'PUT').body")
        assert sorted(sent["site_engineer_ids"]) == ["e1", "e2"]
    finally:
        page.close()


# ── Transfer..., and the panel redrawing on its own ─────────────────────────────────────────

def test_transfer_opens_the_site_engineer_and_security_page(chromium):
    """It used to set location.hash = "#/security" and stop there. The portal routes with
    history.pushState and nothing listens for hashchange, so the button said "Opening it now..."
    and the page never moved."""
    page = _panel(chromium, tweak="""() => {
      const nav = document.createElement('button');
      nav.setAttribute('data-nav', 'security');
      nav.addEventListener('click', () => { window.securityOpened = (window.securityOpened || 0) + 1; });
      document.body.appendChild(nav);
      window.securityOpened = 0;
    }""")
    try:
        page.locator(f'{VIEW}[data-settings-view="engineer"]').click()
        _engineer_card(page, "Ajay Singh").locator("[data-settings-transfer]").click()
        page.wait_for_function("window.securityOpened === 1")
        assert "#/security" not in page.url
        assert "Opening it now" in page.locator(PANEL).inner_text()
    finally:
        page.close()


def test_transfer_says_so_plainly_when_the_page_is_not_open_to_this_role(chromium):
    """No sidebar entry means applyRoleVisibility hid it; promising to open it would be a lie."""
    page = _panel(chromium)
    try:
        page.locator(f'{VIEW}[data-settings-view="engineer"]').click()
        _engineer_card(page, "Ajay Singh").locator("[data-settings-transfer]").click()
        assert "not open to your role" in page.locator(PANEL).inner_text()
    finally:
        page.close()


def test_working_in_the_panel_leaves_the_rest_of_the_page_alone(chromium):
    """Every click in here used to rebuild the whole page -- the account table, all the cards,
    Equipment responsibility and the storage card -- which is what made it flash and threw the
    card list back to the top. Only the panel is replaced now."""
    page = _panel(chromium)
    try:
        page.locator(f'{VIEW}[data-settings-view="engineer"]').click()
        page.locator(".ep-settings__eng-card").first.wait_for()
        # Mark a node OUTSIDE the panel; a full page render would destroy it.
        page.evaluate("""() => {
          const head = document.querySelector('.ep-settings__page-head');
          head.dataset.survived = 'yes';
        }""")
        _engineer_card(page, "Chandan Spare").locator("[data-settings-add-plant]").click()
        page.locator("[data-settings-assign-panel]").wait_for()
        assert page.evaluate(
            "document.querySelector('.ep-settings__page-head').dataset.survived") == "yes"
        page.locator("[data-settings-assign-cancel]").click()
        assert page.evaluate(
            "document.querySelector('.ep-settings__page-head').dataset.survived") == "yes"
    finally:
        page.close()


def test_the_card_list_stays_where_it_was_scrolled_to(chromium):
    """70 cards: being thrown back to the top after every edit means finding the card again."""
    page = _panel(chromium, tweak="""() => {
      // Enough cards for the grid to actually scroll.
      const extra = [];
      for (let n = 0; n < 40; n += 1) {
        const code = 'EXT' + String(n).padStart(2, '0');
        extra.push({id: 'x' + n, site_code: code, plant_name: 'Extra ' + n, status: 'active',
                    supervisor_user_id: null, site_engineers: [], register: []});
      }
      window.teams.plants = window.teams.plants.concat(extra);
    }""")
    try:
        # Clicked through the DOM, not through Playwright: Playwright scrolls a target into
        # view before clicking it, which would move the list itself and prove nothing.
        before = page.evaluate("""() => {
          const grid = document.querySelector('.ep-settings__card-grid');
          grid.scrollTop = 400;
          const reached = grid.scrollTop;
          document.querySelector('[data-settings-assign-open="p3"]').click();
          return reached;
        }""")
        assert before == 400, "the grid must actually be scrollable for this to mean anything"
        page.locator("[data-settings-assign-panel]").wait_for()
        assert page.locator(".ep-settings__card-grid").evaluate("el => el.scrollTop") == 400
    finally:
        page.close()
