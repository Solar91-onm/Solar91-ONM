"""Installable-portal guarantees: the manifest and the offline service worker.

The photo-intelligence UI tests were removed with the frontend bundle they
exercised; the photo API keeps its own tests (test_photo_live_api.py,
test_photo_paging.py, test_photo_webp_pipeline.py).
"""
from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

MANIFEST = ROOT / "frontend/static/pwa/manifest.webmanifest"
SW = ROOT / "frontend/static/pwa/sw.js"


def _manifest() -> dict:
    return json.loads(MANIFEST.read_text(encoding="utf-8"))


def test_pwa_manifest_identity_and_icons_resolve():
    manifest = _manifest()
    assert manifest["start_url"] == "/" and manifest["scope"] == "/" and manifest["display"] == "standalone"
    assert "SOLAR 91" in manifest["name"]
    for icon in manifest["icons"] + [i for s in manifest["shortcuts"] for i in s["icons"]]:
        # /static/pwa/... is served from frontend/static/pwa/...
        assert (ROOT / "frontend" / "static" / icon["src"][len("/static/"):]).is_file(), icon["src"]


def test_desktop_install_hints_are_present():
    """Without these a desktop install opens a second window and loses standalone fallback."""
    manifest = _manifest()
    assert manifest["launch_handler"] == {"client_mode": "navigate-existing"}
    assert manifest["display_override"] == ["standalone", "minimal-ui"]


def test_every_shortcut_points_at_a_route_the_portal_can_actually_open():
    """A shortcut URL is only real if app.js knows how to act on that hash.

    The Calendar shortcut used to be decorative: the hash was read solely to decide whether to
    override a one-plant launch, so tapping it opened the dashboard like any other launch.
    """
    manifest = _manifest()
    urls = [s["url"] for s in manifest["shortcuts"]]
    assert urls == ["/#/calendar", "/#/pm"]

    app = (ROOT / "assets/js/app.js").read_text(encoding="utf-8")
    routes = re.search(r"var LAUNCH_ROUTES = \{(.*?)\};", app, re.S)
    assert routes, "app.js must declare the hashes a shortcut may use"
    known = set(re.findall(r'"(#/[a-z-]+)"', routes.group(1)))
    for url in urls:
        assert url[1:] in known, f"{url} has no entry in LAUNCH_ROUTES"


def test_service_worker_caches_the_shell_and_nothing_private():
    """The worker may keep static assets. It must never keep plant data, a page or a token.

    Everything the portal serves is same-origin, so the guarantee rests on an allow-list of
    paths rather than on blocking known-private ones: a path that is not named is never
    written to a cache at all.
    """
    sw = SW.read_text(encoding="utf-8")

    # One versioned cache, and cleanup is limited to this application's own prefix.
    assert re.search(r"const CACHE = 's91-shell-[^']+'", sw)
    assert sw.count("caches.open(") == 1 and "caches.open(CACHE)" in sw
    assert "caches.delete(name)" in sw and "name.startsWith('s91-shell-')" in sw
    assert "name !== CACHE" in sw

    # Only the static shell is storable.
    allowed = re.search(r"function isShellAsset\(url\) \{(.*?)\n\}", sw, re.S)
    assert allowed, "the storable paths must be stated in one place"
    assert set(re.findall(r"startsWith\('([^']+)'\)", allowed.group(1))) == {"/assets/", "/static/pwa/"}
    assert "if (!isShellAsset(url)) return;" in sw

    # Nothing carrying user data may be cached, by path or by method.
    assert "/api/" not in sw
    assert "request.method !== 'GET'" in sw
    # Pages stay network-first: a cached one would show another engineer's plant.
    assert "request.mode === 'navigate'" in sw
    navigate = sw.split("request.mode === 'navigate'", 1)[1].split("return;", 1)[0]
    assert "cache" not in navigate.lower()


