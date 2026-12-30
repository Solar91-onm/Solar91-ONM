"""The plant access request pop-up, in a browser.

A request raised from the dashboard's Request button used to sit silently in the queue: the
only way to learn of one was to open Site Engineer and Security and look, so reviewers kept
reopening a page that was almost always empty. These pin that the two roles who may decide a
request are shown it without asking, that the decision can be taken in the dialog, that a role
who may not decide never polls at all, and that the same request never pops twice.

Chromium is required: python -m playwright install chromium
"""
from __future__ import annotations

import json
from pathlib import Path

from tests.test_site_issue_responsibility_dialog import chromium  # noqa: F401  (pytest fixture)

ROOT = Path(__file__).resolve().parents[1]

PAGE = """
<main>
  <button type="button" data-nav="security">Site Engineer and Security</button>
</main>
"""

STUB = """([canManage, pending]) => {
  window.calls = [];
  window.navClicks = 0;
  window.localStorage.clear();
  document.querySelector('[data-nav="security"]')
    .addEventListener('click', () => { window.navClicks += 1; });
  window.pendingRows = pending;
  window.Solar91SidebarNotify = {refresh(){}};
  window.Solar91PortalAPI = {
    can: permission => canManage && permission === 'relocation_requests.manage',
    currentUser: () => ({id: 'u-head', role: 'O&M Head'}),
    plants: () => Promise.resolve([]),
    request: (path, options) => {
      const method = (options && options.method) || 'GET';
      window.calls.push({path: path, method: method, body: options && options.body});
      if (path === '/api/relocation-requests' && method === 'GET') {
        return Promise.resolve(window.pendingRows);
      }
      const decided = path.match(/^\\/api\\/relocation-requests\\/([\\w-]+)\\/(confirm|reject)$/);
      if (decided) {
        window.pendingRows = window.pendingRows.filter(r => r.id !== decided[1]);
        return Promise.resolve({id: decided[1], status: decided[2] + 'ed',
                                decisionNote: 'Access at RELO02 added.'});
      }
      return Promise.reject(new Error('Unexpected request: ' + path));
    }
  };
}"""

ADD = {"id": "r1", "userName": "Asha", "fromSiteCode": "RELO01", "toSiteCode": "RELO02",
       "requestKind": "add", "note": "Covering both sites", "status": "pending"}
TRANSFER = {"id": "r2", "userName": "Bhim", "fromSiteCode": "RELO01", "toSiteCode": "RELO03",
            "requestKind": "transfer", "note": None, "status": "pending"}


def _open(browser, pending=(ADD,), can_manage=True):
    page = browser.new_page(viewport={"width": 1280, "height": 900})
    page.set_default_timeout(5000)
    # A real origin, not about:blank: the module remembers which requests it has already shown
    # in localStorage, and a document with no origin cannot read it.
    page.route("**/plant-access-alert-test", lambda route: route.fulfill(
        status=200, content_type="text/html", body="<!doctype html><html><body>" + PAGE +
        "</body></html>"))
    page.goto("https://solar91.test/plant-access-alert-test")
    for css in ("tokens.css", "plant-details.css", "notifications.css"):
        page.add_style_tag(path=str(ROOT / "assets/css" / css))
    page.add_script_tag(path=str(ROOT / "assets/js/format.js"))
    page.evaluate(STUB, [can_manage, [json.loads(json.dumps(row)) for row in pending]])
    page.add_script_tag(path=str(ROOT / "assets/js/plant-access-alert.js"))
    page.evaluate("Solar91PlantAccessAlert.init()")
    return page


def _dialog(page):
    dialog = page.get_by_role("dialog")
    dialog.wait_for()
    return dialog


def test_a_reviewer_is_shown_a_waiting_request_without_opening_any_page(chromium):
    page = _open(chromium)
    try:
        dialog = _dialog(page)
        text = dialog.inner_text()
        assert "A plant access request is waiting" in text
        assert "Asha" in text and "RELO01" in text and "RELO02" in text
        # The consequence is spelled out here, exactly as on the Security page.
        assert "Access at RELO01 is kept." in text
        assert "Covering both sites" in text
    finally:
        page.close()


