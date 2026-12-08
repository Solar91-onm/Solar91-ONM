"""Browser regressions for the central Photo Gallery.

The pytest suite is otherwise static string assertions over the JS source, which cannot catch a
runtime error, an eager thumbnail fetch, a missing debounce or a grid that redraws itself. These
drive the real module in Chromium against a stubbed API.
"""
from pathlib import Path

from tests.test_site_issue_responsibility_dialog import chromium  # noqa: F401  (pytest fixture)

ROOT = Path(__file__).resolve().parents[1]

# One photo from each linked source; expiry is source-specific.
STUB = '''() => {
  window.Solar91PortalFormat = {
    escape: v => String(v ?? '').replaceAll('&','&amp;').replaceAll('<','&lt;')
                               .replaceAll('>','&gt;').replaceAll('"','&quot;')
  };
  window.requests = [];
  window.deleted = [];
  function photo(id, linkType, canDelete, extra) {
    return Object.assign({
      id: id, plant: 'Sunfield One', plantCode: 'SUN01', plantId: 'plant-1',
      linkType: linkType,
      thumbnailUrl: '/api/photos/' + id + '/image?size=thumb',
      originalUrl: '/api/photos/' + id + '/image?size=original',
      uploader: 'Cleaning Engineer', uploadedAt: '2026-12-01T06:30:00+00:00',
      reportDate: '2026-12-01', phase: 'before', slot: 1,
      width: 480, height: 360, canDelete: canDelete, contentType: 'image/webp',
      deleteAfterAt: null
    }, extra || {});
  }
  window.PAGE1 = [
    photo('ph-issue', 'issue', true,
          {sourceLabel: 'Site Issue', recordRef: 'ISS-1042', recordStatus: 'Open',
           deleteAfterAt: '2099-12-31T06:30:00+00:00'}),
    photo('ph-wash', 'washing', false,
          {sourceLabel: 'Module Cleaning', recordRef: 'Cycle 1', recordStatus: 'Confirmed',
           deleteAfterAt: '2099-12-16T06:30:00+00:00'}),
    photo('ph-pm', 'pm', true,
          {sourceLabel: 'Preventive Maintenance', recordRef: 'INV 1', recordStatus: 'Approved',
           pmEquipment: 'Inverter', pmEquipmentId: 'INV 1',
           checkpoint: 'Module cleanning robot inspection', pmDate: '2026-12-01',
           pmDateLabel: 'Inspection date',
           deleteAfterAt: '2099-12-31T06:30:00+00:00'})
  ];
  window.PAGE2 = [photo('ph-extra', 'washing', true,
          {sourceLabel: 'Module Cleaning', recordRef: 'Cycle 2', recordStatus: 'Pending'})];
  window.Solar91PortalAPI = {
    plants: async () => [{ id: 'plant-1', siteCode: 'SUN01', plantName: 'Sunfield One' }],
    request: async (url, options) => {
      window.requests.push(url);
      if ((options || {}).method === 'DELETE') { window.deleted.push(url); return { deleted: true }; }
      if (url.indexOf('/activity') !== -1) {
        return [{ id: 'a1', action: 'Deleted site issue photo', actor: 'Gallery Head',
                  at: '2026-12-01T06:30:00+00:00',
                  metadata: { plant_code: 'SUN01', report_date: '2026-12-01', photos: [{ id: 'ph-issue' }] } }];
      }
      const offset = Number((url.match(/offset=(\\d+)/) || [])[1] || 0);
      const source = (url.match(/source=([a-z]+)/) || [])[1] || 'all';
      let items = offset > 0 ? window.PAGE2 : window.PAGE1;
      if (source !== 'all') items = items.filter(p => p.linkType === source);
      return {
        items: items, total: offset > 0 ? 4 : (source === 'all' ? 4 : items.length),
        has_more: offset === 0 && source === 'all',
        next_offset: (offset === 0 && source === 'all') ? 3 : null,
        uploaders: ['Cleaning Engineer'], sources: ['issue', 'washing', 'pm'],
        retention_days: 30,
        retention_days_by_source: {washing: 15, issue: 30, pm: 30},
        retention_note: 'Module Cleaning photos are permanently deleted 15 days after upload; ' +
                        'Site Issue and PM photos are deleted after 30 days.'
      };
    }
  };
  window.watched = 0;
  window.Solar91PhotoEvidence = {
    watch: () => { window.watched += 1; },
    open: p => { window.opened = p.id; }
  };
}'''


def _open(chromium, viewport=None):
    page = chromium.new_page(viewport=viewport or {'width': 1280, 'height': 900})
    page.set_default_timeout(5000)
    page.set_content('<main id="host"></main>')
    page.add_style_tag(path=str(ROOT / 'assets/css/tokens.css'))
    page.add_style_tag(path=str(ROOT / 'assets/css/photo-gallery.css'))
    page.evaluate(STUB)
    page.add_script_tag(path=str(ROOT / 'assets/js/photo-gallery.js'))
    page.evaluate("Solar91PhotoGallery.show(document.getElementById('host'))")
    page.locator('[data-gallery-tile="ph-issue"]').wait_for()
    return page


