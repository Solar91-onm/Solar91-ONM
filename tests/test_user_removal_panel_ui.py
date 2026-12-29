"""Removing an account in the browser: choosing the person, then the three stages.

Deleting a login is the only action on Login access that nothing can undo, and it is rare, so
it is ONE button beside "+ Invite person" rather than a red button on every row. It opens on a
picker -- which account is this about? -- and only then the three gates: see the account the
server found, acknowledge what removal does, retype the name and email. These tests pin that
the row buttons are gone, that nothing can be skipped, that stepping back un-does what the step
ahead collected, and that an account with recorded work is stopped at the first stage.
"""
from __future__ import annotations

from pathlib import Path

from tests.test_site_issue_responsibility_dialog import chromium  # noqa: F401  (pytest fixture)

ROOT = Path(__file__).resolve().parents[1]

DIALOG = "[data-removal-dialog]"
REMOVE = '.ep-settings__toolbar [data-settings-action="remove-person"]'
PICK = '[data-settings-action="removal-pick"]'
SEARCH = "[data-removal-search]"
NEXT = '[data-settings-action="removal-next"]'
BACK = '[data-settings-action="removal-back"]'
CANCEL = '.ep-settings__dialog--removal footer [data-settings-action="removal-close"]'
CONFIRM = '[data-settings-action="removal-confirm"]'
ACK = '[data-removal-field="ack"]'
NAME = '[data-removal-field="name"]'
EMAIL = '[data-removal-field="email"]'

# u1 was created by mistake and never used; u2 has filed real work; u3 is the person signed in.
STUB = """([canPurge]) => {
  window.Solar91PortalFormat = {escape(v){ return String(v == null ? '' : v)
    .replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;'); }};
  window.confirm = () => true;
  window.calls = [];
  window.users = [
    {id: 'u1', name: 'Tempy Typo', email: 'typo@example.com', role: 'Viewer', active: true,
     invited: true, is_self: false, plants: [], washing_plant_ids: [], pm_plant_ids: [],
     health_plant_ids: []},
    {id: 'u2', name: 'Real Worker', email: 'worker@example.com', role: 'Site Engineer',
     active: true, invited: false, is_self: false, plants: [], washing_plant_ids: [],
     pm_plant_ids: [], health_plant_ids: []},
    {id: 'u3', name: 'The Head', email: 'head@example.com', role: 'O&M Head', active: true,
     invited: false, is_self: true, plants: [], washing_plant_ids: [], pm_plant_ids: [],
     health_plant_ids: []}
  ];
  window.Solar91PortalAPI = {
    can: (permission) => permission === 'users.manage' ||
      (permission === 'users.purge' && canPurge),
    currentUser: () => ({role: 'O&M Head', display_name: 'The Head'}),
    plants: () => Promise.resolve([]),
    request: (path, options) => {
      calls.push({path: path, method: (options && options.method) || 'GET',
                  body: options && options.body});
      if (path === '/api/users') return Promise.resolve(window.users);
      if (path === '/api/users/u1/removal-check') {
        return Promise.resolve({user: window.users[0], traces: [],
          register_plants: [{plant_id: 'p1', site_code: 'LKT01'}],
          blocked_reason: '', can_remove: true});
      }
      if (path === '/api/users/u2/removal-check') {
        return Promise.resolve({user: window.users[1],
          traces: [{table: 'issues', label: 'site issues', count: 12},
                   {table: 'audit_logs', label: 'audit history entries', count: 3}],
          register_plants: [],
          blocked_reason: 'This account has recorded work in the portal, so it cannot be ' +
            'deleted. Disable the login instead -- that takes their access away and keeps ' +
            'the history.',
          can_remove: false});
      }
      if (path === '/api/users/u1' && options.method === 'DELETE') {
        window.users = window.users.filter((u) => u.id !== 'u1');
        return Promise.resolve({removed: {name: 'Tempy Typo', email: 'typo@example.com'},
                                message: 'Tempy Typo has been removed from the portal and the ' +
                                  'database.'});
      }
      return Promise.reject(new Error(path));
    }
  };
}"""


def _page(browser, width=1280, can_purge=True):
    page = browser.new_page(viewport={"width": width, "height": 1000})
    page.set_default_timeout(5000)
    page.set_content('<main id="host"></main>')
    # layout.css carries the border-box reset the real page loads first; without it the
    # dialog measures its padding on top of its width and the phone check is meaningless.
    for css in ("tokens.css", "layout.css", "settings.css"):
        page.add_style_tag(path=str(ROOT / "assets/css" / css))
    page.evaluate(STUB, [can_purge])
    page.add_script_tag(path=str(ROOT / "assets/js/settings.js"))
    page.evaluate("Solar91PortalSettings.render(document.getElementById('host'))")
    page.locator(".ep-settings__table").wait_for()
    return page


