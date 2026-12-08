"""A site engineer with several plants switches between them from the top bar.

One assigned plant is named in the chip. Two, three or four used to read only "Multiple plants
assigned", leaving the engineer to open the navigation -- behind the Menu button on a handset --
every time they moved between sites. The top bar now carries one tab per assigned plant.

The strip is built from the plant catalog the navigation already loaded, which the server has
already scoped to this account, so it can never offer a plant the API would refuse and it costs
no second request.
"""
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FORMAT = ROOT / "assets" / "js" / "format.js"
APP = ROOT / "assets" / "js" / "app.js"

# Enough of the design system to lay the strip out for real: tokens, the top bar, the phone rules.
STYLES = ("tokens.css", "layout.css", "components.css", "mobile-density.css", "mobile-polish.css")


def _real_topbar():
    """The portal's own top bar, lifted out of the shell template so this test cannot drift."""
    shell = (ROOT / "frontend" / "templates" / "index.html").read_text(encoding="utf-8")
    start = shell.index('<div class="ep-topbar">')
    end = shell.index('<div class="ep-page">', start)
    markup = shell[start:end]
    assert "{{" not in markup, "the top bar has gained a template expression this test cannot render"
    assert "data-topbar-plant-tabs" in markup, "the shell no longer carries the plant tab strip"
    return markup


# The sidebar's identity fields live outside the top bar; app.js writes to them on boot.
SHELL = ('<main class="ep-main">' + _real_topbar() + "</main>"
         '<span data-user-name></span><span data-user-role></span>')

# Everything app.js reaches for outside itself. Solar91Modules is deliberately absent, so the
# welcome splash and the notification poller are skipped.
STUBS = """(fixture) => {
  window.__fetched = [];
  window.__errors = [];
  // frontend/static/js/auth-gate.js owns the sign-in panel and these globals; app.js only runs
  // after it, so the test stands in for it rather than booting two gates.
  window.AUTH_IDENTITY = { name: null, role: null };
  window.esc = (value) => String(value);
  window.authSetupCard = (title, body) => { window.__errors.push(title + " " + body); };
  window.__plantCalls = 0;
  window.__navState = { selectedPlant: "" };
  window.s91AuthReady = async () => true;
  window.s91HasSession = async () => true;
  window.s91ShowSignIn = () => { window.__signIn = true; };
  window.apiFetch = async (url) => {
    window.__fetched.push(url);
    if (url === "/api/auth/session") return fixture.session;
    throw new Error("unexpected request " + url);
  };
  window.Solar91PortalAPI = {
    setSession() {},
    plants() { window.__plantCalls += 1; return Promise.resolve(fixture.plants); }
  };
  window.Solar91PortalNav = {
    wire() {},
    applyRoleVisibility() {},
    loadPlants() { return Promise.resolve(); },
    selectPlant(code) {
      window.__navState.selectedPlant = code;
      document.dispatchEvent(new CustomEvent("portal:route-changed"));
    },
    selectView() {},
    getState() { return window.__navState; }
  };
  window.Solar91PortalOverview = { init() {} };
}"""


def _plant(code, name):
    return {"siteCode": code, "displayCode": code, "plantName": name, "displayName": name}


FOUR = [_plant("CL01", "Cluster One"), _plant("CL02", "Cluster Two"),
        _plant("CL03", "Cluster Three"), _plant("CL04", "Cluster Four")]


def test_the_shell_carries_the_strip_the_test_fills():
    """The host element and its styles ship with the portal, not only with this test's fixture."""
    shell = (ROOT / "frontend" / "templates" / "index.html").read_text(encoding="utf-8")
    assert "data-topbar-plant-tabs" in shell
    assert 'aria-label="Switch plant"' in shell
    styles = (ROOT / "assets" / "css" / "layout.css").read_text(encoding="utf-8")
    assert ".ep-topbar__plant-tab {" in styles
    assert ".ep-topbar__plant-tab.is-active" in styles


@pytest.fixture
def boot():
    from playwright.sync_api import sync_playwright
    with sync_playwright() as playwright:
        executable = Path(playwright.chromium.executable_path)
        if not executable.is_file():
            pytest.skip("Chromium unavailable: run python -m playwright install chromium")
        browser = playwright.chromium.launch(executable_path=str(executable), args=["--no-sandbox"])
        pages = []

        def start(role="Site Engineer", plant=None, plant_count=4, plants=None, width=None):
            page = browser.new_page(viewport={"width": width or 1280, "height": 860})
            pages.append(page)
            page.set_default_timeout(5000)
            page.errors = []
            page.on("pageerror", lambda error: page.errors.append(str(error)))
            page.set_content(SHELL)
            for name in STYLES:
                page.add_style_tag(path=str(ROOT / "assets" / "css" / name))
            page.evaluate(STUBS, {
                "session": {"user": {"id": "u1", "name": "Engineer", "email": "e@example.com",
                                     "role": role},
                            "plant": plant, "plant_count": plant_count},
                "plants": FOUR if plants is None else plants,
            })
            page.add_script_tag(path=str(FORMAT))
            page.add_script_tag(path=str(APP))
            page.wait_for_function("document.querySelector('[data-user-role]').textContent !== ''")
            return page

        try:
            yield start
        finally:
            browser.close()


