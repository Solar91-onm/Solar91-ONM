"""The PWA must not close itself, and must not take unsaved work with it when it does.

Two symptoms had the same look on a phone -- the app "closing" -- and three different causes:

* a 401 on save tore the shell down and discarded whatever was typed (auth-gate.js),
* a "Close portal" menu row one tap above "Log out" genuinely quits an installed app,
* a full-resolution decode of a camera photo can get the webview killed (photo-evidence.js).

The third is only partly testable here: the leak on the throw path is, the device OOM is not.

Also covered: every photo control offers both a camera and a file, which used to differ from
screen to screen because `capture="environment"` was set in some places and not others.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
JS = ROOT / "assets/js"
AUTH_GATE = (ROOT / "frontend/static/js/auth-gate.js").read_text(encoding="utf-8")


def _node(script: str) -> str:
    run = subprocess.run(["node", "-e", script], cwd=ROOT, capture_output=True, text=True, timeout=30)
    assert run.returncode == 0, run.stderr or run.stdout
    return run.stdout


# ── Cause A: the session, and the work it used to take with it ────────────────────────────────

def test_the_token_is_refreshed_when_the_app_returns_to_the_foreground():
    """The OS freezes a backgrounded webview and Clerk's refresh timers stop with it.

    Recovering on resume means the token is already current by the time anything is saved, so
    the common case never reaches the 401 path at all.
    """
    assert "visibilitychange" in AUTH_GATE and "pageshow" in AUTH_GATE
    assert "event.persisted" in AUTH_GATE
    assert "function s91RefreshSession()" in AUTH_GATE
    # One refresh at a time, so a resume does not fire a burst of token requests.
    assert "if(s91SessionRefresh)return s91SessionRefresh;" in AUTH_GATE


def test_a_request_waits_for_a_refresh_that_is_already_running():
    """Otherwise the save still goes out with the stale token the refresh is replacing."""
    transport = AUTH_GATE.split("async function transport(){", 1)[1].split("const token=", 1)[0]
    assert "await s91SessionRefresh" in transport


def test_the_401_retry_waits_for_clerk_before_asking_for_a_fresh_token():
    """Straight after a resume Clerk is still re-establishing, so an immediate ask is wasted."""
    assert "function s91ClerkReady(ms)" in AUTH_GATE
    # Bounded: a genuinely signed-out user must not be left waiting indefinitely.
    assert "const deadline=Date.now()+(ms||4000);" in AUTH_GATE
    retry = AUTH_GATE.split("// Expired-on-arrival token", 1)[1].split("if(res.status===401){", 2)[1]
    assert "await s91ClerkReady(4000);" in retry
    assert "await clerkToken(true);" in retry


def test_an_expired_session_keeps_the_entry_and_says_so():
    """A 401 must read as "sign in again", not as the app crashing with the work gone."""
    final = AUTH_GATE.split("// Genuinely expired.", 1)[1]
    # Captured before showClerkSignIn() replaces the shell, or there is nothing left to capture.
    assert final.index("Solar91Drafts?.captureAll()") < final.index("showClerkSignIn(")
    assert "Your session expired" in final
    assert "still here" in final


def test_signing_out_clears_every_draft_even_if_the_draft_module_never_loaded():
    """drafts.js ships with three pages; sign-out has to clear up regardless of that."""
    assert "function s91ClearDrafts()" in AUTH_GATE
    assert 'key.indexOf("solar91.draft.")===0' in AUTH_GATE
    sign_out = AUTH_GATE.split("async function clerkSignOut(){", 1)[1].split("}", 1)[0]
    assert "s91ClearDrafts();" in sign_out


# ── Cause B: a menu row that quits the app ────────────────────────────────────────────────────

def test_close_portal_is_hidden_once_the_portal_is_installed():
    css = (ROOT / "assets/css/mobile-density.css").read_text(encoding="utf-8")
    assert "(display-mode: standalone)" in css
    rule = css.split("(display-mode: standalone)", 1)[1]
    assert '[data-user-action="close"]' in rule
    # display:none, not visibility/opacity: it must leave the tab order too.
    assert "display: none" in rule.split("}", 1)[0]


def test_the_close_row_still_exists_for_an_ordinary_browser_tab():
    page = (ROOT / "frontend/templates/index.html").read_text(encoding="utf-8")
    assert 'data-user-action="close"' in page


# ── Cause C: the decode that can get the webview killed ───────────────────────────────────────

def test_a_decoded_photo_is_released_even_when_encoding_throws():
    """drawImage throws on a canvas the device will not allocate; the bitmap must still go.

    This is the part of Cause C that is testable without a device. A real low-memory OOM is not
    reproduced here and is not claimed.
    """
    evidence = (JS / "photo-evidence.js").read_text(encoding="utf-8")
    guarded = evidence.split("return global.createImageBitmap(file).then(", 1)[1].split("}).catch(", 1)[0]
    assert "try {" in guarded and "image.close();" in guarded
    assert guarded.count("image.close();") == 2, "the normal path and the throw path both release it"


# ── Job 2: one control, both sources, everywhere ──────────────────────────────────────────────

SOURCE_CONTROL = """
  global.window = global;
  const handlers = {};
  global.document = {
    addEventListener: (name, fn) => { handlers[name] = fn; },
    querySelectorAll: () => [],
    createElement: () => ({ getContext: () => null })
  };
  require('fs');
  eval(require('fs').readFileSync('./assets/js/photo-evidence.js', 'utf8'));
  const html = global.Solar91PhotoEvidence.sourceControl(%s);
  console.log(JSON.stringify({ html, events: Object.keys(handlers).sort() }));
