"""The handover dialog: who it offers, what it asks, and when it will act.

The dialog is a preview-then-confirm, like the photo panel: the result on screen is what the
server just measured, and any change to who or what is being moved throws that measurement away
so a stale screen can never authorise a handover nobody was shown.
"""
from __future__ import annotations

from pathlib import Path

from tests.test_site_issue_responsibility_dialog import chromium  # noqa: F401  (pytest fixture)

ROOT = Path(__file__).resolve().parents[1]

LAUNCH = '[data-settings-action="open-handover"]'
DIALOG = "[data-handover-dialog]"
FROM = '[data-handover-pick="from"]'
TO = '[data-handover-pick="to"]'
CHECK = '[data-settings-action="handover-check"]'
APPLY = '[data-settings-action="handover-apply"]'
SCOPE = "[data-handover-scope]"

STUB = """() => {
  window.Solar91PortalFormat = {escape(v){ return String(v == null ? '' : v)
    .replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;'); }};
  window.calls = [];
  window.users = [
    {id: 'a1', name: 'Leaver One', email: 'leaver@example.com', role: 'Assignee', active: true,
     invited: false, is_self: false, plants: [], washing_plant_ids: [], pm_plant_ids: [],
     health_plant_ids: []},
    {id: 'a2', name: 'Taker Two', email: 'taker@example.com', role: 'Assignee', active: true,
     invited: false, is_self: false, plants: [], washing_plant_ids: [], pm_plant_ids: [],
     health_plant_ids: []},
    {id: 'a3', name: 'Off Three', email: 'off@example.com', role: 'Assignee', active: false,
     invited: false, is_self: false, plants: [], washing_plant_ids: [], pm_plant_ids: [],
     health_plant_ids: []},
    {id: 'e1', name: 'An Engineer', email: 'eng@example.com', role: 'Site Engineer', active: true,
     invited: false, is_self: false, plants: [], washing_plant_ids: [], pm_plant_ids: [],
     health_plant_ids: []},
    {id: 'h1', name: 'The Head', email: 'head@example.com', role: 'O&M Head', active: true,
     invited: false, is_self: true, plants: [], washing_plant_ids: [], pm_plant_ids: [],
     health_plant_ids: []}
  ];
  const group = (scope, label, moves, skips) => ({scope: scope, label: label, moves: moves.length,
    skipped: skips.length, items: moves, more: 0, skips: skips});
  window.Solar91PortalAPI = {
    can: (p) => p === 'users.manage' || p === 'users.purge',
    currentUser: () => ({role: 'O&M Head', display_name: 'The Head'}),
    plants: () => Promise.resolve([]),
    request: (path, options) => {
      calls.push({path: path, method: (options && options.method) || 'GET',
                  body: options && options.body});
      if (path === '/api/users') return Promise.resolve(window.users);
      if (path === '/api/responsibility-handover/preview') {
        const scopes = options.body.scopes;
        const groups = [];
        if (scopes.indexOf('site_issues') !== -1) groups.push(group('site_issues',
          'Site issue responsibility',
          [{what: 'LKT01 · Inverter', detail: 'primary owner'}],
          [{what: 'LKT01 · Transformer', reason: 'Taker Two is already the primary on this rule, and one person cannot be both'}]));
        if (scopes.indexOf('pm') !== -1) groups.push(group('pm', 'Preventive Maintenance plants',
          [{what: 'LKT01 · First Plant', detail: 'responsible Assignee'}], []));
        const moves = groups.reduce((n, g) => n + g.moves, 0);
        return Promise.resolve({from: {id: 'a1', name: 'Leaver One'}, to: {id: 'a2', name: 'Taker Two'},
          groups: groups, total_moves: moves,
          total_skipped: groups.reduce((n, g) => n + g.skipped, 0), applied: false});
      }
      if (path === '/api/responsibility-handover/apply') {
        return Promise.resolve({from: {id: 'a1', name: 'Leaver One'}, to: {id: 'a2', name: 'Taker Two'},
          groups: [], total_moves: 2, total_skipped: 1, applied: true});
      }
      return Promise.reject(new Error(path));
    }
  };
}"""


def _page(browser, width=1280):
    page = browser.new_page(viewport={"width": width, "height": 1000})
    page.set_default_timeout(5000)
    page.set_content('<main id="host"></main>')
    for css in ("tokens.css", "layout.css", "settings.css"):
        page.add_style_tag(path=str(ROOT / "assets/css" / css))
    page.evaluate(STUB)
    page.add_script_tag(path=str(ROOT / "assets/js/settings.js"))
    page.evaluate("Solar91PortalSettings.render(document.getElementById('host'))")
    page.locator(".ep-settings__table").wait_for()
    return page


def _open(page):
    page.locator(LAUNCH).click()
    page.locator(DIALOG).wait_for()


def test_the_button_sits_below_site_issue_responsibility(chromium):
    page = _page(chromium)
    try:
        routing = page.locator('[data-settings-action="open-issue-routing"]')
        handover = page.locator(LAUNCH)
        assert routing.count() == 1 and handover.count() == 1
        # Below it, not beside it.
        assert handover.bounding_box()["y"] > routing.bounding_box()["y"]
        assert "Hand over responsibilities" in handover.inner_text()
    finally:
        page.close()


