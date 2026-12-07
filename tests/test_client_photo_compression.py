import base64
import io
from pathlib import Path

import pytest
from PIL import Image
from playwright.sync_api import sync_playwright


ROOT = Path(__file__).resolve().parents[1]
PHOTO_HELPER = ROOT / "assets" / "js" / "photo-evidence.js"


@pytest.fixture(scope="module")
def chromium():
    with sync_playwright() as playwright:
        executable = Path(playwright.chromium.executable_path)
        if not executable.is_file():
            pytest.skip("Chromium unavailable: run python -m playwright install chromium")
        browser = playwright.chromium.launch(
            executable_path=str(executable),
            args=["--no-sandbox"],
        )
        try:
            yield browser
        finally:
            browser.close()


def _page(browser, mobile=False):
    page = browser.new_page(
        viewport={"width": 390, "height": 844} if mobile else {"width": 1280, "height": 900},
        is_mobile=mobile,
        device_scale_factor=2 if mobile else 1,
    )
    page.set_content("<main></main>")
    page.add_script_tag(path=str(PHOTO_HELPER))
    return page


def _jpeg_with_orientation():
    image = Image.new("RGB", (800, 400), "orange")
    exif = Image.Exif()
    exif[274] = 6
    result = io.BytesIO()
    image.save(result, "JPEG", exif=exif)
    return base64.b64encode(result.getvalue()).decode("ascii")


def test_upload_compresses_multiple_photos_and_reports_progress(chromium):
    page = _page(chromium)
    try:
        result = page.evaluate("""async () => {
          async function makePhoto(width, height, name) {
            const canvas = document.createElement('canvas');
            canvas.width = width;
            canvas.height = height;
            const context = canvas.getContext('2d');
            const gradient = context.createLinearGradient(0, 0, width, height);
            gradient.addColorStop(0, '#173f72');
            gradient.addColorStop(1, '#e8b44a');
            context.fillStyle = gradient;
            context.fillRect(0, 0, width, height);
            const blob = await new Promise(resolve => canvas.toBlob(resolve, 'image/jpeg', 0.92));
            return new File([blob], name, {type: 'image/jpeg'});
          }
          const progress = [];
          const received = [];
          window.Solar91PortalAPI = {
            request: async (url, options) => {
              const files = options.body.getAll('files');
              for (const file of files) {
                const bitmap = await createImageBitmap(file);
                received.push({
                  type: file.type,
                  name: file.name,
                  size: file.size,
                  width: bitmap.width,
                  height: bitmap.height
                });
                bitmap.close();
              }
              return {persisted: true};
            }
          };
          await Solar91PhotoEvidence.upload({
            plantId: 'plant-1', category: 'issue', linkType: 'issue', linkId: 'ISS-1',
            files: [
              await makePhoto(3200, 1600, 'wide-camera.jpg'),
              await makePhoto(640, 480, 'small-camera.jpg')
            ],
            onProgress: item => progress.push(item)
          });
          return {received, progress};
        }""")
        assert [item["type"] for item in result["received"]] == ["image/webp", "image/webp"]
        assert [item["name"] for item in result["received"]] == ["wide-camera.webp", "small-camera.webp"]
        assert result["received"][0]["width"] == 1600
        assert result["received"][0]["height"] == 800
        assert result["received"][1]["width"] == 640
        assert result["received"][1]["height"] == 480
        assert result["progress"][0]["stage"] == "compressing"
        assert result["progress"][-2]["stage"] == "uploading"
        assert result["progress"][-1]["stage"] == "complete"
    finally:
        page.close()


def test_exif_orientation_is_applied_in_mobile_browser_context(chromium):
    page = _page(chromium, mobile=True)
    try:
        result = page.evaluate("""async encoded => {
          const bytes = Uint8Array.from(atob(encoded), character => character.charCodeAt(0));
          const source = new File([bytes], 'rotated.jpg', {type: 'image/jpeg'});
          const prepared = await Solar91PhotoEvidence.prepare([source]);
          const bitmap = await createImageBitmap(prepared[0].blob);
          const dimensions = {width: bitmap.width, height: bitmap.height, type: prepared[0].blob.type};
          bitmap.close();
          return dimensions;
        }""", _jpeg_with_orientation())
        assert result == {"width": 400, "height": 800, "type": "image/webp"}
    finally:
        page.close()


def test_pdf_evidence_remains_unchanged(chromium):
    page = _page(chromium)
    try:
        result = page.evaluate("""async () => {
          const source = new File(['existing PDF evidence'], 'manual.pdf', {type: 'application/pdf'});
          const prepared = await Solar91PhotoEvidence.prepare([source]);
          return {
            sameFile: prepared[0].blob === source,
            name: prepared[0].name,
            type: prepared[0].blob.type
          };
        }""")
        assert result == {"sameFile": True, "name": "manual.pdf", "type": "application/pdf"}
    finally:
        page.close()