def test_a_move_and_an_added_plant_do_not_read_alike(chromium):
    page = _open(chromium, pending=(ADD, TRANSFER))
    try:
        dialog = _dialog(page)
        assert "2 plant access requests are waiting" in dialog.inner_text()
        assert dialog.locator(".ep-pac__kind.is-transfer").inner_text() == "Transfer"
        assert dialog.locator(".ep-pac__kind.is-add").inner_text() == "Added access"
        text = dialog.inner_text()
        assert "withdraws access at every plant they hold today" in text
        assert "starting with RELO01" in text
    finally:
        page.close()


def test_the_request_can_be_confirmed_in_the_dialog(chromium):
    page = _open(chromium, pending=(ADD, TRANSFER))
    try:
        dialog = _dialog(page)
        dialog.locator('[data-pac-confirm="r1"]').click()
        page.wait_for_function(
            "window.calls.some(c => c.path === '/api/relocation-requests/r1/confirm')")
        # The one decided leaves the list; the other stays, with the outcome shown.
        page.wait_for_function("!document.querySelector('[data-pac-confirm=r1]')")
        assert page.locator('[data-pac-confirm="r2"]').count() == 1
        assert "Access at RELO02 added." in _dialog(page).inner_text()
    finally:
        page.close()


def test_a_rejection_carries_the_reviewers_reason(chromium):
    page = _open(chromium)
    try:
        dialog = _dialog(page)
        dialog.locator('[data-pac-reject="r1"]').click()
        dialog.locator("[data-pac-reject-note]").fill("Ask your reporting manager first")
        dialog.locator('[data-pac-reject-send="r1"]').click()
        page.wait_for_function(
            "window.calls.some(c => c.path === '/api/relocation-requests/r1/reject')")
        sent = page.evaluate(
            "window.calls.find(c => c.path === '/api/relocation-requests/r1/reject').body")
        assert sent == {"note": "Ask your reporting manager first"}
        # The dialog stays up to say what happened -- deciding the last one must not make the
        # outcome vanish -- but there is nothing left to act on.
        page.wait_for_function("document.querySelector('.ep-pac__done')")
        text = _dialog(page).inner_text()
        assert "Request rejected, with your reason." in text
        assert "Nothing else is waiting." in text
        assert page.locator("[data-pac-confirm]").count() == 0
    finally:
        page.close()


def test_the_same_request_never_pops_a_second_time(chromium):
    """Closing the dialog is an answer of "not now". The bell and the Security page still carry
    the request; re-raising the modal over and over would be the nagging this replaced."""
    page = _open(chromium)
    try:
        _dialog(page).locator("[data-pac-close]").first.click()
        page.wait_for_function("!Solar91PlantAccessAlert.isOpen()")
        page.evaluate("Solar91PlantAccessAlert.refresh()")
        page.wait_for_function("window.calls.filter(c => c.method === 'GET').length === 2")
        assert page.evaluate("Solar91PlantAccessAlert.isOpen()") is False
        # A NEW request does re-open it, with everything still pending listed.
        page.evaluate("""() => {
          window.pendingRows = window.pendingRows.concat([{id: 'r9', userName: 'Chandra',
            fromSiteCode: 'RELO01', toSiteCode: 'RELO04', requestKind: 'add', note: null}]);
        }""")
        page.evaluate("Solar91PlantAccessAlert.refresh()")
        dialog = _dialog(page)
        assert dialog.locator('[data-pac-confirm="r1"]').count() == 1
        assert dialog.locator('[data-pac-confirm="r9"]').count() == 1
    finally:
        page.close()


def test_the_dialog_can_hand_over_to_the_security_page(chromium):
    page = _open(chromium)
    try:
        _dialog(page).locator("[data-pac-open-page]").click()
        page.wait_for_function("window.navClicks === 1")
        assert page.evaluate("Solar91PlantAccessAlert.isOpen()") is False
    finally:
        page.close()


def test_a_role_that_cannot_decide_never_asks_for_the_queue(chromium):
    """A Site Engineer must not poll a manager's endpoint, nor be shown a decision they cannot
    take -- the server would refuse it anyway."""
    page = _open(chromium, can_manage=False)
    try:
        page.wait_for_timeout(250)
        assert page.evaluate("window.calls") == []
        assert page.evaluate("Solar91PlantAccessAlert.isOpen()") is False
    finally:
        page.close()