def test_only_assignees_are_offered_and_only_an_active_one_can_receive(chromium):
    page = _page(chromium)
    try:
        _open(page)
        leaving = page.locator(FROM + " option").all_inner_texts()
        taking = page.locator(TO + " option").all_inner_texts()
        # Neither list offers the Site Engineer or the O&M Head.
        assert not [t for t in leaving + taking if "Engineer" in t or "Head" in t]
        # The disabled Assignee can hand work on, but cannot be given any.
        assert [t for t in leaving if "Off Three" in t]
        assert not [t for t in taking if "Off Three" in t]
        assert "login disabled" in " ".join(leaving)
    finally:
        page.close()


def test_the_person_chosen_on_one_side_is_not_offered_on_the_other(chromium):
    page = _page(chromium)
    try:
        _open(page)
        page.locator(FROM).select_option("a1")
        assert not [t for t in page.locator(TO + " option").all_inner_texts() if "Leaver One" in t]
        page.locator(TO).select_option("a2")
        assert not [t for t in page.locator(FROM + " option").all_inner_texts() if "Taker Two" in t]
    finally:
        page.close()


def test_nothing_can_be_handed_over_before_it_has_been_checked(chromium):
    page = _page(chromium)
    try:
        _open(page)
        # Both buttons start locked: nobody is chosen yet.
        assert page.locator(CHECK).is_disabled()
        assert page.locator(APPLY).is_disabled()

        page.locator(FROM).select_option("a1")
        page.locator(TO).select_option("a2")
        assert page.locator(CHECK).is_enabled()
        # Still locked -- the check has not been run.
        assert page.locator(APPLY).is_disabled()
        assert page.evaluate("calls.filter(c => c.path.indexOf('handover') !== -1).length") == 0

        page.locator(CHECK).click()
        page.locator(".ep-settings__handover-headline").wait_for()
        assert page.locator(APPLY).is_enabled()
        assert "Hand over 2" in page.locator(APPLY).inner_text()
    finally:
        page.close()


def test_the_preview_names_what_moves_and_what_is_left_alone(chromium):
    page = _page(chromium)
    try:
        _open(page)
        page.locator(FROM).select_option("a1")
        page.locator(TO).select_option("a2")
        page.locator(CHECK).click()
        page.locator(".ep-settings__handover-headline").wait_for()
        text = page.locator(DIALOG).inner_text()
        assert "2" in text and "Taker Two" in text
        assert "LKT01 · Inverter" in text
        assert "cannot be both" in text
        assert "left alone" in text
    finally:
        page.close()


def test_changing_who_or_what_throws_the_check_away(chromium):
    page = _page(chromium)
    try:
        _open(page)
        page.locator(FROM).select_option("a1")
        page.locator(TO).select_option("a2")
        page.locator(CHECK).click()
        page.locator(".ep-settings__handover-headline").wait_for()
        assert page.locator(APPLY).is_enabled()

        # Unticking a responsibility changes what would move, so the measurement is void.
        page.locator('[data-handover-scope="pm"]').uncheck()
        assert page.locator(".ep-settings__handover-headline").count() == 0
        assert page.locator(APPLY).is_disabled()

        page.locator(CHECK).click()
        page.locator(".ep-settings__handover-headline").wait_for()
        # Only the site issue group now, because PM is no longer asked for.
        assert page.locator(".ep-settings__handover-group").count() == 1
        assert page.locator(APPLY).is_enabled()

        # So does changing the person.
        page.locator(TO).select_option("a3" if page.locator(TO + ' option[value="a3"]').count()
                                       else "")
        assert page.locator(APPLY).is_disabled()
    finally:
        page.close()


def test_every_responsibility_starts_ticked_and_is_sent_as_chosen(chromium):
    page = _page(chromium)
    try:
        _open(page)
        boxes = page.locator(SCOPE)
        assert boxes.count() == 6
        for index in range(6):
            assert boxes.nth(index).is_checked()

        page.locator(FROM).select_option("a1")
        page.locator(TO).select_option("a2")
        page.locator('[data-handover-scope="washing"]').uncheck()
        page.locator('[data-handover-scope="open_work"]').uncheck()
        page.locator(CHECK).click()
        page.locator(".ep-settings__handover-headline").wait_for()
        sent = page.evaluate("calls.filter(c => c.path.endsWith('/preview')).pop()")
        assert sent["body"]["scopes"] == ["site_issues", "equipment", "pm", "health"]
        assert sent["body"]["from_user_id"] == "a1" and sent["body"]["to_user_id"] == "a2"
    finally:
        page.close()


def test_handing_over_reports_what_happened_and_closes(chromium):
    page = _page(chromium)
    try:
        _open(page)
        page.locator(FROM).select_option("a1")
        page.locator(TO).select_option("a2")
        page.locator(CHECK).click()
        page.locator(".ep-settings__handover-headline").wait_for()
        page.locator(APPLY).click()

        page.locator(".ep-settings__message").wait_for()
        note = page.locator(".ep-settings__message").inner_text()
        assert "2 responsibilities moved from Leaver One to Taker Two" in note
        assert "1 left as they were" in note
        assert page.locator(DIALOG).count() == 0
        sent = page.evaluate("calls.filter(c => c.path.endsWith('/apply'))")
        assert len(sent) == 1 and sent[0]["method"] == "POST"
    finally:
        page.close()


def test_the_dialog_works_on_a_phone(chromium):
    page = _page(chromium, width=390)
    try:
        _open(page)
        panel = page.locator(".ep-settings__dialog--handover")
        assert panel.bounding_box()["width"] <= 390
        page.locator(FROM).select_option("a1")
        page.locator(TO).select_option("a2")
        assert page.locator(CHECK).is_enabled()
    finally:
        page.close()
