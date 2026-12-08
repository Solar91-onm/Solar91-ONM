"""The reviewer's wait: a record's thumbnails must cost one request, not one per photo, and the
pictures themselves must come from Storage rather than through the application.

A static assertion over the source cannot tell whether the images that appear together are
actually asked for together, or whether an expired URL recovers, so this drives the real module
in Chromium against a stubbed fetch and a stubbed Storage host.
"""
import base64
from pathlib import Path

from tests.test_site_issue_responsibility_dialog import chromium  # noqa: F401  (pytest fixture)

ROOT = Path(__file__).resolve().parents[1]

IDS = ["0e9b1a4c-1111-4a2b-8c3d-00000000000%d" % n for n in range(8)]
PIXEL = base64.b64decode("UklGRhIAAABXRUJQVlA4TAYAAAAvAAAAAAfQ//73v/+BiOh/AAA=")
SIGNED = "https://storage.test/storage/v1/object/sign/evidence/"

STUB = """(ids) => {
  window.s91AuthToken = async () => 'token';
  window.calls = [];
  window.failBatch = false;
  window.signature = 0;
  const pixel = 'UklGRhIAAABXRUJQVlA4TAYAAAAvAAAAAAfQ//73v/+BiOh/AAA=';
  window.fetch = async (url) => {
    window.calls.push(url);
    if (url.startsWith('/api/photos/thumbnails')) {
      if (window.failBatch) return {ok: false, status: 500, json: async () => ({})};
      const asked = decodeURIComponent(url.split('ids=')[1]).split(',');
      // Each answer signs afresh, as the server does, so a test can refuse one round of URLs.
      const token = 'sig' + (++window.signature);
      return {ok: true, status: 200, json: async () => ({
        expiresIn: 3600,
        items: asked.map(id => ({
          id,
          url: 'https://storage.test/storage/v1/object/sign/evidence/' + id + '.webp?token=' + token
        }))
      })};
    }
    return {ok: true, status: 200, blob: async () => new Blob([Uint8Array.from(atob(pixel),
      c => c.charCodeAt(0))], {type: 'image/webp'})};
  };
  const host = document.getElementById('host');
  host.innerHTML = ids.map(id =>
    '<img data-photo-src="/api/photos/' + id + '/image?size=thumb" alt="evidence" />').join('');
}"""


def _page(chromium, storage=None):
    page = chromium.new_page(viewport={"width": 420, "height": 900})
    page.set_default_timeout(5000)
    page.route("**/object/sign/**", storage or (lambda route: route.fulfill(
        status=200, content_type="image/webp", body=PIXEL)))
    page.set_content('<main id="host"></main>')
    page.evaluate(STUB, IDS)
    page.add_script_tag(path=str(ROOT / "assets" / "js" / "photo-evidence.js"))
    return page


def test_a_records_thumbnails_are_fetched_in_one_call(chromium):
    reads = []
    page = _page(chromium, storage=lambda route: (
        reads.append(dict(route.request.headers)),
        route.fulfill(status=200, content_type="image/webp", body=PIXEL)))
    try:
        page.evaluate("Solar91PhotoEvidence.watch(document.getElementById('host'))")
        page.wait_for_function("document.querySelectorAll('img[data-photo-loaded]').length===8")
        calls = page.evaluate("window.calls")
        assert len(calls) == 1, f"eight photos, one request: {calls}"
        assert calls[0].startswith("/api/photos/thumbnails?ids=")
        for photo_id in IDS:
            assert photo_id in calls[0]
        # The pictures are read from Storage, not rebuilt from base64 in the page.
        assert page.evaluate(
            "Array.from(document.images).every(i=>i.src.startsWith('%s'))" % SIGNED)
        assert page.evaluate("Array.from(document.images).every(i=>!i.src.startsWith('data:'))")
        page.wait_for_function("Array.from(document.images).every(i=>i.naturalWidth>0)")
        # The signed URL is the whole credential: the browser sends no key of ours with it.
        assert len(reads) == 8
        assert all("authorization" not in headers and "apikey" not in headers for headers in reads)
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


def test_an_expired_url_is_asked_for_once_more_and_then_recovers(chromium):
    """A signed URL can expire while a reviewer reads. One fresh batch fixes every photo."""
    def storage(route):
        # Every URL the first answer signed is refused, as an expired signature would be.
        if "token=sig1" in route.request.url:
            route.fulfill(status=403, content_type="text/plain", body="expired")
            return
        route.fulfill(status=200, content_type="image/webp", body=PIXEL)

    page = _page(chromium, storage=storage)
    try:
        page.evaluate("Solar91PhotoEvidence.watch(document.getElementById('host'))")
        page.wait_for_function("Array.from(document.images).every(i=>i.naturalWidth>0)")
        calls = page.evaluate("window.calls")
        assert len(calls) == 2, f"one re-request for the batch, not one per photo: {calls}"
        assert all(url.startswith("/api/photos/thumbnails?ids=") for url in calls)
        for photo_id in IDS:
            assert photo_id in calls[1], "the re-request covers every photo that failed"
        assert page.evaluate(
            "Array.from(document.images).every(i=>i.alt==='evidence')"), "no error state was shown"
    finally:
        page.close()


def test_a_url_storage_keeps_refusing_ends_in_the_error_state_not_a_loop(chromium):
    page = _page(chromium, storage=lambda route: route.fulfill(
        status=403, content_type="text/plain", body="refused"))
    try:
        page.evaluate("Solar91PhotoEvidence.watch(document.getElementById('host'))")
        page.wait_for_function(
            "Array.from(document.images).every(i=>i.alt==='Photo preview unavailable')")
        calls = page.evaluate("window.calls")
        assert len(calls) == 2, f"asked once more, and only once: {calls}"
        assert page.evaluate("document.querySelectorAll('img[data-photo-loaded]').length") == 0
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
