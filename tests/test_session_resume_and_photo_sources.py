"""The PWA must not close itself, and must not take unsaved work with it when it does.

Two symptoms had the same look on a phone -- the app "closing" -- and three different causes:

* a 401 on save tore the shell down and discarded whatever was typed (auth-gate.js),
* a "Close portal" menu row one tap above "Log out" genuinely quits an installed app,
* a full-resolution decode of a camera photo can get the webview killed (photo-evidence.js).

The third is only partly testable here: the leak on the throw path is, the device OOM is not.

Also covered: photo evidence controls use the live camera without a gallery picker.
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
    """The OS freezes a backgrounded webview and the token-refresh timer stops with it.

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


def test_the_401_retry_waits_for_the_session_before_asking_for_a_fresh_token():
    """Straight after a resume the client is still re-establishing, so an immediate ask is wasted."""
    assert "function s91SessionReady(ms)" in AUTH_GATE
    # Bounded: a genuinely signed-out user must not be left waiting indefinitely.
    assert "const deadline=Date.now()+(ms||4000);" in AUTH_GATE
    retry = AUTH_GATE.split("// Expired-on-arrival token", 1)[1].split("if(res.status===401){", 2)[1]
    assert "await s91SessionReady(4000);" in retry
    assert "await s91AuthToken(true);" in retry


def test_an_expired_session_keeps_the_entry_and_says_so():
    """A 401 must read as "sign in again", not as the app crashing with the work gone."""
    final = AUTH_GATE.split("// Genuinely expired.", 1)[1]
    # Captured before s91ShowSignIn() replaces the shell, or there is nothing left to capture.
    assert final.index("Solar91Drafts?.captureAll()") < final.index("s91ShowSignIn(")
    assert "Your session expired" in final
    assert "still here" in final


def test_signing_out_clears_every_draft_even_if_the_draft_module_never_loaded():
    """drafts.js ships with three pages; sign-out has to clear up regardless of that."""
    assert "function s91ClearDrafts()" in AUTH_GATE
    assert 'key.indexOf("solar91.draft.")===0' in AUTH_GATE
    sign_out = AUTH_GATE.split("async function s91SignOut(){", 1)[1].split("}", 1)[0]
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
    """drawImage or encoding can fail on a low-memory device; the bitmap must still be released.

    This is the part of Cause C that is testable without a device. A real low-memory OOM is not
    reproduced here and is not claimed.
    """
    evidence = (JS / "photo-evidence.js").read_text(encoding="utf-8")
    compressor = evidence.split("function compressPhoto(file)", 1)[1].split("function emitProgress", 1)[0]
    assert "decoded.close();" in compressor
    assert "canvas.width = 0;" in compressor and "canvas.height = 0;" in compressor
    assert "imageOrientation: \"from-image\"" in evidence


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
    """Photo capture is explicitly camera-led, with no gallery picker fallback."""
    html = evidence_control["html"]
    assert 'data-photo-capture' in html
    assert 'type="file"' in html and 'hidden type="file"' in html
    assert 'capture="environment"' not in html
    assert "data-photo-source-toggle" not in html
    assert "Choose file" not in html and "Choose document" not in html
    assert "application/pdf" not in html


def test_the_washing_and_pm_before_after_controls_are_camera_only():
    calendar = (JS / "operations-calendar.js").read_text(encoding="utf-8")
    assert calendar.count("cameraOnly: true") == 2, "the saved slot and the unsaved draft row"
    # No upload control offers a PDF any more. Records that already hold one still display it,
    # which is why the viewer's own application/pdf handling stays.
    assert "accept:" not in calendar
    pm = (JS / "pm-tracking.js").read_text(encoding="utf-8")
    assert "Solar91PhotoEvidence.capture({" in pm
    # A checkpoint slot takes exactly one photo; only the general (non-checkpoint) capture
    # still asks for a batch.
    assert "minFiles:itemId?1:Math.max(1,3-saved)" in pm
    assert "inp.click()" not in pm


def test_the_control_offers_live_camera_and_separate_pdf_document_control(washing_control):
    html = washing_control["html"]
    assert html.count('type="file"') == 2
    assert "data-photo-capture" in html and "Choose document" in html
    assert "Choose file" not in html
    assert 'accept="application/pdf,.pdf"' in html
    assert 'capture="environment"' not in html


def test_camera_bridge_and_document_input_preserve_the_callers_existing_upload_hook(washing_control):
    """Only captured images or explicitly allowed documents reach the upload change handler."""
    camera, document = washing_control["html"].split("Choose document")
    assert 'data-washing-photo-file' in camera
    assert 'data-washing-photo-file' in document
    assert 'accept="image/jpeg,image/png,image/webp"' in camera
    assert 'accept="application/pdf,.pdf"' in document


def test_capture_and_document_controls_carry_the_callers_own_hooks(washing_control):
    """Both supported evidence types keep using the module's existing upload path."""
    assert washing_control["html"].count("data-washing-photo-file") == 2
    assert washing_control["html"].count('data-phase="before"') == 2


