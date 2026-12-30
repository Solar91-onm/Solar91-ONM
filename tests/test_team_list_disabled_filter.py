"""Login access: disabled accounts are leavers, so the people list leaves them out.

A portfolio collects far more leavers than it ever has current people, and a disabled account
cannot be deleted while the portal holds work in its name -- that history is deliberately kept.
So the list and the count under the toolbar are about the people who can actually sign in, and
the leavers are one click away rather than gone: re-enabling somebody means finding them first.

These tests pin that the rows and the count agree with each other, that nothing is hidden
silently, that the filter brings them back, and that disabling someone says where their row went.
"""
from __future__ import annotations

from pathlib import Path

from tests.test_site_issue_responsibility_dialog import chromium  # noqa: F401  (pytest fixture)

ROOT = Path(__file__).resolve().parents[1]

COUNT = ".ep-settings__team .ep-settings__result-count"
STATUS = '[data-settings-filter="status"]'
SEARCH = '[data-settings-filter="search"]'
ROLE = '[data-settings-filter="role"]'
SHOW = '[data-settings-action="show-disabled"]'

# Three can sign in, two are leavers whose records the portal still holds.
STUB = """([canManage]) => {
  window.Solar91PortalFormat = {escape(v){ return String(v == null ? '' : v)
    .replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;'); }};
  window.confirm = () => true;
  window.patches = [];
  window.users = [
    {id: 'u1', name: 'Anita Rao', email: 'anita@example.com', role: 'Site Engineer',
     active: true, invited: false, is_self: false, plants: [], washing_plant_ids: [],
     pm_plant_ids: [], health_plant_ids: []},
    {id: 'u2', name: 'Bikram Shah', email: 'bikram@example.com', role: 'Supervisor',
     active: true, invited: false, is_self: false, plants: [], washing_plant_ids: [],
     pm_plant_ids: [], health_plant_ids: []},
    {id: 'u3', name: 'The Head', email: 'head@example.com', role: 'O&M Head', active: true,
     invited: false, is_self: true, plants: [], washing_plant_ids: [], pm_plant_ids: [],
     health_plant_ids: []},
    {id: 'u4', name: 'Chandan Left', email: 'chandan@example.com', role: 'Site Engineer',
     active: false, invited: false, is_self: false, plants: [], washing_plant_ids: [],
     pm_plant_ids: [], health_plant_ids: []},
    {id: 'u5', name: 'Deepa Gone', email: 'deepa@example.com', role: 'Viewer', active: false,
     invited: false, is_self: false, plants: [], washing_plant_ids: [], pm_plant_ids: [],
     health_plant_ids: []}
  ];
  window.Solar91PortalAPI = {
    can: (permission) => (permission === 'users.manage' && canManage) ||
      permission === 'plants.assign',
    currentUser: () => ({role: 'O&M Head', display_name: 'The Head'}),
    plants: () => Promise.resolve([]),
    request: (path, options) => {
      if (path === '/api/users') return Promise.resolve(window.users);
      var active = /^\\/api\\/users\\/(u\\d)\\/active$/.exec(path);
      if (active && options && options.method === 'PATCH') {
        var person = window.users.find((u) => u.id === active[1]);
        person.active = options.body.is_active;
        window.patches.push([person.id, person.active]);
        return Promise.resolve(Object.assign({}, person, {register_changes: {removed: []}}));
      }
      return Promise.reject(new Error(path));
    }
  };
}"""


def _page(browser, width=1280, can_manage=True):
    page = browser.new_page(viewport={"width": width, "height": 1000})
    page.set_default_timeout(5000)
    page.set_content('<main id="host"></main>')
    for css in ("tokens.css", "layout.css", "settings.css"):
        page.add_style_tag(path=str(ROOT / "assets/css" / css))
    page.evaluate(STUB, [can_manage])
    page.add_script_tag(path=str(ROOT / "assets/js/settings.js"))
    page.evaluate("Solar91PortalSettings.render(document.getElementById('host'))")
    if can_manage:
        page.locator(".ep-settings__table").wait_for()
    else:
        page.locator(".ep-settings").wait_for()
    return page


def _names(page):
    # The name is the first text node of the identity heading: "You" is a span after it.
    return page.evaluate(
        "() => Array.from(document.querySelectorAll('.ep-settings__identity > strong'))"
        ".map((el) => el.firstChild.textContent.trim())"
    )