def test_install_and_update_controls_are_connected_and_user_initiated():
    template = (ROOT / "frontend/templates/index.html").read_text(encoding="utf-8")
    pwa = (ROOT / "frontend/static/js/pwa.js").read_text(encoding="utf-8")
    sw = SW.read_text(encoding="utf-8")

    assert 'data-pwa-install' in template and 'data-pwa-update' in template
    assert 'data-pwa-dialog' in template and 'data-pwa-ios-help' in template
    assert 'beforeinstallprompt' in pwa and 'appinstalled' in pwa
    assert 'Add to Home Screen' in template
    # Still user-initiated: the new worker takes over only when someone taps Refresh now.
    assert 'waiting.postMessage({ type: "SKIP_WAITING" })' in pwa
    assert "function applyUpdate()" in pwa and "confirmUpdate.disabled = true;\n      applyUpdate();" in pwa
    assert "if (acceptedUpdate && !reloading)" in pwa
    assert "self.addEventListener('install', () => self.skipWaiting())" not in sw
    assert "e.data.type === 'SKIP_WAITING'" in sw


def test_install_prompt_waits_for_explicit_user_confirmation():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        executable = Path(playwright.chromium.executable_path)
        if not executable.is_file():
            import pytest
            pytest.skip("Chromium unavailable: run python -m playwright install chromium")
        browser = playwright.chromium.launch(executable_path=str(executable), args=["--no-sandbox"])
        try:
            page = browser.new_page()
            page.set_content("""
              <button data-pwa-install>Install Solar91</button>
              <button data-pwa-update hidden>Update Solar91</button>
              <dialog data-pwa-dialog>
                <p data-pwa-message></p><ol data-pwa-ios-help hidden><li>Add to Home Screen</li></ol>
                <p data-pwa-update-note hidden></p>
                <button data-pwa-close>Close</button><button data-pwa-dismiss>Not now</button>
                <button data-pwa-confirm hidden>Install Solar91</button>
                <button data-pwa-update-confirm hidden>Update Solar91</button>
              </dialog>
            """)
            page.evaluate("""() => {
              Object.defineProperty(navigator, 'serviceWorker', {configurable: true, value: {
                controller: null, addEventListener() {},
                register: () => Promise.resolve({waiting: null, installing: null, addEventListener() {}})
              }});
              window.matchMedia = () => ({matches: false});
              window.installPromptCalled = false;
            }""")
            page.add_script_tag(path=str(ROOT / "frontend/static/js/pwa.js"))
            page.evaluate("window.dispatchEvent(new Event('load'))")
            page.evaluate("""() => {
              const event = new Event('beforeinstallprompt', {cancelable: true});
              event.prompt = () => { window.installPromptCalled = true; return Promise.resolve(); };
              event.userChoice = Promise.resolve({outcome: 'accepted'});
              window.dispatchEvent(event);
            }""")
            page.get_by_role("button", name="Install Solar91").first.click()
            assert page.evaluate("installPromptCalled") is False
            page.get_by_role("button", name="Install Solar91").last.click()
            page.wait_for_function("installPromptCalled === true")
            page.wait_for_function("!document.querySelector('[data-pwa-dialog]').open")
        finally:
            browser.close()