def test_camera_stream_cleanup_and_user_cancel_are_wired(washing_control):
    evidence = (JS / "photo-evidence.js").read_text(encoding="utf-8")
    assert "getUserMedia({" in evidence
    assert "facingMode: { ideal: \"environment\" }" in evidence
    assert "track.stop()" in evidence
    assert "data-camera-cancel" in evidence
    assert "visibilitychange" in evidence and "pagehide" in evidence


def test_camera_capture_review_and_confirm_use_existing_upload_input():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        executable = Path(playwright.chromium.executable_path)
        if not executable.is_file():
            pytest.skip("Chromium unavailable: run python -m playwright install chromium")
        browser = playwright.chromium.launch(executable_path=str(executable), args=["--no-sandbox"])
        try:
            page = browser.new_page()
            page.set_content('<main id="host"></main>')
            page.evaluate("""() => {
              Object.defineProperty(window, 'isSecureContext', {value: true});
              window.cameraStreams = [];
              Object.defineProperty(navigator, 'mediaDevices', {
                configurable: true, value: {getUserMedia: () => {
                  const track = {stopped: false, stop() { this.stopped = true; }};
                  const stream = new MediaStream();
                  stream.getTracks = () => [track];
                  cameraStreams.push({stream, track});
                  return Promise.resolve(stream);
                }}
              });
              HTMLMediaElement.prototype.play = () => Promise.resolve();
              Object.defineProperty(HTMLVideoElement.prototype, 'videoWidth', {get: () => 640});
              Object.defineProperty(HTMLVideoElement.prototype, 'videoHeight', {get: () => 480});
              HTMLCanvasElement.prototype.getContext = () => ({drawImage() {}});
              HTMLCanvasElement.prototype.toBlob = function (callback, type) {
                callback(new Blob(['captured'], {type}));
              };
              window.uploaded = [];
              window.handlePhotoChange = event => {
                if (event.target.name === 'evidence') {
                  uploaded = Array.from(event.target.files).map(file => ({name: file.name, type: file.type}));
                }
              };
            }""")
            page.add_script_tag(path=str(JS / "photo-evidence.js"))
            page.evaluate("""() => {
              const host = document.getElementById('host');
              host.innerHTML = Solar91PhotoEvidence.sourceControl({
                label: 'Add photos', multiple: true, maxFiles: 3, minFiles: 2,
                pendingKey: 'camera-test', attrs: 'name="evidence"'
              });
              host.addEventListener('change', handlePhotoChange);
            }""")

            page.get_by_role("button", name="Take Add photos with the camera").click()
            page.wait_for_function("cameraStreams.length === 1")
            page.get_by_role("button", name="Capture Photo").click()
            page.locator("[data-camera-current]").wait_for()
            assert page.locator("[data-camera-photos] img").count() == 0
            page.locator("[data-camera-retake-current]").click()
            page.wait_for_function("cameraStreams.length === 2")
            page.get_by_role("button", name="Capture Photo").click()
            page.locator("[data-camera-current]").wait_for()
            page.get_by_role("button", name="Use Photo").click()
            page.wait_for_function("document.querySelectorAll('[data-camera-photos] img').length === 1")
            assert page.get_by_text("Review each capture. Tap Remove to discard it before upload.").is_visible()
            page.wait_for_function("cameraStreams.length === 3")
            assert page.locator("[data-camera-confirm]").is_disabled()
            page.get_by_role("button", name="Capture Photo").click()
            page.locator("[data-camera-current]").wait_for()
            page.get_by_role("button", name="Use Photo").click()
            page.wait_for_function("document.querySelectorAll('[data-camera-photos] img').length === 2")
            page.wait_for_function("cameraStreams.length === 4")
            page.get_by_role("button", name="Capture Photo").click()
            page.locator("[data-camera-current]").wait_for()
            page.locator("[data-camera-cancel]").click()
            page.wait_for_function("!document.querySelector('.ep-camera-capture').open")
            assert page.evaluate("uploaded.length") == 0
            assert page.locator("[data-photo-pending] img").count() == 2

            page.get_by_role("button", name="Retake pending photo 2").click()
            page.wait_for_function("cameraStreams.length === 5")
            page.get_by_role("button", name="Capture Photo").click()
            page.locator("[data-camera-current]").wait_for()
            page.get_by_role("button", name="Use Photo").click()
            page.wait_for_function("cameraStreams.length === 6")
            page.get_by_role("button", name="Remove photo 1").click()
            page.wait_for_function("document.querySelectorAll('[data-camera-photos] img').length === 1")
            page.get_by_role("button", name="Capture Photo").click()
            page.locator("[data-camera-current]").wait_for()
            page.get_by_role("button", name="Use Photo").click()
            page.wait_for_function("document.querySelectorAll('[data-camera-photos] img').length === 2")
            assert page.get_by_role("button", name="Remove photo 1").is_visible()
            page.get_by_role("button", name="Confirm and Upload").click()
            page.wait_for_function("uploaded.length === 2")
            assert all(item["type"] == "image/jpeg" for item in page.evaluate("uploaded"))
            assert page.evaluate("cameraStreams.every(item => item.track.stopped)") is True
            assert page.get_by_text("Choose file").count() == 0
        finally:
            browser.close()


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
