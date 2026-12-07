"""The reviewer's wait: a record's thumbnails must cost one request, not one per photo.

A static assertion over the source cannot tell whether the images that appear together are
actually asked for together, so this drives the real module in Chromium against a stubbed fetch.
"""
from pathlib import Path

from tests.test_site_issue_responsibility_dialog import chromium  # noqa: F401  (pytest fixture)

ROOT = Path(__file__).resolve().parents[1]

IDS = ["0e9b1a4c-1111-4a2b-8c3d-00000000000%d" % n for n in range(8)]

STUB = """(ids) => {
  window.s91AuthToken = async () => 'token';
  window.calls = [];
  window.failBatch = false;
  const pixel = 'UklGRhIAAABXRUJQVlA4TAYAAAAvAAAAAAfQ//73v/+BiOh/AAA=';
  window.fetch = async (url) => {
    window.calls.push(url);
    if (url.startsWith('/api/photos/thumbnails')) {
      if (window.failBatch) return {ok: false, status: 500, json: async () => ({})};
      const asked = decodeURIComponent(url.split('ids=')[1]).split(',');
      return {ok: true, status: 200, json: async () => ({
        items: asked.map(id => ({id, contentType: 'image/webp', data: pixel}))
      })};
    }
    return {ok: true, status: 200, blob: async () => new Blob([Uint8Array.from(atob(pixel),
      c => c.charCodeAt(0))], {type: 'image/webp'})};
  };
  const host = document.getElementById('host');
  host.innerHTML = ids.map(id =>
    '<img data-photo-src="/api/photos/' + id + '/image?size=thumb" alt="evidence" />').join('');
}"""


def _page(chromium):
    page = chromium.new_page(viewport={"width": 420, "height": 900})
    page.set_default_timeout(5000)
    page.set_content('<main id="host"></main>')
    page.evaluate(STUB, IDS)
    page.add_script_tag(path=str(ROOT / "assets" / "js" / "photo-evidence.js"))
    return page


def test_a_records_thumbnails_are_fetched_in_one_call(chromium):
    page = _page(chromium)
    try:
        page.evaluate("Solar91PhotoEvidence.watch(document.getElementById('host'))")
        page.wait_for_function("document.querySelectorAll('img[data-photo-loaded]').length===8")
        calls = page.evaluate("window.calls")
        assert len(calls) == 1, f"eight photos, one request: {calls}"
        assert calls[0].startswith("/api/photos/thumbnails?ids=")
        for photo_id in IDS:
            assert photo_id in calls[0]
        assert page.evaluate(
            "Array.from(document.images).every(i=>i.src.startsWith('data:image/webp;base64,'))"
        )
    finally:
        page.close()


def test_a_failed_batch_falls_back_to_one_request_per_photo(chromium):
    page = _page(chromium)
    try:
        page.evaluate("window.failBatch = true")
        page.evaluate("Solar91PhotoEvidence.watch(document.getElementById('host'))")
        page.wait_for_function("document.querySelectorAll('img[data-photo-loaded]').length===8")
        calls = page.evaluate("window.calls")
        assert calls[0].startswith("/api/photos/thumbnails?ids=")
        singles = [url for url in calls if url.endswith("/image?size=thumb")]
        assert len(singles) == 8, "a failed batch still shows every photo"
    finally:
        page.close()


def test_a_url_the_batch_cannot_serve_still_loads_on_its_own(chromium):
    page = _page(chromium)
    try:
        page.evaluate("""() => {
          document.getElementById('host').innerHTML =
            '<img data-photo-src="/api/photos/legacy-id/image?size=thumb" alt="evidence" />';
        }""")
        page.evaluate("Solar91PhotoEvidence.watch(document.getElementById('host'))")
        page.wait_for_function("document.querySelectorAll('img[data-photo-loaded]').length===1")
        assert page.evaluate("window.calls") == ["/api/photos/legacy-id/image?size=thumb"]
    finally:
        page.close()