def test_the_list_opens_on_the_people_who_can_sign_in(chromium):
    page = _page(chromium)
    try:
        names = _names(page)
        assert names == ["Anita Rao", "Bikram Shah", "The Head"]
        assert "Chandan Left" not in names and "Deepa Gone" not in names
        # The count is counted against the same set it is showing, never against all five.
        assert "Showing 3 of 3" in page.locator(COUNT).inner_text()
        assert page.locator(STATUS).input_value() == "enabled"
    finally:
        page.close()


def test_nothing_is_left_out_without_saying_so(chromium):
    page = _page(chromium)
    try:
        count = page.locator(COUNT).inner_text()
        assert "2 disabled accounts are not shown" in count
        page.locator(SHOW).click()
        assert len(_names(page)) == 5
        assert "Showing 5 of 5" in page.locator(COUNT).inner_text()
        # Nothing is being left out now, so there is nothing to say and nothing to click.
        assert "not shown" not in page.locator(COUNT).inner_text()
        assert page.locator(SHOW).count() == 0
        assert page.locator(STATUS).input_value() == "all"
    finally:
        page.close()


def test_the_filter_finds_the_leavers_on_their_own(chromium):
    page = _page(chromium)
    try:
        page.locator(STATUS).select_option("disabled")
        assert _names(page) == ["Chandan Left", "Deepa Gone"]
        assert "Showing 2 of 2" in page.locator(COUNT).inner_text()
        page.locator(STATUS).select_option("enabled")
        assert _names(page) == ["Anita Rao", "Bikram Shah", "The Head"]
    finally:
        page.close()


def test_search_and_role_narrow_within_the_chosen_status(chromium):
    page = _page(chromium)
    try:
        # A leaver is not found by searching while the list is about current people...
        page.locator(SEARCH).fill("Chandan")
        assert _names(page) == []
        assert "No enabled account matches this search." in page.locator(".ep-settings__team .ep-settings__empty").inner_text()
        # ...and is found the moment the filter admits them.
        page.locator(STATUS).select_option("disabled")
        assert _names(page) == ["Chandan Left"]
        page.locator(SEARCH).fill("")
        page.locator(ROLE).select_option("Site Engineer")
        assert _names(page) == ["Chandan Left"]
        assert "Showing 1 of 2" in page.locator(COUNT).inner_text()
    finally:
        page.close()


def test_disabling_someone_says_where_their_row_went(chromium):
    page = _page(chromium)
    try:
        page.locator('[data-settings-action="toggle-active"][data-user-id="u2"]').click()
        page.locator(".ep-settings__message").wait_for()
        message = page.locator(".ep-settings__message").inner_text()
        assert "Login access disabled." in message
        assert "no longer shown in this list" in message
        assert _names(page) == ["Anita Rao", "The Head"]
        assert "Showing 2 of 2" in page.locator(COUNT).inner_text()
        assert "3 disabled accounts are not shown" in page.locator(COUNT).inner_text()
        assert page.evaluate("() => window.patches") == [["u2", False]]
    finally:
        page.close()


def test_re_enabling_brings_them_back_to_the_default_list(chromium):
    page = _page(chromium)
    try:
        page.locator(STATUS).select_option("disabled")
        page.locator('[data-settings-action="toggle-active"][data-user-id="u4"]').click()
        page.locator(".ep-settings__message").wait_for()
        assert page.locator(".ep-settings__message").inner_text().strip() == "Login access enabled."
        # They are enabled now, so this view -- the disabled ones -- is no longer where they are.
        assert _names(page) == ["Deepa Gone"]
        page.locator(STATUS).select_option("enabled")
        assert "Chandan Left" in _names(page)
    finally:
        page.close()


def test_only_the_om_head_sees_the_list_or_its_status_filter(chromium):
    """users.manage is the O&M Head's alone, and the whole panel hangs off it.

    Administration holds plants.assign and reaches the same page for the plant and engineer
    assignments, so this is the case that matters: no people list, no counts, and no control
    that could reveal a disabled account.
    """
    page = _page(chromium, can_manage=False)
    try:
        assert page.locator(".ep-settings__team").count() == 0
        assert page.locator(STATUS).count() == 0
        assert page.locator(SHOW).count() == 0
        assert page.locator(COUNT).count() == 0
        assert page.locator('[data-settings-action="toggle-active"]').count() == 0
        assert "Chandan Left" not in page.locator(".ep-settings").inner_text()
        # The page itself still loads, as the assignment role it is there for.
        assert "Plant & engineer assignments" in page.locator(".ep-settings__page-head").inner_text()
    finally:
        page.close()