def _row(page, user_id):
    """Open the dialog from the toolbar and choose this account out of the picker."""
    page.locator(REMOVE).click()
    page.locator(DIALOG).wait_for()
    page.locator(PICK + '[data-user-id="' + user_id + '"]').click()
    return page.locator(DIALOG)


def test_removal_is_one_toolbar_button_and_never_a_row_button(chromium):
    page = _page(chromium, can_purge=False)
    try:
        assert page.locator('[data-settings-action="remove-person"]').count() == 0
        # Disabling a login is a different permission and stays on the rows.
        assert page.locator('[data-settings-action="toggle-active"]').count() == 2
    finally:
        page.close()

    page = _page(chromium, can_purge=True)
    try:
        # Exactly one, in the toolbar beside "+ Invite person", and none on the rows.
        assert page.locator('[data-settings-action="remove-person"]').count() == 1
        assert page.locator(REMOVE).count() == 1
        toolbar = page.locator(".ep-settings__toolbar").first
        assert "Remove person" in toolbar.inner_text()
        assert "Invite person" in toolbar.inner_text()
        assert page.locator('.ep-settings__table [data-settings-action="remove-person"]').count() == 0
    finally:
        page.close()


def test_the_picker_offers_everyone_but_yourself_and_searches(chromium):
    page = _page(chromium)
    try:
        page.locator(REMOVE).click()
        page.locator(DIALOG).wait_for()
        assert "Choose the person" in page.locator(DIALOG + " header p").inner_text()
        # Two accounts to choose from, not three: your own is never offered.
        assert page.locator(PICK).count() == 2
        assert page.locator(PICK + '[data-user-id="u3"]').count() == 0
        assert "Showing 2 of 3" in page.locator(DIALOG).inner_text()

        page.locator(SEARCH).fill("worker")
        assert page.locator(PICK).count() == 1
        assert page.locator(PICK).first.get_attribute("data-user-id") == "u2"

        page.locator(SEARCH).fill("nobody at all")
        assert page.locator(PICK).count() == 0
        assert "No account matches" in page.locator(DIALOG).inner_text()
    finally:
        page.close()


def test_choosing_someone_moves_on_and_back_returns_to_the_picker(chromium):
    page = _page(chromium)
    try:
        page.locator(REMOVE).click()
        page.locator(DIALOG).wait_for()
        page.locator(SEARCH).fill("typo")
        page.locator(PICK).click()
        assert "Step 1 of 3" in page.locator(DIALOG + " header p").inner_text()
        assert "typo@example.com" in page.locator(DIALOG).inner_text()

        page.locator(BACK).click()
        assert "Choose the person" in page.locator(DIALOG + " header p").inner_text()
        # The search survives, so a mis-click does not mean typing it again.
        assert page.locator(SEARCH).input_value() == "typo"
        assert page.locator(PICK).count() == 1
    finally:
        page.close()


def test_the_three_stages_run_in_order_and_nothing_is_skipped(chromium):
    page = _page(chromium)
    try:
        _row(page, "u1")
        assert "Step 1 of 3" in page.locator(DIALOG + " header p").inner_text()
        # Stage 1 shows the account the server returned, not just the row that was clicked.
        assert "typo@example.com" in page.locator(DIALOG).inner_text()
        assert "LKT01" in page.locator(DIALOG).inner_text()
        assert "Nothing is recorded" in page.locator(DIALOG).inner_text()
        assert page.locator(CONFIRM).count() == 0

        page.locator(NEXT).click()
        assert "Step 2 of 3" in page.locator(DIALOG + " header p").inner_text()
        assert "cannot be undone" in page.locator(DIALOG).inner_text()
        # The tick is what unlocks the step, and it starts clear.
        assert not page.locator(ACK).is_checked()
        assert page.locator(NEXT).is_disabled()
        page.locator(ACK).check()
        assert page.locator(NEXT).is_enabled()

        page.locator(NEXT).click()
        assert "Step 3 of 3" in page.locator(DIALOG + " header p").inner_text()
        assert page.locator(CONFIRM).is_disabled()
        assert page.locator(NAME).input_value() == ""
        assert page.locator(EMAIL).input_value() == ""
    finally:
        page.close()