def test_gallery_shows_all_three_sources_with_their_own_record_reference(chromium):
    page = _open(chromium)
    try:
        assert page.locator('[data-gallery-tile]').count() == 3
        # The source badge is uppercased by CSS, so compare case-insensitively.
        issue = page.locator('[data-gallery-tile="ph-issue"]').inner_text().upper()
        assert 'SITE ISSUE' in issue and 'ISS-1042' in issue and 'OPEN' in issue
        wash = page.locator('[data-gallery-tile="ph-wash"]').inner_text().upper()
        assert 'MODULE CLEANING' in wash and 'CYCLE 1' in wash and 'CONFIRMED' in wash
        assert 'BEFORE' in wash and 'CLEANING DATE:' in wash
        pm = page.locator('[data-gallery-tile="ph-pm"]').inner_text().upper()
        assert 'PREVENTIVE MAINTENANCE' in pm and 'INV 1' in pm and 'APPROVED' in pm
        assert 'BEFORE' in pm and 'CHECKPOINT: MODULE CLEANNING ROBOT INSPECTION' in pm
        assert 'EQUIPMENT: INVERTER' in pm and 'INSPECTION DATE' in pm
        assert 'Showing 3 of 4 photographs' in page.locator('[data-gallery-subtitle]').inner_text()
    finally:
        page.close()


def test_linked_sources_advertise_their_own_deletion_countdown(chromium):
    page = _open(chromium)
    try:
        assert page.locator('[data-gallery-tile="ph-wash"] .ep-gallery__retention-chip').count() == 1
        assert page.locator('[data-gallery-tile="ph-issue"] .ep-gallery__retention-chip').count() == 1
        assert page.locator('[data-gallery-tile="ph-pm"] .ep-gallery__retention-chip').count() == 1
        assert '15 days after upload' in page.locator('[data-gallery-retention]').inner_text()
        assert '30 days' in page.locator('[data-gallery-retention]').inner_text()
    finally:
        page.close()


def test_the_source_filter_narrows_the_view_and_is_sent_to_the_api(chromium):
    page = _open(chromium)
    try:
        page.locator('[data-gallery-filter="source"]').select_option('pm')
        page.wait_for_function('requests[requests.length-1].indexOf("source=pm") !== -1')
        page.wait_for_function("document.querySelectorAll('[data-gallery-tile]').length === 1")
        assert page.locator('[data-gallery-tile="ph-pm"]').count() == 1
        assert 'offset=0' in page.evaluate('requests[requests.length-1]')
        page.locator('[data-gallery-clear]').click()
        page.wait_for_function('requests[requests.length-1].indexOf("source=all") !== -1')
        page.wait_for_function("document.querySelectorAll('[data-gallery-tile]').length === 3")
    finally:
        page.close()


def test_gallery_renders_tiles_thumbnail_first_without_fetching_any_image(chromium):
    page = _open(chromium)
    try:
        # Thumbnail-first: the <img> carries only data-photo-src, so nothing is fetched until the
        # shared IntersectionObserver loader decides to. An eager src here would be a regression.
        image = page.locator('[data-gallery-tile="ph-issue"] img')
        assert image.get_attribute('src') is None
        assert image.get_attribute('data-photo-src') == '/api/photos/ph-issue/image?size=thumb'
        assert image.get_attribute('width') == '480' and image.get_attribute('height') == '360'
        assert page.evaluate('watched') >= 1
        # Only the photos the API marked deletable offer a delete control.
        assert page.locator('[data-gallery-tile="ph-issue"] [data-gallery-delete]').count() == 1
        assert page.locator('[data-gallery-tile="ph-pm"] [data-gallery-delete]').count() == 1
        assert page.locator('[data-gallery-tile="ph-wash"] [data-gallery-delete]').count() == 0
        assert page.evaluate('requests.length') == 1
    finally:
        page.close()


def test_text_search_is_debounced_into_one_request_and_carries_the_term(chromium):
    page = _open(chromium)
    try:
        before = page.evaluate('requests.length')
        page.locator('[data-gallery-search]').click()
        page.keyboard.type('inverter', delay=10)       # eight input events
        page.wait_for_function('requests.length > %d' % before)
        page.wait_for_timeout(400)                     # let any extra debounce fire
        assert page.evaluate('requests.length') == before + 1, page.evaluate('requests')
        assert 'q=inverter' in page.evaluate('requests[requests.length-1]')
        # Typing must not rebuild the filter shell, or focus would be lost mid-word.
        assert page.evaluate("document.activeElement.hasAttribute('data-gallery-search')")
    finally:
        page.close()