def test_a_new_version_raises_a_refresh_popup_and_reloads_only_when_asked():
    """Site Engineers should not need to know how to update. When the server serves a different
    build from the one the page loaded, a popup appears in front: Refresh now / Later. Nothing
    reloads by itself; Later stays quiet; Refresh now reloads and the new page says so."""
    from playwright.sync_api import sync_playwright

    pwa_js = (ROOT / "frontend/static/js/pwa.js").read_text(encoding="utf-8")
    state = {"build": "abc1234.old000000000", "page_loads": 0}

    def page_html():
        return f"""<!doctype html><html><head><meta name="s91-build" content="{state['build']}"></head><body>
          <button data-pwa-install>Install Solar91</button>
          <button data-pwa-update hidden>Update Solar91</button>
          <dialog data-pwa-dialog>
            <p data-pwa-message></p><ol data-pwa-ios-help hidden></ol>
            <p data-pwa-update-note hidden>Save first.</p>
            <button data-pwa-close>x</button><button data-pwa-dismiss>Close</button>
            <button data-pwa-confirm hidden>Install Solar91</button>
            <button data-pwa-update-confirm hidden>Refresh now</button>
          </dialog>
          <script src="/pwa.js"></script></body></html>"""

    with sync_playwright() as playwright:
        executable = Path(playwright.chromium.executable_path)
        if not executable.is_file():
            import pytest
            pytest.skip("Chromium unavailable: run python -m playwright install chromium")
        browser = playwright.chromium.launch(executable_path=str(executable), args=["--no-sandbox"])
        try:
            page = browser.new_page()

            def serve(route):
                url = route.request.url
                if url.endswith("/pwa.js"):
                    return route.fulfill(status=200, content_type="text/javascript", body=pwa_js)
                if url.endswith("/health/version"):
                    return route.fulfill(status=200, content_type="application/json",
                                         body='{"commit_short": "abc1234", "frontend_bundle": "new000000000"}')
                state["page_loads"] += 1
                return route.fulfill(status=200, content_type="text/html", body=page_html())

            page.route("http://s91.test/**", serve)
            page.goto("http://s91.test/")
            assert page.evaluate("window.Solar91AutoUpdate.loadedBuild") == "abc1234.old000000000"

            # The server now serves a newer build: the popup comes up in front.
            page.evaluate("window.Solar91AutoUpdate.check()")
            page.wait_for_function("document.querySelector('[data-pwa-dialog]').open")
            assert "new version of Solar91" in page.locator("[data-pwa-message]").inner_text()
            assert page.locator("[data-pwa-update-confirm]").is_visible()
            assert page.locator("[data-pwa-dismiss]").inner_text() == "Later"
            assert state["page_loads"] == 1, "nothing reloads by itself"

            # Later: closes, and the next check stays quiet for a while.
            page.locator("[data-pwa-dismiss]").click()
            page.wait_for_function("!document.querySelector('[data-pwa-dialog]').open")
            page.evaluate("window.Solar91AutoUpdate.check()")
            page.wait_for_timeout(400)
            assert page.evaluate("document.querySelector('[data-pwa-dialog]').open") is False
            assert page.locator("[data-pwa-update]").is_visible(), "the menu item still offers it"

            # The menu item brings the popup back; Refresh now reloads into the new build.
            page.locator("[data-pwa-update]").click()
            page.wait_for_function("document.querySelector('[data-pwa-dialog]').open")
            state["build"] = "abc1234.new000000000"
            with page.expect_navigation():
                page.locator("[data-pwa-update-confirm]").click()
            assert state["page_loads"] == 2
            page.wait_for_selector(".s91-update-note")
            assert "latest version" in page.locator(".s91-update-note").inner_text()
            # On the new build, the check finds nothing to do.
            page.evaluate("window.Solar91AutoUpdate.check()")
            page.wait_for_timeout(400)
            assert page.evaluate("document.querySelector('[data-pwa-dialog]').open") is False
        finally:
            browser.close()


def test_a_waiting_worker_on_the_current_build_does_not_raise_a_second_popup():
    """After Refresh now the page is already the new build. If sw.js changed in the same release,
    its worker is still waiting: hand over quietly rather than asking for another refresh."""
    pwa = (ROOT / "frontend/static/js/pwa.js").read_text(encoding="utf-8")
    current = pwa.split("if (served === LOADED_BUILD) {", 1)[1].split("return;", 1)[0]
    assert "registration.waiting.postMessage" in current and "promptUpdate" not in current
    assert pwa.count("promptUpdate();") == 1, "only a different build raises the popup"