def test_webp_encoding_falls_back_to_jpeg(chromium):
    page = _page(chromium)
    try:
        result = page.evaluate("""async () => {
          const sourceCanvas = document.createElement('canvas');
          sourceCanvas.width = 64;
          sourceCanvas.height = 48;
          sourceCanvas.getContext('2d').fillRect(0, 0, 64, 48);
          const sourceBlob = await new Promise(resolve => sourceCanvas.toBlob(resolve, 'image/jpeg'));
          const source = new File([sourceBlob], 'evidence.png', {type: 'image/jpeg'});
          const nativeToBlob = HTMLCanvasElement.prototype.toBlob;
          HTMLCanvasElement.prototype.toBlob = function (callback, type, quality) {
            if (type === 'image/webp') {
              callback(new Blob(['unsupported'], {type: 'image/png'}));
              return;
            }
            nativeToBlob.call(this, callback, type, quality);
          };
          try {
            const prepared = await Solar91PhotoEvidence.prepare([source]);
            return {type: prepared[0].blob.type, name: prepared[0].name};
          } finally {
            HTMLCanvasElement.prototype.toBlob = nativeToBlob;
          }
        }""")
        assert result == {"type": "image/jpeg", "name": "evidence.jpg"}
    finally:
        page.close()


def _ladder_result(chromium, oversized_encodes):
    """Run the compressor with the first `oversized_encodes` WebP encodes forced over the 300 KB target."""
    page = _page(chromium)
    try:
        return page.evaluate("""async oversized => {
          const sourceCanvas = document.createElement('canvas');
          sourceCanvas.width = 64;
          sourceCanvas.height = 48;
          const sourceBlob = await new Promise(resolve => sourceCanvas.toBlob(resolve, 'image/jpeg'));
          const source = new File([sourceBlob], 'evidence.jpg', {type: 'image/jpeg'});
          const nativeToBlob = HTMLCanvasElement.prototype.toBlob;
          const qualities = [];
          HTMLCanvasElement.prototype.toBlob = function (callback, type, quality) {
            if (type === 'image/webp') {
              qualities.push(quality);
              if (qualities.length <= oversized) {
                // each forced encode is smaller than the last, so "keep the smallest" is also exercised
                callback(new Blob([new Uint8Array((900 - 100 * qualities.length) * 1024)], {type: 'image/webp'}));
                return;
              }
            }
            nativeToBlob.call(this, callback, type, quality);
          };
          try {
            const prepared = await Solar91PhotoEvidence.prepare([source]);
            return {qualities, type: prepared[0].blob.type, size: prepared[0].blob.size};
          } finally {
            HTMLCanvasElement.prototype.toBlob = nativeToBlob;
          }
        }""", oversized_encodes)
    finally:
        page.close()


def test_photo_over_target_steps_down_the_quality_ladder_until_it_fits(chromium):
    result = _ladder_result(chromium, 1)
    assert result["qualities"] == [0.8, 0.62], "one step is enough once the photo fits the target"
    assert result["type"] == "image/webp"
    assert result["size"] < 300 * 1024


def test_photo_still_over_target_walks_to_the_floor_quality(chromium):
    result = _ladder_result(chromium, 2)
    assert result["qualities"] == [0.8, 0.62, 0.5], "the ladder ends at the floor, it does not loop"
    assert result["type"] == "image/webp"
    assert result["size"] < 300 * 1024


def test_photo_that_will_not_fit_the_target_uploads_the_smallest_encode(chromium):
    # Every encode forced over the target: the smallest of them is uploaded, never the original.
    result = _ladder_result(chromium, 3)
    assert result["qualities"] == [0.8, 0.62, 0.5]
    assert result["type"] == "image/webp"
    assert result["size"] == 600 * 1024, "the third and smallest forced encode wins"


def test_compression_failure_is_visible_and_never_uploads_original(chromium):
    page = _page(chromium)
    try:
        result = page.evaluate("""async () => {
          const sourceCanvas = document.createElement('canvas');
          sourceCanvas.width = 64;
          sourceCanvas.height = 48;
          const sourceBlob = await new Promise(resolve => sourceCanvas.toBlob(resolve, 'image/jpeg'));
          const source = new File([sourceBlob], 'required.jpg', {type: 'image/jpeg'});
          let requests = 0;
          window.Solar91PortalAPI = {request: () => { requests++; return Promise.resolve({}); }};
          const nativeToBlob = HTMLCanvasElement.prototype.toBlob;
          HTMLCanvasElement.prototype.toBlob = callback => callback(null);
          try {
            const message = await Solar91PhotoEvidence.upload({
              plantId: 'plant-1', category: 'pm', linkType: 'pm', linkId: 'PM-1',
              files: [source]
            }).then(() => '', error => error.message);
            return {message, requests};
          } finally {
            HTMLCanvasElement.prototype.toBlob = nativeToBlob;
          }
        }""")
        assert "could not be compressed" in result["message"]
        assert result["requests"] == 0
    finally:
        page.close()