def test_filters_and_clear_view_reset_the_query(chromium):
    page = _open(chromium)
    try:
        page.locator('[data-gallery-filter="phase"]').select_option('before')
        page.wait_for_function('requests[requests.length-1].indexOf("phase=before") !== -1')
        page.locator('[data-gallery-filter="reviewStatus"]').select_option('Pending')
        page.wait_for_function('requests[requests.length-1].indexOf("review_status=Pending") !== -1')
        assert 'offset=0' in page.evaluate('requests[requests.length-1]')
        clear = page.locator('[data-gallery-clear]')
        assert clear.is_visible()
        clear.click()
        page.wait_for_function('requests[requests.length-1].indexOf("phase=all") !== -1')
        assert 'review_status=all' in page.evaluate('requests[requests.length-1]')
        assert page.locator('[data-gallery-filter="phase"]').input_value() == 'all'
        assert not clear.is_visible()
    finally:
        page.close()


def test_load_more_appends_without_discarding_already_rendered_tiles(chromium):
    page = _open(chromium)
    try:
        page.evaluate("document.querySelector('[data-gallery-tile=\"ph-issue\"]').dataset.keepme = 'yes'")
        page.locator('[data-gallery-more]').click()
        page.locator('[data-gallery-tile="ph-extra"]').wait_for()
        assert page.locator('[data-gallery-tile]').count() == 4
        # The original node survived, so its decoded thumbnail was not thrown away and refetched.
        assert page.get_attribute('[data-gallery-tile="ph-issue"]', 'data-keepme') == 'yes'
        assert 'offset=3' in page.evaluate('requests[requests.length-1]')
        assert 'Showing 4 of 4' in page.locator('[data-gallery-subtitle]').inner_text()
        assert not page.locator('[data-gallery-more]').is_visible()
    finally:
        page.close()


def test_opening_a_tile_hands_the_photo_to_the_shared_viewer(chromium):
    page = _open(chromium)
    try:
        page.locator('[data-gallery-tile="ph-wash"] [data-gallery-open]').click()
        assert page.evaluate('opened') == 'ph-wash'
    finally:
        page.close()


def test_delete_removes_only_that_tile_and_keeps_the_rest_rendered(chromium):
    page = _open(chromium)
    try:
        page.evaluate("window.confirm = () => true")
        page.locator('[data-gallery-tile="ph-pm"] [data-gallery-delete]').click()
        page.wait_for_function("document.querySelectorAll('[data-gallery-tile]').length === 2")
        assert page.evaluate('deleted') == ['/api/photos/gallery/ph-pm']
        assert page.locator('[data-gallery-tile="ph-issue"]').count() == 1
        assert page.locator('[data-gallery-tile="ph-wash"]').count() == 1
        assert 'Photograph deleted.' in page.locator('[data-gallery-message]').inner_text()
    finally:
        page.close()


def test_a_cancelled_confirm_deletes_nothing(chromium):
    page = _open(chromium)
    try:
        page.evaluate("window.confirm = () => false")
        page.locator('[data-gallery-tile="ph-issue"] [data-gallery-delete]').click()
        page.wait_for_timeout(200)
        assert page.evaluate('deleted') == []
        assert page.locator('[data-gallery-tile]').count() == 3
    finally:
        page.close()


def test_upload_history_loads_on_demand_only(chromium):
    page = _open(chromium)
    try:
        assert not page.locator('[data-gallery-activity]').is_visible()
        assert page.evaluate("requests.filter(u => u.indexOf('/activity') !== -1).length") == 0
        page.locator('[data-gallery-activity-toggle]').click()
        page.locator('.ep-gallery__activity-row').first.wait_for()
        row = page.locator('.ep-gallery__activity-row').first.inner_text()
        assert 'Deleted site issue photo' in row and 'SUN01' in row
        assert page.locator('[data-gallery-activity-toggle]').get_attribute('aria-expanded') == 'true'
    finally:
        page.close()


def test_a_denied_role_sees_the_reason_instead_of_an_empty_grid(chromium):
    page = chromium.new_page(viewport={'width': 1280, 'height': 900})
    page.set_default_timeout(5000)
    try:
        page.set_content('<main id="host"></main>')
        page.evaluate(STUB)
        page.evaluate('''() => {
          window.Solar91PortalAPI.request = async () => {
            const error = new Error('The Photo Gallery is not available for this account');
            error.status = 403;
            throw error;
          };
        }''')
        page.add_script_tag(path=str(ROOT / 'assets/js/photo-gallery.js'))
        page.evaluate("Solar91PhotoGallery.show(document.getElementById('host'))")
        message = page.locator('[data-gallery-message]')
        message.wait_for()
        assert 'not available for this account' in message.inner_text()
        assert page.locator('[data-gallery-tile]').count() == 0
    finally:
        page.close()


def test_the_gallery_fits_a_phone_without_horizontal_overflow(chromium):
    page = _open(chromium, viewport={'width': 390, 'height': 844})
    try:
        overflow = page.evaluate(
            "document.documentElement.scrollWidth - document.documentElement.clientWidth")
        assert overflow <= 1, 'the gallery overflows a 390px viewport by %spx' % overflow
        # Touch targets stay usable on a phone.
        box = page.locator('[data-gallery-tile="ph-issue"] [data-gallery-delete]').bounding_box()
        assert box['height'] >= 32, box
    finally:
        page.close()
