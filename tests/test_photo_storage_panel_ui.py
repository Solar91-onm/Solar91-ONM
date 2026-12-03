"""The Photo storage panel in the browser: what it shows, and what it refuses to do.

The panel is the screen an O&M Head uses instead of opening Supabase, often on a phone. The
behaviour worth pinning down is the guard rail: "Delete permanently" stays locked until the
person types back the count from the dry run they just ran, and any filter change throws that
measurement away so a stale screen cannot authorise a larger deletion than was seen.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from tests.test_site_issue_responsibility_dialog import chromium  # noqa: F401  (pytest fixture)

ROOT = Path(__file__).resolve().parents[1]

PANEL = "[data-settings-clear]"
CHECK = '[data-settings-action="clear-check"]'
PURGE = '[data-settings-action="clear-purge"]'
DELETE = '[data-settings-action="clear-delete"]'
CONFIRM = '[data-clear-field="confirmCount"]'

# Two photos at one plant, 4 MB all told; one of them still has a full-size original to reclaim.
STUB = """([role]) => {
  window.Solar91PortalFormat = {escape(v){ return String(v == null ? '' : v)
    .replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;'); }};
  window.confirm = () => true;
  window.calls = [];
  window.Solar91PortalAPI = {
    can: () => false,
    currentUser: () => ({role: role, display_name: 'Head'}),
    plants: () => Promise.resolve([]),
    request: (path, options) => {
      calls.push({path: path, body: options && options.body});
      if (path === '/api/photos/plants') {
        return Promise.resolve([{id: 'p1', code: 'LKT01', name: 'First Plant'},
                                {id: 'p2', code: 'CRI01', name: 'Second Plant'}]);
      }
      if (path.indexOf('/api/photos/storage-usage') === 0) {
        return Promise.resolve({configured: true, used_bytes: 420000000,
                                capacity_bytes: 1000000000, warn_bytes: 800000000,
                                block_bytes: 950000000});
      }
      if (path === '/api/photos/bulk-delete') {
        if (options.body.dry_run === false) return Promise.resolve({
          dry_run: false, photos: 2, bytes: 4000000, truncated: false,
          by_plant: [], by_link_type: {}, from_date: '2025-12-01', to_date: '2025-12-15'});
        return Promise.resolve({
          dry_run: true, photos: 2, bytes: 4000000, truncated: false,
          by_plant: [{plant_id: 'p1', site_code: 'LKT01', plant_name: 'First Plant',
                      photos: 2, bytes: 4000000}],
          by_link_type: {pm: {photos: 2, bytes: 4000000}},
          from_date: '2025-12-01', to_date: '2025-12-15'});
      }
      if (path === '/api/photos/retention/purge') {
        return Promise.resolve({dry_run: !!options.body.dry_run, photos: 1,
                                bytes_reclaimed: 3000000, more_remaining: false,
                                from_date: '2025-12-01', to_date: '2025-12-15'});
      }
      return Promise.reject(new Error(path));
    }
  };
}"""


def _panel(browser, width=1280, role="O&M Head"):
    page = browser.new_page(viewport={"width": width, "height": 1000})
    page.set_default_timeout(5000)
    page.set_content('<main id="host"></main>')
    for css in ("tokens.css", "settings.css"):
        page.add_style_tag(path=str(ROOT / "assets/css" / css))
    page.evaluate(STUB, [role])
    page.add_script_tag(path=str(ROOT / "assets/js/settings.js"))
    page.evaluate("Solar91PortalSettings.render(document.getElementById('host'))")
    page.locator(PANEL).wait_for()
    return page


def _set_range(page):
    page.locator('[data-clear-field="from"]').fill("2025-12-01")
    page.locator('[data-clear-field="to"]').fill("2025-12-15")


def test_the_panel_opens_with_no_range_chosen_and_check_disabled(chromium):
    page = _panel(chromium)
    try:
        assert page.locator('[data-clear-field="from"]').input_value() == ""
        assert page.locator('[data-clear-field="to"]').input_value() == ""
        assert page.locator(CHECK).is_disabled()
        # Nothing is offered to delete before anything has been measured.
        assert page.locator(DELETE).count() == 0 and page.locator(PURGE).count() == 0
        # The usage figure is the headline, and it is read once on open.
        assert "420.0 MB" in page.locator(".ep-settings__storage-headline").inner_text()
    finally:
        page.close()


def test_check_reports_the_count_size_and_plant_spread_in_plain_words(chromium):
    page = _panel(chromium)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    try:
        _set_range(page)
        page.locator(CHECK).click()
        headline = page.locator(".ep-settings__clear-headline")
        headline.wait_for()
        assert headline.inner_text() == "2 photos · 4.0 MB · across 1 plant"
        # Broken down by plant.
        assert "LKT01 — First Plant" in page.locator(".ep-settings__clear-breakdown").inner_text()
        # The check measured and deleted nothing: both calls were dry runs.
        sent = page.evaluate("calls.filter(c => c.body && 'dry_run' in c.body).map(c => c.body.dry_run)")
        assert sent == [True, True]
        assert not errors
    finally:
        page.close()


def test_delete_permanently_stays_locked_until_the_count_is_typed_back(chromium):
    page = _panel(chromium)
    try:
        _set_range(page)
        page.locator(CHECK).click()
        page.locator(DELETE).wait_for()
        # Measured, but not yet authorised.
        assert page.locator(DELETE).is_disabled()
        page.locator(CONFIRM).fill("3")
        assert page.locator(DELETE).is_disabled(), "a wrong count must not unlock the deletion"
        assert "does not match 2" in page.locator(PANEL).inner_text()
        page.locator(CONFIRM).fill("2")
        assert page.locator(DELETE).is_enabled()
        page.locator(DELETE).click()
        page.locator(".ep-settings__clear-done").wait_for()
        assert "Deleted 2 photo(s) permanently" in page.locator(".ep-settings__clear-done").inner_text()
        # The deletion went out with dry_run false, and the usage figure was re-read afterwards.
        real = page.evaluate("calls.filter(c => c.path === '/api/photos/bulk-delete' && c.body.dry_run === false).length")
        assert real == 1
        assert page.evaluate("calls.filter(c => c.path.indexOf('/api/photos/storage-usage') === 0).length") >= 2
    finally:
        page.close()


def test_changing_a_filter_discards_the_measurement_that_authorised_a_deletion(chromium):
    """A stale screen must not be able to authorise a bigger deletion than the person saw."""
    page = _panel(chromium)
    try:
        _set_range(page)
        page.locator(CHECK).click()
        page.locator(DELETE).wait_for()
        page.locator(CONFIRM).fill("2")
        assert page.locator(DELETE).is_enabled()

        # Widening the range invalidates the count it was measured from.
        page.locator('[data-clear-field="to"]').fill("2025-12-31")
        assert page.locator(DELETE).count() == 0
        assert page.locator(".ep-settings__clear-headline").count() == 0
        # And the typed confirmation is cleared with it.
        page.locator(CHECK).click()
        page.locator(DELETE).wait_for()
        assert page.locator(CONFIRM).input_value() == ""
        assert page.locator(DELETE).is_disabled()
    finally:
        page.close()


def test_the_two_actions_say_what_survives_them(chromium):
    page = _panel(chromium)
    try:
        _set_range(page)
        page.locator(CHECK).click()
        page.locator(PURGE).wait_for()
        text = page.locator(".ep-settings__clear-choices").inner_text()
        # Freeing space keeps the record; deleting does not.
        assert "keeps the thumbnail" in text
        assert "only full resolution is lost" in text
        assert "disappear from the records they are attached to" in text
        assert "cannot be recovered" in text
        # Each action is measured on its own terms: one original to reclaim, two photos to delete.
        assert "1 original · 3.0 MB would be reclaimed" in text
        assert page.locator(DELETE).inner_text() == "Delete 2 photos permanently"
    finally:
        page.close()


def test_freeing_space_keeps_the_records_and_re_reads_the_usage(chromium):
    page = _panel(chromium)
    try:
        _set_range(page)
        page.locator(CHECK).click()
        page.locator(PURGE).wait_for()
        # No typed confirmation: this action is not destructive to the record.
        assert page.locator(PURGE).is_enabled()
        page.locator(PURGE).click()
        page.locator(".ep-settings__clear-done").wait_for()
        done = page.locator(".ep-settings__clear-done").inner_text()
        assert "Freed 3.0 MB" in done and "Thumbnails and records kept" in done
        purges = page.evaluate(
            "calls.filter(c => c.path === '/api/photos/retention/purge' && c.body.dry_run === false)")
        assert len(purges) == 1
        # The range and filters the person saw are exactly what was sent.
        assert purges[0]["body"]["from_date"] == "2025-12-01"
        assert purges[0]["body"]["to_date"] == "2025-12-15"
    finally:
        page.close()


def test_the_filters_are_sent_and_the_record_type_offers_unlinked(chromium):
    page = _panel(chromium)
    try:
        _set_range(page)
        page.locator('[data-clear-field="plantId"]').select_option("p2")
        page.locator('[data-clear-field="linkType"]').select_option("unlinked")
        page.locator(CHECK).click()
        page.locator(".ep-settings__clear-headline").wait_for()
        body = page.evaluate("calls.filter(c => c.path === '/api/photos/bulk-delete').pop().body")
        assert body["plant_id"] == "p2" and body["link_type"] == "unlinked"
        assert body["dry_run"] is True
    finally:
        page.close()


@pytest.mark.parametrize("role", ["O&M Head", "Administration", "Assignee"])
def test_the_three_responsible_roles_get_the_panel(chromium, role):
    page = _panel(chromium, role=role)
    try:
        assert page.locator(PANEL).count() == 1
        assert page.locator(".ep-settings__storage-headline").count() == 1
    finally:
        page.close()


@pytest.mark.parametrize("role", ["Site Engineer", "Supervisor", "Viewer"])
def test_a_site_engineer_or_supervisor_is_not_shown_the_panel_at_all(chromium, role):
    page = chromium.new_page(viewport={"width": 1280, "height": 1000})
    page.set_default_timeout(5000)
    try:
        page.set_content('<main id="host"></main>')
        for css in ("tokens.css", "settings.css"):
            page.add_style_tag(path=str(ROOT / "assets/css" / css))
        page.evaluate(STUB, [role])
        page.add_script_tag(path=str(ROOT / "assets/js/settings.js"))
        page.evaluate("Solar91PortalSettings.render(document.getElementById('host'))")
        assert page.locator(PANEL).count() == 0
        assert page.locator(".ep-settings__storage").count() == 0
        # And the bucket figure was never even requested for them.
        assert page.evaluate("calls.filter(c => c.path.indexOf('/api/photos/storage-usage') === 0).length") == 0
    finally:
        page.close()


def test_the_panel_fits_a_390px_phone_with_44px_touch_targets(chromium):
    page = _panel(chromium, width=390)
    try:
        _set_range(page)
        page.locator(CHECK).click()
        page.locator(DELETE).wait_for()
        page.locator(CONFIRM).fill("2")
        panel = page.locator(PANEL)
        # Nothing overflows the viewport sideways.
        assert panel.evaluate("e => e.scrollWidth <= e.clientWidth + 1")
        for selector in (CHECK, PURGE, DELETE, CONFIRM,
                         '[data-clear-field="from"]', '[data-clear-field="linkType"]'):
            box = page.locator(selector).bounding_box()
            assert box["height"] >= 44, f"{selector} is only {box['height']}px tall"
            assert box["x"] >= 0 and box["x"] + box["width"] <= 390, f"{selector} overflows"
    finally:
        page.close()