"""


@pytest.fixture(scope="module")
def washing_control() -> dict:
    """A ticket's evidence control: a camera option and a file option behind one button."""
    options = '{ label: "+ Add photo", describe: "evidence photos", ' \
              'accept: "image/jpeg,image/png,image/webp,application/pdf,.pdf", ' \
              'attrs: \'data-washing-photo-file data-phase="before"\' }'
    return json.loads(_node(SOURCE_CONTROL % options))


@pytest.fixture(scope="module")
def evidence_control() -> dict:
    """A before/after slot: a live photo only, so the menu collapses to a single button."""
    options = '{ label: "Take before photo", describe: "before photo", cameraOnly: true, ' \
              'attrs: \'data-washing-photo-file data-phase="before"\' }'
    return json.loads(_node(SOURCE_CONTROL % options))


def test_before_and_after_evidence_goes_straight_to_the_camera(evidence_control):
    """A cleaning record claims someone stood at the array; an existing file does not show that."""
    html = evidence_control["html"]
    assert html.count('type="file"') == 1
    assert 'capture="environment"' in html
    # No menu to step through, and no way to pick an old file or a PDF.
    assert "data-photo-source-toggle" not in html
    assert "Choose file" not in html
    assert "application/pdf" not in html


def test_the_washing_and_pm_before_after_controls_are_camera_only():
    calendar = (JS / "operations-calendar.js").read_text(encoding="utf-8")
    assert calendar.count("cameraOnly: true") == 2, "the saved slot and the unsaved draft row"
    # No upload control offers a PDF any more. Records that already hold one still display it,
    # which is why the viewer's own application/pdf handling stays.
    assert "accept:" not in calendar
    pm = (JS / "pm-tracking.js").read_text(encoding="utf-8")
    assert "inp.capture='environment';" in pm


def test_the_control_offers_a_camera_and_a_file(washing_control):
    html = washing_control["html"]
    assert html.count('type="file"') == 2
    assert "Take photo" in html and "Choose file" in html
    # One visible button; the inputs sit inside the menu it opens.
    assert html.count("data-photo-source-toggle") == 1


def test_only_the_camera_input_captures_and_only_the_file_input_takes_a_pdf(washing_control):
    """`capture` on an input that also accepts PDFs makes the PDF unselectable on some Androids."""
    camera, chooser = washing_control["html"].split("Choose file")[0], washing_control["html"].split("Take photo")[1]
    assert 'capture="environment"' in camera
    assert "application/pdf" not in camera
    assert "application/pdf" in chooser
    assert 'capture="environment"' not in chooser.split("Choose file", 1)[1]


def test_both_inputs_carry_the_callers_own_hooks(washing_control):
    """Both routes must land in the upload path the calling module already has."""
    assert washing_control["html"].count("data-washing-photo-file") == 2
    assert washing_control["html"].count('data-phase="before"') == 2


def test_the_menu_closes_on_escape_and_on_an_outside_click(washing_control):
    assert washing_control["events"] == ["change", "click", "keydown"]
    evidence = (JS / "photo-evidence.js").read_text(encoding="utf-8")
    assert 'event.key === "Escape"' in evidence
    assert "aria-expanded" in evidence


def test_every_photo_control_goes_through_the_shared_one():
    """No screen may keep its own input: that is how the two behaviours diverged in the first place."""
    for name in ("operations-calendar.js", "site-issues.js"):
        source = (JS / name).read_text(encoding="utf-8")
        assert 'capture="environment"' not in source, name + " still has a camera-only input"
        assert "Solar91PhotoEvidence.sourceControl(" in source, name


def test_the_control_meets_the_minimum_tap_target():
    css = (ROOT / "assets/css/mobile-density.css").read_text(encoding="utf-8")
    block = css.split(".ep-photo-source__toggle", 1)[1].split("}", 1)[0]
    assert "min-height: 44px" in block
    item = css.split(".ep-photo-source__item {", 1)[1].split("}", 1)[0]
    assert "min-height: 44px" in item