def test_both_fields_must_match_before_the_button_works(chromium):
    page = _page(chromium)
    try:
        _row(page, "u1")
        page.locator(NEXT).click()
        page.locator(ACK).check()
        page.locator(NEXT).click()

        page.locator(NAME).fill("Tempy Typo")
        assert page.locator(CONFIRM).is_disabled()
        assert "email does not match" in page.locator(DIALOG).inner_text()

        page.locator(EMAIL).fill("typo@example.co")
        assert page.locator(CONFIRM).is_disabled()

        # Case and surrounding space are not the test; the words are.
        page.locator(EMAIL).fill(" TYPO@EXAMPLE.COM ")
        assert "Both match" in page.locator(DIALOG).inner_text()
        assert page.locator(CONFIRM).is_enabled()

        # One wrong keystroke locks it again.
        page.locator(NAME).fill("Tempy Typoo")
        assert page.locator(CONFIRM).is_disabled()
    finally:
        page.close()


def test_confirming_removes_the_account_and_says_so(chromium):
    page = _page(chromium)
    try:
        _row(page, "u1")
        page.locator(NEXT).click()
        page.locator(ACK).check()
        page.locator(NEXT).click()
        page.locator(NAME).fill("Tempy Typo")
        page.locator(EMAIL).fill("typo@example.com")
        page.locator(CONFIRM).click()

        page.locator('.ep-settings__message').wait_for()
        assert "removed from the portal and the database" in \
            page.locator(".ep-settings__message").inner_text()
        assert page.locator(DIALOG).count() == 0
        # The listing is reloaded, so the row goes with it.
        assert page.locator(".ep-settings__table").inner_text().count("typo@example.com") == 0

        sent = page.evaluate("calls.filter((c) => c.method === 'DELETE')")
        assert len(sent) == 1
        assert sent[0]["path"] == "/api/users/u1"
        assert sent[0]["body"] == {"confirm_name": "Tempy Typo",
                                   "confirm_email": "typo@example.com", "understood": True}
    finally:
        page.close()


def test_stepping_back_gives_up_what_the_step_ahead_collected(chromium):
    page = _page(chromium)
    try:
        _row(page, "u1")
        page.locator(NEXT).click()
        page.locator(ACK).check()
        page.locator(NEXT).click()
        page.locator(NAME).fill("Tempy Typo")
        page.locator(EMAIL).fill("typo@example.com")
        assert page.locator(CONFIRM).is_enabled()

        page.locator(BACK).click()
        assert "Step 2 of 3" in page.locator(DIALOG + " header p").inner_text()
        assert not page.locator(ACK).is_checked()

        page.locator(ACK).check()
        page.locator(NEXT).click()
        assert page.locator(NAME).input_value() == ""
        assert page.locator(EMAIL).input_value() == ""
        assert page.locator(CONFIRM).is_disabled()
    finally:
        page.close()


def test_cancelling_leaves_nothing_behind(chromium):
    page = _page(chromium)
    try:
        _row(page, "u1")
        page.locator(NEXT).click()
        page.locator(ACK).check()
        page.locator(NEXT).click()
        page.locator(NAME).fill("Tempy Typo")
        page.locator(CANCEL).click()
        assert page.locator(DIALOG).count() == 0
        assert page.evaluate("calls.filter((c) => c.method === 'DELETE').length") == 0

        # Opening it again starts from stage one with empty fields.
        _row(page, "u1")
        assert "Step 1 of 3" in page.locator(DIALOG + " header p").inner_text()
    finally:
        page.close()


def test_an_account_with_work_is_stopped_at_the_first_stage(chromium):
    page = _page(chromium)
    try:
        _row(page, "u2")
        text = page.locator(DIALOG).inner_text()
        assert "12" in text and "site issues" in text
        assert "3" in text and "audit history entries" in text
        assert "Disable the login instead" in text
        assert page.locator(NEXT).is_disabled()
        assert page.locator(CONFIRM).count() == 0
    finally:
        page.close()


def test_the_dialog_still_works_on_a_phone(chromium):
    page = _page(chromium, width=390)
    try:
        _row(page, "u1")
        dialog = page.locator(".ep-settings__dialog--removal")
        assert dialog.bounding_box()["width"] <= 390
        page.locator(NEXT).click()
        page.locator(ACK).check()
        page.locator(NEXT).click()
        page.locator(NAME).fill("Tempy Typo")
        page.locator(EMAIL).fill("typo@example.com")
        assert page.locator(CONFIRM).is_enabled()
        box = page.locator(CONFIRM).bounding_box()
        assert box["height"] >= 34
    finally:
        page.close()