def _tabs(page):
    return page.eval_on_selector_all(
        "[data-plant-tab]", "nodes => nodes.map(n => n.getAttribute('data-plant-tab'))")


def test_an_engineer_with_four_plants_gets_a_tab_for_each(boot):
    page = boot()
    page.wait_for_selector("[data-plant-tab]")
    assert _tabs(page) == ["CL01", "CL02", "CL03", "CL04"], "every assigned plant, in catalog order"
    assert page.eval_on_selector("[data-topbar-plant-tabs]", "el => el.hidden") is False
    # The strip names the plants, so the "Multiple plants assigned" text would only repeat it.
    assert page.eval_on_selector("[data-topbar-plant]", "el => el.hidden") is True


def test_the_strip_reads_the_catalog_the_navigation_already_loaded(boot):
    page = boot()
    page.wait_for_selector("[data-plant-tab]")
    assert page.evaluate("window.__fetched") == ["/api/auth/session"], \
        "no second plant request: the cached catalog is reused"
    assert page.evaluate("window.__plantCalls") == 1


def test_tapping_a_tab_opens_that_plant_and_marks_it(boot):
    page = boot()
    page.wait_for_selector("[data-plant-tab]")
    page.click('[data-plant-tab="CL03"]')
    assert page.evaluate("window.__navState.selectedPlant") == "CL03"
    assert page.eval_on_selector('[data-plant-tab="CL03"]',
                                 "el => el.classList.contains('is-active')") is True
    assert page.eval_on_selector('[data-plant-tab="CL03"]',
                                 "el => el.getAttribute('aria-current')") == "page"
    assert page.eval_on_selector_all(
        "[data-plant-tab].is-active", "nodes => nodes.length") == 1


def test_choosing_a_plant_elsewhere_moves_the_highlight(boot):
    page = boot()
    page.wait_for_selector("[data-plant-tab]")
    page.click('[data-plant-tab="CL01"]')
    # As the sidebar does it: the navigation changes plant and announces the new route.
    page.evaluate("Solar91PortalNav.selectPlant('CL04')")
    assert page.eval_on_selector('[data-plant-tab="CL01"]',
                                 "el => el.classList.contains('is-active')") is False
    assert page.eval_on_selector('[data-plant-tab="CL04"]',
                                 "el => el.classList.contains('is-active')") is True


def test_no_plant_is_marked_before_one_is_opened(boot):
    page = boot()
    page.wait_for_selector("[data-plant-tab]")
    assert page.eval_on_selector_all("[data-plant-tab].is-active", "nodes => nodes.length") == 0


def test_a_one_plant_engineer_keeps_the_chip_and_gets_no_strip(boot):
    page = boot(plant={"id": "p1", "site_code": "CL01", "plant_name": "Cluster One"},
                plant_count=1, plants=[FOUR[0]])
    assert page.eval_on_selector("[data-topbar-plant-tabs]", "el => el.hidden") is True
    assert _tabs(page) == []
    assert page.eval_on_selector("[data-topbar-plant]", "el => el.textContent").startswith(
        "Cluster One")


def test_a_portfolio_role_gets_no_strip(boot):
    page = boot(role="O&M Head", plant_count=None)
    assert page.eval_on_selector("[data-topbar-plant-tabs]", "el => el.hidden") is True
    assert _tabs(page) == []


def test_every_tab_is_reachable_on_a_phone(boot):
    """The complaint that drove this: a control the engineer cannot reach is not a control."""
    for width in (430, 390, 360):
        page = boot(width=width)
        page.wait_for_selector("[data-plant-tab]")
        assert len(_tabs(page)) == 4, f"not every plant offered at {width}px"
        for code in _tabs(page):
            tab = page.locator(f'[data-plant-tab="{code}"]')
            tab.scroll_into_view_if_needed()
            assert tab.is_visible(), f"{code} hidden at {width}px"
            box = tab.bounding_box()
            assert box["height"] >= 36, f"{code} is a {box['height']}px tap target at {width}px"
            assert box["width"] > 0
        # Tapping the last one still works, which is what scrolling the strip is for.
        page.locator('[data-plant-tab="CL04"]').click()
        assert page.evaluate("window.__navState.selectedPlant") == "CL04"
        # The strip must not push the notification bell off the bar.
        bell = page.eval_on_selector(
            "[data-notification-toggle]",
            "node => { const b = node.getBoundingClientRect();"
            " return b.width > 0 && b.right <= window.innerWidth + 0.5 && b.left >= -0.5; }")
        assert bell is True, f"the bell was pushed off screen at {width}px"
        assert page.errors == []
        page.close()
