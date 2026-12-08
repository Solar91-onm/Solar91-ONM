"""A site engineer who refuses, or mis-taps, the camera prompt must not be stuck.

The browser raises the permission prompt only on a fresh getUserMedia call, so a dialog that
reports the refusal and offers no button leaves the only camera path in the portal closed --
photo gallery selection is deliberately not offered. One control asks again; when the device
has remembered the refusal, asking cannot work and the dialog says where to turn it back on.
"""
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
JS = ROOT / "assets" / "js"

SETUP = """(permissionState) => {
  Object.defineProperty(window, 'isSecureContext', {value: true});
  window.asks = 0;
  window.allow = false;
  Object.defineProperty(navigator, 'mediaDevices', {
    configurable: true, value: {getUserMedia: () => {
      window.asks += 1;
      if (!window.allow) {
        const error = new Error('denied');
        error.name = 'NotAllowedError';
        return Promise.reject(error);
      }
      const track = {stop() {}};
      const stream = new MediaStream();
      stream.getTracks = () => [track];
      return Promise.resolve(stream);
    }}
  });
  if (permissionState) {
    Object.defineProperty(navigator, 'permissions', {
      configurable: true,
      value: {query: () => Promise.resolve({state: permissionState})}
    });
  }
  HTMLMediaElement.prototype.play = () => Promise.resolve();
  Object.defineProperty(HTMLVideoElement.prototype, 'videoWidth', {get: () => 640});
  Object.defineProperty(HTMLVideoElement.prototype, 'videoHeight', {get: () => 480});
  HTMLCanvasElement.prototype.getContext = () => ({drawImage() {}});
  HTMLCanvasElement.prototype.toBlob = function (callback, type) {
    callback(new Blob(['captured'], {type}));
  };
}"""

MOUNT = """() => {
  const host = document.getElementById('host');
  host.innerHTML = Solar91PhotoEvidence.sourceControl({
    label: 'Add photos', multiple: false, maxFiles: 1, minFiles: 1,
    pendingKey: 'permission-test', attrs: 'name="evidence"'
  });
}"""


def _page(browser, permission_state=None):
    page = browser.new_page()
    page.set_default_timeout(5000)
    page.set_content('<main id="host"></main>')
    page.evaluate(SETUP, permission_state)
    page.add_script_tag(path=str(JS / "photo-evidence.js"))
    page.evaluate(MOUNT)
    page.get_by_role("button", name="Take Add photos with the camera").click()
    page.wait_for_function("window.asks === 1")
    return page


@pytest.fixture
def browser():
    from playwright.sync_api import sync_playwright
    with sync_playwright() as playwright:
        executable = Path(playwright.chromium.executable_path)
        if not executable.is_file():
            pytest.skip("Chromium unavailable: run python -m playwright install chromium")
        launched = playwright.chromium.launch(executable_path=str(executable), args=["--no-sandbox"])
        try:
            yield launched
        finally:
            launched.close()


def test_a_refused_camera_offers_a_way_to_ask_again(browser):
    page = _page(browser)
    try:
        allow = page.locator("[data-camera-allow]")
        allow.wait_for(state="visible")
        assert "Allow camera" in allow.inner_text()
        # Capture is useless without a stream, so it stays out of the way.
        assert page.locator("[data-camera-capture]").is_disabled()
        # Asking again is what raises the prompt a second time.
        page.evaluate("window.allow = true")
        allow.click()
        page.wait_for_function("window.asks === 2")
        page.wait_for_selector("[data-camera-allow]", state="hidden")
        assert page.locator("[data-camera-capture]").is_enabled()
        # And the engineer can get on with the job.
        page.get_by_role("button", name="Capture Photo").click()
        page.locator("[data-camera-current]").wait_for()
    finally:
        page.close()


def test_a_remembered_refusal_is_told_where_to_turn_the_camera_back_on(browser):
    """"Try again" cannot work once the device has stored the refusal, so do not say it alone."""
    page = _page(browser, permission_state="denied")
    try:
        status = page.locator("[data-camera-status]")
        page.wait_for_function(
            "document.querySelector('[data-camera-status]').textContent.includes('blocked')")
        text = status.inner_text()
        assert "Camera blocked for this app" in text
        assert "settings" in text.lower()
        assert "Photo gallery selection is not offered." in text
        # The control stays, because turning the permission on is done outside the page.
        assert page.locator("[data-camera-allow]").is_visible()
    finally:
        page.close()


def test_a_first_refusal_that_was_not_remembered_just_asks_again(browser):
    page = _page(browser, permission_state="prompt")
    try:
        page.wait_for_function(
            "document.querySelector('[data-camera-status]').textContent.includes('Camera unavailable')")
        text = page.locator("[data-camera-status]").inner_text()
        assert "Allow camera" in text and "blocked for this app" not in text
    finally:
        page.close()
