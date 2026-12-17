"""A portal left open all night must not keep showing yesterday's figures.

After two hours with no activity the page reloads itself. The one thing it must never do is
reload over work in progress, so an open dialog or a focused field holds it off.
"""
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "assets" / "js" / "app.js"

# app.js boots the portal on load; the sign-in gate it calls is not present here, so the boot
# is stubbed out and only the idle behaviour is exercised.
SETUP = """() => {
  window.reloads = 0;
  window.s91AuthReady = () => new Promise(() => {});
}"""

# A browser will not let a test replace location, so the module holds its reload behind a name.
COUNT_RELOADS = "() => { Solar91IdleRefresh.reload = () => { window.reloads += 1; }; }"


@pytest.fixture
def page():
    from playwright.sync_api import sync_playwright
    with sync_playwright() as playwright:
        executable = Path(playwright.chromium.executable_path)
        if not executable.is_file():
            pytest.skip("Chromium unavailable: run python -m playwright install chromium")
        browser = playwright.chromium.launch(executable_path=str(executable), args=["--no-sandbox"])
        try:
            opened = browser.new_page()
            opened.set_default_timeout(5000)
            opened.set_content("<main></main>")
            opened.evaluate(SETUP)
            opened.add_script_tag(path=str(APP))
            opened.evaluate(COUNT_RELOADS)
            yield opened
        finally:
            browser.close()


def _age(page, hours):
    """Push the last activity back by `hours`, as sitting untouched would."""
    page.evaluate(
        "hours => { const r = Solar91IdleRefresh; r.noteActivity();"
        " const real = Date.now; Date.now = () => real() + hours * 3600000; }", hours)


def test_two_hours_is_the_threshold(page):
    assert page.evaluate("Solar91IdleRefresh.idleMs") == 2 * 60 * 60 * 1000


def test_an_untouched_portal_reloads_itself_after_two_hours(page):
    page.evaluate("Solar91IdleRefresh.check()")
    assert page.evaluate("window.reloads") == 0, "a portal in use is left alone"
    _age(page, 1.9)
    page.evaluate("Solar91IdleRefresh.check()")
    assert page.evaluate("window.reloads") == 0, "under two hours is not idle enough"
    _age(page, 2.1)
    page.evaluate("Solar91IdleRefresh.check()")
    assert page.evaluate("window.reloads") == 1


def test_activity_puts_the_clock_back(page):
    _age(page, 3)
    page.evaluate("Solar91IdleRefresh.noteActivity()")
    page.evaluate("Solar91IdleRefresh.check()")
    assert page.evaluate("window.reloads") == 0


def test_a_real_keypress_counts_as_activity(page):
    assert page.evaluate("Solar91IdleRefresh.idleFor()") >= 0
    page.keyboard.press("a")
    assert page.evaluate("Solar91IdleRefresh.idleFor()") < 1000


def test_it_never_reloads_over_an_open_dialog(page):
    page.evaluate("""() => {
      document.body.insertAdjacentHTML('beforeend',
        '<section role="dialog"><input id="typed" value="135-156"></section>');
    }""")
    _age(page, 5)
    page.evaluate("Solar91IdleRefresh.check()")
    assert page.evaluate("window.reloads") == 0, "a half-typed entry must not be thrown away"
    # Once the dialog is closed the deferred reload happens at the next check.
    page.evaluate("() => document.querySelector('[role=dialog]').remove()")
    page.evaluate("Solar91IdleRefresh.check()")
    assert page.evaluate("window.reloads") == 1


def test_it_never_reloads_while_a_field_is_being_filled(page):
    page.evaluate("""() => {
      document.body.insertAdjacentHTML('beforeend', '<input id="loose">');
      document.getElementById('loose').focus();
    }""")
    _age(page, 5)
    page.evaluate("Solar91IdleRefresh.check()")
    assert page.evaluate("window.reloads") == 0
    page.evaluate("() => document.getElementById('loose').blur()")
    page.evaluate("Solar91IdleRefresh.check()")
    assert page.evaluate("window.reloads") == 1


def test_a_hidden_tab_is_reloaded_on_the_way_back(page):
    """Timers are throttled in a hidden tab, so returning to it is the check that matters."""
    page.evaluate("""() => {
      document.body.insertAdjacentHTML('beforeend', '<section role="dialog"></section>');
      Object.defineProperty(document, 'visibilityState', {configurable: true, get: () => 'hidden'});
    }""")
    _age(page, 5)
    page.evaluate("Solar91IdleRefresh.check()")
    assert page.evaluate("window.reloads") == 1, "nothing on screen to lose while hidden"


# ─── Reopening the portal ──────────────────────────────────────────────────────
# A portal put down and picked up again is the other way stale figures reach somebody. Coming
# back after half an hour away reloads on the way in; ordinary field work out of the app -- the
# camera, a call, a paper sheet between entries -- stays well under it and costs no reload.

def _away(page, minutes):
    """Put the portal in the background for `minutes`, then bring it back."""
    page.evaluate(
        "minutes => { Solar91IdleRefresh.markHidden(Date.now() - minutes * 60000); }", minutes)
    page.evaluate("""() => {
      Object.defineProperty(document, 'visibilityState', {value: 'visible', configurable: true});
      document.dispatchEvent(new Event('visibilitychange'));
    }""")


def test_half_an_hour_is_the_reopen_threshold(page):
    assert page.evaluate("Solar91IdleRefresh.awayMs") == 30 * 60 * 1000


def test_reopening_after_half_an_hour_away_reloads(page):
    _away(page, 31)
    assert page.evaluate("window.reloads") == 1


def test_a_quick_hop_to_the_camera_and_back_does_not_reload(page):
    _away(page, 1)
    assert page.evaluate("window.reloads") == 0, "a short trip out of the app costs no reload"


def test_a_long_errand_still_under_the_threshold_does_not_reload(page):
    """Twenty-five minutes on a paper sheet or a call is field work, not a new session."""
    _away(page, 25)
    assert page.evaluate("window.reloads") == 0, "under half an hour is not away long enough"
    assert page.evaluate("Solar91IdleRefresh.idleFor()") < 1000, "coming back counts as activity"


def test_reopening_never_reloads_over_an_open_record_sheet(page):
    page.evaluate("""() => {
      const sheet = document.createElement('div');
      sheet.setAttribute('data-calendar-record-modal', '');
      document.body.appendChild(sheet);
    }""")
    _away(page, 30)
    assert page.evaluate("window.reloads") == 0


def test_reopening_never_reloads_over_a_photo_still_uploading(page):
    page.evaluate("() => { window.Solar91PhotoEvidence = { busy: () => true }; }")
    _away(page, 30)
    assert page.evaluate("window.reloads") == 0, "a photo on its way must not be thrown away"
    page.evaluate("() => { window.Solar91PhotoEvidence = { busy: () => false }; }")
    _away(page, 30)
    assert page.evaluate("window.reloads") == 1, "once it has landed, the reload goes ahead"
