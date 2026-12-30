"""Regression tests for the portal frontend served at /.

The portal design replaced the previous layered frontend bundle. These tests pin
what that swap must keep true:

  * the page is served at / behind the unchanged sign-in gate
  * every stylesheet and script it references exists and parses
  * the sign-in panel loads before the application that boots after it
  * the retired equipment register and Asset & Warranty pages stay removed
  * no production token is embedded in the page
"""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest

from app.core.config import get_settings
from app.scheduled.schemas import WashingExceptionReason

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "frontend" / "templates" / "index.html"
PORTAL_ASSETS = ROOT / "assets"


def _page(client) -> str:
    response = client.get("/")
    assert response.status_code == 200, response.text
    return response.text


# ── Shell ────────────────────────────────────────────────────────────────────

def test_root_serves_the_portal_shell(client):
    page = _page(client)
    assert "<title>Solar91 - O&amp;M Intelligence Centre</title>" in page
    # The sign-in panel replaces #app, so the shell must live inside it.
    assert '<div id="app">' in page
    assert page.index('<div id="app">') < page.index('class="ep-shell"')
    assert 'class="ep-sidebar"' in page and 'class="ep-main"' in page


def test_sidebar_order_and_overview_metric_grid(client):
    page = _page(client)
    styles = (PORTAL_ASSETS / "css" / "components.css").read_text(encoding="utf-8")
    assert page.index('data-nav-group="views"') < page.index('data-nav-group="plants"')
    assert '<span class="ep-nav-item__label">Dashboard</span>' in page
    assert page.index('data-nav-group="plants"') < page.index('data-nav="security"')
    assert '<span class="ep-nav-item__label">Overview</span>' in page
    # Six tiles: one column on phones, two in zoomed/tablet layouts, and three only when the
    # content area is wide enough.
    assert "  grid-template-columns: repeat(2, minmax(0, 1fr));\n  gap: var(--ep-s-4);" in styles
    assert "@media (min-width: 1200px) {\n  .ep-metrics { grid-template-columns: repeat(3, minmax(0, 1fr)); }\n}" in styles
    assert ".ep-metrics > :nth-child(5)" not in styles
    assert "@media (max-width: 760px) { .ep-metrics { grid-template-columns: 1fr; } }" in styles
    assert ".ep-metric__chip" in styles and "border-radius: 50%;" in styles
    assert "  min-height: 180px;" in styles
    assert "  padding: 12px 14px;" in styles
    assert "grid-template-columns: repeat(3, minmax(0, 1fr));" in styles
    assert ".ep-metric__legend--2 { grid-template-columns: repeat(2, minmax(0, 1fr)); }" in styles
    assert "grid-template-rows: auto auto;" in styles
    assert ".ep-generation__chart" in styles
    density = (PORTAL_ASSETS / "css" / "mobile-density.css").read_text(encoding="utf-8")
    assert "@media (max-width: 820px) {\n  .ep-metric { min-height: 188px;" in density
    assert "@media (max-width: 760px)" in density


def test_dashboard_access_request_offers_three_distinct_new_plant_selectors():
    """An engineer covering three nearby sites asks once. The slots are generated from the
    limit rather than written out one by one, and the limit must match the server's own
    MAX_PLANTS_PER_ACCESS_REQUEST (app/relocation/router.py), which validates the list."""
    overview = (PORTAL_ASSETS / "js" / "overview.js").read_text(encoding="utf-8")
    router = (ROOT / "app" / "relocation" / "router.py").read_text(encoding="utf-8")
    assert "MAX_PLANTS_PER_ACCESS_REQUEST = 3" in overview
    assert "MAX_PLANTS_PER_ACCESS_REQUEST = 3" in router
    assert "'<select name=\"toCode' + (index + 1) + '\"'" in overview
    # Every slot is read on submit, and a missing one is skipped: a transfer renders a single
    # destination, so reading .value off a field that is not in the form would throw.
    assert 'const field = form["toCode" + index];' in overview
    assert 'if (field && field.value.trim()) toCodes.push(field.value.trim());' in overview
    assert 'name="toCodes" multiple' not in overview


def test_plants_navigation_hides_total_and_search_match_counts():
    page = (ROOT / "frontend" / "templates" / "index.html").read_text(encoding="utf-8")
    navigation = (PORTAL_ASSETS / "js" / "navigation.js").read_text(encoding="utf-8")
    notifications = (PORTAL_ASSETS / "js" / "sidebar-notifications.js").read_text(encoding="utf-8")
    assert 'data-nav-plant-total' not in page
    assert 'data-plant-nav-count' not in page
    assert 'data-nav-notify="plants_attention"' not in page
    assert "var totalCount = allPlants.length;" not in navigation
    assert 'filtered.length + " of " + totalLabel' not in navigation
    assert 'data-nav-notify="plants_attention"' not in notifications


def test_record_photo_evidence_is_not_a_top_level_gallery_page(client):
    page = _page(client)
    assert 'data-nav="photo-gallery"' not in page
    assert 'data-tab-view="photo-gallery"' not in page
    assert "/assets/js/photo-gallery.js" not in page
    # The stylesheet is linked, which is harmless on its own: a page becomes reachable through
    # the module map, a script tag and a navigation route, and none of those exist. Those three
    # are what this test guards; the link is not asserted either way.
    navigation = (PORTAL_ASSETS / "js" / "navigation.js").read_text(encoding="utf-8")
    assert "photo-gallery" not in navigation
    pm = (PORTAL_ASSETS / "js" / "pm-tracking.js").read_text(encoding="utf-8")
    washing = (PORTAL_ASSETS / "js" / "operations-calendar.js").read_text(encoding="utf-8")
    issues = (PORTAL_ASSETS / "js" / "site-issues.js").read_text(encoding="utf-8")
    assert "/api/photos?link=pm" in pm
    assert "/api/photos?link=washing" in washing
    assert "/api/photos?link=issue" in issues


def test_portal_dashboard_reflows_without_text_overflow_across_zoom_widths():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        executable = Path(playwright.chromium.executable_path)
        if not executable.is_file():
            pytest.skip("Chromium unavailable: run python -m playwright install chromium")
        browser = playwright.chromium.launch(executable_path=str(executable), args=["--no-sandbox"])
        try:
            page = browser.new_page(viewport={"width": 320, "height": 800})
            page.set_content("""
              <div class="ep-shell">
                <aside class="ep-sidebar"></aside>
                <main class="ep-main">
                  <header class="ep-topbar"><div class="ep-topbar__inner">
                    <span class="ep-topbar__title">Dashboard</span>
                    <span class="ep-topbar__meta">Connected · Updated just now</span>
                  </div></header>
                  <div class="ep-page"><div class="ep-page__inner">
                    <section class="ep-tab-view is-visible">
                      <div class="ep-overview-toolbar" aria-hidden="true"></div>
                      <div class="ep-panel"><div class="ep-metrics">
                        <button class="ep-metric" data-overview-destination="pm">
                          <span class="ep-metric__head"><span class="ep-metric__chip"></span><span class="ep-metric__title">Preventive Maintenance</span><span class="ep-metric__chevron"></span></span>
                          <span class="ep-metric__figure"><span class="ep-metric__value">0</span><span class="ep-metric__unit">%</span></span>
                          <span class="ep-meter"><span class="ep-meter__seg ep-meter__seg--accent" style="width:0%"></span></span>
                          <span class="ep-metric__legend"><span class="ep-metric__stat"><span class="ep-metric__stat-label">Awaiting review</span><strong>727</strong></span></span>
                        </button>
                        <div class="ep-metric-wrap ep-metric-wrap--washing" data-tile="wash">
                        <button class="ep-metric" data-overview-destination="washing">
                          <span class="ep-metric__head"><span class="ep-metric__chip"></span><span class="ep-metric__title">Module Cleaning</span><span class="ep-metric__chevron"></span></span>
                          <span class="ep-metric__figure"><span class="ep-metric__value">15.3</span><span class="ep-metric__unit">%</span></span>
                          <span class="ep-meter"><span class="ep-meter__seg ep-meter__seg--accent" style="width:15.3%"></span><span class="ep-meter__seg ep-meter__seg--washing-track" style="width:84.7%"></span></span>
                          <span class="ep-metric__subline">Cycle 1: 11 · Cycle 2: 1 · Cycle 3: 1</span>
                          <span class="ep-metric__secondary">
                            <span class="ep-metric__secondary-panel">
                              <span class="ep-metric__secondary-icon"><svg width="28" height="28"></svg></span>
                              <span class="ep-metric__secondary-copy">
                                <span class="ep-metric__secondary-title">Plants Cleaned Yesterday</span>
                                <span class="ep-metric__secondary-count"><b class="ep-metric__secondary-value">4 / 43</b></span>
                              </span>
                              <svg class="ep-metric__secondary-chevron" width="16" height="16"></svg>
                            </span>
                            <span class="ep-metric__secondary-panel">
                              <span class="ep-metric__secondary-icon"><svg width="28" height="28"></svg></span>
                              <span class="ep-metric__secondary-copy">
                                <span class="ep-metric__secondary-title">PV Tables Cleaned Yesterday</span>
                                <span class="ep-metric__secondary-count"><b class="ep-metric__secondary-value">94 / 8,669</b><small class="ep-metric__secondary-percent">(1.1%)</small></span>
                              </span>
                              <svg class="ep-metric__secondary-chevron" width="16" height="16"></svg>
                            </span>
                          </span>
                          <span class="ep-metric__legend ep-metric__legend--3">
                            <span class="ep-metric__stat"><span class="ep-hint-light ep-hint-light--green"></span><span class="ep-metric__stat-label">Completed</span><b class="ep-metric__stat-value">14</b></span>
                            <span class="ep-metric__stat"><span class="ep-hint-light"></span><span class="ep-metric__stat-label">Pending</span><b class="ep-metric__stat-value">109</b></span>
                            <span class="ep-metric__stat"><span class="ep-hint-light ep-hint-light--red"></span><span class="ep-metric__stat-label">Overdue</span><b class="ep-metric__stat-value">0</b></span>
                          </span>
                        </button>
                        </div>
                        <button class="ep-metric" data-overview-destination="inverters">
                          <span class="ep-metric__head"><span class="ep-metric__chip"></span><span class="ep-metric__title">Inverters</span><span class="ep-metric__chevron"></span></span>
                          <span class="ep-metric__figure"><span class="ep-metric__value">383/383</span></span>
                          <span class="ep-meter"><span class="ep-meter__seg ep-meter__seg--accent" style="width:100%"></span></span>
                          <span class="ep-metric__legend"><span class="ep-metric__stat"><span class="ep-metric__stat-label">Total inverters</span><strong>383</strong></span></span>
                        </button>
                        <button class="ep-metric">
                          <span class="ep-metric__head"><span class="ep-metric__chip"></span><span class="ep-metric__title">Strings</span><span class="ep-metric__chevron"></span></span>
                          <span class="ep-metric__figure"><span class="ep-metric__value">8,659/8,669</span></span>
                          <span class="ep-meter"><span class="ep-meter__seg ep-meter__seg--accent" style="width:99%"></span></span>
                          <span class="ep-metric__legend"><span class="ep-metric__stat"><span class="ep-metric__stat-label">Not working</span><strong>10</strong></span></span>
                        </button>
                        <button class="ep-metric">
                          <span class="ep-metric__head"><span class="ep-metric__chip"></span><span class="ep-metric__title">Open Site Issues</span><span class="ep-metric__chevron"></span></span>
                          <span class="ep-metric__figure"><span class="ep-metric__value">185</span><span class="ep-metric__caption">open across the portfolio</span></span>
                          <span class="ep-meter"><span class="ep-meter__seg ep-meter__seg--red" style="width:90%"></span></span>
                          <span class="ep-metric__legend ep-metric__legend--4"><span class="ep-metric__stat"><span class="ep-metric__stat-label">Unsolved</span><strong>167</strong></span></span>
                        </button>
                        <div class="ep-metric ep-metric--accent ep-metric--placeholder" role="group" aria-label="Generation (41/43)">
                          <span class="ep-metric__head"><span class="ep-metric__chip"></span><span class="ep-metric__title">Generation (41/43)</span><span class="ep-metric__chevron"></span></span>
                          <div class="ep-generation">
                            <div class="ep-generation__stat"><span class="ep-generation__label">Avg Daily Generation</span><strong class="ep-generation__value">— <small>(kWh/day)</small></strong></div>
                            <div class="ep-generation__stat"><span class="ep-generation__label">Yesterday's Generation</span><strong class="ep-generation__value">— <small>(kW)</small></strong></div>
                          </div>
                          <div class="ep-generation__chart" aria-hidden="true"></div>
                        </div>
                      </div>
                      </div>
                      <section class="ep-panel">
                        <div class="ep-panel__head"><span class="ep-panel__title">A very long operational panel title for narrow screens</span><div class="ep-panel__tools"><button>Apply filter</button></div></div>
                        <div class="ep-panel__body">UnbrokenOperationalIdentifierThatMustWrapWithoutEscapingItsPanel</div>
                      </section>
                    </section>
                  </div></div>
                </main>
              </div>
            """)
            page.add_style_tag(content=".ep-overview-toolbar { height: 80px; }")
            for name in ("tokens.css", "layout.css", "components.css", "mobile-density.css"):
                page.add_style_tag(path=str(PORTAL_ASSETS / "css" / name))

            for width in (320, 390, 760, 820, 821, 900, 1024, 1199, 1200, 1280, 1440, 1600, 1767):
                page.set_viewport_size({"width": width, "height": 800})
                assert page.evaluate(
                    "document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1"
                ), f"document overflows at {width}px"
                assert page.locator(".ep-metric").evaluate_all(
                    "(els) => els.every((el) => el.scrollWidth <= el.clientWidth + 1)"
                ), f"dashboard card overflows at {width}px"
                assert page.locator(".ep-metric__secondary-panel").evaluate_all(
                    "(els) => els.every((el) => el.scrollWidth <= el.clientWidth + 1 && "
                    "el.querySelector('.ep-metric__secondary-value').getBoundingClientRect().height <= "
                    "parseFloat(getComputedStyle(el.querySelector('.ep-metric__secondary-value')).lineHeight) + 1)"
                ), f"cleaning counts wrap or overflow at {width}px"
                cleaning_content_fits = page.locator(
                    '.ep-metric[data-overview-destination="washing"]'
                ).evaluate("""tile => {
                  const rect = selector => tile.querySelector(selector).getBoundingClientRect();
                  const value = rect(".ep-metric__value");
                  const unit = rect(".ep-metric__unit");
                  const panels = [...tile.querySelectorAll(".ep-metric__secondary-panel")];
                  const panelContentFits = panels.map(panel => {
                      const icon = panel.querySelector(".ep-metric__secondary-icon").getBoundingClientRect();
                      const copy = panel.querySelector(".ep-metric__secondary-copy").getBoundingClientRect();
                      const chevronEl = panel.querySelector(".ep-metric__secondary-chevron");
                      const chevron = chevronEl.getBoundingClientRect();
                      const chevronVisible = getComputedStyle(chevronEl).display !== "none";
                      const title = panel.querySelector(".ep-metric__secondary-title").getBoundingClientRect();
                      const count = panel.querySelector(".ep-metric__secondary-count").getBoundingClientRect();
                      return {
                        fits: icon.right <= copy.left + 1 &&
                          (!chevronVisible || copy.right <= chevron.left + 1) &&
                          title.bottom <= count.top + 1,
                        titleBottom: title.bottom,
                        countTop: count.top
                      };
                    });
                  return {
                    unitAdjacent: unit.left >= value.right - 1 && unit.left <= value.right + 2,
                    panelContentFits,
                    valueRight: value.right,
                    unitLeft: unit.left
                  };
                }""")
                assert cleaning_content_fits["unitAdjacent"] and all(
                    panel["fits"] for panel in cleaning_content_fits["panelContentFits"]
                ), f"cleaning tile text overlaps at {width}px: {cleaning_content_fits}"
                assert page.locator(".ep-panel").evaluate_all(
                    "(els) => els.every((el) => el.scrollWidth <= el.clientWidth + 1)"
                ), f"panel overflows at {width}px"
                if width >= 1100:
                    summary_layout = page.locator(
                        '.ep-metric[data-overview-destination="washing"]'
                    ).evaluate("""tile => {
                      const box = selector => tile.querySelector(selector).getBoundingClientRect();
                      const figure = box(".ep-metric__figure");
                      const legend = box(".ep-metric__legend");
                      const meter = box(".ep-meter");
                      const head = box(".ep-metric__head");
                      const secondary = [...tile.querySelectorAll(".ep-metric__secondary-panel")]
                        .map(el => el.getBoundingClientRect());
                      return {
                        // The six-equal-tiles redesign stacks every tile's figure above its
                        // legend, Module Cleaning included; it only caps both to the same
                        // 50px height as its neighbours' rows (see the "wash" tile rules in
                        // components.css), so there is no side-by-side arrangement to check.
                        figureAndLegendCompact: figure.height <= 51 && legend.height <= 51 &&
                          figure.bottom <= legend.top + 1,
                        meterSpans: meter.width >= tile.getBoundingClientRect().width * 0.9,
                        secondarySideBySide: Math.abs(secondary[0].top - secondary[1].top) < 1,
                        geometry: {
                          head: {top: head.top, height: head.height},
                          figure: {top: figure.top, height: figure.height},
                          legend: {top: legend.top, height: legend.height},
                          meter: {top: meter.top, height: meter.height},
                          gap: getComputedStyle(tile).rowGap
                        }
                      };
                    }""")
                    assert summary_layout["figureAndLegendCompact"], summary_layout
                    assert summary_layout["meterSpans"], summary_layout
                    assert summary_layout["secondarySideBySide"], summary_layout
                if width > 760:
                    first_row_count = page.locator(".ep-metrics").evaluate(
                        "(el) => { const cards = [...el.children]; const top = cards[0].getBoundingClientRect().top; "
                        "return cards.filter(card => Math.abs(card.getBoundingClientRect().top - top) < 1).length; }"
                    )
                    # The cleaning tile's figure and legend are each capped to a shorter,
                    # fixed height than the unchanged compliance tiles use, so its bar
                    # lands in a different grid row from theirs.
                    card_geometry = page.locator(".ep-metric").evaluate_all(
                        "(els) => els.slice(0, " + str(first_row_count) +
                        ").filter(el => el.dataset.overviewDestination !== 'washing')" +
                        ".map((el) => ({head: el.querySelector('.ep-metric__head').getBoundingClientRect().height, "
                        + "figure: el.querySelector('.ep-metric__figure').getBoundingClientRect().height, "
                        + "meterTop: el.querySelector('.ep-meter').getBoundingClientRect().top}))"
                    )
                    bar_tops = [item["meterTop"] for item in card_geometry]
                    assert max(bar_tops) - min(bar_tops) <= 1, (
                        f"dashboard progress bars are misaligned at {width}px: {card_geometry}"
                    )
            for width, height in ((1200, 720), (1366, 768), (1440, 800)):
                page.set_viewport_size({"width": width, "height": height})
                assert page.locator(".ep-metric").count() == 6
                # The two tile rows share the window's free height so the dashboard usually
                # fits without scrolling, but components.css documents the fallback for a
                # window too short for the content: the rows stop at their content height and
                # the page scrolls instead of clipping anything. So this only checks that no
                # tile is pushed off the top or overlaps another -- not that every tile fits
                # above the fold, which the CSS itself does not guarantee.
                assert page.locator(".ep-metric").evaluate_all(
                    "(els) => els.every((el) => el.getBoundingClientRect().top >= 0)"
                ), f"a dashboard tile is pushed off the top of the viewport at {width}x{height}"
                row_tops = page.locator(".ep-metric").evaluate_all(
                    "(els) => els.map((el) => el.getBoundingClientRect().top)"
                )
                assert len(set(round(top) for top in row_tops[:3])) == 1 and \
                    len(set(round(top) for top in row_tops[3:])) == 1 and row_tops[0] < row_tops[3], (
                    f"the two dashboard tile rows should not overlap at {width}x{height}"
                )
            page.set_viewport_size({"width": 1440, "height": 900})
            # At this height the two tile rows stretch to share the window's free height (see
            # the clamp() in components.css), so a tile's own height grows with the window --
            # the thing worth guarding is that its content still fits inside it once stretched.
            tile_geometry = page.locator(".ep-metric").evaluate_all(
                "(els) => els.map((el) => ({height: el.getBoundingClientRect().height, "
                "scrollHeight: el.scrollHeight, clientHeight: el.clientHeight, "
                "children: [...el.children].map(child => ({className: child.className, "
                "height: child.getBoundingClientRect().height}))}))"
            )
            assert all(item["scrollHeight"] <= item["clientHeight"] + 1 for item in tile_geometry[:3]), (
                f"compact dashboard tiles should retain all content without internal overflow: {tile_geometry}"
            )
        finally:
            browser.close()


def test_mobile_tables_render_every_field_as_labeled_cards_without_sideways_scrolling():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        executable = Path(playwright.chromium.executable_path)
        if not executable.is_file():
            pytest.skip("Chromium unavailable: run python -m playwright install chromium")
        browser = playwright.chromium.launch(executable_path=str(executable), args=["--no-sandbox"])
        try:
            page = browser.new_page(viewport={"width": 390, "height": 844})
            page.set_content("""
              <main class="ep-main">
                <div class="ep-table-wrap">
                  <table class="ep-table">
                    <thead><tr><th><button type="button" data-sort-key="activity">Activity</button></th>
                      <th>Status</th><th>Due Date</th><th>Assigned To</th></tr></thead>
                    <tbody><tr><td>Inverter thermal inspection</td><td>Pending review</td>
                      <td>2026-12-01</td><td>Site Engineer 01</td></tr></tbody>
                  </table>
                </div>
              </main>
            """)
            for name in ("tokens.css", "layout.css", "components.css", "mobile-density.css"):
                page.add_style_tag(path=str(PORTAL_ASSETS / "css" / name))
            page.add_script_tag(path=str(PORTAL_ASSETS / "js" / "responsive-tables.js"))
            page.wait_for_function(
                "document.querySelector('tbody td')?.getAttribute('data-label') === 'Activity'"
            )

            for width in (320, 360, 375, 390, 412, 430, 760):
                page.set_viewport_size({"width": width, "height": 844})
                assert page.evaluate(
                    "document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1"
                ), f"page scrolls horizontally at {width}px"
                assert page.locator(".ep-responsive-table-wrap").evaluate(
                    "(el) => getComputedStyle(el).overflowX === 'visible'"
                ), f"table wrapper scrolls horizontally at {width}px"
                assert page.locator("table").evaluate(
                    "(el) => el.getBoundingClientRect().width <= document.documentElement.clientWidth + 1"
                ), f"table exceeds viewport at {width}px"
                assert page.locator("td").evaluate_all(
                    "(cells) => cells.map((cell) => [cell.dataset.label, cell.textContent.trim()])"
                ) == [
                    ["Activity", "Inverter thermal inspection"],
                    ["Status", "Pending review"],
                    ["Due Date", "2026-12-01"],
                    ["Assigned To", "Site Engineer 01"],
                ]
                assert page.locator("[data-sort-key]").is_visible()
                assert page.locator("[data-sort-key]").evaluate(
                    "(el) => el.getBoundingClientRect().height >= 44"
                )
                assert page.locator("tbody tr").evaluate(
                    "(el) => getComputedStyle(el).display === 'block'"
                )
            page.set_viewport_size({"width": 1280, "height": 900})
            assert page.locator("table").evaluate(
                "(el) => getComputedStyle(el).display === 'table'"
            ), "desktop table layout changed"
        finally:
            browser.close()


def test_mobile_own_plant_views_keep_details_readable_and_assets_compact():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        executable = Path(playwright.chromium.executable_path)
        if not executable.is_file():
            pytest.skip("Chromium unavailable: run python -m playwright install chromium")
        browser = playwright.chromium.launch(executable_path=str(executable), args=["--no-sandbox"])
        try:
            page = browser.new_page(viewport={"width": 390, "height": 844})
            page.set_content("""
              <main class="ep-main">
                <section class="ep-tab-view is-visible" data-tab-view="plant-details">
                  <div class="ep-pt ep-pt--single">
                    <div class="ep-pt__table-wrap"><div class="ep-pt__scroll">
                      <table class="ep-pt__table ep-responsive-cards">
                        <thead><tr><th>Plant</th><th>SPV</th><th>AC (KW)</th><th>DC (KWP)</th>
                          <th>District</th><th>Discom</th><th>Site Engineer</th>
                          <th>COD</th><th>Location</th><th>Map</th><th>CCTV</th>
                          <th>Last Activity</th><th>Edit</th></tr></thead>
                        <tbody><tr>
                          <td data-label="Plant" class="ep-pt__codecell"><span class="ep-pt__code">BST01</span><span class="ep-pt__name">Banasthali 01</span></td>
                          <td data-label="SPV">1</td><td data-label="AC (KW)">100</td><td data-label="DC (KWP)">120</td>
                          <td data-label="District">Jaipur</td><td data-label="Discom">JVVNL</td><td data-label="Site Engineer">Pranjal Dave</td>
                          <td data-label="COD">01-01-25</td>
                          <td data-label="Location">Near the highway and solar station, Jaipur, Rajasthan</td>
                          <td data-label="Map">Open map</td><td data-label="CCTV">View</td>
                          <td data-label="Last Activity">12/12/25</td><td data-label="Edit">—</td>
                        </tr></tbody>
                      </table>
                    </div></div>
                  </div>
                </section>
                <section class="ep-tab-view is-visible" data-tab-view="movable-assets">
                  <div class="ep-pt__scroll ep-ma__scroll">
                    <table class="ep-pt__table ep-ma__table ep-ma__table--single">
                      <colgroup><col class="ep-ma__col-code"><col class="ep-ma__col-part"></colgroup>
                      <thead><tr><th>Part</th><th>Fire extinguisher</th></tr></thead>
                      <tbody><tr><td>ABH01ABHANERIEDIT</td><td class="num mono">1</td></tr></tbody>
                    </table>
                  </div>
                </section>
              </main>
            """)
            for name in ("tokens.css", "layout.css", "components.css", "plant-details.css", "mobile-density.css"):
                page.add_style_tag(path=str(PORTAL_ASSETS / "css" / name))
            page.add_script_tag(path=str(PORTAL_ASSETS / "js" / "responsive-tables.js"))
            page.wait_for_function(
                "document.querySelector('[data-tab-view=\\\"plant-details\\\"] td')?.dataset.label === 'Plant'"
            )

            for width in (320, 360, 390, 430, 760):
                page.set_viewport_size({"width": width, "height": 844})
                assert page.evaluate(
                    "document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1"
                ), f"plant views scroll horizontally at {width}px"
                assert page.locator(
                    '[data-tab-view="plant-details"] tbody td'
                ).first.evaluate("""(cell) => {
                    const columns = getComputedStyle(cell).gridTemplateColumns.split(' ');
                    return columns.length === 2 && parseFloat(columns[1]) > parseFloat(columns[0]);
                }"""), f"plant details value is squeezed at {width}px"
                assert page.locator(
                    '[data-tab-view="plant-details"] .ep-pt__code'
                ).evaluate("""(value) => {
                    const rect = value.getBoundingClientRect();
                    return rect.width >= 150 && value.scrollWidth <= value.clientWidth + 1;
                }"""), f"plant name/code is squeezed at {width}px"
                assert page.locator(
                    '[data-tab-view="plant-details"] thead'
                ).evaluate("(head) => head.getBoundingClientRect().height <= 1"), \
                    f"single-plant column headings waste vertical space at {width}px"
                assets = page.locator('[data-tab-view="movable-assets"] table')
                assert "ep-responsive-cards" not in assets.get_attribute("class").split()
                assert assets.evaluate(
                    "(table) => table.getBoundingClientRect().width <= table.parentElement.clientWidth + 1"
                ), f"single-plant Movable Assets exceeds its panel at {width}px"
            page.set_viewport_size({"width": 1280, "height": 900})
            assert page.locator('[data-tab-view="plant-details"] table').evaluate(
                "(table) => getComputedStyle(table).display === 'table'"
            ), "desktop plant table layout changed"
        finally:
            browser.close()


def test_security_register_supports_multiple_contacts_and_edit_overlay():
    security = (PORTAL_ASSETS / "js" / "security.js").read_text(encoding="utf-8")
    styles = (PORTAL_ASSETS / "css" / "security.css").read_text(encoding="utf-8")
    for label in ("Site Engineer", "Reporting Manager", "Site Engineer No.", "Security Guard",
                  "Mobile No.", "Guard Shift"):
        assert label in security
    assert '"Site Code (" + plants.length + ")"' in security
    assert '"Site Engineer (" + counts.engineers + ")"' in security
    assert '"Security Guard (" + counts.guards + ")"' in security
    assert '<p class="ep-pt__sub">' not in security
    assert "function updateRegisterHeadings(container)" in security
    assert ".ep-pt__table.ep-security__table thead th" in styles
    # The engineer's duty shift is not tracked in the register; only guards keep a shift.
    assert "Engineer Shift" not in security
    assert "<th>Guard Name</th>" not in security
    assert 'data-security-register-search' in security
    assert "applyRegisterFilters(container)" in security
    assert "plant code, site engineer, or security name" in security
    assert 'data-security-table="register"' in security
    assert 'data-security-open-edit' in security
    assert 'aria-modal="true"' in security
    assert 'data-security-search' in security and 'data-security-site-filter' in security
    assert 'data-security-contact-shift="' in security
    assert 'data-security-contact-manager="' in security
    assert 'data-security-add="engineer"' in security and 'data-security-add="guard"' in security
    # The register saves through its own narrow write (O&M Head + Assignee, scoped server-side),
    # not the whole-plant PATCH that needs plants.manage.
    assert '"/security-contacts", {' in security
    assert "body: payload.contacts" in security
    assert 'return role === "O&M Head" || role === "Assignee";' in security
    assert 'var registerSort = { column: 0, direction: "ascending" };' in security
    # Reporting Manager inserted its own sortable column between Site Engineer and Site Engineer No.
    assert 'var sortableRegisterColumns = [0, 1, 2, 4, 6];' in security
    assert 'if (editingRows || sortableRegisterColumns.indexOf(column) === -1)' in security
    assert 'data-security-sort="' in security and 'data-security-sort-value="' in security
    assert '\'<td data-label="Site Engineer No.">\'' in security
    assert '\'<td data-label="Mobile No.">\'' in security
    assert 'function applyRegisterSort(container)' in security
    assert 'return headerHTML(label, index, editingRows);' in security
    assert "registerSort.direction === \"ascending\" ? result : -result" in security
    assert ".ep-security__table th[aria-sort=\"ascending\"]" in styles
    assert ".ep-security__table th[aria-sort=\"descending\"]" in styles
    assert "<th>Actions</th>" not in security
    assert ".ep-security__site-code {\n  text-align: center;" in styles
    assert ".ep-security__overlay {" in styles and "overflow-x: hidden;" in styles
    # The modal's flex child is the table wrapper; without its own sizing the table grows to fit
    # every plant and pushes Save/Cancel outside the clipped modal, where no user can reach them.
    assert ".ep-security__modal .ep-pt__table-wrap {" in styles
    assert ".ep-security__modal .ep-security__scroll {" in styles


def test_adding_a_security_contact_puts_the_cursor_in_the_new_box():
    """Reported from the live portal: "I can't add another person as security or site engineer."

    The row WAS being added -- but the cursor never moved to it. The read-only register table and
    the editor table both mark their rows with `data-security-row`, and the register renders first,
    so the container-wide lookup in the add handler returned the register's row, which holds no
    inputs. `nameInput` came back null, nothing was focused or scrolled to, and on a long register
    the new empty box appeared off screen. Driven in Chromium before and after the fix.
    """
    security = (PORTAL_ASSETS / "js" / "security.js").read_text(encoding="utf-8")

    # Row lookups are scoped to the editor table, never the whole container.
    assert "function editorRows(container)" in security
    assert "function editorRow(container, siteCode)" in security
    assert ('container.querySelector(' + chr(39) + '[data-security-table="editor"]' + chr(39) + ')') in security
    add = security[security.index('var add = event.target.closest("[data-security-add]");'):]
    add = add[:add.index('var remove = event.target.closest(')]
    assert "var targetRow = editorRow(container, addSite);" in add
    assert "nameInput.focus();" in add
    assert "nameInput.scrollIntoView" in add, "the new box is brought into view, not just focused"
    assert 'container.querySelectorAll("[data-security-row]")' not in add,         "an unscoped lookup finds the read-only register row instead of the editor's"

    # syncDrafts reads the editor's inputs for the same reason.
    sync = security[security.index("function syncDrafts(container) {"):]
    sync = sync[:sync.index("function checkedContacts")]
    assert "editorRows(container)" in sync
    assert 'container.querySelectorAll("[data-security-row]")' not in sync

    # Re-rendering must not throw the editor's scroll position away.
    render = security[security.index("function render(container) {"):]
    render = render[:render.index("function readContactList")]
    assert "var keepScrollTop = openScroller ? openScroller.scrollTop : 0;" in render
    assert "scroller.scrollTop = keepScrollTop;" in render


def test_issue_register_input_handler_never_reads_an_undefined_action():
    """The unit-config Retry once sat in the register's *input* handler, which has no `action`:
    every keystroke threw a ReferenceError, so the search box and custom dates never ran."""
    issues = (PORTAL_ASSETS / "js" / "site-issues.js").read_text(encoding="utf-8")
    start = issues.index('host.addEventListener("input", function (event) {')
    end = issues.index('host.addEventListener("change", function (event) {')
    assert "action ===" not in issues[start:end]
    assert 'if (action === "retry-unit-config") {' in issues   # handled where `action` exists (click)


def test_raise_issue_keeps_the_register_mounted_and_loads_assignees_on_demand():
    issues = (PORTAL_ASSETS / "js" / "site-issues.js").read_text(encoding="utf-8")
    load_live = issues[issues.index("function loadLiveIssues"):issues.index("function loadIssuePhotos")]
    drawer = issues[issues.index("function renderDrawerOnly"):issues.index("function renderWizardView")]

    assert '"/api/issues/assignees"' not in load_live
    assert 'if (state.wizardStep === 3 && direction === "next" && !state.isAssignee)' in issues
    assert 'data-plant-search aria-label="Search plants by name or code"' in issues
    assert 'plantLabel(plant) + " " + plant.displayCode' in issues
    assert "option.hidden = !matches;" in issues
    assert 'state.draft.plantSearch = event.target.value;' in issues
    # Equipment responsibility takes priority over the reporting Assignee.
    step_three = issues[issues.index("function renderWizardStepThree"):]
    step_three = step_three[:step_three.index("function ", len("function renderWizardStepThree"))]
    assert "var assignmentField = state.isAssignee" in step_three
    assert "Automatic by plant and equipment (you if no eligible owner)" in step_three
    assert '<option value="">Automatic by plant and equipment</option>' in step_three
    submit = issues[issues.index("function submitLiveIssue"):]
    assert "assigned_to: draft.assignee || null" in submit
    assert "oldOverlay.outerHTML = markup;" in drawer
    assert 'root.insertAdjacentHTML("beforeend", markup);' in drawer
    assert "host.innerHTML" not in drawer


def test_page_modules_are_prefetched_when_the_browser_is_idle():
    """Opening a page must not wait for its script: the modules are prefetched (downloaded, not
    run) once the first screen is usable, and never on Data Saver or 2G connections."""
    modules = (PORTAL_ASSETS / "js" / "modules.js").read_text(encoding="utf-8")
    assert 'link.rel = "prefetch";' in modules
    assert "requestIdleCallback(prefetchAll" in modules
    assert "connection.saveData" in modules
    assert "if (pending[name]) return;" in modules   # a module already loading is not fetched twice


def test_issue_edit_form_fits_one_screen():
    issues = (PORTAL_ASSETS / "js" / "site-issues.js").read_text(encoding="utf-8")
    styles = (PORTAL_ASSETS / "css" / "site-issues.css").read_text(encoding="utf-8")
    assert 'state.modalMode === "edit" ? "Edit " + ((issue && issue.id) || "issue") :' in issues
    assert '<div class="ep-issues__wizard-fields ep-issues__wizard-fields--three">' in issues
    assert '<div class="ep-issues__wizard-actions ep-issues__edit-actions">' in issues
    # Save / Cancel stay pinned to the bottom of the drawer.
    assert ".ep-issues__edit-actions {\n  position: sticky;" in styles


def test_raise_issue_overlay_omits_intro_and_plant_note():
    issues = (PORTAL_ASSETS / "js" / "site-issues.js").read_text(encoding="utf-8")
    styles = (PORTAL_ASSETS / "css" / "site-issues.css").read_text(encoding="utf-8")
    assert "Step-by-step issue capture" not in issues
    assert "What you will add" not in issues
    assert "Issue category and fault area" not in issues
    assert "Issue priority and details" not in issues
    assert "Optional evidence photos and assignee" not in issues
    assert "This ticket will be saved against the selected plant." not in issues
    assert "Quick templates" not in issues
    assert "data-issue-template" not in issues
    assert ".ep-issues__wizard-info" not in styles
    assert ".ep-issues__wizard-demo-note" not in styles


def test_security_tab_label_and_header_count_people():
    navigation = (PORTAL_ASSETS / "js" / "navigation.js").read_text(encoding="utf-8")
    security = (PORTAL_ASSETS / "js" / "security.js").read_text(encoding="utf-8")
    page = TEMPLATE.read_text(encoding="utf-8")

    assert 'data-nav="security"' in page
    assert "Site Engineer and Security" in page
    assert 'navState.activeView === "security"' in navigation
    assert 'titleEl.textContent = "Site Engineer and Security"' in navigation
    # The heading still carries the page label; a pending-requests count badge now sits inside
    # it, so the </h1> no longer follows the text directly.
    assert '<h1 class="ep-pt__title">Site Engineer and Security' in security
    assert 'ep-security__pending-badge' in security
    # The counts moved out of a pluralised subtitle and into the column headings (commit 44ab719),
    # so the helper that built "3 site engineers" is gone. What matters is unchanged and still
    # asserted here: the header reports how many PEOPLE are on the register, not how many plants.
    assert "function registerHeadings(counts)" in security
    assert '"Site Engineer (" + counts.engineers + ")"' in security
    assert '"Security Guard (" + counts.guards + ")"' in security
    assert "engineers += contacts.engineers.length;" in security
    assert "guards += contacts.guards.length;" in security
    assert 'row.parentNode.replaceChild(fresh, row)' in security
    assert 'api.request("/api/plants/security/move"' in security
    assert "other portal views could not refresh" in security
    # One role list gates the page everywhere: the button, its click handler and the route guard.
    # Assignee was once shown the button but bounced to the Dashboard by a stricter guard.
    assert 'var SECURITY_PAGE_ROLES = ["O&M Head", "Assignee", "Administration"];' in navigation
    assert 'if (security) security.hidden = !canOpenSecurity(role);' in navigation
    assert 'if (!canOpenSecurity(currentRole)) return;' in navigation
    assert 'navState.activeView === "security" && !canOpenSecurity(currentRole)' in navigation
    assert 'currentRole !== "Administration"' not in navigation


def test_requirements_page_is_the_plant_wise_catalogue_with_role_layouts(client):
    page = _page(client)
    navigation = (PORTAL_ASSETS / "js" / "navigation.js").read_text(encoding="utf-8")
    modules = (PORTAL_ASSETS / "js" / "modules.js").read_text(encoding="utf-8")
    requirements = (PORTAL_ASSETS / "js" / "requirements.js").read_text(encoding="utf-8")
    styles = (PORTAL_ASSETS / "css" / "requirements.css").read_text(encoding="utf-8")

    assert page.index('data-nav="security"') < page.index('data-nav="requirements"')
    assert '<span class="ep-nav-item__label">Requirements</span>' in page
    assert 'data-tab-view="requirements"' in page
    assert '"requirements": "/assets/js/requirements.js?v=' in page
    assert 'if (navState.activeView === "requirements") return ["requirements"];' in navigation
    assert "requirements: []," in modules

    # One module, two mounts: the Requirements page is the tickets, Spare Parts > All Plants is
    # the catalogue of numbers. Both read the same catalogue, fetched once.
    assert "global.Solar91PortalRequirements = { show: show, showCatalogue: showCatalogue };" in requirements
    assert "function ticketsBody()" in requirements and "function catalogueBody()" in requirements

    # Header and the four counts the brief names, all read from the server.
    assert "<h1>Requirements</h1>" in requirements
    assert "Requirements raised against the equipment catalogue." in requirements
    for label in ("Total Plants", "Total Equipment", "Total Sub-parts / Specifications", "Pending Requirements"):
        assert label in requirements
    for route in ("/api/requirements/catalogue", "/api/requirements/overview", "/api/requirements/plants?",
                  "/api/requirements/requests", "/items"):
        assert route in requirements
    # The all-plants matrix: plants down, equipment across under their categories, and the whole
    # page of plants with its quantities in one request.
    assert 'scope="col" class="ep-rq-mx__plant">Plant</th>' in requirements
    assert 'scope="colgroup" class="ep-rq-mx__cat' in requirements
    assert 'params.set("detail", "1");' in requirements
    assert "All categories" in requirements
    for label in ("Search Plant", "Search Equipment", "Search Sub-part / Specification", "Search Make",
                  "All Plants", "Request Status"):
        assert label in requirements
    # Opening a cell lists every sub-part with its make and number.
    for label in ("Sub Part / Specification", "Make", "No. of Items", "Not recorded"):
        assert label in requirements
    # One way to raise a requirement: the Requirements page header button. Nothing in the matrix,
    # the cards or a specification row raises one.
    assert requirements.count('data-rq-act="raise"') == 1
    for retired in ("raise-item", "raise-eq", "+ Raise Requirement", "+ Raise for equipment"):
        assert retired not in requirements
    # The All Plants view no longer links out to a plant's BOM page.
    for retired in ("open-bom", "ep-rq-bomlink", "Open this plant"):
        assert retired not in requirements
    # Its form walks plant > category > equipment > sub-part > make, with complete equipment too.
    # (The order on screen is checked in a browser: tests/test_requirements_page_ui.py.)
    for field in ("raisePlant", "raiseCategory", "raiseEquipment", "raiseSpec", "raiseMake", "raiseQty", "raiseRemark"):
        assert 'data-rq-field="' + field + '"' in requirements
    assert "Complete equipment — all sub-parts" in requirements
    assert "Number of Items Required" in requirements and "Submit Requirement" in requirements
    # Layout follows permission, never a role name: the server decides scope.
    assert 'function singleMode() { return !canManage(); }' in requirements
    code = re.sub(r"/\*.*?\*/", "", requirements, flags=re.S)
    code = re.sub(r"^\s*//.*$", "", code, flags=re.M)
    for role in ("Site Engineer", "O&M Head", "Assignee", "Administration", "Supervisor"):
        assert '"' + role + '"' not in code
    # One submission id per opened form, and the button is disabled while it is in flight.
    assert "submissionId: uuid()" in requirements
    assert 'if (!r || r.submitting) return;' in requirements
    assert "Solar91SidebarNotify.refresh" in requirements
    # Approval stays the existing maker-checker route.
    assert '"/api/inventory/requests/" + encodeURIComponent(id) + "/review"' in requirements

    # The older tickets keep their own section with paging and a status filter.
    assert "Existing Plant Requirements" in requirements
    assert 'return "/api/requirements?" + params.toString();' in requirements
    assert 'data-legacy-page="next"' in requirements

    # Soft, consistent colours: one tone per category, and the five status colours.
    for tone in ("green", "blue", "orange", "purple", "cyan", "yellow", "rose"):
        assert ".ep-rq-tone--" + tone + " " in styles
    for status in ("pending", "approved", "rejected", "in_progress", "completed"):
        assert ".ep-rq-status--" + status in styles
    assert "var(--ep-accent-soft)" in styles and "var(--ep-accent-strong)" in styles
    # The matrix keeps its plant column and headings in view, and scrolls inside its own box.
    assert ".ep-rq-mx .ep-rq-mx__plant {" in styles and "position: sticky;" in styles
    assert ".ep-rq-mxwrap {" in styles and "overflow: auto;" in styles
    # Narrow layouts stack rather than scroll sideways.
    assert "@container (max-width: 620px)" in styles
    assert "@media (max-width: 760px)" in styles


def test_site_engineers_reach_both_inventory_pages_and_the_server_scopes_them(client):
    """Spare Parts holds a plant's own equipment numbers now, so its page opens for them too."""
    navigation = (PORTAL_ASSETS / "js" / "navigation.js").read_text(encoding="utf-8")
    assert "if (spareParts) spareParts.hidden = !canOpenSpareParts(role);" in navigation
    assert "if (inventoryGroup) inventoryGroup.hidden = !canOpenInventory(role);" in navigation
    assert 'var REQUIREMENTS_PAGE_ROLES = ["O&M Head", "Assignee", "Administration", "Site Engineer", "Supervisor"];' in navigation


def test_inventory_management_group_holds_requirements_and_spare_parts(client):
    """Requirements moved under Inventory Management; Spare Parts joined it beside."""
    page = _page(client)
    navigation = (PORTAL_ASSETS / "js" / "navigation.js").read_text(encoding="utf-8")
    modules = (PORTAL_ASSETS / "js" / "modules.js").read_text(encoding="utf-8")

    assert '<span class="ep-nav-item__label">Inventory Management</span>' in page
    group = page[page.index('data-nav-group="inventory"'):]
    group = group[:group.index("</div>\n        </div>") + 1]
    # Both pages live inside that one group, Requirements first.
    assert group.index('data-nav="requirements"') < group.index('data-nav="spare-parts"')
    assert '<span class="ep-nav-item__label">Spare Parts</span>' in group

    # Spare Parts is a real page with its own lazily fetched module, not a stub.
    assert 'data-tab-view="spare-parts"' in page
    assert "data-spare-parts-host" in page
    assert '"spare-parts": "/assets/js/spare-parts.js?v=' in page
    assert 'if (navState.activeView === "spare-parts") return ["spare-parts"];' in navigation
    # Its All Plants tab is the catalogue the requirements module owns, so that module comes too.
    assert '"spare-parts": ["table-sort", "table-column-filter", "requirements"]' in modules
    spare = (PORTAL_ASSETS / "js" / "spare-parts.js").read_text(encoding="utf-8")
    assert "Solar91PortalRequirements.showCatalogue(panel)" in spare
    assert '[["stock", "Stock"], ["catalogue", portfolio() ? "All Plants" : "My Plant"]]' in spare
    assert 'data-sp-tab' in spare

    # Its two dots are the low-stock and out-of-stock counts, amber and red, no capsules.
    assert 'data-nav-notify="spare_parts_low"' in group
    assert 'data-nav-notify="spare_parts_out"' in group
    assert "ep-nav-notify--amber" in group and "ep-nav-notify--red" in group


def test_spare_parts_never_asks_the_browser_to_decide_who_may_see_warehouse_stock(client):
    """Scope is the server's answer; the page only renders what /locations returned."""
    spare = (PORTAL_ASSETS / "js" / "spare-parts.js").read_text(encoding="utf-8")
    assert "/api/inventory/locations" in spare
    assert "/api/inventory/stock" in spare
    # No role name in the executable code. Comments may name roles to explain the rule; what
    # must not exist is a branch in this file that decides visibility from one.
    code = re.sub(r"/\*.*?\*/", "", spare, flags=re.S)
    code = re.sub(r"^\s*//.*$", "", code, flags=re.M)
    for role in ("Site Engineer", "O&M Head", "Assignee", "Administration"):
        assert role not in code, f"{role} must not be a client-side visibility rule"


def test_the_catalogue_page_decides_its_own_approval_wording_from_the_data_not_the_role(client):
    """A first entry is saved; only a change to an entered number waits (migrations 077, 078)."""
    rq = (PORTAL_ASSETS / "js" / "requirements.js").read_text(encoding="utf-8")
    assert 'return !!(known && known.source === "manual");' in rq
    assert "/api/requirements/quantity-history?" in rq
    # The history box and the Remove button are gated on permissions, never on a role name.
    assert 'function canPurge() { return can("requirements.purge"); }' in rq
    assert 'if (!canManage()) return "";' in rq
    # Role names appear in this file only as wording a person reads. What must not exist is a
    # branch that decides what someone may do by comparing their role.
    code = re.sub(r"/\*.*?\*/", "", rq, flags=re.S)
    code = re.sub(r"^\s*//.*$", "", code, flags=re.M)
    assert not re.search(r"\brole\s*[=!]==?", code), "visibility must come from can(), not the role"
    # Removing a legacy ticket asks first, and says it cannot be undone from the portal.
    assert 'data-rq-act="legacy-remove"' in rq
    assert "cannot be brought back from here" in rq
    assert 'method: "DELETE"' in rq


def test_a_stock_operation_picks_its_item_from_the_equipment_catalogue(client):
    """Not from ``inventory_catalogue``, which holds a row only once a sub-part was requested.

    That list is why a plant with no requirement history saw an empty "Select item" and could not
    record a receipt. The pick list is read per location, because the available figures that decide
    what may be taken out of a location are that location's own.
    """
    spare = (PORTAL_ASSETS / "js" / "spare-parts.js").read_text(encoding="utf-8")
    assert "/api/inventory/catalogue/for-location?location_id=" in spare
    assert "/api/inventory/catalogue?limit=" not in spare
    # Category > item > sub part > make, and the sub-part id is what the server is told.
    for name in ('name="category"', 'name="equipment"', 'name="item_id"', 'name="make"'):
        assert name in spare
    assert "requirement_item_id: item.id" in spare
    assert "catalogue_id" not in spare
    # Only what a location holds may be taken off it.
    assert 'var TAKES_OUT = ["Material Consumption", "Stock Out", "Stock Transfer"];' in spare
    assert "Number(row.available) > 0" in spare
    # The three operations that could not be submitted at all before now ask for what they need.
    for name in ('name="destination_location_id"', 'name="counted_quantity"', 'name="condition"'):
        assert name in spare


def test_inverter_issue_description_and_refresh_are_wired():
    overview = (PORTAL_ASSETS / "js" / "overview.js").read_text(encoding="utf-8")
    inverter_health = (PORTAL_ASSETS / "js" / "inverter-health.js").read_text(encoding="utf-8")
    issues = (PORTAL_ASSETS / "js" / "site-issues.js").read_text(encoding="utf-8")
    styles = (PORTAL_ASSETS / "css" / "plant-details.css").read_text(encoding="utf-8")

    assert '{ key: "issuedesc", label: "Issue description"' in inverter_health
    assert '"Issue description", typeConfig.type === "string" ? "Working %" : "Running %", "Open tickets"' in inverter_health
    assert 'return ticket.equipment_running === false;' in inverter_health
    assert 'class="ep-ih__plant-table"' not in inverter_health
    assert 'Per-plant health' not in inverter_health
    assert "refreshInverterHealth()" in overview
    assert "overview.refreshInverterHealth()" in issues


def test_merged_health_controls_and_compact_close_drawer():
    issues = (PORTAL_ASSETS / "js" / "site-issues.js").read_text(encoding="utf-8")
    styles = (PORTAL_ASSETS / "css" / "plant-details.css").read_text(encoding="utf-8")

    assert '(context.plantDetailsMerged ? "" : headerControls)' in issues
    assert "'<h2>Health</h2><span class=\"ep-pd__open-count\">' + openCount + ' open</span>'" in issues
    assert 'headerControls +' in issues
    assert 'data-issue-full-details' in issues
    assert 'var showLegacySerial = !isBreakdown;' in issues
    assert 'global.localStorage.getItem(issueDetailsPreferenceKey())' in issues
    assert 'global.localStorage.setItem(issueDetailsPreferenceKey()' in issues
    assert 'data-issue-close-form' in issues
    assert '<textarea name="remark" rows="3" maxlength="2000" required>' in issues
    assert '<select name="resolved" required>' in issues
    # "Send back to" now names the status the ticket actually came from (`status_from`), rather
    # than always saying "In Progress"; In Progress remains the fallback when none was recorded.
    assert 'Confirm closure' in issues
    assert "'>Send back to ' + escape(closureReturnStatus)" in issues
    assert 'request.status_from || "In Progress"' in issues
    assert '.ep-pd__health-head' in styles and 'flex-wrap: wrap' in styles


def test_portal_route_redirects_to_the_app(client):
    moved = client.get("/portal", follow_redirects=False)
    assert moved.status_code == 308
    assert moved.headers["location"] == "/"


def test_sign_in_gate_loads_before_the_portal_application(client):
    page = _page(client)
    gate = page.index("/static/js/auth-gate.js")
    app_boot = page.index("/assets/js/app.js")
    assert gate < app_boot, "the access panel must be defined before the app boots"
    # The panel keeps its own stylesheet, unchanged.
    assert "/static/css/login.css" in page


def test_login_access_uses_real_users_and_hides_categories_from_settings(client):
    page = _page(client)
    settings = (PORTAL_ASSETS / "js" / "settings.js").read_text(encoding="utf-8")
    assert "Login access" in page and "data-nav=\"settings\"" in page
    assert 'request("/api/users")' in settings
    assert "/api/users/invite" in settings
    assert "Arun Demo" not in settings and "Demo invite" not in settings
    assert "Solar91PortalCategories" not in settings
    assert "data-categories-host" not in settings
    # Portfolio access is independent of the dedicated plant PM responsibility editor.
    assert "Scope · Module Cleaning" not in settings
    assert "Scope · Preventive Maintenance" not in settings and "Scope · Health" not in settings
    assert "data-settings-washing-plants" not in settings
    assert "Equipment responsibility" in settings
    assert 'data-settings-action="edit-equipment"' in settings
    assert "/api/equipment-responsibilities" in settings
    assert 'data-settings-action="edit-pm-responsibility"' in settings
    assert '"/pm-responsibility"' in settings
    assert 'values.getAll("pm_plants")' in settings
    # Site Engineers can be assigned one or more plants here.
    assert 'var plantsRequired = role === "Site Engineer";' in settings
    assert "Select one or more plants." in settings
    assert "Role &amp; plant assignments" not in settings
    # The Photo storage card carries the retention window and the one-off sweep.
    assert "/api/photos/retention" in settings
    assert "data-settings-retention-days" in settings and "data-settings-purge-days" in settings
    settings_render = settings.split("function render() {", 1)[1].split("// Declared here", 1)[0]
    assert settings_render.index("renderEquipmentPanel(canManage)") < settings_render.index("renderStorageCard(canManage)")


def test_photo_storage_panel_clears_a_date_range_without_opening_supabase():
    """The Photo storage card carries the date-range tool, its two actions and its guard rails."""
    settings = (PORTAL_ASSETS / "js" / "settings.js").read_text(encoding="utf-8")
    styles = (PORTAL_ASSETS / "css" / "settings.css").read_text(encoding="utf-8")

    # Both endpoints are called, and the check is explicitly a dry run.
    assert '"/api/photos/bulk-delete"' in settings
    assert "dry_run: true" in settings and "dry_run: false" in settings
    # A range, and the optional plant and record-type filters.
    for field in ("from", "to", "plantId", "linkType"):
        assert 'data-clear-field="%s"' % field in settings
    assert '["unlinked", "Unlinked"]' in settings
    # The three actions the panel offers, kept distinct.
    for action in ("clear-check", "clear-purge", "clear-delete"):
        assert 'data-settings-action="%s"' % action in settings
    # Deleting permanently is unlocked only by typing the count from the dry run.
    assert 'data-clear-field="confirmCount"' in settings
    assert 'typed !== String(preview.photos)' in settings
    # Changing a filter throws the measurement away, so a stale screen cannot authorise more.
    assert "resetClearPreview()" in settings
    # The panel is drawn for the three roles the API allows, and no one else.
    assert 'var PHOTO_STORAGE_ROLES = ["O&M Head", "Administration", "Assignee"];' in settings
    assert "canClearPhotoStorage()" in settings
    # Touch targets and a phone-width layout.
    assert ".ep-settings__clear-filters input," in styles
    assert "min-height: 44px;" in styles
    assert "@media (max-width: 560px) {" in styles


def test_login_access_sidebar_icon_and_toggle_are_sized_and_scoped():
    styles = (PORTAL_ASSETS / "css" / "layout.css").read_text(encoding="utf-8")
    nav = (PORTAL_ASSETS / "js" / "navigation.js").read_text(encoding="utf-8")
    assert ".ep-sidebar__settings .ep-nav-icon { width: 16px; height: 16px; }" in styles
    assert ".ep-shell.is-login-access:not(.is-sidebar-collapsed) [data-sidebar-toggle]" in styles
    assert 'classList.toggle("is-login-access", navState.activeView === "settings")' in nav


def _on_disk(url_path: str) -> Path:
    """Map a served URL to its file: /assets/... -> assets/..., /static/... -> frontend/static/..."""
    if url_path.startswith("/assets/"):
        return ROOT / "assets" / url_path[len("/assets/"):]
    return ROOT / "frontend" / "static" / url_path[len("/static/"):]


def test_every_referenced_asset_exists(client):
    page = _page(client)
    referenced = set(re.findall(r'(?:href|src)="(/(?:assets|static)/[^"?]+)', page))
    assert referenced, "the page should reference local assets"
    missing = [path for path in sorted(referenced) if not _on_disk(path).is_file()]
    assert missing == [], f"page references files that do not exist: {missing}"
    assert (PORTAL_ASSETS / "js" / "security.js").is_file()
    assert (PORTAL_ASSETS / "css" / "security.css").is_file()


def test_assets_are_content_hashed_for_cache_busting(client):
    page = _page(client)
    for asset in ("/assets/js/app.js", "/assets/css/tokens.css", "/static/js/auth-gate.js"):
        assert re.search(re.escape(asset) + r"\?v=[0-9a-f]{12}", page), f"{asset} is not content-hashed"


SECRET_MARKERS = ("sk_live", "sk_test", "service_role", "sb_secret_", "SUPABASE_SERVICE_ROLE_KEY",
                  "DATABASE_URL", "SOLARSMART_API_KEY", "solarsmart_api_key")


def test_homepage_does_not_embed_production_tokens(client):
    page = _page(client)
    config = re.search(r'<script id="s91-config"[^>]*>(.*?)</script>', page, re.S)
    assert config, "the page must publish its public auth config as JSON"
    parsed = json.loads(config.group(1))
    assert set(parsed) == {"authProvider", "supabaseUrl", "supabaseAnonKey"}
    assert parsed["authProvider"] == "supabase"
    # Only the anon (publishable) key may ever reach the browser.
    for secret in SECRET_MARKERS:
        assert secret not in page


def test_a_signed_thumbnail_response_embeds_no_production_token(client, db, monkeypatch):
    """Thumbnails are now fetched by the browser from Storage, so the URL list is scanned too:
    a signed URL is a signature over one object and must carry nothing else."""
    import app.storage.service as storage_service
    from app.core.config import Settings
    from app.core.models import Plant, SitePhoto
    from tests.conftest import login_user

    login_user(client, db, role="O&M Head", email="signed-url-scan@example.com")
    site = Plant(site_code="SIGN01", plant_name="Signed URL Scan Plant")
    db.add(site)
    db.commit()
    photo = SitePhoto(plant_id=site.id, uploader_name="Scan", category="other",
                      storage_path="site-photos/a.webp", thumbnail_path="site-photo-thumbnails/a.webp",
                      file_name="a.webp", content_type="image/webp", size_bytes=1024)
    db.add(photo)
    db.commit()

    key = "sb_secret_service_role_scan_key"

    class _Signed:
        status_code = 200

        @staticmethod
        def json():
            return {"signedURL": "/object/sign/evidence/site-photo-thumbnails/a.webp?token=sig"}

    monkeypatch.setattr(storage_service, "get_storage_http_client",
                        lambda: type("C", (), {"post": lambda self, *a, **k: _Signed()})())
    monkeypatch.setattr("app.photos.router.SupabaseStorage", lambda: storage_service.SupabaseStorage(
        Settings(supabase_url="https://project.supabase.co", supabase_service_role_key=key,
                 supabase_storage_bucket="evidence", database_url="sqlite://")))

    response = client.get("/api/photos/thumbnails", params={"ids": str(photo.id)})
    assert response.status_code == 200, response.text
    body = response.text
    assert "token=sig" in body, "the browser does get the signature it needs"
    assert key not in body
    for secret in SECRET_MARKERS:
        assert secret not in body, secret
    assert key not in str(dict(response.headers))
    # And the URL list itself must not be stored anywhere: it stops working.
    assert response.headers["Cache-Control"] == "no-store"


def test_solarsmart_api_key_never_reaches_a_client_side_file(client):
    """The generation key is server-only: it is a bearer token sent from app/generation/client.py.

    The page is checked above; this walks every file the browser is served, because a key
    pasted into a script or a stylesheet would be just as public as one in the HTML.
    """
    settings = get_settings()
    page = _page(client)
    assert settings.solarsmart_base_url  # the default is public and may appear; the key may not
    served = [
        path
        for folder in (PORTAL_ASSETS, ROOT / "frontend" / "static", ROOT / "frontend" / "templates")
        for path in folder.rglob("*")
        if path.is_file() and path.suffix in {".js", ".css", ".html", ".json", ".map"}
    ]
    assert served, "no client-side files were found to scan"
    for path in served:
        text = path.read_text(encoding="utf-8", errors="ignore")
        for secret in ("SOLARSMART_API_KEY", "solarsmart_api_key", "solarsmartApiKey"):
            assert secret not in text, f"{path.name} mentions the SolarSmart key"

    # The auth config endpoint is the one place the server deliberately publishes settings.
    config = client.get("/api/auth/config")
    body = config.text if config.status_code == 200 else ""
    for secret in ("solarsmart", "SOLARSMART"):
        assert secret not in body
    assert "solarsmart" not in page.lower()


def test_overview_area_filter_and_operational_trend_controls_are_wired(client):
    page = _page(client)
    overview = (PORTAL_ASSETS / "js" / "overview.js").read_text(encoding="utf-8")
    adapter = (PORTAL_ASSETS / "js" / "data-adapter.js").read_text(encoding="utf-8")
    styles = (PORTAL_ASSETS / "css" / "components.css").read_text(encoding="utf-8")
    overview_markup = page[page.index('data-tab-view="overview"'):page.index('data-tab-view="info-health"')]

    assert 'data-filter="district"' in overview_markup
    assert "data-filter=\"period\"" not in overview_markup
    assert "data-trend-metric" not in overview_markup
    # The chart's own From / To / Apply are gone. They were wired to nothing and were hidden from
    # JavaScript after the data loaded, so a hard refresh painted them and a failed load left them
    # on screen. The Range selector in the filter bar is the one date control.
    assert "data-trend-from" not in overview_markup and "data-trend-to" not in overview_markup
    assert "data-trend-apply" not in overview_markup
    assert 'data-filter="date"' in overview_markup
    assert '<option value="last-month">Last month</option>' in overview_markup
    assert "districtsByKey" in overview and "(plant.district || \"\").trim()" in overview
    assert 'filters.district === "__all" || districtKey(plant.district) === districtKey(filters.district)' in overview
    assert overview.count("if (!districtMatches(plant)) return false;") == 1   # the tile rows
    # Picking a plant narrows SPV + district to it; All plants / an emptied plant box resets both.
    assert "syncLocationFilters(row ? row.plant : null);" in overview
    assert 'if (!plantInput.value.trim() && filters.plant !== "__all") selectPlantFilter("__all");' in overview
    assert "selectPlantFilter(code);" in overview
    # The Overview is the metric tiles and nothing else: the trend chart was removed from the tab,
    # markup and script alike, so the tiles fit one screen without scrolling.
    assert "data-overview-trend-chart" not in overview_markup
    assert "ep-overview-trend" not in overview_markup
    assert "renderTrendChart" not in overview
    assert "fetchPortfolioTrend" not in overview
    assert 'data-overview-metrics' in overview_markup
    # The adapter keeps the endpoint it already exposed; only the Overview stopped calling it.
    assert "/api/portal/overview/trend?" in adapter


def test_dashboard_last_month_selects_the_full_previous_calendar_month():
    overview = (PORTAL_ASSETS / "js" / "overview.js").read_text(encoding="utf-8")
    assert 'period === "last-month"' in overview
    assert 'endDate = shiftDate(today.slice(0, 8) + "01", -1);' in overview
    assert 'startDate = endDate.slice(0, 8) + "01";' in overview
    assert "fromDate.value = startDate;" in overview
    assert "toDate.value = endDate;" in overview


def test_overview_filters_keep_full_options_and_metric_tiles_open_scoped_pages():
    overview = (PORTAL_ASSETS / "js" / "overview.js").read_text(encoding="utf-8")
    page = TEMPLATE.read_text(encoding="utf-8")
    pm = (PORTAL_ASSETS / "js" / "pm-tracking.js").read_text(encoding="utf-8")

    assert "syncDependentOptions" not in overview
    assert "const matched = allRows.filter(({ plant }) =>" in overview
    assert 'filters[filterName] = ev.target.value;' in overview
    assert 'data-overview-destination="${c.destination}"' in overview
    assert 'destination: "pm"' in overview
    assert 'destination: "washing"' in overview
    assert 'destination: "health"' in overview
    assert "global.Solar91PortalNav.selectView(destination, dateRange)" in overview
    assert 'filters.plant === "__all" ? null : filters.plant' in overview
    assert "global.Solar91PortalNav.selectPlantPage(filters.plant, destination, dateRange, row.plant)" in overview
    # Action tiles are real buttons; the placeholder is intentionally static.
    assert '<button type="button" class="ep-metric ep-metric--${c.tone}"' in overview
    assert 'title: generationCoverage ? `Generation (${generationCoverage})` : "Generation",' in overview
    assert "placeholder: true" in overview
    assert 'class="ep-metric ep-metric--${c.tone} ep-metric--placeholder"' in overview
    assert "aria-label=\"${photo?'View':'Add'} ${phase} photo${PM_SLOTS>1?' '+slot:''}\"" in pm
    assert "Avg Daily Generation" in overview
    assert "Yesterday's Generation" in overview
    # The em-dash stays the no-data state even though the tile now carries real figures:
    # a plant with no SolarSmart mapping, or a day with no report, must not read as a zero.
    assert 'class="ep-generation__value">— <small>(${fmt.escape(unit)})</small>' in overview
    assert 'class="ep-generation__value">${fmt.escape(kilowattText(value))}<small>(${fmt.escape(unit)})</small>' in overview
    # Figures are shown as the stored kWh reading and the tile scales nothing, so what is read
    # here is what was reported. The daily average is labelled kWh/day to match that reading;
    # Yesterday's Generation still carries the kW label the O&M team asked for.
    assert "const kilowattText = (kwh) =>" in overview
    assert "kwh / 1000" not in overview
    assert 'c.generation.avgDaily, "kWh/day"' in overview
    assert 'c.generation.yesterday, "kW"' in overview
    assert "generationFigures()" in overview
    assert "generationStatus()" in overview
    assert "No SolarSmart sites mapped; sync skipped." in overview
    # A partly mapped portfolio is normal and says nothing under the figures. The counts stay
    # in the payload; the sentence that used to sit here does not.
    assert "totals include available daily reports only." not in overview
    assert "plants are mapped" not in overview
    assert 'class="ep-generation__status" role="status"' in overview
    # Each figure carries its change against the period before, and the window's reported days
    # are drawn as one line. Neither invents a value: a null change renders nothing, and fewer
    # than two reported days keeps the plain band.
    assert "const generationDelta = (percent) =>" in overview
    assert 'if (percent === null || percent === undefined) return "";' in overview
    assert "const generationChart = (series) =>" in overview
    assert 'class="ep-generation__area"' in overview and 'class="ep-generation__line"' in overview
    assert "loadGeneration(false, startDate, endDate)" in overview
    assert "data.fetchGeneration(startDate, endDate)" in overview
    assert "generation.window.start === generation.window.end" in overview
    # A partly mapped portfolio is told in the heading -- "Generation (41/43)" -- and no longer
    # in a sentence under the figures, which is the one thing on the tile nobody needed to read.
    assert "generationCoverageLabel()" in overview
    assert "`Generation (${generationCoverage})`" in overview
    assert "return `${coverage.mappedPlants}/${coverage.plantsInScope}`;" in overview
    assert "generation totals include mapped plants only." not in overview
    assert "plants mapped;" not in overview
    assert 'role="link" tabindex="0"' not in overview
    navigation = (PORTAL_ASSETS / "js" / "navigation.js").read_text(encoding="utf-8")
    assert "selectView: selectView" in navigation
    assert ">All SPV</option>" in page
    assert 'Filter by SPV' in page


def test_overview_plant_combo_reopens_full_list_and_range_accepts_one_day():
    """Two fixes to the Overview filter bar, both of them about not having to clear first.

    * The plant box held the selected plant's name, and the box's own text was being used as
      the search term, so reopening the list showed only the plant already chosen: switching
      plants meant going through "All plants" first. The typed text is a search term only
      when it is not simply the current selection read back.
    * The custom-date form only took a span. One day is now its own mode, routed through the
      same ``applyRange`` so a single date is validated and fetched like any other period.
    """
    overview = (PORTAL_ASSETS / "js" / "overview.js").read_text(encoding="utf-8")
    page = TEMPLATE.read_text(encoding="utf-8")

    assert "function selectedPlantLabel()" in overview
    assert 'if (filters.plant === "__all") return "";' in overview
    assert "const showsSelection = typed !== \"\" && typed === selectedPlantLabel();" in overview
    assert 'renderPlantOptions(showsSelection ? "" : typed);' in overview
    # Typing then replaces the label instead of appending to it.
    assert "if (showsSelection) plantInput.select();" in overview

    assert 'data-date-mode="range"' in page and 'data-date-mode="single"' in page
    assert "data-date-range-inputs" in page and "data-date-single-inputs" in page
    assert 'type="date" data-date-on' in page
    assert "function setDateMode(mode, apply)" in overview
    assert 'applyRange(onDate.value, onDate.value);' in overview
    assert "onDate.max = today;" in overview
    # Revealing the form must not fire a request for a period nobody chose, which is what the
    # `apply` argument is for. The "Clear view" button that used to call setDateMode('range',
    # false) was retired in commit f743663 -- handler, markup and CSS together -- so only the
    # guard itself is asserted here, not a caller that no longer exists.
    assert "if (!apply) return;" in overview
    assert "function activeDateMode()" in overview
    assert ".ep-date-mode button.is-active" in (
        (PORTAL_ASSETS / "css" / "components.css").read_text(encoding="utf-8")
    )


def test_overview_range_and_trend_requests_are_cached_deduped_and_bounded():
    """The Overview refetches on every filter change, so repeats must not reach the API.

    Guards the four properties that make that safe: a repeat is served from
    cache, concurrent identical calls share one request, a failure is never
    cached, and the cache cannot grow without bound.
    """
    script = """
      global.window = global;
      let calls = 0;
      const urls = [];
      let fail = false;
      global.Solar91PortalAPI = {
        request: (url) => { calls++; urls.push(url); return fail ? Promise.reject(new Error('boom'))
                                                                 : Promise.resolve({ rows: [], totals: {} }); },
        normalizePlant: (p) => p,
        plants: () => Promise.resolve([])
      };
      require('./assets/js/data-adapter.js');
      const d = global.Solar91PortalData;
      const fail_if = (cond, msg) => { if (cond) throw new Error(msg); };

      (async () => {
        // A repeated range costs one request, not three.
        calls = 0;
        await d.fetchPortfolioRange('2026-10-01', '2026-10-31');
        await d.fetchPortfolioRange('2026-10-01', '2026-10-31');
        await d.fetchPortfolioRange('2026-10-01', '2026-10-31');
        fail_if(calls !== 1, 'repeated range made ' + calls + ' requests, expected 1');
        calls = 0;
        urls.length = 0;
        await d.fetchGeneration('2026-10-04', '2026-10-04');
        await d.fetchGeneration('2026-10-04', '2026-10-04');
        await d.fetchGeneration('2026-10-05', '2026-10-05');
        fail_if(calls !== 2, 'generation date ranges were not cached by selection');
        fail_if(!urls[0].includes('start_date=2026-10-04') ||
                !urls[0].includes('end_date=2026-10-04') ||
                !urls[1].includes('start_date=2026-10-05'),
          'generation date selection was not sent to the API');
        calls = 0;
        urls.length = 0;
        await d.fetchPortfolioRange('2026-10-01', '2026-10-31', 'PM-NORTH');
        await d.fetchPortfolioRange('2026-10-01', '2026-10-31', 'PM-SOUTH');
        fail_if(calls !== 2 || !urls.every(url => url.includes('&site_code=')),
          'plant-scoped range requests were not kept distinct');

        // Concurrent identical trend calls share one in-flight request.
        calls = 0;
        await Promise.all([
          d.fetchPortfolioTrend('2026-10-01', '2026-10-31', ['A', 'B']),
          d.fetchPortfolioTrend('2026-10-01', '2026-10-31', ['B', 'A'])
        ]);
        fail_if(calls !== 1, 'concurrent trend made ' + calls + ' requests, expected 1');

        // A write invalidates, so the next read is fresh rather than stale.
        calls = 0;
        d.invalidate();
        await d.fetchPortfolioRange('2026-10-01', '2026-10-31');
        fail_if(calls !== 1, 'invalidate() did not force a refetch');

        // A failed request must not be cached, or the error would stick.
        fail = true;
        calls = 0;
        await d.fetchPortfolioTrend('2026-08-01', '2026-08-31', []).catch(() => {});
        fail = false;
        await d.fetchPortfolioTrend('2026-08-01', '2026-08-31', []).catch(() => {});
        fail_if(calls !== 2, 'a failure was cached; retry made ' + calls + ' requests, expected 2');

        // The cache is bounded: the oldest entry is evicted, not kept forever.
        await d.fetchPortfolioRange('2020-01-01', '2020-01-02');
        for (let i = 1; i <= 40; i++) {
          await d.fetchPortfolioRange('2021-01-01', '2021-02-' + String(i).padStart(2, '0'));
        }
        calls = 0;
        await d.fetchPortfolioRange('2020-01-01', '2020-01-02');
        fail_if(calls !== 1, 'the cache is unbounded: the oldest entry was never evicted');
      })().catch((error) => { console.error(error.message); process.exit(1); });
    """
    run = subprocess.run(["node", "-e", script], cwd=ROOT, capture_output=True, text=True, timeout=30)
    assert run.returncode == 0, run.stderr or run.stdout


def test_overview_no_longer_requests_a_trend_for_filter_changes():
    overview = (PORTAL_ASSETS / "js" / "overview.js").read_text(encoding="utf-8")
    # The chart is gone, so changing plant, district or company redraws the tiles and asks for nothing else.
    assert "trendTimer" not in overview
    assert "reloadTrendForFilters" not in overview
    assert "recomputeAndRender();" in overview


def test_register_import_export_is_offered_beside_raise_issue_and_set_up_pm():
    page = TEMPLATE.read_text(encoding="utf-8")
    register = (PORTAL_ASSETS / "js" / "register-io.js").read_text(encoding="utf-8")
    issues = (PORTAL_ASSETS / "js" / "site-issues.js").read_text(encoding="utf-8")
    calendar = (PORTAL_ASSETS / "js" / "operations-calendar.js").read_text(encoding="utf-8")
    styles = (PORTAL_ASSETS / "css" / "components.css").read_text(encoding="utf-8")

    # The shared control is fetched with the pages that use it (modules.js), not on every page load.
    assert '"register-io": "/assets/js/register-io.js"' in page
    assert '<script defer src="/assets/js/register-io.js"' not in page
    modules = (PORTAL_ASSETS / "js" / "modules.js").read_text(encoding="utf-8")
    assert '"site-issues": ["table-sort", "table-column-filter", "register-io", "photo-evidence", "drafts"]' in modules
    assert '"operations-calendar": ["register-io", "photo-evidence", "extra-cleaning", "drafts"]' in modules

    # It points at the importers that already existed, plus the new downloads.
    for url in ("/api/issues/import", "/api/issues/import/template", "/api/issues/export",
                "/api/pm-plan/import", "/api/pm-plan/import/template", "/api/pm-plan/export"):
        assert url in register, url
    assert 'url = register.exportUrl + "/selected"' in register
    assert '@router.post("/export/selected"' in (ROOT / "app" / "issues" / "router.py").read_text(encoding="utf-8")

    # Import is two steps: the file is validated with dry_run before anything is written. Both
    # steps go through uploadParams, so a register's own upload options (the PM cycle start) are
    # on the check AND the save — a dry run checked under different parameters than the save
    # would describe work that is not what gets created.
    assert 'dry_run: dryRun ? "true" : "false"' in register
    assert "uploadParams(true)" in register and "uploadParams(false)" in register

    # Mounted beside each primary action, not replacing it.
    assert 'Solar91RegisterIO.controls("issues"' in issues
    assert 'exportIds: function ()' in issues
    assert 'rowsFor(active.context).map(function (issue) { return issue.dbId; })' in issues
    assert 'downloadOptions = { method: "POST", body: { issue_ids: options.exportIds() || [] } };' in register
    assert 'function downloadFile(url, fallbackName, options)' in (PORTAL_ASSETS / "js" / "portal-api.js").read_text(encoding="utf-8")
    assert "currently loaded issues matching the active filters" in register
    assert 'data-issue-action="raise"' in issues
    assert 'Solar91RegisterIO.controls("pm"' in calendar
    assert 'data-calendar-action="open-pm-setup"' in calendar
    assert ".ep-sheet-io__button" in styles


def test_pm_upload_can_follow_each_plants_cycle_plan():
    """The PM upload sends follow_cycle and cycle_start.

    A stored cycle plan becomes work orders by exactly one route: /api/pm-plan/import with
    follow_cycle and a cycle_start. Without them the importer dates rows from the file's own Start
    date column and the plans have no effect on anything the register shows, which is how a
    portfolio of configured plants ended up with an empty PM page.
    """
    register = (PORTAL_ASSETS / "js" / "register-io.js").read_text(encoding="utf-8")
    styles = (PORTAL_ASSETS / "css" / "components.css").read_text(encoding="utf-8")

    options = register[register.index("      options: {"):]
    options = options[:options.index("\n      }\n")]
    assert 'data-sheet-option="follow_cycle"' in options
    assert 'data-sheet-option="cycle_start"' in options
    assert 'type="month"' in options, "a cycle runs from the first day of a calendar month"
    assert 'cycle_start: month.value + "-01"' in options
    assert 'follow_cycle: "true"' in options
    # Unticked means the file's own Start date column decides, so neither parameter is sent.
    assert "if (!follow || !follow.checked) return {};" in options
    # A month must be chosen rather than silently falling back to the server's default.
    assert "Choose the month the PM cycle starts in." in options

    # Changing an option invalidates the dry run it was checked against.
    change = register[register.index('if (event.target.hasAttribute("data-sheet-option"))'):]
    assert "check();" in change[:300]

    assert ".ep-sheet-io__options" in styles


def test_register_import_is_gated_on_the_same_permission_as_creating_the_record():
    issues = (PORTAL_ASSETS / "js" / "site-issues.js").read_text(encoding="utf-8")
    calendar = (PORTAL_ASSETS / "js" / "operations-calendar.js").read_text(encoding="utf-8")
    # Uploading issues raises tickets, so it follows canRaise; the PM plan follows PM setup rights.
    assert "canImport: state.canRaise" in issues
    assert "canImport: canManagePMSetup()" in calendar


def test_pm_setup_offers_all_plants_all_parts_and_all_tasks():
    calendar = (PORTAL_ASSETS / "js" / "operations-calendar.js").read_text(encoding="utf-8")
    assert 'var ALL_PLANTS = "__all"' in calendar
    assert 'var ALL_PARTS = "All parts"' in calendar
    assert 'var ALL_TASKS = "All tasks"' in calendar
    # Offered at the top of each list, beside the specific choices.
    assert "[ALL_PARTS].concat(partOptions)" in calendar
    assert "[ALL_TASKS].concat(taskOptions)" in calendar
    assert ">All plants (" in calendar
    # "All parts" must not be treated as a part name when narrowing the task list.
    assert 'item.part === ALL_PARTS ? "" : item.part' in calendar


def test_root_url_opens_the_portal_with_its_sign_in_gate_without_redirecting(client):
    """Typing the bare site URL must land on the portal itself, not a redirect or a landing page."""
    response = client.get("/")
    assert response.status_code == 200
    assert response.history == [], "the root URL must serve the portal directly"
    assert "text/html" in response.headers["content-type"]
    page = response.text
    assert '<div id="app">' in page and 'class="ep-shell"' in page
    # The sign-in panel loads before the application that boots behind it.
    assert "/static/js/auth-gate.js" in page
    # The old /portal bookmark still arrives at the same place.
    legacy = client.get("/portal", follow_redirects=False)
    assert legacy.status_code == 308 and legacy.headers["location"] == "/"


def test_portal_is_not_offered_to_search_engines(client):
    """A sign-in-gated operations portal has nothing to index; being listed only advertises the login."""
    robots = client.get("/robots.txt")
    assert robots.status_code == 200
    assert robots.headers["content-type"].startswith("text/plain")
    assert "User-agent: *" in robots.text and "Disallow: /" in robots.text
    assert '<meta name="robots" content="noindex, nofollow"/>' in client.get("/").text


def test_shared_link_carries_a_preview_card_and_a_canonical_url(client):
    page = client.get("/").text
    for tag in ('property="og:type"', 'property="og:title"', 'property="og:description"',
                'property="og:url"', 'property="og:image"', 'name="twitter:card"'):
        assert tag in page, tag
    assert 'rel="canonical"' in page
    # Absolute, or a crawler and a chat client cannot resolve them.
    for attr in re.findall(r'(?:og:url|og:image)" content="([^"]+)"', page):
        assert attr.startswith("http"), attr
    assert re.search(r'<link rel="canonical" href="https?://[^"]+/"', page)
    # theme-color was already declared once; the preview tags must not duplicate it.
    assert page.count('name="theme-color"') == 1


def test_record_washing_keeps_the_last_cycle_open_for_extra_washing():
    """A plant that washes again after all three cycles are full must still get rows for those days.

    Cycles 1 and 2 hand the month over to the next cycle on the day they fill, so their grid stops
    there. The last cycle has nothing to hand over to - the backend keeps later days on it as extra
    washing - so closing its grid on the completion date hid work that was really done.
    """
    script = """
      global.window = global;
      global.document = { querySelector: () => null, querySelectorAll: () => [], addEventListener: () => {} };
      global.Solar91PortalFormat = { escape: (s) => String(s == null ? '' : s) };
      global.Solar91PortalAPI = { request: () => Promise.resolve({}), can: () => true,
                                  currentUser: () => ({ role: 'O&M Head' }) };
      const fs = require('fs');
      eval(fs.readFileSync('./assets/js/extra-cleaning.js', 'utf8'));
      let src = fs.readFileSync('./assets/js/operations-calendar.js', 'utf8');
      src = src.replace('  global.Solar91PortalCalendar = { render: render };',
                        '  global.__i = { recordRows };');
      eval(src);

      const cycles = [
        { cycle_no: 1, start_date: '2026-10-01', due_date: '2026-10-10', confirmed: 10, state: 'Completed' },
        { cycle_no: 2, start_date: '2026-10-11', due_date: '2026-10-20', confirmed: 10, state: 'Completed' },
        { cycle_no: 3, start_date: '2026-10-21', due_date: '2026-10-31', confirmed: 20, state: 'Completed' }
      ];
      // Cycles filled on the 5th, 15th and 24th; the plant then washed everything again on the 28th.
      const reports = [5, 15, 24, 28].map((day, i) => ({
        report_date: '2026-10-' + String(day).padStart(2, '0'),
        cycle_no: [1, 2, 3, 3][i], tables_cleaned: 10, job_status: 'Done',
        review_status: 'Confirmed', cycle_completed: day !== 28
      }));
      const rowsFor = (cycleNo) => global.__i.recordRows({
        month: '2026-10', recordCycle: cycleNo, washingDataToday: '2026-10-31',
        washingReports: reports, recordDrafts: {},
        washingPlant: { cycles, table_count: 10, monthly_target: 3 }
      });

      const third = rowsFor(3);
      const dates = third.map((row) => row.date);
      if (!dates.includes('2026-10-28')) {
        throw new Error('the extra wash on the 28th has no row: ' + dates.join(','));
      }
      if (!third.find((row) => row.date === '2026-10-28' && row.report)) {
        throw new Error('the 28th has a row but not its saved report');
      }
      if (dates[dates.length - 1] !== '2026-10-31') {
        throw new Error('the last cycle must stay open to month end, ended ' + dates[dates.length - 1]);
      }
      // The earlier cycles must still close on the day they fill, or their days would double up.
      const first = rowsFor(1).map((row) => row.date);
      if (first[first.length - 1] !== '2026-10-05') {
        throw new Error('cycle 1 should stop at its handover, ended ' + first[first.length - 1]);
      }
    """
    run = subprocess.run(["node", "-e", script], cwd=ROOT, capture_output=True, text=True, timeout=30)
    assert run.returncode == 0, run.stderr or run.stdout


def test_record_sheet_advances_only_after_every_table_is_cleaned():
    """Dates and repeat selections do not start a later cycle; a full table set does."""
    script = """
      global.window = global;
      global.document = { querySelector: () => null, querySelectorAll: () => [], addEventListener: () => {} };
      global.Solar91PortalFormat = { escape: (s) => String(s == null ? '' : s) };
      let role = 'O&M Head';
      global.Solar91PortalAPI = { request: () => Promise.resolve({}), can: () => true, currentUser: () => ({ role: role }) };
      const fs = require('fs');
      eval(fs.readFileSync('./assets/js/extra-cleaning.js', 'utf8'));
      let src = fs.readFileSync('./assets/js/operations-calendar.js', 'utf8');
      src = src.replace('  global.Solar91PortalCalendar = { render: render };', '  global.__i = { recordRows };');
      eval(src);
      const fail = (m) => { throw new Error(m); };
      const cycles = [
        { cycle_no: 1, start_date: '2026-10-01', due_date: '2026-10-10', state: 'In progress' },
        { cycle_no: 2, start_date: '2026-10-11', due_date: '2026-10-20', state: 'Upcoming' },
        { cycle_no: 3, start_date: '2026-10-21', due_date: '2026-10-31', state: 'Upcoming' }
      ];
      const day1 = { id: 'a', report_date: '2026-10-01', cycle_no: 1, tables_cleaned: 3, job_status: 'Done',
                     review_status: 'Confirmed', cycle_completed: false, cleaned_table_codes: ['Table 001', 'Table 002', 'Table 003'] };
      const rows = (reports, cycleNo, drafts) => global.__i.recordRows({
        month: '2026-10', recordCycle: cycleNo, washingDataToday: '2026-10-17', washingReports: reports,
        recordDrafts: drafts || {}, washingPlant: { cycles, table_count: 10, monthly_target: 3 } });

      // Re-cleaning a table before this cycle is full is rejected for the Head too.
      const drafts = { '2026-10-03': { list: '2-5' }, '2026-10-04': { list: '1' } };
      const planned = rows([day1], 1, drafts);
      const third = planned.find((r) => r.date === '2026-10-03');
      if (!/already cleaned in this cycle/.test(third.error) || third.numbers.length) fail('Head repeat: ' + third.error);
      const fourth = planned.find((r) => r.date === '2026-10-04');
      if (!/already cleaned in this cycle/.test(fourth.error) || fourth.numbers.length) fail('later day repeat: ' + fourth.error);

      // A Site Engineer is subject to the same duplicate-table rule.
      role = 'Site Engineer';
      const se = rows([day1], 1, drafts).find((r) => r.date === '2026-10-03');
      if (!/already cleaned in this cycle/.test(se.error) || se.numbers.length) fail('engineer: ' + se.error);
      role = 'O&M Head';

      // When all 10 tables are cleaned on the 3rd, Cycle 2 begins on the 4th.
      const day3 = Object.assign({}, day1, {
        id: 'b', report_date: '2026-10-03', cycle_no: 1, tables_cleaned: 7, cycle_completed: true,
        cleaned_table_codes: ['Table 004', 'Table 005', 'Table 006', 'Table 007', 'Table 008', 'Table 009', 'Table 010']
      });
      const c1 = rows([day1, day3], 1);
      if (c1[c1.length - 1].date !== '2026-10-03') fail('cycle 1 should end when all tables are cleaned: ' + c1.map((r) => r.date).join(','));
      const unfinished = rows([day1], 1);
      if (unfinished[unfinished.length - 1].date !== '2026-10-17') {
        fail('Cycle 1 should remain recordable after its scheduled window until all tables are cleaned');
      }
      // Cycle 2 begins on the very day cycle 1 filled, because the next round is often begun that
      // same afternoon -- but it is not a second blank row on that date. The day that finishes a
      // cycle carries the next cycle's tables in its OWN entry, which the sheet splits in two on
      // save. So cycle 2's tab must not offer the completion date as an ordinary blank row.
      // test_washing_sheet_rollover_ui.py is the detailed spec for the split.
      const blocked = rows([day1, day3], 2, { '2026-10-04': { list: '5' } });
      if (blocked.some((r) => r.date === '2026-10-03' && !r.report)) {
        fail('the completion date must not be offered as an ordinary blank row');
      }
      if (blocked.openTables.join(',') !== '1,2,3,4,5,6,7,8,9,10') fail('cycle 2 open tables: ' + blocked.openTables);
      if (c1.cleanedTables.join(',') !== '1,2,3,4,5,6,7,8,9,10') fail('cycle 1 cleaned tables: ' + c1.cleanedTables);

      // A day that finishes the running cycle rolls its repeated tables into the next cycle, on
      // its own, with nothing to press: 4-10 finish cycle 1 and the 1-3 typed with them start
      // cycle 2 on that same date.
      const split = rows([day1], 1, { '2026-10-04': { list: '4-10, 1-3' } }).find((r) => r.date === '2026-10-04');
      if (split.error || split.numbers.join(',') !== '4,5,6,7,8,9,10' || split.nextNumbers.join(',') !== '1,2,3') {
        fail('a cycle-finishing day should split by itself: ' + JSON.stringify(split));
      }
      if (!/start cycle 2/.test(split.note)) fail('the split must say so: ' + split.note);

      // Cycle 3 has no next cycle: a repeat that does not finish it is an error even for the Head,
      // and the message says why there is nothing to roll into.
      const c3day = Object.assign({}, day1, { id: 'c', report_date: '2026-10-02', cycle_no: 3 });
      const last = rows([c3day], 3, { '2026-10-04': { list: '1' } }).find((r) => r.date === '2026-10-04');
      if (!/last cycle/.test(last.error)) fail('cycle 3 repeat: ' + last.error);
    """
    run = subprocess.run(["node", "-e", script], cwd=ROOT, capture_output=True, text=True, timeout=30)
    assert run.returncode == 0, run.stderr or run.stdout


def test_record_sheet_counts_from_a_plant_s_own_first_table_number():
    """A plant set up as a range (migration 079) is recorded under the numbers it carries on site.
    Tables 301-306 means the sheet offers 301-306, refuses 1-3 and 307, rolls the cycle over at
    306, and fills a legacy count-only day from 301 rather than from 1."""
    script = """
      global.window = global;
      global.document = { querySelector: () => null, querySelectorAll: () => [], addEventListener: () => {} };
      global.Solar91PortalFormat = { escape: (s) => String(s == null ? '' : s) };
      global.Solar91PortalAPI = { request: () => Promise.resolve({}), can: () => true,
                                  currentUser: () => ({ role: 'O&M Head' }) };
      const fs = require('fs');
      eval(fs.readFileSync('./assets/js/extra-cleaning.js', 'utf8'));
      let src = fs.readFileSync('./assets/js/operations-calendar.js', 'utf8');
      src = src.replace('  global.Solar91PortalCalendar = { render: render };', '  global.__i = { recordRows };');
      eval(src);
      const fail = (m) => { throw new Error(m); };
      const cycles = [
        { cycle_no: 1, start_date: '2026-10-01', due_date: '2026-10-10', state: 'In progress' },
        { cycle_no: 2, start_date: '2026-10-11', due_date: '2026-10-20', state: 'Upcoming' },
        { cycle_no: 3, start_date: '2026-10-21', due_date: '2026-10-31', state: 'Upcoming' }
      ];
      const plant = { cycles, table_count: 6, table_start: 301, monthly_target: 3 };
      const rows = (reports, drafts) => global.__i.recordRows({
        month: '2026-10', recordCycle: 1, washingDataToday: '2026-10-05',
        washingReports: reports || [], recordDrafts: drafts || {}, washingPlant: plant });

      const empty = rows();
      if (empty.openTables.join(',') !== '301,302,303,304,305,306') {
        fail('open tables: ' + empty.openTables.join(','));
      }
      const low = rows([], { '2026-10-02': { list: '1-3' } }).find((r) => r.date === '2026-10-02');
      if (!/between 301 and 306/.test(low.error)) fail('1-3 should be refused: ' + low.error);
      const high = rows([], { '2026-10-02': { list: '305-307' } }).find((r) => r.date === '2026-10-02');
      if (!/between 301 and 306/.test(high.error)) fail('307 should be refused: ' + high.error);
      const good = rows([], { '2026-10-02': { list: '301-303' } }).find((r) => r.date === '2026-10-02');
      if (good.error || good.numbers.join(',') !== '301,302,303') fail('301-303: ' + good.error);

      // Four tables done; 305-306 finish the cycle and a repeat of 301 rolls into Cycle 2 that day.
      const done = { id: 'a', report_date: '2026-10-01', cycle_no: 1, tables_cleaned: 4,
                     job_status: 'Done', review_status: 'Confirmed', cycle_completed: false,
                     cleaned_table_codes: ['Table 301', 'Table 302', 'Table 303', 'Table 304'] };
      if (rows([done]).openTables.join(',') !== '305,306') {
        fail('open after 301-304: ' + rows([done]).openTables.join(','));
      }
      const roll = rows([done], { '2026-10-02': { list: '305-306, 301' } })
        .find((r) => r.date === '2026-10-02');
      if (roll.numbers.join(',') !== '305,306' || roll.nextNumbers.join(',') !== '301') {
        fail('roll-over: ' + JSON.stringify([roll.numbers, roll.nextNumbers, roll.error]));
      }

      // A day saved before table numbers were stored takes this plant's lowest free tables.
      const legacy = { id: 'b', report_date: '2026-10-01', cycle_no: 1, tables_cleaned: 2,
                       job_status: 'Done', review_status: 'Confirmed', cleaned_table_codes: [] };
      if (rows([legacy]).openTables.join(',') !== '303,304,305,306') {
        fail('legacy count-only day: ' + rows([legacy]).openTables.join(','));
      }
    """
    run = subprocess.run(["node", "-e", script], cwd=ROOT, capture_output=True, text=True, timeout=30)
    assert run.returncode == 0, run.stderr or run.stdout


def test_table_entry_hints_use_the_plant_s_own_numbers_and_are_valid_input():
    """The "e.g. 1-5, 9, 12" hints name tables a plant numbered 301-506 does not have. Each hint is
    built from the plant's own range, and is itself something the sheet would accept."""
    script = """
      global.window = global;
      global.document = { querySelector: () => null, querySelectorAll: () => [], addEventListener: () => {} };
      global.Solar91PortalFormat = { escape: (s) => String(s == null ? '' : s) };
      global.Solar91PortalAPI = { request: () => Promise.resolve({}), can: () => true,
                                  currentUser: () => ({ role: 'O&M Head' }) };
      const fs = require('fs');
      eval(fs.readFileSync('./assets/js/extra-cleaning.js', 'utf8'));
      let src = fs.readFileSync('./assets/js/operations-calendar.js', 'utf8');
      src = src.replace('  global.Solar91PortalCalendar = { render: render };',
                        '  global.__i = { tableListExample, rangeLabelOf, parseTableList };');
      eval(src);
      const fail = (m) => { throw new Error(m); };
      if (global.__i.tableListExample({ table_start: 1, table_count: 128 }) !== '1-5, 9, 12') {
        fail('the familiar 1-N plant must keep its hint');
      }
      if (global.__i.rangeLabelOf({ table_start: 301, table_count: 206 }) !== '301\u2013506') {
        fail('range label: ' + global.__i.rangeLabelOf({ table_start: 301, table_count: 206 }));
      }
      // Whatever the plant, the hint must parse against that plant without an error.
      [[1,128],[301,206],[1,12],[1,11],[1,6],[1,4],[1,3],[1,2],[500,1],[4995,6]].forEach(([start, count]) => {
        const plant = { table_start: start, table_count: count };
        const hint = global.__i.tableListExample(plant);
        const parsed = global.__i.parseTableList(hint, count, start);
        if (parsed.error) fail('hint "' + hint + '" for ' + start + '/' + count + ': ' + parsed.error);
      });
    """
    run = subprocess.run(["node", "-e", script], cwd=ROOT, capture_output=True, text=True, timeout=30)
    assert run.returncode == 0, run.stderr or run.stdout


def test_module_cleaning_setup_opens_read_only_for_administration():
    """Only the O&M Head and Assignees may change the setup; Administration may read it."""
    calendar = (PORTAL_ASSETS / "js" / "operations-calendar.js").read_text(encoding="utf-8")
    # The button is drawn for the three roles that may OPEN the dialog...
    assert 'return !!(user && ["O&M Head", "Assignee", "Administration"].indexOf(user.role) !== -1);' in calendar
    assert "context.plantCode && canViewWashingSetup();" in calendar
    # ...and saving is still the O&M team's alone, on both the form and the submit handler.
    assert "var editable = canManageWashing();" in calendar
    assert "if (state.setupSaving || !setup || !canManageWashing()) return;" in calendar
    # The server agrees on both halves.
    service = (ROOT / "app" / "scheduled" / "washing_cycles.py").read_text(encoding="utf-8")
    assert 'WASHING_READ_ONLY_ROLES = {"Administration"}' in service
    assert "if not _is_washing_manager(db, user):" in service


def test_every_portfolio_table_sorts_from_its_column_headings():
    """Clicking a heading orders the rows by that column and flips on a second click, with the
    arrow pair in the heading showing which way they run — the shared control in table-sort.js."""
    sort = (PORTAL_ASSETS / "js" / "table-sort.js").read_text(encoding="utf-8")
    page = TEMPLATE.read_text(encoding="utf-8")
    styles = (PORTAL_ASSETS / "css" / "components.css").read_text(encoding="utf-8")

    # It is fetched with every table that uses it, and never on its own page load.
    assert '"table-sort": "/assets/js/table-sort.js"' in page
    assert '<script defer src="/assets/js/table-sort.js"' not in page
    modules = (PORTAL_ASSETS / "js" / "modules.js").read_text(encoding="utf-8")
    for module in ("plants-table", "liasoning", "bom", "site-issues"):
        needs = re.search(r'"?' + re.escape(module) + r'"?: \[([^\]]*)\]', modules)
        assert needs and "table-sort" in needs.group(1), module
    for module in ("plants-table", "site-issues", "inverter-health", "washing-board"):
        needs = re.search(r'"?' + re.escape(module) + r'"?: \[([^\]]*)\]', modules)
        assert needs and "table-column-filter" in needs.group(1), module
    shared_filter = (PORTAL_ASSETS / "js" / "table-column-filter.js").read_text(encoding="utf-8")
    assert '"table-column-filter": "/assets/js/table-column-filter.js"' in page

    # Second click on the same column flips it; a different column starts ascending.
    assert 'if (sortState.key === key) sortState.dir = sortState.dir === "asc" ? "desc" : "asc";' in sort
    assert 'else { sortState.key = key; sortState.dir = "asc"; }' in sort
    # Blanks sink in both directions, and equal values keep the order they arrived in.
    assert "if (aBlank) return 1;" in sort and "if (bBlank) return -1;" in sort
    assert "return result !== 0 ? result * dir : a.index - b.index;" in sort
    # A column with no reader (Edit, Action) stays a plain heading.
    assert 'if (!column.sort) return "<th" + cls + ">" + escape(column.label) + "</th>";' in sort
    assert "ep-sort__arrows" in sort and 'aria-sort="' in sort
    assert ".ep-sort[data-dir=\"asc\"] .ep-sort__up," in styles

    # The tables that use it, and the old plants "Sort:" dropdown it replaced.
    table = (PORTAL_ASSETS / "js" / "plants-table.js").read_text(encoding="utf-8")
    assert "COLUMNS.map(columnHeaderHTML).join(\"\")" in table
    assert 'global.Solar91PortalSort.thHTML(column, ui.sort, "data-pt-sort")' in table
    assert "Solar91PortalSort.apply(rows, ui.sort, COLUMNS)" in table
    assert "Sort: plant code" not in table
    liasoning = (PORTAL_ASSETS / "js" / "liasoning.js").read_text(encoding="utf-8")
    assert "Solar91PortalSort.headerHTML(COLUMNS, ui.sort, \"data-lia-sort\")" in liasoning
    issues = (PORTAL_ASSETS / "js" / "site-issues.js").read_text(encoding="utf-8")
    issue_styles = (PORTAL_ASSETS / "css" / "site-issues.css").read_text(encoding="utf-8")
    assert 'Solar91PortalSort.thHTML(column, state.columnSort, "data-issue-sort")' in issues
    assert 'global.Solar91PortalColumnFilter.headerHTML' in issues
    assert "ep-issues__column-filter-row" not in issues
    assert "ep-issues__th-content" in issues and "data-issue-column-filter" in issues
    assert ".ep-issues__th-content {" in issue_styles and "display: flex;" in issue_styles
    assert ".ep-issues__table th {\n  height: 36px;" in issue_styles
    assert "vertical-align: middle;" in issue_styles
    assert "text-overflow: ellipsis;" in issue_styles
    assert '"data-issue-column-filter-toggle"' in issues
    assert 'popover="auto"' in shared_filter
    assert '"data-issue-column-filter-search"' in issues
    assert '"data-issue-column-filter-option"' in issues
    assert "function filterOptions(menu, term, options)" in shared_filter
    assert "position(toggle, menu)" in shared_filter
    assert "function filterColumnOptions" not in issues
    assert ".ep-issues__table-wrap {\n  width: 100%;\n  min-width: 0;\n  overflow: hidden;" in issue_styles
    assert ".ep-issues__table {\n  width: 100%;\n  border-collapse: collapse;\n  table-layout: fixed;" in issue_styles
    assert ".ep-issues__table td .ep-issues__date-age {\n  display: block;" in issue_styles
    # The phone card layout stacks the cells, so it must outrank the desktop per-column percentages.
    assert ".ep-issues__table td:nth-child(n) { width: 100%; }" in issue_styles


def test_sorting_orders_rows_and_keeps_blanks_last():
    """The comparator itself: numbers numerically, text naturally, blanks last either way."""
    script = """
      global.window = global;
      const fs = require('fs');
      eval(fs.readFileSync('./assets/js/table-sort.js', 'utf8'));
      const S = global.Solar91PortalSort;
      const cols = [{ key: 'n', label: 'N', sort: (r) => r.n }, { key: 't', label: 'T', sort: (r) => r.t }];
      const rows = [{ n: 10, t: 'b' }, { n: 2, t: null }, { n: null, t: 'a' }, { n: 7, t: 'c' }];
      const fail = (m) => { throw new Error(m); };
      const asc = S.apply(rows, { key: 'n', dir: 'asc' }, cols).map((r) => r.n);
      if (String(asc) !== '2,7,10,') fail('ascending: ' + asc);
      const desc = S.apply(rows, { key: 'n', dir: 'desc' }, cols).map((r) => r.n);
      if (String(desc) !== '10,7,2,') fail('descending keeps the blank last: ' + desc);
      const text = S.apply(rows, { key: 't', dir: 'asc' }, cols).map((r) => r.t);
      if (String(text) !== 'a,b,c,') fail('text: ' + text);
      // A heading shows the direction it is sorted; an unsorted one shows neither.
      const head = S.headerHTML(cols, { key: 'n', dir: 'desc' }, 'data-x');
      if (!/data-x="n" data-dir="desc"/.test(head)) fail('active heading: ' + head);
      if (!/data-x="t" data-dir=""/.test(head)) fail('idle heading: ' + head);
      if (!/aria-sort="descending"/.test(head)) fail('aria-sort: ' + head);
      // Clicking cycles asc then desc.
      const state = { key: '', dir: 'asc' };
      S.next(state, 'n'); if (state.dir !== 'asc') fail('first click is ascending');
      S.next(state, 'n'); if (state.dir !== 'desc') fail('second click flips');
      S.next(state, 't'); if (state.key !== 't' || state.dir !== 'asc') fail('another column restarts');
    """
    run = subprocess.run(["node", "-e", script], cwd=ROOT, capture_output=True, text=True, timeout=30)
    assert run.returncode == 0, run.stderr or run.stdout


def test_plant_links_open_the_matching_module_or_default_plant_page():
    app = (PORTAL_ASSETS / "js" / "app.js").read_text(encoding="utf-8")
    assert 'ev.target.closest("[data-open-plant]")' in app
    assert 'openBtn.getAttribute("data-open-plant-page")' in app
    assert "Solar91PortalNav.selectPlantPage(openBtn.getAttribute(\"data-open-plant\"), pageId)" in app
    assert "Solar91PortalNav.selectPlant(openBtn.getAttribute(\"data-open-plant\"))" in app

    for module in ("plants-table.js",):
        source = (PORTAL_ASSETS / "js" / module).read_text(encoding="utf-8")
        assert 'class="ep-plantlink"' in source or 'ep-plantlink ep-plantlink--name' in source, module
        assert "data-open-plant=" in source, module
    for module in ("liasoning.js", "bom.js", "design.js"):
        source = (PORTAL_ASSETS / "js" / module).read_text(encoding="utf-8")
        assert "data-open-plant=" not in source, module

    issues = (PORTAL_ASSETS / "js" / "site-issues.js").read_text(encoding="utf-8")
    calendar = (PORTAL_ASSETS / "js" / "operations-calendar.js").read_text(encoding="utf-8")
    assert 'data-open-plant=' not in issues
    assert 'data-issue-plant-toggle=' in issues
    assert 'data-open-plant-page="health"' not in issues
    assert 'global.Solar91PortalNav.selectPlantPage(plantRow.dataset.issuePlant, "health")' not in issues
    assert 'data-open-plant-page="' + "' + context.type +" in calendar


def test_site_issue_plant_codes_filter_issue_rows_grouped_by_plant():
    issues = (PORTAL_ASSETS / "js" / "site-issues.js").read_text(encoding="utf-8")
    assert '"/api/bom?site_code="' not in issues
    assert "BOM_PAGE_SIZE" not in issues
    assert "data-issue-bom-" not in issues
    # The register is one flat table; clicking a row's plant code filters every row down to that
    # plant instead of collapsing the table into per-plant groups.
    assert "return renderIssueRow(issue, headers);" in issues
    assert 'selectedIssuePlantCode: ""' in issues
    assert ("if (state.selectedIssuePlantCode && issue.plantCode !== state.selectedIssuePlantCode)"
            " return false;") in issues
    assert 'state.selectedIssuePlantCode = state.selectedIssuePlantCode === plantCode ? "" : plantCode' in issues
    assert "reportedAtSort: String(issue.created_at || \"\")" in issues
    assert "bReportedAt.localeCompare(aReportedAt)" in issues
    assert 'class="ep-issues__plant-group-toggle"' not in issues
    assert 'class="ep-issues__plant-code-filter' in issues
    assert 'aria-pressed="' + "' + String(selectedPlant)" in issues
    assert "renderIssueRow(issue, headers)" in issues

    # A single plant's own page has nothing to link to, so it keeps a plain cell.
    table = (PORTAL_ASSETS / "js" / "plants-table.js").read_text(encoding="utf-8")
    assert 'var codeCell = mode.kind === "single"' in table
    styles = (PORTAL_ASSETS / "css" / "components.css").read_text(encoding="utf-8")
    assert ".ep-plantlink" in styles


def test_health_issue_register_uses_column_menus_without_duplicate_filter_dropdown_grid():
    issues = (PORTAL_ASSETS / "js" / "site-issues.js").read_text(encoding="utf-8")
    styles = (PORTAL_ASSETS / "css" / "site-issues.css").read_text(encoding="utf-8")
    assert 'class="ep-issues__toolbar-grid"' not in issues
    assert 'data-issue-filter="deadline"' not in issues
    assert 'data-issue-filter="tracking"' not in issues
    assert 'data-issue-column-filter-toggle' in issues
    assert 'global.Solar91PortalColumnFilter.headerHTML' in issues
    # The Tracking column was removed from the register; Action Log, Issue ID and Action remain.
    assert '"current", "type", "id", "action"' in issues
    assert '{ key: "tracking"' not in issues
    columns = issues[issues.index("var COLUMNS = ["):issues.index("  function issueColumnValue")]
    assert "Est. completion" not in columns
    assert '{ key: "etc"' not in columns
    assert 'data-issue-filter="search"' in issues
    assert 'data-issue-filter="sort"' in issues
    # The Status column is the server-backed override to the actionable default.
    assert 'data-issue-status=' not in issues
    assert 'ep-issues__status-filters' not in issues
    # The "Applied filters" strip stays: it is how you see what is narrowing the register,
    # drop one filter, or clear them all.
    assert 'ep-issues__active-filters' in issues
    assert 'data-issue-remove-filter' in issues
    assert 'data-issue-action="clear"' in issues
    assert 'Clear all filters' in issues
    assert 'statusFilter: "Active"' in issues
    assert 'add("status", "Status"' not in issues
    assert '.ep-issues__toolbar-grid' not in styles
    assert '.ep-issues__toolbar-field' not in styles


def test_details_and_health_header_filters_are_limited_to_head_and_assignee():
    plants = (PORTAL_ASSETS / "js" / "plants-table.js").read_text(encoding="utf-8")
    issues = (PORTAL_ASSETS / "js" / "site-issues.js").read_text(encoding="utf-8")
    inverter = (PORTAL_ASSETS / "js" / "inverter-health.js").read_text(encoding="utf-8")
    shared_filter = (PORTAL_ASSETS / "js" / "table-column-filter.js").read_text(encoding="utf-8")
    assert '["O&M Head", "Assignee"].indexOf(user.role) !== -1' in plants
    assert "function columnHeaderHTML(column)" in plants
    assert '"data-pt-column-filter-toggle"' in plants
    assert '"data-pt-column-filter-search"' in plants
    assert '"data-pt-column-filter-option"' in plants
    assert 'global.Solar91PortalColumnFilter.headerHTML' in plants
    assert "columnFilterRowHTML" not in plants
    assert 'data-pt-column-filter="' not in plants
    assert 'FILTERABLE_COLUMNS.some(function (key)' in plants
    # Column menus now cover every register column, not only the original seven.
    assert "var FILTERABLE_ISSUE_COLUMNS = [" in issues
    for _column in ("plant", "equipment", "subpart", "problem", "maker", "occurred",
                    "assignee", "status", "tracking", "current", "id", "action"):
        assert '"%s"' % _column in issues
    # The issue register's column menus are offered to every role and now filter on the exact
    # value picked from the menu, so they are applied without a canEdit gate: the gate only ever
    # made a viewer's chosen filter do nothing. Role-restricted Details/Health header filters are
    # asserted against plants-table.js above; this is a display filter, not an authorisation one.
    assert "if (Object.keys(state.columnFilters).some(function (key)" in issues
    assert "state.canEdit && Object.keys(state.columnFilters)" not in issues
    assert "return issueColumnValue(issue, key).toLowerCase() !== term;" in issues
    assert '"data-issue-column-filter-toggle"' in issues
    assert '"data-issue-column-filter-search"' in issues
    assert '"data-issue-column-filter-option"' in issues
    assert 'global.Solar91PortalColumnFilter.headerHTML' in issues
    assert "function issueColumnOptions(key)" in issues
    assert "state.rows.forEach(function (issue)" in issues
    assert 'global.Solar91PortalColumnFilter.headerHTML' in inverter
    assert "function positionFilter" not in inverter
    assert "function filterSearch" not in inverter
    assert "function positionColumnFilter" not in plants
    assert "function filterColumnOptions" not in plants
    assert shared_filter.count("function filterOptions(") == 1
    assert shared_filter.count("function position(") == 1
    assert 'placeholder="Search options..."' in shared_filter


def test_health_occurrence_date_age_uses_calendar_days():
    issues = (PORTAL_ASSETS / "js" / "site-issues.js").read_text(encoding="utf-8")
    styles = (PORTAL_ASSETS / "css" / "site-issues.css").read_text(encoding="utf-8")
    assert "function elapsedDays(date, today)" in issues
    assert "occurrenceDateCell(issue.occurredAt)" in issues
    assert 'class="ep-issues__date-age"' in issues
    assert ".ep-issues__date-age" in styles
    script = r"""
      const fs=require('fs'),vm=require('vm'),assert=require('assert');
      const source=fs.readFileSync('assets/js/site-issues.js','utf8');
      const start=source.indexOf('function elapsedDays(');
      assert(start>=0,'elapsedDays missing');
      const open=source.indexOf('{',start);let depth=0,end=-1;
      for(let i=open;i<source.length;i++){
        if(source[i]==='{')depth++;
        else if(source[i]==='}'&&--depth===0){end=i+1;break}
      }
      const box={};vm.createContext(box);
      vm.runInContext(source.slice(start,end)+';this.elapsedDays=elapsedDays',box);
      assert.strictEqual(box.elapsedDays('2026-11-03','2026-11-13'),10);
      assert.strictEqual(box.elapsedDays('2024-02-28','2024-03-01'),2);
      assert.strictEqual(box.elapsedDays('2026-11-13','2026-11-13'),0);
      assert.strictEqual(box.elapsedDays('2026-11-15','2026-11-13'),-2);
      assert.strictEqual(box.elapsedDays('2026-02-30','2026-03-01'),null);
    """
    run = subprocess.run(["node", "-e", script], cwd=ROOT, capture_output=True, text=True, timeout=20)
    assert run.returncode == 0, run.stderr or run.stdout


def test_module_cleaning_board_shows_every_plant_and_opens_one_plants_calendar():
    """Views → Module Cleaning (and the Overview tile) is a board of plant cards; a card opens that
    plant's own cleaning calendar. One request feeds it, and the colour is the server's own
    lateness bucket, so the board and the calendar cannot disagree."""
    board = (PORTAL_ASSETS / "js" / "washing-board.js").read_text(encoding="utf-8")
    nav = (PORTAL_ASSETS / "js" / "navigation.js").read_text(encoding="utf-8")
    page = TEMPLATE.read_text(encoding="utf-8")
    styles = (PORTAL_ASSETS / "css" / "washing-board.css").read_text(encoding="utf-8")

    assert "/assets/js/washing-board.js" in page
    assert "/assets/css/washing-board.css" in page
    assert 'data-tab-view="washing-board"' in page and "data-washing-board-host" in page

    code_style = styles[styles.index(".ep-wb__code {"):styles.index("\n}", styles.index(".ep-wb__code {"))]
    assert "font-size: var(--ep-fs-mini);" in code_style
    assert "color: var(--ep-text-strong);" in code_style
    assert "font-weight: 700;" in code_style

    # One read, the same figures the plant calendar uses.
    assert '"/api/scheduled/washing/overview?month="' in board
    assert "include_reports=false" in board

    # on_track / 1d / 3d / 7d are the server's buckets; they become the three words and colours.
    assert 'on_track: { key: "ontrack", label: "On track" }' in board
    assert '"3d": { key: "behind", label: "Behind" }' in board
    assert '"7d": { key: "late", label: "Late" }' in board
    for cls in ("ep-wb__card--ontrack", "ep-wb__card--behind", "ep-wb__card--late"):
        assert cls in styles

    # Cards carry the cycle ring, the numbered pips and the table progress. The assignee and the
    # repeated "x of y tables cleaned" line were dropped: the card already states the progress.
    # The three cycles are stacked one per row, each with its own score bar, not numbered dots.
    for piece in ("ep-wb__ring", "ep-wb__pips", "ep-wb__cbar", "ep-wb__table-count"):
        assert piece in board
    assert ".ep-wb__pips { display: flex; flex-direction: column;" in styles
    assert "ep-wb__assignee" not in board
    assert '<span class="ep-wb__tables">' not in board
    # The plant name drops its trailing site number; the code chip still separates ALN01 from ALN02.
    assert 'name.replace(/\\s+\\d{1,}$/, "")' in board
    assert "rowsWithUnconfiguredPlants(body)" in board
    assert 'class="ep-wb__date">' in board
    assert "border-top: 3px solid var(--wb-tone);" in styles
    assert ".ep-wb__cycle-pip--done" in styles

    # A card opens that plant's Module Cleaning page, on the month the board is showing
    # (tests/test_washing_board_month_handoff.py covers the hand-off itself).
    assert 'openPlantCalendar(card.getAttribute("data-wb-plant"))' in board
    assert 'selectPlantPage(siteCode, "washing", null, null,' in board

    # Portfolio-wide Module Cleaning is the board; one plant is still the calendar.
    assert 'if (calendarType === "washing" && !plantCode && global.Solar91PortalWashingBoard)' in nav
    assert "Solar91PortalWashingBoard.show(document.querySelector(\"[data-washing-board-host]\"))" in nav


def test_module_cleaning_xlsx_export_uses_authenticated_download():
    board = (PORTAL_ASSETS / "js" / "washing-board.js").read_text(encoding="utf-8")
    export_handler = board[board.index('var exportBtn = container.querySelector("[data-wb-export-summary]");'):
                          board.index('var month = container.querySelector("[data-wb-month]");')]
    assert 'api().downloadFile(url, "Module_Cleaning_Summary.xlsx")' in export_handler
    assert 'global.location.href = url' not in export_handler
    assert "exportBtn.disabled = true" in export_handler
    assert "global.alert(error.message" in export_handler


def test_pm_summary_xlsx_export_uses_authenticated_download():
    tracking = (PORTAL_ASSETS / "js" / "pm-tracking.js").read_text(encoding="utf-8")
    assert "api().downloadFile('/api/pm-plan/tracking/summary/export?month='" in tracking
    assert "global.location.href='/api/pm-plan/tracking/summary/export" not in tracking


def test_pm_portfolio_shows_unplanned_new_plants_by_default():
    tracking = (PORTAL_ASSETS / "js" / "pm-tracking.js").read_text(encoding="utf-8")
    show = tracking[tracking.index("function show("):tracking.index("function resume(")]
    assert "plan:'all'" in show
    assert 'option("all","All plants",s.plan)' in tracking
    assert 'option("unplanned","Not planned",s.plan)' in tracking
    assert "summaryExport.disabled=true" in tracking
    assert "The PM summary could not be downloaded." in tracking


def test_module_cleaning_table_reuses_board_rows_and_compliance():
    board = (PORTAL_ASSETS / "js" / "washing-board.js").read_text(encoding="utf-8")
    helper = (PORTAL_ASSETS / "js" / "table-column-filter.js").read_text(encoding="utf-8")
    board_styles = (PORTAL_ASSETS / "css" / "washing-board.css").read_text(encoding="utf-8")
    assert 'view: "cards"' in board
    assert "solar91.washingBoardView.v1." in board
    assert "currentUser()" in board and "localStorage.getItem(key)" in board
    assert 'localStorage.setItem(viewPreferenceKey(), ui.view)' in board
    assert 'label: "Compliance (%)"' in board
    assert "function cardHTML(row)" in board and "function monthlyCompliance(row)" in board
    assert 'ringHTML(compliance, "Compliance"' in board
    assert "monthly_compliance_percent" in board
    assert 'class="ep-issues__table-wrap"><table class="ep-issues__table ep-wb__table"' in board
    assert 'data-label="Table range"' in board
    assert 'label: "Tables cleaned"' in board
    assert 'data-label="Tables cleaned"' in board
    assert "function cleaningTableRecord(row)" in board
    assert 'escape(cleanedRangeValue(row)) + "</td>"' in board
    assert "st.dayActivity.byCode" in board and "day.table_data_by_cycle" in board
    assert "row.cycle_table_data" in board
    assert "entry.tables_cleaned" in board and "entry.table_range" in board
    assert 'data-label="Running cycle"' in board
    assert 'data-label="Compliance (%)"' in board
    assert "Solar91PortalColumnFilter.headerHTML" in board
    assert "global.Solar91PortalSort.apply(filtered, ui.tableSort, TABLE_COLUMNS)" in board
    assert 'openPlantCalendar(row.getAttribute("data-wb-plant"))' in board
    assert ".ep-wb__table th,\n.ep-wb__table td { text-align: center; }" in board_styles
    assert ".ep-wb__table td {\n  padding: 10px 8px;\n  color: var(--ep-text-strong);" in board_styles
    toggle = board[board.index('viewToggle.addEventListener("click"'):]
    toggle = toggle[:toggle.index('var month = container.querySelector("[data-wb-month]")')]
    assert "api().request" not in toggle and "render(container)" in toggle
    assert "function filterOptions(menu, term, options)" in helper


def test_module_cleaning_card_ring_uses_monthly_compliance_without_zero_fallback():
    script = r"""
      const fs=require('fs'),vm=require('vm'),assert=require('assert');
      const source=fs.readFileSync('assets/js/washing-board.js','utf8');
      function extract(name){
        const start=source.indexOf('function '+name+'(');
        assert(start>=0,name+' missing');
        const open=source.indexOf('{',start);let depth=0;
        for(let i=open;i<source.length;i++){
          if(source[i]==='{')depth++;
          else if(source[i]==='}'&&--depth===0)return source.slice(start,i+1);
        }
        throw new Error(name+' is incomplete');
      }
      const box={RING:2*Math.PI*22,escape:s=>String(s)};
      vm.createContext(box);
      vm.runInContext(extract('monthlyCompliance')+extract('monthlyComplianceValue')+
        extract('ringHTML')+';this.compliance=monthlyCompliance;'+
        'this.value=monthlyComplianceValue;this.ring=ringHTML',box);
      const row={table_count:10,monthly_compliance_percent:133.3};
      assert.strictEqual(box.compliance(row),133.3);
      assert.strictEqual(box.value(row),'133.3%');
      const html=box.ring(box.compliance(row),'Compliance',{key:'ontrack'});
      assert(html.includes('133.3%'));
      // The word is no longer printed inside the circle -- a score above 100 overflowed it --
      // but it still reaches a screen reader, which would otherwise be read a bare number.
      assert(!html.includes('<small>'),'the label must not be visible inside the ring');
      assert(html.includes('<span class="ep-wb__sr-only">Compliance</span>'));
      assert.strictEqual(box.compliance({table_count:10}),null);
      assert.strictEqual(box.compliance({table_count:0,monthly_compliance_percent:100}),null);
      assert.strictEqual(box.value({table_count:10}),'Not available');
      assert.strictEqual(box.value({table_count:0}),'Not configured');
      assert(box.ring(null,'Compliance',{key:'unset'}).includes('<strong>—</strong>'));
    """
    run = subprocess.run(["node", "-e", script], cwd=ROOT, capture_output=True, text=True, timeout=20)
    assert run.returncode == 0, run.stderr or run.stdout


def test_module_cleaning_board_includes_unconfigured_plants_as_setup_tiles():
    script = r"""
      const fs=require('fs'),vm=require('vm'),assert=require('assert');
      const source=fs.readFileSync('assets/js/washing-board.js','utf8');
      const start=source.indexOf('function rowsWithUnconfiguredPlants(');
      assert(start>=0,'unconfigured plant merger missing');
      const open=source.indexOf('{',start);let depth=0,end=-1;
      for(let i=open;i<source.length;i++){
        if(source[i]==='{')depth++;
        else if(source[i]==='}'&&--depth===0){end=i+1;break;}
      }
      const box={};vm.createContext(box);
      vm.runInContext(source.slice(start,end)+';this.merge=rowsWithUnconfiguredPlants',box);
      const rows=box.merge({
        plants:[{site_code:'CFG01',table_count:12}],
        unconfigured:[
          {site_code:'NEW01',plant:'New Plant',district:'Dausa'},
          {site_code:'CFG01',plant:'Duplicate'}
        ]
      });
      assert.strictEqual(JSON.stringify(rows.map(r=>[r.site_code,r.table_count||0,r.district||''])),
        JSON.stringify([['CFG01',12,''],['NEW01',0,'Dausa']]));
    """
    run = subprocess.run(["node", "-e", script], cwd=ROOT, capture_output=True, text=True, timeout=20)
    assert run.returncode == 0, run.stderr or run.stdout


def test_module_cleaning_compliance_sort_matches_the_card_ring_in_both_directions():
    script = r"""
      const fs=require('fs'),vm=require('vm'),assert=require('assert');
      const source=fs.readFileSync('assets/js/washing-board.js','utf8');
      function extract(name){
        const start=source.indexOf('function '+name+'(');
        assert(start>=0,name+' missing');
        const open=source.indexOf('{',start);let depth=0;
        for(let i=open;i<source.length;i++){
          if(source[i]==='{')depth++;
          else if(source[i]==='}'&&--depth===0)return source.slice(start,i+1);
        }
        throw new Error(name+' is incomplete');
      }
      const box={};
      vm.createContext(box);
      vm.runInContext(extract('monthlyCompliance')+extract('sortByCompliance')+
        ';this.sort=sortByCompliance',box);
      const rows=[
        {site_code:'BEE01',table_count:10,monthly_compliance_percent:0,cycle_grades:[{compliance_percent:0}]},
        {site_code:'NSR01',table_count:10,monthly_compliance_percent:16.5,cycle_grades:[{compliance_percent:49.5}]},
        {site_code:'RAM01',table_count:10,monthly_compliance_percent:13.3,cycle_grades:[{compliance_percent:40}]},
        {site_code:'EXTRA01',table_count:10,monthly_compliance_percent:133.3},
        {site_code:'NONE01',table_count:0,monthly_compliance_percent:0}
      ];
      const high=box.sort(rows.slice(),'compliance-high').map(row=>row.site_code);
      assert.deepStrictEqual(Array.from(high),['EXTRA01','NSR01','RAM01','BEE01','NONE01']);
      const low=box.sort(rows.slice(),'compliance-low').map(row=>row.site_code);
      assert.deepStrictEqual(Array.from(low),['BEE01','RAM01','NSR01','EXTRA01','NONE01']);
    """
    run = subprocess.run(["node", "-e", script], cwd=ROOT, capture_output=True, text=True, timeout=20)
    assert run.returncode == 0, run.stderr or run.stdout


def test_module_cleaning_cycle_sort_and_board_breakdown():
    overview = (PORTAL_ASSETS / "js" / "overview.js").read_text(encoding="utf-8")
    adapter = (PORTAL_ASSETS / "js" / "data-adapter.js").read_text(encoding="utf-8")
    board = (PORTAL_ASSETS / "js" / "washing-board.js").read_text(encoding="utf-8")
    board_styles = (PORTAL_ASSETS / "css" / "washing-board.css").read_text(encoding="utf-8")

    # "Portfolio Cleaning Compliance", "Completed Activities", "Pending Activities" and
    # "Overdue Activities" used to be asserted here. They were the headings of the Overview's
    # Cleaning-compliance panel, whose markup had already been taken out of the page: the
    # renderer was left with no caller and no DOM to write into, so these four assertions were
    # pinning the text of dead code. The renderer is gone and so are they. The figures
    # themselves are the adapter arithmetic checked below, and the board owns the display.
    # Monthly compliance is a weighted aggregation of completed/planned activities.
    # The score counts a part-finished cycle by how much of it is cleaned; the legend count stays whole.
    assert "washingWork.done += single ? progress : Math.min(progress, planned);" in adapter
    assert "washingWork.completed += completed;" in adapter
    # The denominator is the month's own plan, not completed + pending, which would grow with
    # any extra cleaning and so could never read above 100%.
    assert "washingWork.due += planned || (completed + pending);" in adapter
    assert "Math.round(1000 * washingWork.done / washingWork.due) / 10" in adapter
    assert "Math.min(pending, Math.max(0, Number(profile.washing.overdue) || 0))" in adapter
    assert "global.Solar91PortalNav.selectView(destination, dateRange)" in overview
    assert "tables_done" in board and "tables_due" in board
    assert "selectedPlant.table_count" in board
    assert "visibleRows()" in board
    assert "monthly_compliance_percent" in board
    assert "function cycleCompliance(rows)" not in board
    assert "data-wb-compliance-cycle" not in board
    assert "complianceHTML" not in board and "ep-wb__compliance" not in board
    assert 'data-wb-period="week"' not in board and 'data-wb-period="month"' not in board
    assert 'value="compliance-high"' in board and 'value="compliance-low"' in board
    assert "global.Solar91WashingBoardPrefill" in board
    assert "cycle_grades" in board
    assert ".ep-wb__compliance" not in board_styles and ".ep-wb__donut" not in board_styles


def test_module_cleaning_calendar_defaults_to_month_with_week_toggle_available():
    """Module Cleaning opens on the full month; users can still switch to the current week."""
    calendar = (PORTAL_ASSETS / "js" / "operations-calendar.js").read_text(encoding="utf-8")

    assert 'span: "month",' in calendar
    assert "weekStart: weekStartOf(" in calendar
    assert 'var week = state.span === "week";' in calendar
    assert "var cells = week ? 7 :" in calendar
    # ‹ › move a week at a time, and the month follows so that week's records are read.
    assert "state.weekStart = shiftDays(state.weekStart, shift * 7);" in calendar
    assert "state.month = state.weekStart.slice(0, 7);" in calendar
    # The Week / Month switch.
    assert 'data-calendar-action="span-week"' in calendar
    assert 'data-calendar-action="span-month"' in calendar
    assert "displayWeek(state.weekStart)" in calendar


def test_overview_inverter_tile_counts_units_and_opens_standalone_health():
    """The fourth tile opens a standalone drill-down without registering another navigation view."""
    overview = (PORTAL_ASSETS / "js" / "overview.js").read_text(encoding="utf-8")
    inverter_health = (PORTAL_ASSETS / "js" / "inverter-health.js").read_text(encoding="utf-8")
    issues = (PORTAL_ASSETS / "js" / "site-issues.js").read_text(encoding="utf-8")

    assert 'title: "Inverters"' in overview
    assert 'destination: "inverters"' in overview
    # Nothing is invented: units come from the saved PM unit configuration, and "not running"
    # from the server's count of open Inverter tickets and the units they name.
    assert '"/api/pm-plan/unit-config"' in overview
    assert '"/api/issues/equipment-summary?vertical=Inverter"' in overview
    assert "tickets += Number(row.open) || 0;" in overview
    assert "down += Number(row.units) || 0;" in overview
    assert "runningPercent: total ? Math.round(running / total * 100) : null" in overview
    # The headline is a count pair, not a percentage: 375 of 376 rounds to "100%" and reads as
    # nothing being down, while one inverter is actually off.
    assert 'value: fmt.formatNumber(inv.running) + "/" + fmt.formatNumber(inv.total),' in overview
    # The legend states the total, what is not running, and open tickets.
    assert '{ dot: "green", label: "Total inverters", value: fmt.formatNumber(inv.total) }' in overview
    assert 'label: "Not running", value: fmt.formatNumber(inv.down), bad: inv.down > 0' in overview
    assert 'label: "Open tickets", value: fmt.formatNumber(inv.tickets), bad: inv.tickets > 0' in overview
    # The filters narrow it: only the plants the tiles are showing are counted.
    assert "const codes = new Set(state ? state.rows.map(({ plant }) => plant.siteCode) : []);" in overview
    # The unit configuration is not open to every role; the tile still shows the tickets.
    assert "inverters.unitsRestricted = true;" in overview
    assert "Unit counts are not available to your role" in overview
    # Opening it does not route through the normal tab navigation.
    assert 'if (destination === "inverters") {' in overview
    assert "openInverterHealth();" in overview
    assert 'data-inverter-health' in (TEMPLATE.read_text(encoding="utf-8"))
    assert "openTicket: openTicket" in issues
    assert 'data-ih-edit="${fmt.escape(ticket.ticket_no || "")}"' in inverter_health
    assert 'global.Solar91PortalIssues.openTicket(ticket.dataset.ihTicket || ticket.dataset.ihEdit, code, mode)' in inverter_health
    assert "function openTicket(ticketNo, siteCode, mode)" in issues
    assert 'state.modalMode = mode === "edit" && canEditIssue(mapped) ? "edit" : "details";' in issues
    styles = (PORTAL_ASSETS / "css" / "components.css").read_text(encoding="utf-8")
    assert "left: var(--ep-sidebar-w);" in styles
    # Shared with the String Health panel, which collapses its position the same way.
    assert ".ep-shell.is-sidebar-collapsed .ep-inverter-health,\n.ep-shell.is-sidebar-collapsed .ep-string-health { left: var(--ep-sidebar-w-collapsed); }" in styles
    assert 'data-navigation-history="back"' in TEMPLATE.read_text(encoding="utf-8")
    assert 'data-navigation-history="forward"' in TEMPLATE.read_text(encoding="utf-8")
    assert 'const INVERTER_HISTORY_KEY = "solar91InverterHealthOpen";' in overview

    navigation = (PORTAL_ASSETS / "js" / "navigation.js").read_text(encoding="utf-8")
    markup = TEMPLATE.read_text(encoding="utf-8")
    assert "inverter-health" not in navigation
    assert 'data-tab-view="inverter-health"' not in markup
    assert 'event.key === "Escape" && panelState.open' in inverter_health
    assert 'status=open&limit=200' in inverter_health
    assert "calculateInverterTotals" in overview
    # The tile and the drill-down must read the same arithmetic, or the two screens disagree
    # about how many inverters are running for the very same data. Since the panel was generalised
    # (Solar91EquipmentHealth serves both Inverters and Strings), the tile's own function is handed
    # to the panel as ctx.calculateTotals rather than being reached for by name.
    assert overview.count("calculateInverterTotals(") == 2, "one definition and one use by the tile"
    assert "const totals = calculateInverterTotals(codes, inverters.units, inverters.issues);" in overview
    assert "calculateTotals: calculateInverterTotals," in overview, "the panel must reuse the tile's arithmetic"
    assert "const counts = calculateTotals(codes, unitRows, issueRows);" in inverter_health
    assert "const unitRows = getUnitRows(codes, panelState.units, !panelState.unitsRestricted);" in inverter_health


def test_site_issue_register_places_id_before_action_and_labels_description():
    """Issue ID is beside Action, with the description and date columns before them."""
    issues = (PORTAL_ASSETS / "js" / "site-issues.js").read_text(encoding="utf-8")
    columns = issues[issues.index("var COLUMNS = ["):issues.index("  function renderTable(rows)")]
    order = re.findall(r'\{ key: "([a-zA-Z]+)"', columns)
    assert order == [
        "plant", "equipment", "subpart", "problem", "maker", "occurred",
        "assignee", "status", "current", "type", "id", "action"
    ], order
    assert '{ key: "problem", label: "Issue Description"' in columns
    assert '{ key: "occurred", label: "Occurred on"' in columns
    assert "Est. completion" not in columns
    assert 'subpart: issue.subpart' in issues
    assert "var FILTERABLE_ISSUE_COLUMNS = [" in issues
    filterable = issues[issues.index("var FILTERABLE_ISSUE_COLUMNS = ["):]
    filterable = filterable[:filterable.index("\n  ];")]
    assert '"etc"' not in filterable and '"occurred"' in filterable
    assert '"id", "action"' in filterable
    # Both read stored fields: occurred_at and etc_at, already mapped onto the row.
    assert "occurredAt: String(issue.occurred_at" in issues
    assert "dueAt: issue.etc_at" in issues
    assert "function etcCell(" not in issues
    assert 'var statusView = String(state.columnFilters.status || state.statusFilter);' in issues
    assert 'var issueHeading = statusView === "Active" ? "Open Issues:"' in issues
    # The count beside the heading is the database's total for the chosen status when the
    # server counted this exact scope, so it cannot disagree with the Status menu or with
    # the Dashboard's "Open Site Issues" tile; the loaded rows are the fallback.
    assert "'<h2>' + issueHeading + ' <span>' +" in issues
    # The count now also says whether every closed ticket is on screen, so the heading agrees
    # with the Status menu when the reader has asked for the closed ones too.
    assert "(headingTotals ? totalForStatus(headingTotals, statusView, showingAllClosed) : rows.length)" in issues


def test_portal_scripts_do_not_reference_removed_endpoints():
    offenders = []
    # The asset register's own route is gone. The pattern stops at a word boundary so the live
    # /api/equipment-responsibilities endpoint (Login access) is not mistaken for it.
    dead_routes = re.compile(r"/api/equipment(?![\w-])")
    for path in sorted(PORTAL_ASSETS.rglob("*.js")):
        body = path.read_text(encoding="utf-8")
        if dead_routes.search(body):
            offenders.append(f"{path.name}: /api/equipment")
        for dead in ("Solar91PortalAssets", "Solar91PortalMock"):
            if dead in body:
                offenders.append(f"{path.name}: {dead}")
    assert offenders == [], offenders


def test_no_mock_data_module_remains():
    assert not (PORTAL_ASSETS / "js" / "mock-data.js").exists()
    page = TEMPLATE.read_text(encoding="utf-8")
    assert "mock-data.js" not in page
    # The retired "Mock data" badge is replaced by a live-data badge.
    assert "Mock data" not in page
    assert "ep-badge-live" in page


# ── Navigation ───────────────────────────────────────────────────────────────

def test_plant_and_view_sub_pages_are_the_live_pages_only():
    """Asset & Warranty was removed from the portal; no sub-page, host or route may survive it."""
    nav = (PORTAL_ASSETS / "js" / "navigation.js").read_text(encoding="utf-8")
    plant_start = nav.index("PLANT_SUB_PAGES")
    plant_section = nav[plant_start:nav.index("];", plant_start)]
    assert re.findall(r'id:\s*"([a-z-]+)"', plant_section) == [
        "details", "pm", "washing", "movable-assets"
    ]
    assert '{ id: "details",         label: "Info & Health" }' in plant_section
    view_start = nav.index("VIEW_SUB_PAGES")
    view_section = nav[view_start:nav.index("];", view_start)]
    assert re.findall(r'id:\s*"([a-z-]+)"', view_section) == [
        "details", "pm", "washing", "movable-assets"
    ]
    # The portfolio-wide Overview group's combined "details" page now has its own sidebar entry
    # labeled "Info" (Health gets its own separate sidebar entry below it) -- unlike the per-plant
    # page above, which keeps the single merged "Info & Health" label untouched.
    assert '{ id: "details",         label: "Info" }' in view_section
    page = TEMPLATE.read_text(encoding="utf-8")
    for dead in ("asset-warranty", "data-asset-warranty-host", "Solar91PortalAssetWarranty"):
        assert dead not in nav, dead
        assert dead not in page, dead
    assert not (PORTAL_ASSETS / "js" / "asset-warranty.js").exists()
    assert not (PORTAL_ASSETS / "css" / "asset-warranty.css").exists()
    register = (PORTAL_ASSETS / "js" / "register-io.js").read_text(encoding="utf-8")
    assert "/api/asset-warranty" not in register


def test_portfolio_info_health_has_separate_info_and_health_sidebar_entries():
    """Info and Health are two independent sidebar entries inside Overview (Health sits right
    below Info), not one combined page with an in-page switcher. Under the hood both still land
    on the same "details" view-sub page/panels (reusing the Design/MDL-style
    view:details:<section> routing and the existing site-issues/plants-table rendering), but the
    old in-page Info/Health toggle is hidden now that the sidebar is the only way to switch."""
    nav = (PORTAL_ASSETS / "js" / "navigation.js").read_text(encoding="utf-8")
    page = TEMPLATE.read_text(encoding="utf-8")
    styles = (PORTAL_ASSETS / "css" / "components.css").read_text(encoding="utf-8")
    assert 'data-tab-view="info-health"' in page
    assert 'data-view-section-item="info"' in page
    assert 'data-view-section-item="health"' in page
    assert 'data-view-section-panel="info" hidden' in page
    assert '</div>\n            <section class="ep-view-section-panel" role="region" id="view-info-panel"' in page
    assert '</section>\n            <section class="ep-view-section-panel" role="region" id="view-health-panel"' in page
    # The sidebar's Overview group: "Info" keeps its own Design/MDL/Liasoning/BOM sub-menu, and a
    # new flat "Health" entry sits right after it (no nested sub-menu of its own), ahead of
    # Preventive Maintenance -- not a standalone top-level item outside the Overview group.
    assert '<span class="ep-nav-item__label">Info</span>' in page
    overview_body = page[page.index('data-nav-group="views"'):page.index('data-nav-group="plants"')]
    assert 'data-nav="view:details">' in overview_body
    assert 'data-nav="view:details:health">' in overview_body
    assert overview_body.index('data-nav="view:details">') < overview_body.index('data-nav="view:details:health">')
    assert overview_body.index('data-nav="view:details:health">') < overview_body.index('data-nav="view:pm">')
    assert '<span class="ep-nav-item__label">Health</span>' in overview_body
    # No standalone top-level "Health" nav item next to Dashboard.
    assert 'data-nav="health"' not in page
    assert '"health-tab"' not in nav
    assert 'data-health-tab-host' not in page
    # The in-page Info/Health switcher pills are hidden -- the sidebar is now the only switch.
    assert '.ep-view-section-switcher {\n  /* Info and Health are now two separate sidebar entries' in styles
    assert 'display: none;' in styles[styles.index(".ep-view-section-switcher {"):styles.index(".ep-view-section-switcher {") + 400]
    assert 'return ["plants-table", "site-issues"];' in nav
    assert 'data-nav="view:health"' not in page
    assert 'if (pageId === "health") {' in nav
    assert 'pageId = "details";' in nav
    assert 'detailSection = "health";' in nav
    assert 'snapshot.selectedViewPage === "health" ? "details" : snapshot.selectedViewPage' in nav
    assert '(section === "details" || section === "health")) {' in nav
    assert 'navState.selectedDetailSection === "health"' in nav
    assert 'document.querySelector("[data-issues-host]")' in nav


def test_long_site_engineer_and_issue_description_cells_start_collapsed():
    plants = (PORTAL_ASSETS / "js" / "plants-table.js").read_text(encoding="utf-8")
    issues = (PORTAL_ASSETS / "js" / "site-issues.js").read_text(encoding="utf-8")
    styles = (PORTAL_ASSETS / "css" / "components.css").read_text(encoding="utf-8")
    assert 'class="ep-compact-cell__content ep-pt__engcell-lines is-collapsed"' in plants
    assert 'class="ep-compact-cell__content is-collapsed" data-compact-content' in issues
    # Site Engineer keeps its two-line allowance (a name plus a number); Location opts into a
    # single line (data-compact-lines="1") since an address that merely wraps to a second line
    # must still offer "More" instead of being clipped with no way to reach the rest.
    assert "content.scrollHeight > lineHeight * maxLines + 1" in plants
    assert 'data-compact-lines="1"' in plants
    assert "content.scrollHeight > lineHeight * 2 + 1" in issues
    assert 'container.querySelectorAll("[data-compact-cell-toggle]")' in plants
    assert 'event.target.closest("[data-compact-cell-toggle]")' in issues
    assert 'document.addEventListener("portal:info-health-panel-opened"' in issues
    assert ".ep-compact-cell__content.is-collapsed { max-height: 1.4em; overflow: hidden; }" in styles


def test_module_cleaning_photo_slot_reads_are_bounded_and_update_only_the_open_day():
    calendar = (PORTAL_ASSETS / "js" / "operations-calendar.js").read_text(encoding="utf-8")
    start = calendar.index("function loadRecordPhotos")
    end = calendar.index("function uploadRecordPhoto", start)
    loader = calendar[start:end]
    model = (ROOT / "app" / "core" / "models.py").read_text(encoding="utf-8")
    migration = (ROOT / "database" / "migrations" / "043_site_photo_link_lookup.sql").read_text(encoding="utf-8")
    # The request is bounded by one number, WASHING_PHOTO_FETCH, rather than a literal here: it
    # has to cover a whole cleaning day AND a day recorded while more slots per phase were
    # offered, or the oldest photographs drop out of the sheet and read as never taken.
    assert '&phase_slots=true&window=all&limit=" + WASHING_PHOTO_FETCH + "&meta=false' in loader
    assert loader.count("updateRecordPhotoContent(host, state, reportId)") >= 3
    assert "renderView(" not in loader
    assert "Solar91PhotoEvidence.watch(container)" in calendar
    assert 'Index("ix_site_photos_link_created", "link_type", "link_id", "created_at")' in model
    assert "CREATE INDEX IF NOT EXISTS ix_site_photos_link_created" in migration


def test_plant_details_page_is_wired_up():
    page = TEMPLATE.read_text(encoding="utf-8")
    assert "data-plant-details-host" in page
    assert "/assets/js/plant-details.js" in page
    assert "/assets/css/plant-details.css" in page
    nav = (PORTAL_ASSETS / "js" / "navigation.js").read_text(encoding="utf-8")
    # Details is the plant table either way: one plant's row when a plant is
    # selected, every plant's row portfolio-wide.
    assert "Solar91PortalPlantsTable" in nav
    assert "siteCode: plantCode" in nav
    assert "section: navState.selectedDetailSection" in nav
    assert "data-plant-details-host" in nav


def test_single_plant_details_shows_only_that_plant_row():
    table = (PORTAL_ASSETS / "js" / "plants-table.js").read_text(encoding="utf-8")
    # A single plant shows its heading and row, without portfolio controls.
    assert '(single ? "" : toolbarHTML())' in table
    assert 'single ? "" :' in table
    assert 'data-pt-export="csv"' in table
    assert 'data-pt-export="excel"' in table
    editor = (PORTAL_ASSETS / "js" / "plant-details.js").read_text(encoding="utf-8")
    # The removed detail page must not come back as a second rendering of the same record.
    assert "Solar91PortalPlantEditor" in editor
    assert "Solar91PortalPlantDetails" not in editor


def test_plant_details_health_merge_preserves_site_engineer_scope_and_views_health():
    nav = (PORTAL_ASSETS / "js" / "navigation.js").read_text(encoding="utf-8")
    table = (PORTAL_ASSETS / "js" / "plants-table.js").read_text(encoding="utf-8")
    issues = (PORTAL_ASSETS / "js" / "site-issues.js").read_text(encoding="utf-8")
    page = TEMPLATE.read_text(encoding="utf-8")

    assert '"Site Engineer":   ["health", "pm", "washing", "movable-assets"]' in nav
    assert 'return pageId === "health" ? "details" : pageId;' in nav
    assert 'selectedViewPlant: null' in nav
    assert 'plantCode: navState.selectedViewPlant' in nav
    assert 'navState.selectedViewPlant = healthView && typeof plantCode === "string" ? plantCode : null;' in nav
    assert 'pageId === "details" && allowed.indexOf("health") !== -1' in nav
    assert 'if (navState.selectedSubPage === "details" && !canShowPlantDetailSections())' in nav

    modules = nav[nav.index("function modulesForState()"):nav.index("function hostForState()")]
    assert 'return plantCode ? ["plants-table", "site-issues"] : ["plants-table"];' in modules
    assert 'if (section === "design-mdl") return ["plants-table", "design"];' in modules
    assert 'if (section === "liasoning") return ["plants-table", "liasoning"];' in modules
    assert 'if (section === "bom") return ["plants-table", "bom"];' in modules
    assert 'document.querySelector(plantCode ? "[data-plant-details-host]"' in nav

    assert 'document.querySelector("[data-plant-issues-host]")' in nav
    assert 'document.querySelector("[data-issues-host]")' in nav
    assert 'data-plant-issues-host' in page
    assert 'data-issues-host' in page
    assert 'context.plantDetailsMerged ? ""' in issues
    assert 'plantDetailsMerged: true' in nav
    assert '<h2>Health</h2>' in issues
    assert 'data-plant-details-toggle' in table
    assert 'global.localStorage.setItem(detailsCollapseKey(plant)' in table
    header_start = table.index('var pageHeader = !single && detailSection === "details"')
    merged_header = table[header_start:table.index("var table =", header_start)]
    assert merged_header.count("<h1") == 2  # the two single-plant heading variants; portfolio Info is blank
    assert 'var pageHeader = !single && detailSection === "details"\n      ? ""' in merged_header
    assert "pageHeader + card" in table
    assert '<h2>Health</h2>' in issues


def test_sidebar_lights_plants_only_when_an_inverter_is_in_breakdown():
    """A blinking red light marks breakdown inverters, not other open inverter tickets.

    The counts come from the per-plant equipment summary the Inverters tile already holds, so the
    sidebar and the tile can never disagree, and a plant with no breakdown units gets no light."""
    navigation = (PORTAL_ASSETS / "js" / "navigation.js").read_text(encoding="utf-8")
    overview = (PORTAL_ASSETS / "js" / "overview.js").read_text(encoding="utf-8")
    styles = (PORTAL_ASSETS / "css" / "components.css").read_text(encoding="utf-8")

    # The light is rendered between the name and the code chip, in that order.
    row = navigation[navigation.index("container.innerHTML = filtered.map"):]
    row = row[:row.index("}).join")]
    assert row.index("ep-nav-plant__name") < row.index("plantAlertHTML(plant.siteCode)") \
        < row.index("ep-nav-plant__code")

    # Open tickets alone do not light the sidebar; only a breakdown unit does.
    assert "function plantAlertHTML(siteCode)" in navigation
    assert "if (down <= 0) return \"\";" in navigation
    # It reuses the portal's one traffic-light primitive rather than a second dot.
    assert 'class="ep-hint-light ep-hint-light--red ep-nav-plant__alert"' in navigation
    # The dot is never the only signal: it carries a title and an aria-label naming the fault.
    assert "inverter in breakdown" in navigation
    assert "open inverter ticket" not in navigation[navigation.index("function plantAlertHTML"):]
    assert "aria-label=" in navigation[navigation.index("function plantAlertHTML"):]

    # Fed from the counts the tile already read -- the sidebar adds no request of its own.
    assert "function publishPlantAlerts()" in overview
    assert "(inverters.issues || []).forEach((row) => {" in overview
    assert "if (!row.site_code || down <= 0) return;" in overview
    assert "alerts[row.site_code] = { down: down };" in overview
    assert "nav.setPlantAlerts(alerts);" in overview
    assert "setPlantAlerts: setPlantAlerts," in navigation
    # Republished on every inverter refresh, so raising or resolving a ticket moves the light.
    loader = overview[overview.index("function loadInverters(force)"):]
    loader = loader[:loader.index("\n  /**")]
    assert "publishPlantAlerts();" in loader
    assert overview.count('"/api/issues/equipment-summary?vertical=Inverter"') == 1

    # It pulses, and holds still for anyone who does not want motion.
    assert "@keyframes ep-nav-alert-pulse" in styles
    assert ".ep-nav-plant__alert {\n  margin-left: auto;\n  animation: ep-nav-alert-pulse" in styles
    reduced = styles[styles.index(".ep-nav-plant__alert {"):]
    reduced = reduced[:reduced.index(".ep-nav-plant__code {")]
    assert "@media (prefers-reduced-motion: reduce)" in reduced
    assert "animation: none;" in reduced


def test_plant_and_portfolio_details_sections_are_in_left_navigation():
    table = (PORTAL_ASSETS / "js" / "plants-table.js").read_text(encoding="utf-8")
    navigation = (PORTAL_ASSETS / "js" / "navigation.js").read_text(encoding="utf-8")
    page = TEMPLATE.read_text(encoding="utf-8")
    plant_subnav = navigation[
        navigation.index("function renderPlantSubNav"):navigation.index("function selectPlant(")
    ]
    for section in ("design-mdl", "liasoning", "bom"):
        assert section in navigation
        assert f'data-nav="view:details:{section}"' in page
        assert f'id: "{section}"' in navigation
    assert 'var navId = "plant:" + siteCode + ":" + page.id;' in navigation
    assert 'if (page.id === "details" && canShowPlantDetailSections())' in plant_subnav
    assert 'detailsToggleHTML("plant", siteCode)' in plant_subnav
    assert "DETAIL_SECTIONS.map(function (section)" in plant_subnav
    assert "selectedDetailSubpage" in plant_subnav
    assert 'if (!selectedDetailSubpage)' in plant_subnav
    assert 'navId + ":" + section.id' in plant_subnav
    assert 'data-nav-details-row="view"' in page
    assert 'if (viewDetailsRow) viewDetailsRow.hidden = false;' in navigation
    assert 'return !allowed || allowed.indexOf("details") !== -1;' in navigation
    assert "(parts.length === 3 || parts.length === 4)" in navigation
    assert 'section: navState.selectedDetailSection' in navigation
    assert "data-pt-detail-tab" not in table
    assert "ep-pt__detail-tabs" not in table
    assert 'var DETAIL_SECTIONS = ["details", "design-mdl", "liasoning", "bom"];' in table
    assert 'detailSection === "details"' in table
    assert 'data-detail-section="' in table
    assert 'if (loaded) {' in table


def test_design_mdl_renders_empty_index_and_saves_a_merged_custom_fields_patch():
    page = TEMPLATE.read_text(encoding="utf-8")
    table = (PORTAL_ASSETS / "js" / "plants-table.js").read_text(encoding="utf-8")
    module = (PORTAL_ASSETS / "js" / "design.js").read_text(encoding="utf-8")
    assert (PORTAL_ASSETS / "css" / "design.css").exists()
    assert page.index('/assets/js/bom.js"') < page.index('/assets/js/design.js"')
    assert page.index('/assets/css/plant-details.css"') < page.index('/assets/css/design.css"')
    assert 'detailSection === "design-mdl" && global.Solar91PortalDesign' in table
    assert "global.Solar91PortalDesign.show(container, { siteCode: mode.siteCode });" in table
    assert table.index("Solar91PortalBom.show") < table.index("Solar91PortalDesign.show") < table.index("if (loaded) {")
    assert "global.Solar91PortalDesign = {" in module

    script = r"""
      global.window = global;
      global.document = { activeElement: null };
      require('./assets/js/format.js');
      const plant = { dbId: '7', siteCode: 'ABH01', plantName: 'Abhaneri 01', displayName: 'Abhaneri',
        district: 'Dausa', projectCompany: 'P1', customFields: { cctv_url: 'https://cctv.example.invalid/a' } };
      let rows = [{ plant: plant, profile: {} }], invalidated = 0, patches = [];
      global.Solar91PortalData = {
        fetchPortfolio: () => Promise.resolve({ rows: rows }),
        invalidate: () => { invalidated++; }
      };
      global.Solar91PortalAPI = {
        can: (perm) => perm === 'plants.manage',
        currentUser: () => ({ role: 'O&M Head' }),
        // The freshly read record carries a key this page has not seen; the save must keep it.
        plants: () => Promise.resolve([Object.assign({}, plant, { customFields: { cctv_url: 'https://cctv.example.invalid/a',
          design_link: 'https://folder.example.invalid/ABH01', design_index: { legacy_extra: true } } })]),
        request: (url, opts) => { patches.push({ url, opts }); return Promise.resolve({}); }
      };
      require('./assets/js/design.js');

      function container() {
        const el = { isConnected: true, html: '', nodes: {}, checks: [] };
        Object.defineProperty(el, 'innerHTML', {
          get() { return el.html; },
          set(v) {
            el.html = v; el.nodes = {};
            el.checks = [...v.matchAll(/data-dsn-check="([a-z0-9_]+)"( checked)?/g)].map(m => ({ checked: !!m[2], getAttribute: () => m[1] }));
          }
        });
        el.querySelector = (sel) => {
          const key = (sel.match(/^\[(data-dsn-[a-z]+)\]$/) || [])[1];
          if (!key || el.html.indexOf(key) === -1) return null;
          return el.nodes[key] || (el.nodes[key] = { on: {}, textContent: '', classList: { toggle() {} },
            addEventListener(t, f) { this.on[t] = f; }, click() { this.on.click(); } });
        };
        el.querySelectorAll = (sel) => sel === '[data-dsn-check]' ? el.checks : [];
        return el;
      }
      const tick = () => new Promise(r => setTimeout(r, 0));
      const fail = (msg) => { throw new Error(msg); };

      (async () => {
        const reg = Solar91PortalDesign.REGISTER;
        if (reg.length !== 32 || reg.filter(d => d.section === 'key').length !== 10) fail('register size changed');

        // Portfolio with no design data: every plant row still renders with placeholders.
        const all = container();
        await Solar91PortalDesign.show(all, {});
        if (!all.html.includes('Not set') || !all.html.includes('0/32') || !all.html.includes('0/22')) fail('portfolio placeholders missing');
        if (!all.html.includes('data-dsn-export')) fail('portfolio CSV export missing');

        // Single plant with no design data: full two-section index, every drawing "Not added".
        const one = container();
        await Solar91PortalDesign.show(one, { siteCode: 'ABH01' });
        const html = one.html;
        if (!html.includes('Abhaneri · Design/MDL')) fail('header missing');
        if (!html.includes('Link not added yet') || html.includes('<a class="ep-dsn__code"')) fail('missing link should render plain');
        if (!html.includes('<strong>0</strong>/32 present')) fail('counter missing');
        if (html.indexOf('Key drawings') < 0 || html.indexOf('Key drawings') > html.indexOf('Miscellaneous')) fail('sections missing');
        if ((html.match(/class="ep-dsn__tile is-off"/g) || []).length !== 32) fail('every drawing should show as not added');
        if (html.includes('class="ep-dsn__tile is-on"')) fail('no drawing should show as added');
        if (!html.includes('data-dsn-edit')) fail('edit toggle missing for plants.manage');

        // Edit -> tick GA Layout -> Save sends the merged custom_fields.
        one.querySelector('[data-dsn-edit]').click();
        if (one.checks.length !== 32) fail('edit mode should show a checkbox per drawing');
        one.checks.find(c => c.getAttribute() === 'ga').checked = true;
        rows = [{ plant: Object.assign({}, plant, { customFields: { cctv_url: 'https://cctv.example.invalid/a',
          design_link: 'https://folder.example.invalid/ABH01', design_index: { ga: true, legacy_extra: true } } }), profile: {} }];
        one.querySelector('[data-dsn-save]').click();
        for (let i = 0; i < 6; i++) await tick();
        if (patches.length !== 1) fail('expected one PATCH, got ' + patches.length);
        const p = patches[0];
        if (p.url !== '/api/plants/7' || p.opts.method !== 'PATCH') fail('wrong PATCH target ' + p.url);
        const cf = p.opts.body.custom_fields;
        if (cf.cctv_url !== 'https://cctv.example.invalid/a') fail('cctv_url was dropped');
        if (cf.design_link !== 'https://folder.example.invalid/ABH01') fail('design_link was dropped');
        if (JSON.stringify(cf.design_index) !== JSON.stringify({ legacy_extra: true, ga: true })) fail('bad index ' + JSON.stringify(cf.design_index));
        if (!invalidated) fail('cache not invalidated');
        if (!one.html.includes('<strong>1</strong>/32 present') || !one.html.includes('href="https://folder.example.invalid/ABH01"')) fail('saved state not re-rendered');
        if (one.nodes['data-dsn-status'].textContent !== 'Saved.') fail('success not shown');
      })().catch(e => { console.error(e.message); process.exit(1); });
    """
    run = subprocess.run(["node", "-e", script], cwd=ROOT, capture_output=True, text=True, timeout=20)
    assert run.returncode == 0, run.stderr


def test_plant_table_uses_balanced_shared_columns_and_numeric_spv_label():
    styles = (PORTAL_ASSETS / "css" / "components.css").read_text(encoding="utf-8")
    widths = [
        int(value) for value in re.findall(
            r"\.ep-pt__table th:nth-child\(\d+\), \.ep-pt__table td:nth-child\(\d+\) \{ width: (\d+)%; \}",
            styles,
        )
    ]
    assert len(widths) == 14      # no obsolete assignee columns; separate Location and Map
    assert sum(widths) == 100
    assert widths[9] >= 8, "the Location column should accommodate an address"
    assert widths[13] >= 6, "the Edit column should remain visible"
    # Every column shares the frame on a desktop: no table minimum width, so nothing scrolls sideways.
    # A phone is too narrow to fit 14 columns legibly, so the scroll fallback lives in that media query only.
    assert "width: 100%; min-width: 0; table-layout: fixed" in styles
    assert re.search(r"\.ep-pt__table\s*\{\s*min-width:\s*1200px", styles) is None
    assert "@media (max-width: 760px) {\n  .ep-pt__table { min-width: 1080px; }" in styles
    assert "overflow-x: auto" in styles
    table = (PORTAL_ASSETS / "js" / "plants-table.js").read_text(encoding="utf-8")
    assert "function spvNumber(plant)" in table
    for obsolete_column in ("Cleaning Assignee", "PM Assignee", "Health Assignee"):
        assert obsolete_column not in table
    assert "p.washingAssignee" not in table
    assert "p.pmAssignee" not in table
    assert "p.healthAssignee" not in table
    assert table.index('{ key: "location",  label: "Location",') < table.index('{ key: "map",       label: "Map",')
    assert table.index('{ key: "map",       label: "Map",') < table.index('{ key: "cctv",      label: "CCTV",')
    assert table.index('{ key: "cctv",      label: "CCTV",') < table.index('{ key: "activity",  label: "Last Activity",')
    assert 'plant.customFields && plant.customFields.cctv_url' in table
    assert 'url.protocol === "http:" || url.protocol === "https:"' in table
    assert '<span class="ep-pt__cctv-placeholder">Add link</span>' in table
    assert 'class="ep-pt__loc" href="' in table
    assert 'class="ep-pt__loccell ep-compact-cell" data-compact-cell' in table
    assert 'p.address ? fmt.escape(p.address)' in table
    assert 'p.mapsUrl' in table
    assert 'data-compact-cell-toggle' in table
    assert "cctvUrl(p)" in table

    script = """
      const fs = require('fs');
      const vm = require('vm');
      global.window = global;
      require('./assets/js/portal-api.js');
      const plant = Solar91PortalAPI.normalizePlant({
        id: 1, site_code: 'ABH01',
        project_company: 'Solar91 Project Thirty Five Private Limited',
        address: 'Plot 14, Solar Park Road',
        latitude: 26.2389, longitude: 73.0243,
        custom_fields: { cctv_url: 'https://cctv.example.invalid/feed' }
      });
      if (plant.address !== 'Plot 14, Solar Park Road') throw new Error('address was not normalized');
      if (!plant.mapsUrl.includes(encodeURIComponent('26.2389,73.0243'))) {
        throw new Error('map must use latitude and longitude');
      }
      const noCoordinates = Solar91PortalAPI.normalizePlant({
        site_code: 'NOCOORD', plant_name: 'No coordinates', location: 'Dausa'
      });
      if (noCoordinates.mapsUrl !== '') throw new Error('map link must not fall back to city text');
      if (plant.projectCompanyShort !== 'SPV 35') {
        throw new Error('Expected numeric project label, got ' + plant.projectCompanyShort);
      }
      const source = fs.readFileSync('assets/js/plants-table.js', 'utf8');
      const start = source.indexOf('function cctvUrl(plant)');
      if (start < 0) throw new Error('CCTV URL resolver is missing');
      const open = source.indexOf('{', start);
      let depth = 0, end = -1;
      for (let i = open; i < source.length; i++) {
        if (source[i] === '{') depth++;
        if (source[i] === '}' && --depth === 0) { end = i + 1; break; }
      }
      const box = { URL };
      vm.createContext(box);
      vm.runInContext(source.slice(start, end) + ';this.resolve=cctvUrl;', box);
      if (box.resolve(plant) !== 'https://cctv.example.invalid/feed') {
        throw new Error('Configured CCTV URL was not preserved');
      }
      if (box.resolve({ customFields: { cctv_url: 'javascript:alert(1)' } }) !== '') {
        throw new Error('Unsafe CCTV URL protocol was accepted');
      }
      if (box.resolve({ customFields: {} }) !== '') {
        throw new Error('Missing CCTV URL should not create a link');
      }
    """
    run = subprocess.run(["node", "-e", script], cwd=ROOT, capture_output=True, text=True, timeout=20)
    assert run.returncode == 0, run.stderr


def test_plant_washing_calendar_shows_a_date_on_a_card_and_keeps_its_setup_action():
    """The date drawer and the overlay inside it are gone: a date is read on the card anchored
    beside it, built from the month already loaded. Details: tests/test_washing_calendar_hover_card.py."""
    calendar = (PORTAL_ASSETS / "js" / "operations-calendar.js").read_text(encoding="utf-8")
    styles = (PORTAL_ASSETS / "css" / "calendar.css").read_text(encoding="utf-8")
    page = TEMPLATE.read_text(encoding="utf-8")
    assert "renderWashingHoverCard(state, day.dataset.date)" in calendar
    # the day's own saved records, out of state -- no request is made while hovering
    assert 'event.kind === "report" && event.date === date' in calendar
    assert 'exceptionReason: report.exception_reason' in calendar
    assert 'event.jobStatus !== "Done"' in calendar          # a day not done shows its reason
    assert 'event.status === "Awaiting confirmation"' in calendar
    # the card's sections, and the action that replaced the drawer's footer button
    assert "ep-calendar__hover-facts" in calendar and ".ep-calendar__hover-facts" in styles
    assert 'data-calendar-action="record-selected-day"' in calendar
    assert 'tooltip.dataset.requestId === String(state.requestId)' in calendar
    assert 'data-calendar-action="open-setup">Set up module cleaning' in calendar
    assert '"/api/scheduled/washing/assignees"' in calendar
    assert '"/api/scheduled/washing/setup"' in calendar
    assert "ep-calendar__wash-hover-card" in styles
    assert "ep-calendar__wash-hover-card--day" in styles
    assert "ep-calendar__setup-button" in styles
    assert "renderCycleSummary(state)" not in calendar
    assert "/assets/js/operations-calendar.js" in page
    assert "/assets/css/calendar.css" in page


def test_calendar_days_do_not_show_native_plain_text_hover_tooltips():
    calendar = (PORTAL_ASSETS / "js" / "operations-calendar.js").read_text(encoding="utf-8")
    grid = calendar[
        calendar.index("function renderCalendarGrid"):
        calendar.index("function renderEventCards")
    ]
    assert 'title="' not in grid


def test_module_cleaning_calendar_header_carries_the_plant_code_alone():
    """One plant's own month: the code names it, and nothing in the header repeats that.

    The plant name and the "Module Cleaning" title said what the navigation and the plant
    chip already say. The heading stays in the document, off screen, so the page keeps one.
    """
    calendar = (PORTAL_ASSETS / "js" / "operations-calendar.js").read_text(encoding="utf-8")
    styles = (PORTAL_ASSETS / "css" / "calendar.css").read_text(encoding="utf-8")
    assert 'var isWashingPlant = context.type === "washing" && !!context.plantCode;' in calendar
    assert 'class="ep-calendar__plant-code"' in calendar
    assert 'class="ep-calendar__plant-name"' not in calendar
    assert ".ep-calendar__plant-name" not in styles
    assert 'ep-calendar__head-title--quiet' in calendar
    assert ".ep-calendar__head h1.ep-calendar__head-title--quiet {" in styles
    assert "clip: rect(0, 0, 0, 0);" in styles
    assert 'var subtitleMarkup = context.type === "washing" ? ""' in calendar
    assert ".ep-calendar__plant-code { color: var(--ep-accent-strong); }" in styles
    assert "font-size: 22px;" in styles
    # Plant calendar / Search / Status: nothing to scope or search in one plant's month.
    assert '(context.type === "washing" ? "" : renderToolbar(state, context))' in calendar


def test_operations_calendar_month_dates_fit_one_responsive_frame():
    calendar = (PORTAL_ASSETS / "js" / "operations-calendar.js").read_text(encoding="utf-8")
    styles = (PORTAL_ASSETS / "css" / "calendar.css").read_text(encoding="utf-8")
    assert 'ep-calendar__grid--weeks-' + "' + (cells / 7)" in calendar
    for weeks in (4, 5, 6):
        assert f".ep-calendar__grid--weeks-{weeks}" in styles
    assert ".ep-calendar__grid {\n  display: grid;\n  grid-template-columns: repeat(7, minmax(0, 1fr));\n  height: auto;" in styles
    assert ".ep-calendar__grid--weeks-6 { grid-template-rows: 34px repeat(6, minmax(128px, auto)); }" in styles
    assert ".ep-calendar__grid--weeks-6 { grid-template-rows: 28px repeat(6, minmax(144px, auto)); }" in styles
    assert ".ep-calendar__day {\n  display: flex;\n  min-width: 0;\n  min-height: 0;" in styles


def test_plant_pm_calendar_shows_job_hover_card_for_scheduled_dates():
    calendar = (PORTAL_ASSETS / "js" / "operations-calendar.js").read_text(encoding="utf-8")
    styles = (PORTAL_ASSETS / "css" / "calendar.css").read_text(encoding="utf-8")
    page = TEMPLATE.read_text(encoding="utf-8")
    assert "function renderPreventiveHoverCard(state, date)" in calendar
    assert 'context.type === "pm" && !!context.plantCode' in calendar
    assert "renderPreventiveHoverCard(state, day.dataset.date)" in calendar
    assert 'event.date === date;' in calendar
    assert "equipmentLabel(event, active.context)" in calendar
    assert "event.unitNo && event.totalUnits" in calendar
    assert "event.assignee" in calendar
    assert 'id="' + "' + hoverId + '" in calendar
    assert "ep-calendar__pm-hover-card" in styles
    assert "ep-calendar__pm-tip-job" in styles
    assert "/assets/js/operations-calendar.js" in page
    assert "/assets/css/calendar.css" in page


def test_pm_overview_routes_through_role_scoped_portal_data_and_existing_calendar():
    page = TEMPLATE.read_text(encoding="utf-8")
    overview = (PORTAL_ASSETS / "js" / "pm-overview.js").read_text(encoding="utf-8")
    navigation = (PORTAL_ASSETS / "js" / "navigation.js").read_text(encoding="utf-8")
    calendar = (PORTAL_ASSETS / "js" / "operations-calendar.js").read_text(encoding="utf-8")
    styles = (PORTAL_ASSETS / "css" / "pm-overview.css").read_text(encoding="utf-8")

    assert 'data-tab-view="pm-overview"' in page
    assert '"pm-overview": "/assets/js/pm-overview.js"' in page
    assert 'href="/assets/css/pm-overview.css"' in page
    assert 'data.fetchPortfolioRange(period.start, period.end, state.siteCode || "")' in overview
    assert "function withTimeout(promise, requestName)" in overview
    assert "state.calendarLoading = false;" in overview
    # The month index rides on the SAME request, so the portfolio can open on a month that holds
    # work and bound its picker without a second round trip.
    assert 'data.fetchCalendarMonth("pm", state.month, state.siteCode || "",' in overview
    assert "{ includeMonths: !state.siteCode }" in overview
    # aggregatePortfolio returns the totals object itself (overview.js assigns it straight to
    # state.totals), so the PM page must NOT reach for a .totals property that does not exist.
    assert "data.aggregatePortfolio(rows)" in overview
    assert "data.aggregatePortfolio(rows).totals" not in overview
    assert 'entry.status !== "Cancelled"' in overview
    assert 'data-pm-open-plant="' in overview
    assert 'data-pm-open-event="' in overview
    # Both PM screens are now one module (pm-tracking): the portfolio, a plant's page and the
    # calendar are states of it, which is what test_pm_two_screens.py pins. The washing calendar
    # still routes to operations-calendar.
    assert 'if (pageId === "pm") return ["pm-tracking"];' in navigation
    assert 'initialMonth: calendarType === "pm" && navState.pmCalendarOpen' in navigation
    assert "function focusPMEvent(state, eventId)" in calendar
    assert 'data-calendar-action="return-to-pm-overview"' in calendar
    assert ".ep-pm__plants-grid" in styles and ".ep-pm__detail-categories" in styles


def test_pm_overview_renders_monthly_plants_and_opens_selected_saved_task():
    script = r"""
      const fs = require('fs');
      const vm = require('vm');
      const month = new Intl.DateTimeFormat('en-CA', {
        timeZone: 'Asia/Kolkata', year: 'numeric', month: '2-digit'
      }).format(new Date());
      const plant = { siteCode: 'PM-NORTH', plantName: 'North Plant', status: 'Active' };
      const row = { plant, profile: { pm: {
        completed: 3, pending: 1, overdue: 1, compliancePercent: 60
      }}};
      const entry = {
        id: 'saved-pm-task', plantSiteCode: 'PM-NORTH', plantName: 'North Plant',
        title: 'Inspect inverter', reference: 'WO-1', equipmentType: 'Inverter',
        frequency: 'Monthly', status: 'Scheduled', assignee: 'Engineer',
        date: month + '-28', completedOn: null
      };
      const listeners = {};
      let pauseCalendar = false;
      let finishCalendar;
      const portfolioScopes = [];
      const host = {
        innerHTML: '',
        addEventListener: (name, callback) => { listeners[name] = callback; },
        querySelector: () => null
      };
      const calls = [];
      global.window = global;
      global.Solar91PortalFormat = { escape: value => String(value).replace(/[&<>"]/g, c =>
        ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' })[c]) };
      global.Solar91PortalData = {
        fetchPortfolioRange: (start, end, siteCode) => {
          portfolioScopes.push(siteCode || '');
          return Promise.resolve({ rows: [row] });
        },
        fetchCalendarMonth: () => pauseCalendar
          ? new Promise(resolve => { finishCalendar = resolve; })
          : Promise.resolve({ entries: [entry], truncated: false, limit: 4000 }),
        aggregatePortfolio: rows => ({ totals: {
          pmCompleted: rows.reduce((n, r) => n + r.profile.pm.completed, 0),
          pmPending: rows.reduce((n, r) => n + r.profile.pm.pending, 0),
          pmOverdue: rows.reduce((n, r) => n + r.profile.pm.overdue, 0),
          pmCompliancePercent: 60
        }})
      };
      global.Solar91PortalNav = {
        selectPlantPage: (...args) => calls.push(['plant', ...args]),
        openPMCalendar: (...args) => calls.push(['calendar', ...args]),
        selectView: (...args) => calls.push(['view', ...args])
      };
      vm.runInThisContext(fs.readFileSync('assets/js/pm-overview.js', 'utf8'));

      const tick = () => new Promise(resolve => setTimeout(resolve, 0));
      (async () => {
        Solar91PortalPMOverview.show(host, { parent: 'overview' });
        await tick();
        if (!host.innerHTML.includes('North Plant') || !host.innerHTML.includes('60%')) {
          throw new Error('portfolio PM data was not rendered');
        }
        listeners.click({ target: { closest: selector => selector === '[data-pm-open-plant]'
          ? { getAttribute: () => 'PM-NORTH' } : null } });
        if (calls[0][0] !== 'plant' || calls[0][1] !== 'PM-NORTH' ||
            calls[0][5].pmParent !== 'overview') {
          throw new Error('plant card did not preserve the Overview parent');
        }

        Solar91PortalPMOverview.show(host, { siteCode: 'PM-NORTH', parent: 'overview', plant });
        await tick();
        if (portfolioScopes[portfolioScopes.length - 1] !== 'PM-NORTH') {
          throw new Error('single-plant PM view requested the whole portfolio');
        }
        if (!host.innerHTML.includes('PM work orders') || !host.innerHTML.includes('Inspect inverter')) {
          throw new Error('plant PM schedule was not rendered');
        }
        listeners.click({ target: { closest: selector => selector === '[data-pm-open-event]'
          ? { getAttribute: name => name === 'data-pm-open-event' ? 'saved-pm-task' : month + '-28' }
          : null } });
        const calendar = calls.find(call => call[0] === 'calendar');
        if (!calendar || calendar[1] !== (month + '-28').slice(0, 7) ||
            calendar[2] !== 'saved-pm-task') {
          throw new Error('saved PM task did not open in its calendar month');
        }

        pauseCalendar = true;
        Solar91PortalPMOverview.show(host, { parent: 'overview' });
        await tick();
        if (!host.innerHTML.includes('North Plant') ||
            host.innerHTML.includes('Loading PM overview…') ||
            !host.innerHTML.includes('Loading scheduled PM work…')) {
          throw new Error('PM portfolio did not render while its schedule request was pending');
        }
        finishCalendar({ entries: [entry], truncated: false, limit: 4000 });
        await tick();
        if (!host.innerHTML.includes('Inverter')) {
          throw new Error('PM schedule did not render after its delayed response');
        }
      })().catch(error => { console.error(error.stack || error.message); process.exit(1); });
    """
    run = subprocess.run(["node", "-e", script], cwd=ROOT, capture_output=True, text=True, timeout=30)
    assert run.returncode == 0, run.stderr or run.stdout


def test_pm_calendar_setup_is_a_frontend_only_preview_for_plant_and_portfolio():
    calendar = (PORTAL_ASSETS / "js" / "operations-calendar.js").read_text(encoding="utf-8")
    styles = (PORTAL_ASSETS / "css" / "calendar.css").read_text(encoding="utf-8")
    assert 'data-calendar-action="open-pm-setup">Set up PM' in calendar
    assert 'var showPMSetupButton = context.type === "pm" && canManagePMSetup();' in calendar
    # Equipment, Part and Maintenance task are pickers built from the category
    # list, so their attribute is assembled at runtime — see the picker test below.
    for field in ("equipment", "part", "task"):
        assert 'picker("' + field + '"' in calendar
    assert 'field("numberOfUnits"' in calendar
    assert 'field("unitName", "Unit name(s) (optional)", "text", false)' in calendar
    assert 'key === "unitName" ? \' placeholder="e.g. INV-1, INV-2"\'' in calendar
    assert 'field("supervisor", "Supervisor", "text", false)' in calendar
    assert 'key === "supervisor" ? \' placeholder="Name (optional)"\'' in calendar
    assert 'field("startDate"' in calendar
    assert 'data-pm-setup-field="frequency"' in calendar
    assert 'data-pm-setup-field="remarks"' in calendar
    assert "Add another PM item" in calendar
    assert "Preview setup" in calendar
    assert "Frontend preview only. Nothing is saved or scheduled yet." in calendar
    assert "renderPMSetupModal(state, context)" in calendar
    assert "/api/pm-plan/" not in calendar
    assert ".ep-calendar__pm-setup-fields" in styles
    assert ".ep-calendar__pm-setup-preview-items" in styles


def test_pm_setup_equipment_part_and_task_are_pickers_driven_by_work_categories():
    """Equipment, Part and Maintenance task come from the category list, and cascade.

    Equipment is the category, Part comes from that category's pm_parts, and the
    Maintenance task comes from the chosen part. Each is a datalist-backed input,
    so it drops down, filters as you type, and still accepts a value that is not
    on the list yet. Number of units is a required positive whole-number count,
    and unit labels such as INV-1 / INV-2 are optional.
    """
    calendar = (PORTAL_ASSETS / "js" / "operations-calendar.js").read_text(encoding="utf-8")
    styles = (PORTAL_ASSETS / "css" / "calendar.css").read_text(encoding="utf-8")

    assert 'api.request("/api/categories")' in calendar, "the picker lists come from the API"
    assert "function pmPartsFor(equipment)" in calendar
    assert "function pmTasksFor(equipment, part)" in calendar

    # the cascading pickers, a required unit count, and optional unit labels
    assert 'picker("equipment", "Equipment"' in calendar
    assert 'picker("part", "Part"' in calendar
    assert 'picker("task", "Maintenance task"' in calendar
    assert 'field("numberOfUnits", "Number of units", "number", true)' in calendar
    assert 'key === "numberOfUnits" ? \' min="1" step="1" inputmode="numeric"\'' in calendar
    assert 'item.numberOfUnits && "Number of units: " + item.numberOfUnits' in calendar
    assert 'item.unitName && "Unit name(s): " + item.unitName' in calendar
    assert "(item.supervisor ? '<p>Supervisor: ' + escape(item.supervisor) + '</p>' : \"\")" in calendar
    assert "Part number (optional)" not in calendar

    # a datalist, not a <select>: typing a value that is not listed still works
    assert '<datalist id="' in calendar
    assert 'list="' + "' + listId + '" in calendar

    # changing equipment clears the cascading part/task and any name tied to the old equipment
    assert 'if (field === "equipment") { item.part = ""; item.unitName = ""; }' in calendar
    assert ".ep-calendar__pm-setup-hint" in styles

    # "subpart" was a fault field borrowed from Site Issues; PM uses parts instead
    assert "subpart" not in calendar


def test_plant_pm_calendar_date_click_opens_summary_then_saved_job_detail():
    calendar = (PORTAL_ASSETS / "js" / "operations-calendar.js").read_text(encoding="utf-8")
    styles = (PORTAL_ASSETS / "css" / "calendar.css").read_text(encoding="utf-8")
    assert 'if (context.type === "pm" && context.plantCode)' in calendar
    assert 'aria-labelledby="calendar-dialog-title"' in calendar
    assert ">Daily summary</h2>" in calendar
    assert 'data-calendar-filter="modal-search"' in calendar
    assert "renderPlantPMSummaryEvents(events, state)" in calendar
    assert 'data-calendar-event-index="' in calendar
    assert "renderEventDetail(state, context)" in calendar
    assert 'data-calendar-action="close-event-detail"' in calendar
    assert "ep-calendar__pm-summary-modal" in styles
    assert "ep-calendar__pm-summary-item" in styles
    assert ".ep-calendar__event-detail-modal { z-index: 70; }" in styles


def test_portfolio_pm_and_washing_use_centered_daily_summary_not_side_drawer():
    calendar = (PORTAL_ASSETS / "js" / "operations-calendar.js").read_text(encoding="utf-8")
    styles = (PORTAL_ASSETS / "css" / "calendar.css").read_text(encoding="utf-8")
    page = TEMPLATE.read_text(encoding="utf-8")
    assert "if (!context.plantCode)" in calendar
    assert "renderPortfolioSummaryEvents(events, context, state)" in calendar
    portfolio_branch = calendar[
        calendar.index("if (!context.plantCode)", calendar.index("function renderModal")):
        calendar.index('if (context.type === "pm" && context.plantCode)')
    ]
    assert 'data-calendar-filter="modal-plant"' in calendar
    assert 'data-calendar-filter="modal-equipment"' in calendar
    assert 'data-calendar-filter="modal-status"' in calendar
    assert 'placeholder="Search plant, reference, status..."' in calendar
    assert "ep-calendar__portfolio-summary-modal" in calendar
    assert "ep-calendar__modal--drawer" not in portfolio_branch
    assert 'class="ep-calendar__modal ep-calendar__pm-summary-modal' in portfolio_branch
    assert ".ep-calendar__portfolio-summary-modal .ep-calendar__dialog" in styles
    assert ".ep-calendar__portfolio-summary-filters" in styles
    assert "renderEventDetail(state, context)" in calendar
    assert "/assets/js/operations-calendar.js" in page
    assert "/assets/css/calendar.css" in page


def test_plant_washing_range_sheet_and_health_issue_wizard_are_wired():
    calendar = (PORTAL_ASSETS / "js" / "operations-calendar.js").read_text(encoding="utf-8")
    calendar_styles = (PORTAL_ASSETS / "css" / "calendar.css").read_text(encoding="utf-8")
    assert 'data-calendar-action="open-record">Record module cleaning' in calendar
    assert '"/api/scheduled/washing/daily-reports/sheet"' in calendar
    assert "table_numbers: row.numbers" in calendar  # the sheet now sends the exact tables of each day
    assert "function syncRecordRangeInputs" in calendar
    # A cycle's sheet opens on the day the cycle before it filled, so the next round started that
    # same afternoon has a row (see test_washing_sheet_rollover_ui.py).
    assert "previousCompletion" in calendar and "startDate = previousCompletion" in calendar
    assert "ep-calendar__record-modal" in calendar_styles
    assert "function renderDraftRecordPhotos(state, row)" in calendar
    assert 'data-record-draft-photo data-date="' in calendar
    # Both phases persist on their own, in order: an After slot stays shut until its Before photo
    # is saved, and neither waits for the daily entry (tests/test_washing_current_date_entry_ui.py).
    # Four counters now: the two site phases and the cleaning staff's entry and exit photo.
    assert "function draftPhotoCounts(state, row)" in calendar
    assert '["before", "Before photos"], ["after", "After photos"]' in calendar
    assert '["entry", "Staff entry"], ["exit", "Staff exit"]' in calendar
    assert 'linkType: "washing_draft"' in calendar
    # The instruction paragraph that used to explain this was removed; the rule it described is
    # still enforced in the markup below, which is what actually matters.
    assert "each one saves the moment it is taken" not in calendar
    assert '"Save Before " + slot + " first"' in calendar
    assert '"Save all " + WASHING_SLOTS + " Before photos first"' in calendar
    assert "function draftBeforeSaved(state, row, slot)" in calendar
    # The gallery summary counts the slots the sheet offers and names any above them
    # separately, so a day recorded under a larger slot set never reads "4/2 captured".
    assert "function washingPhotoTally(state, report)" in calendar
    assert "' captured' +" in calendar and "' · ' + earlier + ' earlier'" in calendar
    assert 'reportDate: report && report.report_date' in calendar
    assert "<summary>Photo gallery" in calendar
    # Before/after evidence is a live photo: one button straight to the camera, rendered by the
    # shared control in photo-evidence.js, so no accept list or capture attribute is written here.
    assert "Solar91PhotoEvidence.sourceControl({" in calendar
    # Two camera-only controls: the saved entry's slot and the draft row's, which now renders both
    # phases through one builder instead of a separate block per phase.
    assert calendar.count("cameraOnly: true") == 2
    assert 'photo.contentType === "application/pdf"' in (PORTAL_ASSETS / "js" / "photo-evidence.js").read_text(encoding="utf-8")
    assert "recordPendingPhotos[draftKey]" in calendar
    assert "Array.isArray(result.reports)" in calendar
    assert "uploadRecordPhotoFile(host, state, item.report, item.phase, item.slot, item.file)" in calendar
    assert 'data-record-photo-retry="' in calendar

    issues = (PORTAL_ASSETS / "js" / "site-issues.js").read_text(encoding="utf-8")
    issue_styles = (PORTAL_ASSETS / "css" / "site-issues.css").read_text(encoding="utf-8")
    assert 'data-issue-wizard' in issues
    assert 'renderRaiseWizard(context)' in issues
    assert 'state.draft = createDraft(active.context)' in issues
    assert '["Plant", "Classification", "Priority & details"]' in issues
    assert "ep-issues__stepper" in issue_styles and "ep-issues__wizard-fields--two" in issue_styles


def test_portfolio_health_hides_hero_and_summary_and_calendar_has_nested_detail():
    issues = (PORTAL_ASSETS / "js" / "site-issues.js").read_text(encoding="utf-8")
    assert "renderSummary" not in issues
    assert "renderPlantSnapshot" not in issues
    assert 'content = \'<section class="ep-issues__results">' in issues
    header = issues[issues.index("function renderHeader"):issues.index("function renderFilters")]
    assert "Site Issues" not in header
    assert "Track reported issues across plants." not in header
    assert 'data-issue-action="raise"' in header
    assert "renderHeader(context)" in issues

    calendar = (PORTAL_ASSETS / "js" / "operations-calendar.js").read_text(encoding="utf-8")
    styles = (PORTAL_ASSETS / "css" / "calendar.css").read_text(encoding="utf-8")
    assert 'data-calendar-filter="modal-equipment"' in calendar
    assert 'data-calendar-event-index="' in calendar
    assert "renderEventDetail(state, context)" in calendar
    assert 'data-calendar-action="close-event-detail"' in calendar
    assert "ep-calendar__event-detail-modal" in styles


def test_health_issue_date_filter_is_local_and_supports_a_date_range():
    issues = (PORTAL_ASSETS / "js" / "site-issues.js").read_text(encoding="utf-8")
    styles = (PORTAL_ASSETS / "css" / "site-issues.css").read_text(encoding="utf-8")
    header = issues[issues.index("function renderHeader"):issues.index("function renderFilters")]
    assert ">Range</span>" in header
    assert 'data-issue-date-mode' in header and 'data-issue-date-period' in header
    assert 'value="month"' in header and "Selected month</option>" in header
    assert 'type="month" data-issue-month' in header
    assert 'data-issue-date-start' in header and 'data-issue-date-end' in header
    assert 'data-issue-date-start' in issues and 'data-issue-date-end' in issues
    assert 'data-issue-date-apply' not in issues
    assert 'data-issue-date-clear' in issues
    assert 'state.issueDateRangeMode = event.target.checked;' in issues
    assert 'datePeriodRange(state.issueDatePeriod, today)' in issues
    assert 'state.issueMonth = today.slice(0, 7);' in issues
    assert 'monthPeriodRange(state.issueMonth, today)' in issues
    assert 'return { start: today.slice(0, 8) + "01", end: today };' in issues
    assert 'event.target.matches("[data-issue-date-start]") ||' in issues
    assert 'state.issueDateStart = dateStart;' in issues
    assert 'state.issueDateEnd = dateEnd;' in issues
    assert 'if (event.target.matches("[data-issue-month]"))' in issues
    assert 'url += "&occurred_from=" + encodeURIComponent(state.issueDateStart + "T00:00:00Z");' in issues
    assert 'url += "&occurred_to=" + encodeURIComponent(state.issueDateEnd + "T23:59:59.999999Z");' in issues
    assert "issue.occurredAt < state.issueDateStart" in issues
    assert "issue.occurredAt > state.issueDateEnd" in issues
    assert 'issueDatePeriod: "all"' in issues
    assert 'state.issueDatePeriod = "all";' in issues
    navigation = (PORTAL_ASSETS / "js" / "navigation.js").read_text(encoding="utf-8")
    health_route = navigation[navigation.index('} else if (pageId === "health" && global.Solar91PortalIssues)'):
                              navigation.index('} else if (pageId === "movable-assets"')]
    assert "startDate:" not in health_route and "endDate:" not in health_route
    clear_action = issues[issues.index('action === "clear"'):issues.index("renderView();", issues.index('action === "clear"'))]
    # Clearing the register resets the date filter through the one helper that owns that state.
    assert "clearIssueDates();" in clear_action
    clear_dates = issues[issues.index("function clearIssueDates()"):]
    clear_dates = clear_dates[:clear_dates.index(chr(10) + "  }")]
    assert 'state.issueDatePeriod = "all";' in clear_dates
    assert 'state.issueDateStart = ""' in clear_dates and 'state.issueDateEnd = ""' in clear_dates
    assert 'state.issueDateRangeMode = false;' in clear_dates
    assert "issue.occurredAt < context.startDate" not in issues
    assert ".ep-issues__date-filter" in styles and ".ep-issues__date-separator" in styles
    assert "min-height: 44px;" in styles and "border-radius: var(--ep-radius-md);" in styles
    assert "box-shadow: none;" in styles
    assert ".ep-issues__date-period" in styles
    assert "renderHeader(context)" in issues


def test_module_cleaning_board_can_load_a_past_month():
    board = (PORTAL_ASSETS / "js" / "washing-board.js").read_text(encoding="utf-8")
    assert 'type="month" data-wb-month' in board
    assert 'month.addEventListener("change"' in board
    assert 'show(container, st.selectedMonth)' in board
    assert '"/api/scheduled/washing/overview?month=" + encodeURIComponent(month)' in board
    assert 'data-wb-filter="plant"' in board
    assert 'data-wb-filter="cycle"' in board
    assert 'data-wb-filter="date"' in board
    assert '(row.cleaned_cycles || []).indexOf(Number(ui.cycle))' in board
    assert "function dateOptions()" in board


def test_module_cleaning_board_filters_missing_entries_for_any_past_or_current_date():
    board = (PORTAL_ASSETS / "js" / "washing-board.js").read_text(encoding="utf-8")
    assert 'data-wb-filter="entryStatus"' in board
    assert ">No entry</option>" in board
    assert '"/api/scheduled/washing/day-activity?day="' in board
    assert 'ui.entryStatus === "missing"' in board
    assert 'if (ui.date !== "__all") {' in board
    assert "No entry · " in board

    script = r"""
      const fs=require('fs'),vm=require('vm'),assert=require('assert');
      const source=fs.readFileSync('assets/js/washing-board.js','utf8');
      function extract(name){
        const start=source.indexOf('function '+name+'(');
        assert(start>=0,name+' missing');
        const open=source.indexOf('{',start);let depth=0,end=-1;
        for(let i=open;i<source.length;i++){
          if(source[i]==='{')depth++;
          else if(source[i]==='}'&&--depth===0){end=i+1;break}
        }
        return source.slice(start,end);
      }
      const box={
        st:{month:'2026-10',selectedMonth:'2026-10',today:'2026-10-12'},
        ui:{date:'__all'},
        pad2:n=>String(n).padStart(2,'0'),
        shortDate:s=>s,
        escape:s=>String(s)
      };
      vm.createContext(box);
      vm.runInContext(extract('dateOptions')+';this.dates=dateOptions;'+
        extract('entryStatusMatches')+';this.matches=entryStatusMatches',box);
      const dates=box.dates();
      assert(dates.includes('value="2026-10-12"'));
      assert(!dates.includes('value="2026-10-13"'),'future dates must not appear');
      assert.strictEqual(box.matches('not_reported','missing'),true);
      for(const status of ['confirmed','awaiting','not_done','rejected'])
        assert.strictEqual(box.matches(status,'recorded'),true,status);
      for(const status of ['paused','upcoming','not_reported'])
        assert.strictEqual(box.matches(status,'recorded'),false,status);
      assert.strictEqual(box.matches('paused','missing'),false);
      assert.strictEqual(box.matches('not_reported','__all'),true);
    """
    run = subprocess.run(["node", "-e", script], cwd=ROOT, capture_output=True, text=True, timeout=20)
    assert run.returncode == 0, run.stderr or run.stdout


def test_module_cleaning_board_lists_entries_still_waiting_for_approval():
    """The "Not approved" option lists the day's recorded-but-undecided plants, and nothing else.

    A rejected entry HAS been decided, and a confirmed one approved, so neither waits on anyone."""
    board = (PORTAL_ASSETS / "js" / "washing-board.js").read_text(encoding="utf-8")
    assert ">Not approved</option>" in board
    assert 'ui.entryStatus === "awaiting"' in board
    # It answers a question about one day, so like the other two it needs a date chosen first.
    assert '<option value="awaiting"' in board
    assert board.count('(ui.date === "__all" ? " disabled" : "")') == 3

    script = r"""
      const fs=require('fs'),vm=require('vm'),assert=require('assert');
      const source=fs.readFileSync('assets/js/washing-board.js','utf8');
      const start=source.indexOf('function entryStatusMatches(');
      const open=source.indexOf('{',start);let depth=0,end=-1;
      for(let i=open;i<source.length;i++){
        if(source[i]==='{')depth++;
        else if(source[i]==='}'&&--depth===0){end=i+1;break}
      }
      const box={};vm.createContext(box);
      vm.runInContext(source.slice(start,end)+';this.matches=entryStatusMatches',box);
      assert.strictEqual(box.matches('awaiting','awaiting'),true);
      for(const status of ['confirmed','rejected','not_done','not_reported','paused','upcoming'])
        assert.strictEqual(box.matches(status,'awaiting'),false,status);
      // The wider answers are unchanged: an undecided entry is still a submitted entry.
      assert.strictEqual(box.matches('awaiting','recorded'),true);
      assert.strictEqual(box.matches('awaiting','missing'),false);
      assert.strictEqual(box.matches('awaiting','__all'),true);
    """
    run = subprocess.run(["node", "-e", script], cwd=ROOT, capture_output=True, text=True, timeout=20)
    assert run.returncode == 0, run.stderr or run.stdout


def test_pm_checkpoint_photo_buttons_name_only_the_slot():
    """The phase heading above the single-slot PM grid says Before or After, so the button says "Add".

    The full wording stays on aria-label, and the in-place refresh has to agree with the first
    render or a button would change its own wording after one upload."""
    pm = (PORTAL_ASSETS / "js" / "pm-tracking.js").read_text(encoding="utf-8")
    assert "const PM_SLOTS=1" in pm
    assert "`${photo?'View':'Add'}${PM_SLOTS>1?' '+slot:''}`" in pm
    assert "aria-label=\"${photo?'View':'Add'} ${phase} photo${PM_SLOTS>1?' '+slot:''}\"" in pm
    assert "const act=retryHere?'Retry':photo?'View':'Add';" in pm
    assert "act+(PM_SLOTS>1?' '+b.dataset.slot:'');" in pm
    assert "b.setAttribute('aria-label',act+' '+b.dataset.phase+' photo'+(PM_SLOTS>1?' '+b.dataset.slot:''));" in pm
    # Rectification evidence is After-only and sits in its own form, so it carries its own heading.
    assert '<strong>After photos</strong>' in pm
    assert "`Capture After photo ${slot}`" not in pm
    assert "`${photo?'View':'Capture'} ${phase} photo ${slot}`" not in pm


def test_calendar_day_cells_show_saved_washing_table_numbers():
    calendar = (PORTAL_ASSETS / "js" / "operations-calendar.js").read_text(encoding="utf-8")
    styles = (PORTAL_ASSETS / "css" / "calendar.css").read_text(encoding="utf-8")
    assert "renderCalendarEventChip(event, context)" in calendar
    assert "ep-calendar__event--washing-detail" in calendar
    assert ".ep-calendar__event-tables {" in styles

    script = r"""
      const fs=require('fs'),vm=require('vm'),assert=require('assert');
      const source=fs.readFileSync('assets/js/operations-calendar.js','utf8');
      const helperStart=source.indexOf('function isWashingCycleComplete(');
      assert(helperStart>=0,'isWashingCycleComplete missing');
      const helperOpen=source.indexOf('{',helperStart);let helperDepth=0,helperEnd=-1;
      for(let i=helperOpen;i<source.length;i++){
        if(source[i]==='{')helperDepth++;
        else if(source[i]==='}'&&--helperDepth===0){helperEnd=i+1;break}
      }
      const start=source.indexOf('function washingTablesLabel(');
      assert(start>=0,'washingTablesLabel missing');
      const open=source.indexOf('{',start);let depth=0,end=-1;
      for(let i=open;i<source.length;i++){
        if(source[i]==='{')depth++;
        else if(source[i]==='}'&&--depth===0){end=i+1;break}
      }
      const box={};vm.createContext(box);
      vm.runInContext(source.slice(helperStart,helperEnd)+'\n'+source.slice(start,end)+';this.label=washingTablesLabel',box);
      const label=box.label;
      assert.strictEqual(label({tablesCleaned:3,tablesList:'1–2, 4'},{type:'washing'}),'Tables: 1–2, 4');
      assert.strictEqual(label({tablesCleaned:3,tablesList:''},{type:'washing'}),'Table numbers not recorded');
      assert.strictEqual(label({tablesCleaned:0,tablesList:''},{type:'washing'}),'');
      assert.strictEqual(label({tablesCleaned:3,tablesList:'1–2, 4'},{type:'pm'}),'');
    """
    run = subprocess.run(["node", "-e", script], cwd=ROOT, capture_output=True, text=True, timeout=20)
    assert run.returncode == 0, run.stderr or run.stdout


def test_mobile_module_cleaning_keeps_calendar_and_marks_missing_reports():
    calendar = (PORTAL_ASSETS / "js" / "operations-calendar.js").read_text(encoding="utf-8")
    styles = (PORTAL_ASSETS / "css" / "calendar.css").read_text(encoding="utf-8")
    assert "renderCalendarGrid(state, events, hoverEnabled, hoverId, context)" in calendar
    assert "renderMobileAgenda" not in calendar
    # A missing report is only missing once the day has passed: the chip is gated on the business
    # date, never the browser clock, and never on a day outside the month being shown.
    assert "var showNotRecorded = plainDay && inMonth && !hasWashingReport(dayEvents) &&" in calendar
    assert "!!washingToday && date <= washingToday;" in calendar
    assert 'var washingToday = state.washingDataToday || "";' in calendar
    assert '<span class="ep-calendar__not-recorded">Not recorded</span>' in calendar
    assert "No Module Cleaning report recorded for this date." in calendar
    assert ".ep-calendar__grid { display: none; }" not in styles
    assert ".ep-calendar__not-recorded {" in styles
    assert ".ep-calendar__not-recorded-message {" in styles

    script = r"""
      const fs=require('fs'),vm=require('vm'),assert=require('assert');
      const source=fs.readFileSync('assets/js/operations-calendar.js','utf8');
      const start=source.indexOf('function hasWashingReport(');
      assert(start>=0,'hasWashingReport missing');
      const open=source.indexOf('{',start);let depth=0,end=-1;
      for(let i=open;i<source.length;i++){
        if(source[i]==='{')depth++;
        else if(source[i]==='}'&&--depth===0){end=i+1;break}
      }
      const box={};
      vm.createContext(box);
      vm.runInContext(source.slice(start,end)+';this.hasReport=hasWashingReport',box);
      assert.strictEqual(box.hasReport([{kind:'deadline'}]),false,
        'a cycle deadline must not count as a written daily report');
      assert.strictEqual(box.hasReport([{kind:'report',status:'Pending'}]),true,
        'a pending saved report is still recorded');
    """
    run = subprocess.run(["node", "-e", script], cwd=ROOT, capture_output=True, text=True, timeout=20)
    assert run.returncode == 0, run.stderr or run.stdout


def test_a_module_cleaning_day_is_only_called_not_recorded_once_it_has_passed():
    """A date still ahead has nothing missing yet.

    The plant calendar marked every dateless day "Not recorded", so opening next month showed a
    full grid of missing reports for days nobody could have worked yet. The grid is rendered here
    for a real month and asked which days carry the mark.
    """
    script = r"""
      const fs=require('fs'),vm=require('vm'),assert=require('assert');
      const source=fs.readFileSync('assets/js/operations-calendar.js','utf8');
      const start=source.indexOf('function renderCalendarGrid(');
      assert(start>=0,'renderCalendarGrid missing');
      const open=source.indexOf('{',start);let depth=0,end=-1;
      for(let i=open;i<source.length;i++){
        if(source[i]==='{')depth++;
        else if(source[i]==='}'&&--depth===0){end=i+1;break}
      }
      const box={
        WEEKDAYS:['S','M','T','W','T','F','S'],
        pad2:n=>String(n).padStart(2,'0'),
        monthParts:m=>({year:+m.slice(0,4),month:+m.slice(5,7)}),
        monthKey:d=>d.getFullYear()+'-'+String(d.getMonth()+1).padStart(2,'0'),
        dateFromKey:k=>new Date(k+'T00:00:00'),
        pmDayProgress:()=>null, renderPMDayCount:()=>'', renderPMDayBar:()=>'',
        renderCalendarEventChip:()=>'<i></i>', eventCellDescription:()=>'',
        hasWashingReport:evts=>evts.some(e=>e.kind==='report'),
        escape:v=>String(v), displayDate:d=>d, displayMonth:m=>m, displayWeek:w=>w,
      };
      vm.createContext(box);
      vm.runInContext(source.slice(start,end)+';this.grid=renderCalendarGrid',box);

      // The 8th is the business date; the 3rd already has a written report.
      const state={month:'2026-12',span:'month',tooltips:{},liveWashing:true,
                   washingPlant:{id:'p1'},washingDataToday:'2026-12-08'};
      const html=box.grid(state,[{date:'2026-12-03',kind:'report',status:'Confirmed'}],
                          false,'',{type:'washing'});
      const marked=[...html.matchAll(/data-date="(\d{4}-\d{2}-\d{2})"[^]*?(?=<button|$)/g)]
        .filter(m=>m[0].includes('ep-calendar__not-recorded')).map(m=>m[1]);
      assert.deepStrictEqual(marked,
        ['2026-12-01','2026-12-02','2026-12-04','2026-12-05','2026-12-06','2026-12-07','2026-12-08'],
        'only days up to the business date, and not the one that has a report: '+marked.join(','));

      // Days belonging to the neighbouring months are not this month's to report on.
      const outside=html.split('<button').slice(1).filter(c=>c.includes('ep-calendar__day--outside'));
      assert(outside.length>0,'the grid should have leading/trailing cells');
      assert.strictEqual(outside.filter(c=>c.includes('not-recorded')).length,0,
        'a greyed-out cell must not claim a missing report');

      // A whole month ahead of the business date says nothing at all.
      const ahead=box.grid({...state,month:'2027-01'},[],false,'',{type:'washing'});
      assert.strictEqual((ahead.match(/not-recorded/g)||[]).length,0,
        'a future month must carry no missing-report marks');

      // Without a known business date the calendar claims nothing either.
      const unknown=box.grid({...state,washingDataToday:''},[],false,'',{type:'washing'});
      assert.strictEqual((unknown.match(/not-recorded/g)||[]).length,0,
        'an unknown business date must not be read as "every day is missing"');
    """
    run = subprocess.run(["node", "-e", script], cwd=ROOT, capture_output=True, text=True, timeout=20)
    assert run.returncode == 0, run.stderr or run.stdout


def test_calendar_shows_confirmed_cycle_completion_without_deadline_chips():
    calendar = (PORTAL_ASSETS / "js" / "operations-calendar.js").read_text(encoding="utf-8")
    styles = (PORTAL_ASSETS / "css" / "calendar.css").read_text(encoding="utf-8")
    assert 'cycleCompleted: report.review_status === "Confirmed" && report.cycle_completed === true' in calendar
    assert 'event.kind === "washing.done" && event.status === "Confirmed"' in calendar
    assert '!(context.type === "washing" && event.source === "cycle")' in calendar
    assert 'title: "Cycle " + cycle.cycle_no + " deadline"' not in calendar
    assert "Hover a date for its reports and deadline." not in calendar
    assert ".ep-calendar__event--cycle-complete {" in styles
    assert "background: linear-gradient(120deg, #006b32, #004b24);" in styles
    assert ".ep-calendar__day-events {\n  display: flex;\n  flex: 0 0 auto;" in styles
    assert ".ep-calendar__event--cycle-complete {\n  white-space: normal;\n  overflow-wrap: anywhere;" in styles
    assert ".ep-calendar__event--complete {" in styles

    script = r"""
      const fs=require('fs'),vm=require('vm'),assert=require('assert');
      const source=fs.readFileSync('assets/js/operations-calendar.js','utf8');
      const start=source.indexOf('function statusClass(');
      const end=source.indexOf('  function visibleEvents(',start);
      assert(start>=0&&end>start,'calendar chip helpers missing');
      const box={escape:value=>String(value)};vm.createContext(box);
      vm.runInContext(source.slice(start,end)+
        ';this.chip=renderCalendarEventChip;this.statusClass=statusClass',box);
      const context={type:'washing'};
      assert.strictEqual(box.statusClass('Behind'),'ep-calendar__event--behind');
      assert.strictEqual(box.statusClass('Really behind'),'ep-calendar__event--overdue');
      assert.strictEqual(box.statusClass('Awaiting confirmation'),'ep-calendar__event--awaiting');
      assert.strictEqual(box.statusClass('Rejected'),'ep-calendar__event--overdue');
      assert.strictEqual(box.statusClass('Scheduled'),'ep-calendar__event--scheduled');
      const plant=box.chip({title:'50 tables cleaned',status:'Completed',kind:'report',
        cycleNo:2,cycleCompleted:true,tablesCleaned:50,tablesList:'1–50'},context);
      const plantChips=plant.split('<span class="ep-calendar__event ');
      assert.strictEqual(plantChips.length-1,2,'report and cycle completion render as separate chips');
      assert(plantChips[1].includes('ep-calendar__event--complete'),'table report keeps regular completed style');
      assert(!plantChips[1].includes('ep-calendar__event--cycle-complete'),'table report is not the completion chip');
      assert(plantChips[1].includes('50 tables cleaned'),'table report title and count');
      assert(plantChips[1].includes('Tables: 1–50'),'table report numbers');
      assert(plantChips[2].includes('ep-calendar__event--cycle-complete'),'plant completion style');
      assert(plantChips[2].includes('Cycle 2 completed'),'plant completion message');
      const portfolio=box.chip({title:'Cycle 2 · 50 tables cleaned',status:'Confirmed',
        kind:'washing.done',reference:'Cycle 2',tablesCleaned:50,tablesList:'1–50'},context);
      assert.strictEqual((portfolio.match(/<span class="ep-calendar__event /g)||[]).length,2,
        'portfolio report and cycle completion render as separate chips');
      assert(portfolio.includes('ep-calendar__event--complete'),'confirmed portfolio wash uses completed colors');
      assert(portfolio.includes('Cycle 2 completed'),'portfolio completion message');
      const awaiting=box.chip({title:'Cycle 2 · 50 tables cleaned',status:'Pending',
        kind:'washing.done',reference:'Cycle 2',tablesCleaned:50,tablesList:'1–50'},context);
      assert(!awaiting.includes('ep-calendar__event--cycle-complete'),'unconfirmed cycle is not complete');
      assert(awaiting.includes('Cycle 2 · 50 tables cleaned'),'unconfirmed report keeps its report title');
    """
    run = subprocess.run(["node", "-e", script], cwd=ROOT, capture_output=True, text=True, timeout=20)
    assert run.returncode == 0, run.stderr or run.stdout


def test_health_month_filter_uses_complete_month_bounds():
    script = r"""
      const fs=require('fs'),vm=require('vm'),assert=require('assert');
      const source=fs.readFileSync('assets/js/site-issues.js','utf8');
      const start=source.indexOf('function monthPeriodRange(');
      assert(start>=0,'monthPeriodRange missing');
      const open=source.indexOf('{',start);let depth=0,end=-1;
      for(let i=open;i<source.length;i++){
        if(source[i]==='{')depth++;
        else if(source[i]==='}'&&--depth===0){end=i+1;break}
      }
      const box={};vm.createContext(box);
      vm.runInContext(source.slice(start,end)+';this.range=monthPeriodRange',box);
      const range=(month,today)=>JSON.parse(JSON.stringify(box.range(month,today)));
      assert.deepStrictEqual(range('2024-02','2024-03-10'),{start:'2024-02-01',end:'2024-02-29'});
      assert.deepStrictEqual(range('2026-10','2026-11-13'),{start:'2026-10-01',end:'2026-10-31'});
      assert.deepStrictEqual(range('2026-11','2026-11-13'),{start:'2026-11-01',end:'2026-11-13'});
    """
    run = subprocess.run(["node", "-e", script], cwd=ROOT, capture_output=True, text=True, timeout=20)
    assert run.returncode == 0, run.stderr or run.stdout


def test_assignee_issue_register_defaults_to_all_dates_and_recent_order():
    issues = (PORTAL_ASSETS / "js" / "site-issues.js").read_text(encoding="utf-8")
    styles = (PORTAL_ASSETS / "css" / "site-issues.css").read_text(encoding="utf-8")
    # The call now carries whether the Dashboard sent the reader here from "Open Site Issues",
    # which widens the default from "mine" to the whole backlog; the defaults themselves are
    # still applied for an Assignee on load, and are exercised for real further down.
    assert "if (state.isAssignee) applyAssigneeRegisterDefaults(" in issues
    assert "if (state.assigneeDefaultPending && state.isAssignee)" in issues
    assert ".ep-issues__table td .ep-issues__plant-code-filter strong { font-size: 1.3em; }" in styles
    script = r"""
      const fs=require('fs'),vm=require('vm'),assert=require('assert');
      const source=fs.readFileSync('assets/js/site-issues.js','utf8');
      function extract(name) {
        const start=source.indexOf('function '+name+'(');
        assert(start>=0,name+' missing');
        const open=source.indexOf('{',start);let depth=0;
        for(let i=open;i<source.length;i++){
          if(source[i]==='{')depth++;
          else if(source[i]==='}'&&--depth===0)return source.slice(start,i+1);
        }
        throw new Error(name+' is incomplete');
      }
      const box={state:{
        issueOwnerView:'all',issueDatePeriod:'month',issueMonth:'2026-11',
        issueDateStart:'2026-11-01',issueDateEnd:'2026-11-30',
        issueDateDraftStart:'2026-11-01',issueDateDraftEnd:'2026-11-30',
        issueDateRangeMode:false,issueDateError:'',sort:'priority',
        columnSort:{key:'occurred',dir:'asc'},scope:'',pageSize:200,isAssignee:true,
        columnFilters:{},statusFilter:'Active'
      }};
      vm.createContext(box);
      vm.runInContext(extract('clearIssueDates')+extract('applyAssigneeRegisterDefaults')+
        extract('issuesUrl')+';this.apply=applyAssigneeRegisterDefaults;this.url=issuesUrl;',box);
      box.apply();
      assert.strictEqual(box.state.issueOwnerView,'mine');
      assert.strictEqual(box.state.issueDatePeriod,'all');
      assert.strictEqual(box.state.issueDateStart,'');
      assert.strictEqual(box.state.issueDateEnd,'');
      assert.strictEqual(box.state.sort,'recent');
      assert.strictEqual(box.state.columnSort.key,'');
      const defaultUrl=box.url(0);
      assert(defaultUrl.includes('&mine=true'));
      assert(!defaultUrl.includes('occurred_from=')&&!defaultUrl.includes('occurred_to='));
      box.state.issueDateStart='2026-10-01';box.state.issueDateEnd='2026-10-31';
      const manualUrl=box.url(0);
      assert(manualUrl.includes('occurred_from=2026-10-01T00%3A00%3A00Z'));
      assert(manualUrl.includes('occurred_to=2026-10-31T23%3A59%3A59.999999Z'));
    """
    run = subprocess.run(["node", "-e", script], cwd=ROOT, capture_output=True, text=True, timeout=20)
    assert run.returncode == 0, run.stderr or run.stdout


def test_health_loading_does_not_wait_for_categories_and_table_search_is_debounced():
    issues = (PORTAL_ASSETS / "js" / "site-issues.js").read_text(encoding="utf-8")
    plants = (PORTAL_ASSETS / "js" / "plants-table.js").read_text(encoding="utf-8")

    issue_load = issues[issues.index("function load()"):issues.index("function loadCategoriesForWizard")]
    assert "loadLiveIssues(requestId)" in issue_load
    assert "loadCategories()" not in issue_load
    assert "loadCategoriesForWizard(host)" in issues
    assert 'data-issue-action="retry-categories"' in issues
    assert "setTimeout(function ()" in issues and "}, 120);" in issues
    assert "setTimeout(function ()" in plants and "}, 120);" in plants


def test_issue_edit_loads_configured_categories_and_can_close_without_changing_them():
    issues = (PORTAL_ASSETS / "js" / "site-issues.js").read_text(encoding="utf-8")
    edit_form = issues[issues.index("function renderEditForm"):issues.index("function formatIssueDate")]

    assert "loadCategoriesForEdit(host, state.modalId)" in issues
    assert "function loadCategoriesForEdit(host, issueId)" in issues
    assert '<select name="equipment">' in edit_form
    assert "existing category" in issues
    assert "Existing: ' + escape(selected)" in issues
    assert 'data-issue-action="start-close"' in issues
    assert '"/api/issues/" + encodeURIComponent(issue.dbId) + "/close"' in issues
    script = r"""
      const fs=require('fs'),vm=require('vm'),assert=require('assert');
      const source=fs.readFileSync('assets/js/site-issues.js','utf8');
      function extract(name) {
        const start=source.indexOf('function '+name+'(');
        assert(start>=0,name+' missing');
        const open=source.indexOf('{',start);let depth=0;
        for(let i=open;i<source.length;i++){
          if(source[i]==='{')depth++;
          else if(source[i]==='}'&&--depth===0)return source.slice(start,i+1);
        }
        throw new Error(name+' is incomplete');
      }
      const box={
        CATEGORIES:[],
        state:{categoryLoading:false,categoryError:''},
        escape:(value)=>String(value).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;')
      };
      vm.createContext(box);
      vm.runInContext(
        'function categoryNames(){return CATEGORIES.map(c=>c.name)}' +
        'function subProblemsFor(name){const row=CATEGORIES.find(c=>c.name===name);return row?row.sub_problems:[]}' +
        extract('renderEquipmentOptions')+extract('renderSubpartOptions')+
        ';this.equipment=renderEquipmentOptions;this.subpart=renderSubpartOptions;',
        box
      );
      assert.match(box.equipment('IDT'),/value="IDT" selected/);
      assert.match(box.subpart('Not recorded','IDT'),/value="Not recorded" selected/);
      box.CATEGORIES=[{name:'Inverter',sub_problems:['Fan failure']}];
      assert.match(box.equipment('Inverter'),/value="Inverter" selected/);
      assert.match(box.equipment('IDT'),/Existing: IDT/);
      assert.match(box.subpart('Legacy fault','Inverter'),/Existing: Legacy fault/);
    """
    run = subprocess.run(["node", "-e", script], cwd=ROOT, capture_output=True, text=True, timeout=20)
    assert run.returncode == 0, run.stderr or run.stdout


# ── Syntax ───────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("script", sorted(p.name for p in (ROOT / "assets" / "js").glob("*.js")))
def test_portal_scripts_parse(script):
    target = PORTAL_ASSETS / "js" / script
    run = subprocess.run(["node", "--check", str(target)], capture_output=True, text=True, timeout=20)
    assert run.returncode == 0, run.stderr


def test_sign_in_gate_parses():
    gate = ROOT / "frontend" / "static" / "js" / "auth-gate.js"
    run = subprocess.run(["node", "--check", str(gate)], capture_output=True, text=True, timeout=20)
    assert run.returncode == 0, run.stderr


def test_issue_dates_typed_in_india_reach_the_api_as_exact_utc_instants():
    """A date typed in the browser is plant-local (IST); the API must receive the exact instant."""
    script = r"""
      const fs=require('fs'),vm=require('vm'),assert=require('assert');
      const s=fs.readFileSync('assets/js/site-issues.js','utf8');
      const a=s.indexOf('function toUtcTimestamp(');assert(a>0,'toUtcTimestamp missing');
      let i=s.indexOf('{',a),depth=0,end=-1;
      for(let j=i;j<s.length;j++){if(s[j]==='{')depth++;else if(s[j]==='}'&&--depth===0){end=j+1;break}}
      const box={};vm.createContext(box);
      vm.runInContext(s.slice(a,end)+';this.f=toUtcTimestamp',box);
      // 09:00 IST on 2026-03-01 is 03:30 UTC the same day.
      assert.strictEqual(box.f('2026-03-01','09:00'),'2026-03-01T03:30:00.000Z');
      // A time after 18:30 IST rolls into the next UTC day.
      assert.strictEqual(box.f('2026-03-01T23:00'),'2026-03-01T17:30:00.000Z');
      assert.strictEqual(box.f(''),null);
    """
    run = subprocess.run(["node", "-e", script], cwd=ROOT, capture_output=True, text=True, timeout=20)
    assert run.returncode == 0, run.stderr

def test_record_sheet_lets_managers_edit_saved_days_through_the_report_patch():
    calendar = (PORTAL_ASSETS / "js" / "operations-calendar.js").read_text(encoding="utf-8")
    styles = (PORTAL_ASSETS / "css" / "calendar.css").read_text(encoding="utf-8")

    # The Edit button is offered only where the server says the viewer may change the day.
    assert "row.report.can_edit && !state.recordSaving" in calendar
    assert 'data-record-edit="' in calendar
    # Saving goes through the existing report PATCH, with the table range for numbered days.
    assert '"/api/scheduled/washing/daily-reports/" + encodeURIComponent(pending.id)' in calendar
    assert 'method: "PATCH"' in calendar
    assert "body.table_numbers = parsed.numbers;" in calendar  # an edited day sends the exact tables
    # A failed save stays visible in the editor and is never reported as success.
    assert 'saveState.recordEdit.error = "Not saved. "' in calendar
    assert 'saveState.recordNotice = "Day updated.";' in calendar
    assert "if (pending.saving) return;" in calendar  # no double submit
    assert ".ep-calendar__record-row--editing" in styles and ".ep-calendar__record-edit" in styles


def test_record_sheet_saves_a_not_done_day_with_its_reason():
    calendar = (PORTAL_ASSETS / "js" / "operations-calendar.js").read_text(encoding="utf-8")
    # The old "0 cleaned" tick is gone: a day with nothing cleaned picks its reason from the list the
    # API accepts, so compliance and the month's records read the real reason instead of "Other".
    assert "data-record-zero" not in calendar and "0 cleaned" not in calendar
    assert "data-record-notdone" in calendar
    # The list the dropdown offers must be exactly the list the API accepts, in the same order.
    # Comparing the two lists, rather than pinning a copy of the strings here, is what keeps a
    # reason added to one side from becoming a 422 on save.
    offered = re.search(r"var NOT_DONE_REASONS = \[(.*?)\];", calendar, re.S)
    assert offered, "the reason list must stay a single JS constant"
    offered = re.findall(r'"([^"]+)"', offered.group(1))
    assert offered == list(WashingExceptionReason.__args__), (offered, WashingExceptionReason.__args__)
    assert offered[-1] == "Other", offered
    # washing_daily_reports.exception_reason is varchar(80) / String(80).
    assert max(len(reason) for reason in offered) <= 80, offered
    # Reasons are added, never removed: the column also holds free text from before the list
    # existed, and a dropped value would fail validation the next time such a record is edited.
    for reason in ("Rain", "Water shortage", "Machine breakdown", "Access restriction",
                   "Safety stand-down", "Cycle Gap", "Other"):
        assert reason in offered, reason
    assert 'job_status: "Not done",' in calendar and "exception_reason: row.draft.reason," in calendar
    assert "tables_cleaned: 0," in calendar
    # Save is enabled for a not-done day even though no table number was typed
    assert "function rowEntered(row)" in calendar and "row.zero" in calendar


def test_record_sheet_tracks_exactly_which_tables_were_cleaned():
    calendar = (PORTAL_ASSETS / "js" / "operations-calendar.js").read_text(encoding="utf-8")
    # one way to enter a day: the list of tables cleaned, such as 1, 2, 4, 7-8, 13 / 100-91
    assert "data-record-list placeholder=" in calendar
    assert "From start" not in calendar and "From end" not in calendar
    assert "data-record-mode" not in calendar and "data-record-end" not in calendar
    # `first` is the plant's first table number: 1 on a plant set up by count, 301 on one set up
    # as the range 301-506 (migration 079).
    assert "function parseTableList(text, total, first)" in calendar
    assert "function planDay(state, draft, used, total, post, first)" in calendar
    # the exact tables are sent, shown for every saved day, and summarised for the cycle
    assert "table_numbers: row.numbers," in calendar
    assert "formatTableList(row.numbers)" in calendar
    assert "Cleaned this cycle:" in calendar and "Not cleaned yet:" in calendar
    assert '(item.state === "Upcoming" ? " disabled" : "")' in calendar


def test_record_sheet_preserves_entered_table_range_direction():
    # The parser is shared with the Module Cleaning board's extra-cleaning form, so it lives in
    # assets/js/extra-cleaning.js and the calendar calls through to it.
    script = r"""
      const fs=require('fs'),vm=require('vm'),assert=require('assert');
      const source=fs.readFileSync('assets/js/extra-cleaning.js','utf8');
      function extract(name) {
        const start=source.indexOf('function '+name+'(');
        assert(start>=0,name+' missing');
        const open=source.indexOf('{',start);
        let depth=0;
        for(let i=open;i<source.length;i++) {
          if(source[i]==='{') depth++;
          else if(source[i]==='}' && --depth===0) return source.slice(start,i+1);
        }
        throw new Error(name+' is incomplete');
      }
      const box={}; vm.createContext(box);
      vm.runInContext(extract('firstTable')+extract('parseTableList')+extract('formatTableList')+
        ';this.parse=parseTableList;this.format=formatTableList;',box);
      const parsed=box.parse('100-91, 1-3',100);
      assert.strictEqual(parsed.error,'');
      assert.deepStrictEqual(Array.from(parsed.numbers),[100,99,98,97,96,95,94,93,92,91,1,2,3]);
      assert.strictEqual(box.format(parsed.numbers),'100\u201391, 1\u20133');
      // The same, on a plant whose tables start at 301: direction is kept and 1-3 is refused.
      const ranged=box.parse('306-301',6,301);
      assert.strictEqual(ranged.error,'');
      assert.deepStrictEqual(Array.from(ranged.numbers),[306,305,304,303,302,301]);
      assert.match(box.parse('1-3',6,301).error,/between 301 and 306/);
    """
    run = subprocess.run(["node", "-e", script], cwd=ROOT, capture_output=True, text=True, timeout=20)
    assert run.returncode == 0, run.stderr or run.stdout


def test_issue_edit_resolution_keeps_only_the_closing_remark_field():
    issues = (PORTAL_ASSETS / "js" / "site-issues.js").read_text(encoding="utf-8")
    form = issues[issues.index("function renderEditForm(issue)"):
                  issues.index("function formatIssueDate(value)")]

    assert "Closing remark" in form and 'name="resolutionRemark"' in form
    assert "Fixed on" in form and 'name="fixedOn"' in form
    assert "Fix photos (optional, up to 10)" in form
    assert "Root cause" not in form and "Corrective action" not in form
    assert "Reason for the change" not in form and 'name="changeReason"' not in form


def test_record_sheet_uses_wheel_safe_numeric_text_inputs():
    calendar = (PORTAL_ASSETS / "js" / "operations-calendar.js").read_text(encoding="utf-8")
    assert 'data-record-edit-count value="' in calendar
    assert 'type="text" inputmode="numeric" pattern="[0-9]*" autocomplete="off" data-record-edit-count' in calendar
    assert not re.search(r'<input type="number"[^>]*data-record-edit-count', calendar)


def test_calendar_day_detail_lists_the_cleaned_tables():
    calendar = (PORTAL_ASSETS / "js" / "operations-calendar.js").read_text(encoding="utf-8")
    assert '["Which tables", event.tablesList]' in calendar
    assert "tablesList: formatTableList(tableNumbersOf(report))" in calendar


def test_bom_table_merges_sections_splits_maker_and_supplier_and_keeps_boq_order():
    """The BOM table's columns, its merged Section cell and its unformatted quantities.

    Column order, left to right: (Plant) | Section | Item Description | Specs | Maker | Supplier |
    Quantity | Unit | T.R. | W.C. | Item Serial No. | Invoice | (Edit). The Section cell is drawn
    once per block with a rowspan, recomputed on every render, and quantities print as raw digits.
    """
    module = (PORTAL_ASSETS / "js" / "bom.js").read_text(encoding="utf-8")
    styles = (PORTAL_ASSETS / "css" / "plant-details.css").read_text(encoding="utf-8")
    assert '{ key: "section", label: "Section", w: ' in module
    assert '{ key: "itemName", label: "Item Description", w: ' in module
    assert '{ key: "maker", label: "Maker", w: ' in module
    assert '{ key: "supplier", label: "Supplier", w: ' in module
    assert module.index('{ key: "itemName"') < module.index('{ key: "specs"') < module.index('{ key: "maker"')
    assert module.index('{ key: "maker"') < module.index('{ key: "supplier"') < module.index('{ key: "quantity"')
    assert module.index('{ key: "quantity"') < module.index('{ key: "unit"') < module.index('{ key: "testReport"')
    assert "Maker/Supplier" not in module and "makerSupplier" not in module
    # Portfolio mode keeps a plant row and code visible at all times; its detail table expands in
    # the remaining columns. The single-plant table remains unchanged.
    assert "ep-pt__table ep-bom__table" in module
    assert "function visiblePlants()" in module
    assert "function plantRowHTML(row, colCount, editor)" in module
    assert "function loadPlantDetails(container, siteCode, append)" in module
    assert "ep-bom__detail-table" in module
    assert "position: sticky; top: 40px;" in styles
    assert ".ep-bom__table.is-portfolio tbody td.ep-bom__plant { z-index: 1; }" in styles
    assert 'data-bom-plant-toggle="' in module
    assert "expandedPlants[siteCode] === true" in module
    assert 'data-bom-plant-more="' in module and 'data-bom-plant-retry="' in module
    assert 'rowspan="' in module and "function sectionBlocks(items)" in module
    # The quantity cell is the only one that drops fmt.formatNumber.
    assert "function qtyText(value)" in module and "fmt.formatNumber(" not in module
    assert 'data-bom-filter="section"' in module and 'data-bom-filter="supplier"' in module
    assert 'step="0.001"' in module and 'data-bom-field="sort_order"' in module
    assert '"/api/bom/sections/order"' in module and 'method: "PATCH"' in module

    script = r"""
      global.window = global;
      global.document = { activeElement: null, body: { appendChild() {}, removeChild() {} },
        createElement: () => ({ click() {}, style: {} }), addEventListener() {}, removeEventListener() {} };
      let csv = '';
      global.Blob = function (parts) { csv = parts.join(''); };
      global.URL.createObjectURL = () => 'blob:bom';
      global.URL.revokeObjectURL = () => {};
      require('./assets/js/format.js');

      const abh = { id: 'p1', siteCode: 'ABH01', plantName: 'Abhaneri 01', displayName: 'Abhaneri', district: 'Dausa', projectCompany: 'P1' };
      const bgr = { id: 'p2', siteCode: 'BGR02', plantName: 'Bagru 02', displayName: 'Bagru', district: 'Jaipur', projectCompany: 'P1' };
      global.Solar91PortalData = { fetchPortfolio: () => Promise.resolve({ rows: [{ plant: abh, profile: {} }, { plant: bgr, profile: {} }] }) };

      const base = { siteCode: 'ABH01', maker: null, supplier: null, quantity: null, unit: null, section: null,
        sectionOrder: null, sortOrder: null, specs: null, testReport: null, warrantyCert: null,
        serialNo: null, invoice: null, invoiceUrl: null, version: 1 };
      const row = (over) => Object.assign({}, base, over);
      // Exactly as the API sends them: section ORDER, then BOQ line order. "PV Section" (order 1)
      // leads "14x2 MMS Hardware Quantity" (order 2) -- alphabetically it would be the other way.
      const PLANT_ITEMS = [
        row({ id: '1', itemName: 'Solar PV Modules', maker: 'Adani', supplier: 'Shakti Traders',
              quantity: 5334, unit: 'kWp', section: 'PV Section', sectionOrder: 1, sortOrder: 1, specs: 'Mono PERC 550 Wp' }),
        row({ id: '2', itemName: 'DC Cable', maker: 'Polycab', supplier: 'Shakti Traders',
              quantity: 7180.8, unit: 'Mtrs', section: 'PV Section', sectionOrder: 1, sortOrder: 2 }),
        row({ id: '3', itemName: 'JOINTING KIT', section: '14x2 MMS Hardware Quantity', sectionOrder: 2, sortOrder: 3, specs: '95 sqmm' }),
        row({ id: '4', itemName: 'JOINTING KIT', section: '14x2 MMS Hardware Quantity', sectionOrder: 2, sortOrder: 4,
              specs: '185 sqmm', quantity: 12, unit: 'Set' }),
        row({ id: '5', itemName: 'Aux transformer' })
      ];
      const SECTIONS = ['PV Section', '14x2 MMS Hardware Quantity'];
      // Two plants, both with a "PV Section": one plant's block must not merge into the next.
      const ALL_ITEMS = [
        row({ id: '1', itemName: 'Solar PV Modules', section: 'PV Section', sectionOrder: 1, sortOrder: 1 }),
        row({ id: '2', itemName: 'DC Cable', section: 'PV Section', sectionOrder: 1, sortOrder: 2 }),
        row({ id: '6', siteCode: 'BGR02', itemName: 'Solar PV Modules', section: 'PV Section', sectionOrder: 1, sortOrder: 1 }),
        row({ id: '7', siteCode: 'BGR02', itemName: 'DC Cable', section: 'PV Section', sectionOrder: 1, sortOrder: 2 })
      ];

      let items = PLANT_ITEMS, sections = SECTIONS, editor = false, urls = [], patched = null;
      global.Solar91PortalAPI = {
        can: () => editor,
        currentUser: () => ({ role: 'O&M Head' }),
        request: (url, opts) => {
          urls.push(url);
          if (opts && opts.method === 'PATCH') { patched = JSON.parse(opts.body); return Promise.resolve({ sections: patched.sections }); }
          // The server filters by plant and section; this stands in for it.
          const siteCode = (url.match(/[?&]site_code=([^&]*)/) || [])[1];
          const want = (url.match(/[?&]section=([^&]*)/) || [])[1];
          let shown = siteCode ? items.filter(i => i.siteCode === decodeURIComponent(siteCode)) : items;
          if (want) shown = shown.filter(i => i.section === decodeURIComponent(want));
          const total = shown.length;
          const offset = Number((url.match(/[?&]offset=(\d+)/) || [])[1] || 0);
          const limit = Number((url.match(/[?&]limit=(\d+)/) || [])[1] || 200);
          return Promise.resolve({ items: shown.slice(offset, offset + limit), total: total, makers: ['Adani', 'Polycab'],
            suppliers: ['Shakti Traders'], sections: sections, limit: 200, offset: 0 });
        }
      };
      require('./assets/js/bom.js');

      function container() {
        const el = { isConnected: true, html: '', nodes: {} };
        Object.defineProperty(el, 'innerHTML', { get() { return el.html; }, set(v) { el.html = v; } });
        const make = (key) => el.nodes[key] || (el.nodes[key] = { on: {}, value: '', textContent: '',
          classList: { toggle() {} }, getAttribute: () => key.split('=')[1] || key,
          addEventListener(t, f) { this.on[t] = f; }, click() { if (this.on.click) this.on.click(); } });
        el.querySelector = (sel) => {
          const name = sel.charAt(0) === '.' ? sel.slice(1) : sel.slice(1, -1);
          return el.html.indexOf(name) === -1 ? null : make(name);
        };
        el.querySelectorAll = (sel) => {
          const name = sel.slice(1, -1), found = [];
          let i = -1;
          while ((i = el.html.indexOf(name + '="', i + 1)) !== -1) {
            const from = i + name.length + 2;
            found.push(make(name + '=' + el.html.slice(from, el.html.indexOf('"', from))));
          }
          return found;
        };
        return el;
      }
      const tick = () => new Promise(r => setTimeout(r, 0));
      const fail = (m) => { throw new Error(m); };
      const at = (html, text) => { const i = html.indexOf(text); if (i === -1) fail('missing: ' + text); return i; };
      const count = (html, re) => (html.match(re) || []).length;
      const settle = async (n) => { for (let i = 0; i < (n || 8); i++) await tick(); };

      (async () => {
        // ── Plant -> Details -> BOM ───────────────────────────────────────────
        let el = container();
        Solar91PortalBom.show(el, { siteCode: 'ABH01' });
        await settle();
        let html = el.html;

        // The whole header row, left to right, in one piece.
        if (html.indexOf('<th>Section</th><th>Item Description</th><th>Specs</th><th>Maker</th>' +
          '<th>Supplier</th><th>Quantity</th><th>Unit</th><th>T.R.</th><th>W.C.</th>' +
          '<th>Item Serial No.</th><th>Invoice</th>') === -1) fail('column order: ' + html.slice(at(html, '<thead>'), at(html, '</thead>')));
        if (html.indexOf('<th>Item Name</th>') !== -1 || html.indexOf('Maker/Supplier') !== -1) fail('old column names remain');
        if (html.indexOf('<table') !== html.lastIndexOf('<table')) fail('the page must stay one table');

        // Section: ONE merged cell per block of consecutive rows, not one per row.
        if (count(html, /class="ep-bom__section/g) !== 3) fail('expected three section blocks, got ' + count(html, /class="ep-bom__section/g));
        if (count(html, /rowspan="2"/g) !== 2) fail('two two-row blocks must carry rowspan="2"');
        if (count(html, />PV Section<\/td>/g) !== 1) fail('the section name must be printed once per block');
        if (count(html, />14x2 MMS Hardware Quantity<\/td>/g) !== 1) fail('second block repeated its name');
        if (html.indexOf('rowspan="1"') !== -1) fail('a one-row block needs no rowspan');
        // The no-section rows form their own block, shown as a dash, after the named ones.
        if (at(html, 'Aux transformer') < at(html, '>14x2 MMS Hardware Quantity</td>')) fail('unsectioned rows must come last');

        // The server's order is the page's order: BOQ order, never alphabetical.
        if (at(html, '>PV Section</td>') > at(html, '>14x2 MMS Hardware Quantity</td>')) fail('sections were re-sorted alphabetically');
        const order = ['Solar PV Modules', 'DC Cable', '95 sqmm', '185 sqmm', 'Aux transformer'].map(t => at(html, t));
        for (let i = 1; i < order.length; i++) if (order[i] < order[i - 1]) fail('row order changed');
        if (count(html, /JOINTING KIT<\/td>/g) !== 2) fail('a repeated item name was collapsed');

        // Maker and Supplier are two cells; Specs sits right after the description.
        if (html.indexOf('<td class="ep-bom__item">Solar PV Modules</td><td class="ep-bom__specs">Mono PERC 550 Wp</td>' +
          '<td>Adani</td><td>Shakti Traders</td>') === -1) fail('cell order: ' + html.slice(at(html, 'Solar PV Modules'), at(html, 'Solar PV Modules') + 260));

        // Quantities: the raw digits, no thousands separator, no padded zeros.
        if (html.indexOf('>5334<') === -1) fail('quantity must print as 5334');
        if (html.indexOf('5,334') !== -1 || html.indexOf('7,180.8') !== -1) fail('a thousands separator leaked in');
        if (html.indexOf('>7180.8<') === -1 || html.indexOf('>12<') === -1) fail('decimal or whole quantity lost');
        if (html.indexOf('12.000') !== -1 || html.indexOf('>5368<') !== -1) fail('quantity padded or rounded');

        // Nothing invented for the empty line.
        if (html.indexOf('undefined') !== -1) fail('undefined leaked into the table');
        if (count(html, /ep-pt__dash/g) < 10) fail('missing placeholders');

        // Both filter lists are fed by the API, in the API's order.
        if (at(html, '>PV Section</option>') > at(html, '>14x2 MMS Hardware Quantity</option>')) fail('the filter dropdown re-sorted the sections');
        if (html.indexOf('>Shakti Traders</option>') === -1 || html.indexOf('>All suppliers</option>') === -1) fail('supplier filter missing');

        // ── The spans are recomputed, never reused ────────────────────────────
        el.nodes['data-bom-filter=section'].value = 'PV Section';
        el.nodes['data-bom-filter=section'].on.change();
        await settle();
        html = el.html;
        if (urls[urls.length - 1].indexOf('section=PV%20Section') === -1) fail('section not sent: ' + urls[urls.length - 1]);
        if (count(html, /class="ep-bom__section/g) !== 1) fail('the filtered table must hold one block');
        if (count(html, /rowspan="2"/g) !== 1) fail('the span must be recomputed for the two rows left');
        if (html.indexOf('rowspan="4"') !== -1 || html.indexOf('rowspan="5"') !== -1) fail('a stale span survived the filter');
        if (html.indexOf('14x2 MMS Hardware Quantity</td>') !== -1) fail('a filtered-out block still rendered');

        // ── CSV: the table's columns, the section on every row, raw quantities ─
        el.nodes['data-bom-filter=section'].value = '__all';
        el.nodes['data-bom-filter=section'].on.change();
        await settle();
        el.nodes['data-bom-export=csv'].on.click();
        await settle();
        const lines = csv.replace(/^﻿/, '').split('\r\n');
        if (lines[0] !== 'Section,Item Description,Specs,Maker,Supplier,Quantity,Unit,T.R.,W.C.,Item Serial No.,Invoice,Invoice Link,Plant Code') fail('CSV header: ' + lines[0]);
        if (lines[1] !== 'PV Section,Solar PV Modules,Mono PERC 550 Wp,Adani,Shakti Traders,5334,kWp,,,,,,ABH01') fail('CSV row: ' + lines[1]);
        // A merged cell on screen, a repeated one in the file.
        if (lines[2].indexOf('PV Section,DC Cable,,Polycab,Shakti Traders,7180.8,Mtrs,') !== 0) fail('CSV must repeat the section: ' + lines[2]);
        if (lines[4].indexOf('14x2 MMS Hardware Quantity,JOINTING KIT,185 sqmm,,,12,Set,') !== 0) fail('CSV row 4: ' + lines[4]);
        if (lines[5].indexOf(',Aux transformer,,,,,') !== 0) fail('CSV empty row: ' + lines[5]);
        if (csv.indexOf('5,334') !== -1) fail('a formatted quantity reached the CSV');

        // ── Reorder sections: editors, single-plant mode only ─────────────────
        if (el.html.indexOf('data-bom-reorder') !== -1) fail('a viewer must not be offered the reorder button');
        editor = true;
        el = container();
        Solar91PortalBom.show(el, { siteCode: 'ABH01' });
        await settle();
        if (el.html.indexOf('data-bom-reorder') === -1) fail('an editor needs the reorder button');
        if (el.html.indexOf('>Reorder sections<') === -1) fail('reorder button label');

        // ── Views -> Details -> BOM (all plants) ──────────────────────────────
        items = ALL_ITEMS;
        el = container();
        Solar91PortalBom.show(el, {});
        await settle();
        html = el.html;
        if (html.indexOf('<th>Plant</th><th>Section</th><th>Item Description</th>') === -1) fail('Plant must lead across plants: ' + html.slice(at(html, '<thead>'), at(html, '</thead>')));
        if (html.indexOf('data-bom-reorder') !== -1) fail('reordering must not be offered across plants');
        // Every plant remains visible. Expanding one fetches only its BOM lines into the details
        // region to the right; additional plants can remain expanded independently.
        if (count(html, /data-bom-plant-toggle="/g) !== 2) fail('each plant needs an expandable row');
        if (count(html, /class="ep-bom__plant-summary"/g) !== 2) fail('plants should start collapsed');
        if (count(html, /class="ep-bom__plant-row/g) !== 2) fail('every plant must have one stable row');
        if (html.indexOf('Solar PV Modules</td>') !== -1) fail('BOM lines should start collapsed');
        const abhToggle = el.nodes['data-bom-plant-toggle=ABH01'];
        if (!abhToggle || !abhToggle.on.click) fail('first plant toggle is not wired');
        abhToggle.click();
        await settle();
        html = el.html;
        if (count(html, /class="ep-bom__plant-summary"/g) !== 1) fail('expanding one plant changed another');
        if (count(html, /class="ep-bom__section/g) !== 1) fail('the expanded plant needs its section block');
        if (count(html, /rowspan="2"/g) !== 1) fail('only the section cell should span its line rows');
        if (count(html, /data-bom-plant-toggle="ABH01"/g) !== 1) fail('expanded plant code should appear once');
        const abhParentRow = html.indexOf('data-bom-plant-toggle="ABH01"');
        const abhParentEnd = html.indexOf('</tr>', abhParentRow);
        const abhDetailTable = html.indexOf('ep-bom__detail-table', abhParentRow);
        if (abhParentEnd < 0 || abhDetailTable < abhParentRow || abhDetailTable > abhParentEnd) {
          fail('expanded plant details must remain in the plant row so its code can stay sticky and collapsible');
        }
        if (count(html, /Solar PV Modules<\/td>/g) !== 1) fail('first plant lines were not expanded');
        const bgrToggle = el.nodes['data-bom-plant-toggle=BGR02'];
        if (!bgrToggle || !bgrToggle.on.click) fail('second plant toggle is not wired');
        bgrToggle.click();
        await settle();
        html = el.html;
        if (count(html, /class="ep-bom__plant-summary"/g) !== 0) fail('both plants should remain expanded');
        if (count(html, /class="ep-bom__section/g) !== 2) fail('same-named sections from two plants must stay separate');
        if (count(html, /rowspan="2"/g) !== 2) fail('each plant section must span only its own rows');
        if (count(html, /Solar PV Modules<\/td>/g) !== 2) fail('both plants should show their BOM lines');
        abhToggle.click();
        html = el.html;
        if (count(html, /class="ep-bom__plant-summary"/g) !== 1) fail('collapsing one plant should leave the other open');
        if (count(html, /Solar PV Modules<\/td>/g) !== 1) fail('collapsing first plant hid or kept the wrong rows');

        // Per-plant pagination must append the next page without hiding the fixed plant list.
        items = Array.from({ length: 201 }, (_, i) => row({ id: 'page-' + i, siteCode: 'ABH01',
          itemName: 'Paginated item ' + i, section: 'PV Section', sectionOrder: 1, sortOrder: i }));
        sections = ['PV Section'];
        el = container();
        Solar91PortalBom.show(el, {});
        await settle();
        el.nodes['data-bom-plant-toggle=ABH01'].click();
        await settle();
        if (el.html.indexOf('Paginated item 199</td>') === -1 ||
            el.html.indexOf('Paginated item 200</td>') !== -1) fail('the first plant page should contain only 200 lines');
        const plantMore = el.nodes['data-bom-plant-more=ABH01'];
        if (!plantMore || !plantMore.on.click) fail('plant-specific load more is not wired');
        plantMore.click();
        await settle();
        if (el.html.indexOf('Paginated item 200</td>') === -1) fail('the next plant page was not appended');
        if (count(el.html, /data-bom-plant-toggle="/g) !== 2) fail('pagination must keep every plant visible');
        if (el.html.indexOf('data-bom-plant-more=') !== -1) fail('the load-more control should disappear after the final page');
      })().catch(e => { console.error(e.message); process.exit(1); });
    """
    run = subprocess.run(["node", "-e", script], cwd=ROOT, capture_output=True, text=True, timeout=30)
    assert run.returncode == 0, run.stderr


def test_bom_removal_asks_twice_and_never_uses_a_bare_browser_confirm():
    """The x in the Edit column must not be one click away from deleting a BOQ line.

    It opens a dialog that states what is being removed, asks again for a final decision, and
    only then sends DELETE. The safe answer holds the focus, so Enter cannot remove a line.
    """
    module = (PORTAL_ASSETS / "js" / "bom.js").read_text(encoding="utf-8")
    assert "global.confirm(" not in module, "a browser confirm() is too easy to dismiss by reflex"
    assert "function openRemove(container, item, trigger)" in module
    assert "Is this your final decision?" in module and "Remove this BOM line?" in module
    assert 'role="alertdialog"' in module and "ep-pd__btn--danger" in module
    # The first question's safe answer is focused, and the step only advances on an explicit click.
    assert 'overlay.querySelector("[data-bom-del-no]")' in module
    assert "if (step === 1) { step = 2; paint(); return; }" in module

    script = r"""
      global.window = global;
      const listeners = {};
      let overlayEl = null;
      // A DOM small enough to drive the dialog: innerHTML is parsed only for the attributes
      // the module looks up, which is all the dialog needs to be clicked through.
      function node(tag) {
        const el = { tag, children: [], on: {}, html: '', disabled: false, focused: 0, parentNode: null,
          className: '', isConnected: true };
        Object.defineProperty(el, 'innerHTML', { get: () => el.html, set(v) { el.html = v; } });
        el.addEventListener = (t, f) => { el.on[t] = f; };
        el.focus = () => { el.focused += 1; };
        el.querySelector = (sel) => el.querySelectorAll(sel)[0] || null;
        el.querySelectorAll = (sel) => {
          const name = sel.slice(1, -1), found = [];
          let i = -1;
          while ((i = el.html.indexOf(name, i + 1)) !== -1) {
            const before = el.html.lastIndexOf('<', i);
            const key = name + '@' + before;
            found.push(el.nodes[key] || (el.nodes[key] = Object.assign(node('button'), {
              disabled: el.html.slice(before, i).indexOf('disabled') !== -1 ||
                        el.html.slice(i, el.html.indexOf('>', i)).indexOf('disabled') !== -1 })));
          }
          return found;
        };
        el.nodes = {};
        return el;
      }
      global.document = {
        activeElement: null,
        body: { appendChild(el) { overlayEl = el; el.parentNode = { removeChild() { overlayEl = null; } }; },
                removeChild() {} },
        createElement: (tag) => node(tag),
        addEventListener(t, f) { listeners[t] = f; },
        removeEventListener() {}
      };
      global.Blob = function () {};
      global.URL.createObjectURL = () => 'blob:bom';
      global.URL.revokeObjectURL = () => {};
      require('./assets/js/format.js');

      const plant = { id: 'p1', siteCode: 'ABH01', plantName: 'Abhaneri 01', displayName: 'Abhaneri', district: 'Dausa', projectCompany: 'P1' };
      global.Solar91PortalData = { fetchPortfolio: () => Promise.resolve({ rows: [{ plant: plant, profile: {} }] }) };
      const ITEM = { id: 'line-1', siteCode: 'ABH01', itemName: 'Solar PV module (Wp)', maker: 'Renew',
        supplier: null, quantity: 9856, unit: 'Nos.', section: 'PV Section', sectionOrder: 1, sortOrder: 1,
        specs: '540/545/550', testReport: null, warrantyCert: null, serialNo: null, invoice: null,
        invoiceUrl: null, version: 3 };
      let calls = [], fails = false;
      global.Solar91PortalAPI = {
        can: () => true,
        currentUser: () => ({ role: 'O&M Head' }),
        request: (url, opts) => {
          if (opts && opts.method === 'DELETE') {
            calls.push(url);
            return fails ? Promise.reject(new Error('That line was changed by someone else.')) : Promise.resolve({ removed: true });
          }
          return Promise.resolve({ items: [ITEM], total: 1, makers: ['Renew'], suppliers: [],
            sections: ['PV Section'], limit: 200, offset: 0 });
        }
      };
      require('./assets/js/bom.js');

      function container() {
        const el = { isConnected: true, html: '', nodes: {} };
        Object.defineProperty(el, 'innerHTML', { get() { return el.html; }, set(v) { el.html = v; } });
        const make = (key) => el.nodes[key] || (el.nodes[key] = { on: {}, value: '', textContent: '',
          classList: { toggle() {} }, getAttribute: () => key.split('=')[1] || key,
          addEventListener(t, f) { this.on[t] = f; }, click() { if (this.on.click) this.on.click(); } });
        el.querySelector = (sel) => {
          const name = sel.charAt(0) === '.' ? sel.slice(1) : sel.slice(1, -1);
          return el.html.indexOf(name) === -1 ? null : make(name);
        };
        el.querySelectorAll = (sel) => {
          const name = sel.slice(1, -1), found = [];
          let i = -1;
          while ((i = el.html.indexOf(name + '="', i + 1)) !== -1) {
            const from = i + name.length + 2;
            found.push(make(name + '=' + el.html.slice(from, el.html.indexOf('"', from))));
          }
          return found;
        };
        return el;
      }
      const tick = () => new Promise(r => setTimeout(r, 0));
      const settle = async (n) => { for (let i = 0; i < (n || 8); i++) await tick(); };
      const fail = (m) => { throw new Error(m); };
      const no = () => overlayEl.querySelectorAll('[data-bom-del-no]')[0];
      const yes = () => overlayEl.querySelectorAll('[data-bom-del-yes]')[0];

      (async () => {
        const el = container();
        Solar91PortalBom.show(el, { siteCode: 'ABH01' });
        await settle();
        if (el.html.indexOf('data-bom-del="line-1"') === -1) fail('the remove button is missing');

        // One click opens the dialog and sends nothing.
        el.nodes['data-bom-del=line-1'].click();
        if (!overlayEl) fail('no dialog opened');
        if (overlayEl.html.indexOf('Remove this BOM line?') === -1) fail('step one missing');
        if (overlayEl.html.indexOf('Solar PV module (Wp)') === -1) fail('the dialog must name the line');
        if (overlayEl.html.indexOf('ABH01') === -1) fail('the dialog must name the plant');
        if (calls.length) fail('a click must not delete anything: ' + calls);
        if (no().focused < 1) fail('the safe answer must hold the focus');

        // "No, keep it" closes it, still without a delete.
        no().on.click();
        if (overlayEl) fail('the dialog stayed open');
        if (calls.length) fail('answering No deleted the line');

        // One "Yes" only advances to the final question.
        el.nodes['data-bom-del=line-1'].click();
        yes().on.click();
        if (overlayEl.html.indexOf('Is this your final decision?') === -1) fail('step two missing');
        if (calls.length) fail('the first Yes must not delete: ' + calls);
        // "Go back" returns to step one instead of closing.
        no().on.click();
        if (!overlayEl) fail('Go back must not close the dialog');
        if (overlayEl.html.indexOf('Remove this BOM line?') === -1) fail('Go back must return to step one');
        if (calls.length) fail('Go back deleted the line');

        // Escape at either step leaves the line alone.
        listeners.keydown({ key: 'Escape' });
        if (overlayEl) fail('Escape must close the dialog');
        if (calls.length) fail('Escape deleted the line');

        // Two Yes answers delete once, with the row's current version.
        el.nodes['data-bom-del=line-1'].click();
        yes().on.click();
        yes().on.click();
        await settle();
        if (calls.length !== 1) fail('expected exactly one DELETE, got ' + calls.length);
        if (calls[0] !== '/api/bom/line-1?version=3') fail('DELETE url: ' + calls[0]);
        if (overlayEl) fail('the dialog must close once the line is removed');

        // A refused delete is reported in the dialog and starts over; it is never silent.
        fails = true; calls = [];
        el.nodes['data-bom-del=line-1'].click();
        yes().on.click();
        yes().on.click();
        await settle();
        if (!overlayEl) fail('a failed removal must keep the dialog open');
        if (overlayEl.html.indexOf('Not removed.') === -1) fail('the failure must be shown: ' + overlayEl.html);
        if (overlayEl.html.indexOf('changed by someone else') === -1) fail('the server message must be shown');
        if (overlayEl.html.indexOf('Remove this BOM line?') === -1) fail('a failure must return to step one');
        if (calls.length !== 1) fail('a failed delete must not retry on its own');
      })().catch(e => { console.error(e.message); process.exit(1); });
    """
    run = subprocess.run(["node", "-e", script], cwd=ROOT, capture_output=True, text=True, timeout=30)
    assert run.returncode == 0, run.stderr


def test_only_the_om_head_role_can_remove_a_bom_line():
    """Removal is gated by `plants.manage`, and that permission belongs to O&M Head alone.

    Assignee, Administration and Site Engineer cannot delete a BOQ line, so the approval of
    someone else's deletion never arises: there is no role that can start one.
    """
    from app.core.security import ROLE_PERMISSIONS

    holders = {role for role, perms in ROLE_PERMISSIONS.items() if "plants.manage" in perms}
    assert holders == {"O&M Head"}, holders
    for role in ("Assignee", "Administration", "Site Engineer", "Viewer"):
        assert "plants.manage" not in ROLE_PERMISSIONS[role], role


def test_plant_page_keeps_its_heading_and_portfolio_info_hides_the_redundant_title():
    """A plant page has a heading; the portfolio Info view omits the redundant Plants table banner."""
    script = r"""
      const fs = require('fs');
      const vm = require('vm');
      const source = fs.readFileSync('assets/js/plants-table.js', 'utf8');

      const start = source.indexOf('var pageHeader = !single && detailSection === "details"');
      if (start < 0) throw new Error('the merged page header is missing');
      const end = source.indexOf('var table =', start);
      const expression = source.slice(start, end);

      const fmt = { escape: (v) => String(v == null ? '' : v) };
      const box = {
        fmt,
        title: 'Abhaypur I · Details',
        subtitle: 'ABH01 · Jaipur',
        single: true,
        detailSection: 'details',
        merged: true,
        plant: { displayName: 'Abhaypur I', plantName: 'Abhaypur I',
                 siteCode: 'ABH01', district: 'Jaipur', discom: 'JVVNL' }
      };
      vm.createContext(box);

      const countH1 = (html) => (html.match(/<h1[\s>]/g) || []).length;

      // a) the merged plant page
      box.merged = true;
      vm.runInContext(expression + ';this.out = pageHeader;', box);
      const mergedHtml = box.out;
      if (countH1(mergedHtml) !== 1) {
        throw new Error('merged plant page h1 count = ' + countH1(mergedHtml) + ': ' + mergedHtml);
      }
      if (mergedHtml.indexOf('Abhaypur I') === -1) throw new Error('the plant name is not the heading');
      if (mergedHtml.indexOf('ABH01') === -1) throw new Error('the site code is missing from the subtitle');

      // b) the portfolio Info view intentionally has no redundant page banner
      box.single = false;
      box.detailSection = 'details';
      vm.runInContext(expression + ';this.out = pageHeader;', box);
      const portfolioHtml = box.out;
      if (portfolioHtml !== '') throw new Error('portfolio Info should not show a page banner: ' + portfolioHtml);

      // c) a non-merged single plant page retains its normal heading
      box.single = true;
      box.merged = false;
      vm.runInContext(expression + ';this.out = pageHeader;', box);
      const singleHtml = box.out;
      if (countH1(singleHtml) !== 1) throw new Error('single plant page h1 count = ' + countH1(singleHtml));
      if (singleHtml.indexOf('Abhaypur I · Details') === -1) throw new Error('the single plant title is missing');

      // d) a plant that has not loaded yet still gets a heading, never an empty one
      box.merged = true;
      box.plant = null;
      vm.runInContext(expression + ';this.out = pageHeader;', box);
      if (countH1(box.out) !== 1) throw new Error('a pending plant must still have one h1');
      if (box.out.indexOf('Plant Details') === -1) throw new Error('a pending plant has no fallback title');
    """
    run = subprocess.run(["node", "-e", script], cwd=ROOT, capture_output=True, text=True, timeout=30)
    assert run.returncode == 0, run.stderr or run.stdout


def test_a_site_engineer_sees_the_merged_page_without_design_liasoning_or_bom():
    """A Site Engineer's plant pages are Health (which is the merged page), PM, Washing and
    Movable assets. The Design/MDL, Liasoning and BOM sections hang off Details, which they
    do not have, so the sub-navigation must not offer them and a direct selection must not
    strand them on a section they cannot see."""
    script = r"""
      const fs = require('fs');
      const vm = require('vm');
      const source = fs.readFileSync('assets/js/navigation.js', 'utf8');

      // The role map and the three functions that read it, lifted out together.
      const grab = (marker, stop) => {
        const start = source.indexOf(marker);
        if (start < 0) throw new Error('missing: ' + marker);
        const end = source.indexOf(stop, start);
        return source.slice(start, end);
      };
      const roleMap = grab('var ROLE_TAB_VISIBILITY = {', '};') + '};';
      const pagesConst = grab('var PLANT_SUB_PAGES', '];') + '];';
      const helpers = grab('function restrictedPages()', 'function isPlantPageAllowed');

      const box = { currentRole: null };
      vm.createContext(box);
      vm.runInContext(roleMap + pagesConst + helpers +
        ';this.set = (r) => { currentRole = r; };' +
        ';this.pages = () => plantPages().map((p) => p.id);' +
        ';this.sections = () => canShowPlantDetailSections();', box);

      box.set('Site Engineer');
      const engineerPages = box.pages();
      // Health maps onto the merged Details page, so the page is there under that id.
      if (engineerPages.indexOf('details') === -1) {
        throw new Error('a Site Engineer must still reach the merged page: ' + engineerPages);
      }
      if (box.sections() !== false) {
        throw new Error('a Site Engineer must not get the Design/MDL, Liasoning or BOM sections');
      }

      box.set('O&M Head');
      if (box.sections() !== true) throw new Error('the O&M Head keeps the detail sections');
      box.set('Assignee');
      if (box.sections() !== true) throw new Error('an Assignee keeps the detail sections');
      box.set('Administration');
      if (box.sections() !== true) throw new Error('Administration keeps the detail sections');
    """
    run = subprocess.run(["node", "-e", script], cwd=ROOT, capture_output=True, text=True, timeout=30)
    assert run.returncode == 0, run.stderr or run.stdout

    # And the render path refuses to leave a restricted role sitting on a detail section.
    nav = (PORTAL_ASSETS / "js" / "navigation.js").read_text(encoding="utf-8")
    assert 'if (navState.selectedSubPage === "details" && !canShowPlantDetailSections())' in nav
    assert 'if (page.id === "details" && canShowPlantDetailSections())' in nav


def test_inverter_health_shows_maker_and_capacity_after_the_unit_count():
    """Migration 044's two columns reach the Inverter Health drill-down.

    They sit immediately after "Total inverters", a null reads as a muted dash, and the
    capacity prints with its trailing zeros trimmed (275, never 275.00)."""
    inverter_health = (PORTAL_ASSETS / "js" / "inverter-health.js").read_text(encoding="utf-8")
    fmt = (PORTAL_ASSETS / "js" / "format.js").read_text(encoding="utf-8")
    bom = (PORTAL_ASSETS / "js" / "bom.js").read_text(encoding="utf-8")

    block = inverter_health[inverter_health.index("PLANT_COLUMNS = ["):]
    block = block[:block.index("\n    ];")]
    # Maker and capacity now share the unit column (labelled per equipment type), which sorts by maker.
    assert '{ key: "inverter", label: typeConfig.unitLabel, sort: (row) => (row.config && row.config.maker)' in block
    assert 'colspan="${PLANT_COLUMN_COUNT}"' in inverter_health

    settings = inverter_health[inverter_health.index("const settingsRows ="):]
    settings = settings[:settings.index("\n\n      host.innerHTML")]
    assert "config && config.maker" in settings
    assert "fmt.decimalText(config && config.capacity_kw)" in settings

    # One trailing-zero trimmer, shared with the BOM quantity cell -- not a second copy.
    assert "function decimalText(value)" in fmt and "decimalText: decimalText" in fmt
    assert "function qtyText(value) { return fmt.decimalText(value); }" in bom
    assert "fmt.decimalText(row.config && row.config.capacity_kw)" in inverter_health

    # Absent values read as a muted dash, never "undefined", "null" or "NaN".
    assert 'return value === null || value === undefined || value === ""' in inverter_health
    assert '<span class="ep-text-faint">—</span>' in inverter_health

    # Editable in the settings panel, and saved in the same PUT as the two counts. All four
    # fields go through one cell helper, so they share the read-only-by-role behaviour.
    assert 'data-ih-${attr}="${fmt.escape(plant.siteCode)}"' in inverter_health
    assert 'settingsCell(plant, savedConfig, "maker", `type="text" maxlength="120"' in inverter_health
    assert 'settingsCell(plant, savedConfig, "capacity", `type="number" step="0.01" min="0.01"' in inverter_health
    assert '${panelState.canEdit ? "" : " readonly"}' in inverter_health
    assert "total_units: total, units_per_day: perDay,\n          maker: maker, capacity_kw: capacity" in inverter_health
    assert '<th>Units/day</th><th>Maker</th><th>Capacity (kW)</th>' in inverter_health

    # And the per-plant CSV carries them in the same position as the table (the label is now
    # per equipment type, e.g. "Total inverters" or "Total strings").
    assert '"Total " + label.toLowerCase() + "s", "Maker", "Capacity (kW)",' in inverter_health
    assert 'typeConfig.type === "string" ? "Working" : "Running"' in inverter_health
    assert 'typeConfig.type === "string" ? "Not working" : "Not running"' in inverter_health
    assert "data-ih-export-plants" in inverter_health


def test_inverter_health_removes_plant_table_and_separates_ticket_edit_column():
    inverter_health = (PORTAL_ASSETS / "js" / "inverter-health.js").read_text(encoding="utf-8")
    rendered = inverter_health[inverter_health.index("host.innerHTML ="):]
    rendered = rendered[:rendered.index("wireColumnFilters(host);")]
    assert 'class="ep-ih__plant-table"' not in rendered
    assert "Per-plant health" not in rendered
    assert "data-ih-plant-row" not in rendered
    ticket_rows = inverter_health[inverter_health.index("const ticketRows = filtered.map"):]
    ticket_rows = ticket_rows[:ticket_rows.index("\n      const settingsCell")]
    assert '<td><button type="button" class="ep-ih__ticket"' in ticket_rows
    assert '${panelState.canEdit ? `<td><button type="button" class="ep-ih__button" data-ih-edit=' in ticket_rows
    assert 'panelState.canEdit ? "<th>Edit</th>" : ""' in rendered


def test_progress_bar_fill_is_block_level_so_every_bar_actually_paints():
    """Regression: .ep-bar__fill is a <span> carrying an inline width.

    Width and height do not apply to a non-replaced inline element, so without display:block
    every bar in the portal — plant health, PM, module cleaning, inverter running % — painted
    as an empty grey track whatever the number behind it was."""
    styles = (PORTAL_ASSETS / "css" / "components.css").read_text(encoding="utf-8")
    fill = styles[styles.index(".ep-bar__fill {"):]
    fill = fill[:fill.index("}")]
    assert "display: block;" in fill
    assert "height: 100%;" in fill
    # The meter on the Dashboard tiles carries fills of its own, and has the same requirement.
    assert ".ep-meter__seg { display: block; height: 100%; }" in styles


def test_dashboard_tiles_are_buttons_with_state_coloured_figures_and_meters():
    """Five actionable tiles and a static Generation placeholder."""
    overview = (PORTAL_ASSETS / "js" / "overview.js").read_text(encoding="utf-8")
    styles = (PORTAL_ASSETS / "css" / "components.css").read_text(encoding="utf-8")

    # A button, so Enter and Space reach it without a role or tabindex of our own — and the
    # keydown handler must then stand aside, or the destination opens twice.
    assert '<button type="button" class="ep-metric ep-metric--${c.tone}"' in overview
    assert 'if (!card || card.tagName === "BUTTON") return;' in overview
    assert overview.index('${c.placeholder ? "" : meterHTML(c.meter)}') < overview.index('${c.subline ?')
    assert ".ep-metric:focus-visible {\n  outline: 2px solid var(--ep-accent);" in styles
    assert "ep-metric__productivity" not in overview + styles
    assert "ep-metric__target" not in overview + styles
    assert "totalPvTables" in overview and "pvTablesCleaned" in overview
    assert 'fmt.formatNumber(totals.pvTablesCleaned || 0) + " / " + fmt.formatNumber(totals.totalPvTables || 0)' in overview
    assert "ep-metric__secondary-icon" in overview and "ep-metric__secondary-chevron" in overview
    cleaning_tile = overview[overview.index('title: "Module Cleaning"'):overview.index('title: "Inverters"')]
    assert 'caption: ""' in cleaning_tile
    assert '"Cycle 1: "' in cleaning_tile
    assert '"Completed —' not in cleaning_tile
    assert '" of "' not in cleaning_tile
    assert '" plants"' not in cleaning_tile

    # The headline figure is coloured by the tile's state, from the tokens.
    assert ".ep-metric--accent .ep-metric__value, .ep-metric--accent .ep-metric__unit { color: var(--ep-accent); }" in styles
    assert '.ep-metric[data-overview-destination="health"] .ep-metric__value { color: var(--ep-red); }' in styles
    assert '.ep-metric[data-overview-destination="strings"] .ep-metric__value { color: var(--ep-text-strong); }' in styles
    assert ".ep-metric--neutral .ep-metric__value, .ep-metric--neutral .ep-metric__unit { color: var(--ep-text-muted); }" in styles
    # Icon chip tinted by the same state.
    assert ".ep-metric--accent .ep-metric__chip { background: var(--ep-accent-soft); color: var(--ep-accent-strong); }" in styles
    assert ".ep-metric--red    .ep-metric__chip { background: var(--ep-red-soft); color: var(--ep-red); }" in styles

    # Nothing scheduled reads as a sentence, not as a bare dash that looks like a broken tile.
    assert 'title: "Preventive Maintenance"' in overview
    assert 'empty: pmEmpty ? "No activities this month" : ""' in overview
    assert "const pmEmpty = pmPct === null || pmScheduled === 0;" in overview
    assert 'class="ep-metric__empty"' in overview
    assert 'meter: pmEmpty ? [] : [' in overview

    # Open site issues shows only open + in-progress work: the meter stacks what is still
    # unsolved against what is in progress, within the open count. Closed tickets are not shown.
    assert '{ width: clamp(100 * issueUnsolved / openIss), tone: "red" }' in overview
    assert '{ width: clamp(100 * totals.inProgressIssues / openIss), tone: "accent" }' in overview
    assert "Closed to date" not in overview

    # The legend is pushed to the bottom of the tile so all four line up.
    assert ".ep-metric__legend {" in styles
    assert "margin-top: auto;" in styles
    assert ".ep-metric__stat-value.is-bad { color: var(--ep-red); }" in styles
    # And the tile shows it is clickable.
    assert "ep-metric__chevron" in overview
    assert ".ep-metric:hover { transform: translateY(-2px);" in styles
    assert ".ep-metric--placeholder { cursor: default; position: relative; }" in styles
    assert ".ep-generation__stat + .ep-generation__stat" in styles


def test_inverter_health_hero_band_fleet_composition_and_fitted_ticket_table():
    """The drill-down's own presentation: one hero card, fleet composition, fitted plant columns."""
    inverter_health = (PORTAL_ASSETS / "js" / "inverter-health.js").read_text(encoding="utf-8")
    styles = (PORTAL_ASSETS / "css" / "components.css").read_text(encoding="utf-8")

    # One hero card with the ring and three KPIs on hairline rules, not five ragged cards.
    assert 'class="ep-panel ep-ih__hero"' in inverter_health
    assert ".ep-ih__kpi { display: flex;" in styles and "border-left: 1px solid var(--ep-border-soft);" in styles
    assert "width: 104px; height: 104px; flex: 0 0 104px;" in styles
    assert "ep-ih__ring-card" not in inverter_health # the five separate stat cards are gone

    # All-zero severities say so once instead of four chips reading 0.
    assert 'const severityBlock = severityTotal' in inverter_health
    assert '<span class="ep-ih__all-clear">✓ All clear</span>' in inverter_health
    assert "filter((severity) => severityCounts[severity] > 0)" in inverter_health

    # Fleet composition is derived from the unit configuration already loaded.
    assert "function fleetMakes(totals)" in inverter_health
    assert "totals.configs.forEach((config)" in inverter_health
    fleet_block = inverter_health[inverter_health.index("function fleetMakes(totals)"):]
    fleet_block = fleet_block[:fleet_block.index("\n    }")]
    assert "api.request" not in fleet_block and "/api/" not in fleet_block
    assert "const fleetUnits = fleet.reduce((sum, item) => sum + item.units, 0);" in inverter_health
    assert "units · " in inverter_health and "plants · " in inverter_health and "kW" in inverter_health
    # Lightness steps of the brand green, never three different hues.
    assert ".ep-ih__fleet-seg--1 { background: var(--ep-accent-strong); }" in styles
    assert ".ep-ih__fleet-seg--3 { background: color-mix(in srgb, var(--ep-accent) 55%, #FFFFFF); }" in styles

    rendered = inverter_health[inverter_health.index("host.innerHTML ="):]
    rendered = rendered[:rendered.index("wireColumnFilters(host);")]
    assert "Per-plant health" not in rendered
    assert 'class="ep-ih__plant-table"' not in rendered

    # The CSV still carries every field separately, whatever the screen merges. The "Total X"
    # label is now built per equipment type ("Total inverters" / "Total strings"), not literal.
    csv = inverter_health[inverter_health.index("function exportPlantCsv()"):]
    csv = csv[:csv.index("downloadCsv(")]
    for column in ('"Total " + label.toLowerCase() + "s"', '"Maker"', '"Capacity (kW)"', '"Running"',
                   '"Not running"', '"Issue description"', '"Running %"', '"Open tickets"', '"Site code"'):
        assert column in csv, column

    # The ticket table fits the frame instead of scrolling sideways.
    assert "min-width: 1420px" not in styles
    assert ".ep-ih__tickets { table-layout: fixed; width: 100%; min-width: 0; }" in styles
    assert ".ep-ih__tickets thead th {" in styles
    assert ".ep-ih__tickets .ep-ih__th-content .ep-sort__label {" in styles
    assert "padding: 8px 5px;" in styles


def test_inverter_health_plant_table_is_sortable_and_aligned_like_the_register():
    """Register-style layout: centred headings over centred entries, every column sortable.

    Running, Not running and the plant code are ordered by their value, not by the rendered
    HTML, and the CSV follows whatever order is on screen."""
    inverter_health = (PORTAL_ASSETS / "js" / "inverter-health.js").read_text(encoding="utf-8")
    page = TEMPLATE.read_text(encoding="utf-8")
    styles = (PORTAL_ASSETS / "css" / "components.css").read_text(encoding="utf-8")

    block = inverter_health[inverter_health.index("PLANT_COLUMNS = ["):]
    block = block[:block.index("\n    ];")]
    # Plant code, Running and Not running are sorted by value; every column carries a reader.
    assert 'sort: (row) => row.plant.siteCode' in block
    assert 'sort: (row) => row.running' in block and 'sort: (row) => row.percent' in block
    # Six columns on screen: maker and capacity share the unit column, running and total share Running.
    assert block.count("sort: (row)") == 6
    # The short/numeric columns are centred, which is the register's own alignment.
    assert block.count('align: "num"') == 3
    assert ".ep-ih__plant-table th.num,\n.ep-ih__plant-table td.num { text-align: center; }" in styles
    assert ".ep-ih__plant-table th.num .ep-sort { justify-content: center; }" in styles

    # Sorting is the shared table-sort module, fetched on first open; plain headings until then.
    # Each heading is built by columnHeader, which adds the Health page's column filter. Generalised
    # (Solar91EquipmentHealth, used by both Inverters and Strings): panelState / PLANT_COLUMNS /
    # renderHealth replace the old inverter-only names.
    assert 'columnHeader(column, "plant", "data-ih-sort", panelState.plantSort)' in inverter_health
    assert "Sort.thHTML(column, sortState, sortAttr)" in inverter_health
    assert 'Sort.apply(rows, panelState.plantSort, PLANT_COLUMNS)' in inverter_health
    assert 'Sort.next(panelState.plantSort, sortBy.getAttribute("data-ih-sort"))' in inverter_health
    assert 'global.Solar91Modules.load("table-sort").then(renderHealth)' in inverter_health
    assert '"table-sort": "/assets/js/table-sort.js"' in page

    # The unit-configuration list is deliberately NOT the filtered plant ordering. The plant
    # breakdown table and its "Only plants with issues" checkbox were removed from this panel,
    # so reading the filtered rows here hid every plant with no open ticket - exactly the ones
    # whose units still need entering. The export keeps the filtered ordering.
    assert "const plants = plantRows(totals);" in inverter_health
    assert "sortedPlantRows()" in inverter_health
    assert "const values = sortedPlantRows().map((row) => {" in inverter_health
    assert 'panelState.plantSort = { key: "", dir: "" };' in inverter_health # reset on reopen


def test_inverter_plant_sorting_and_capacity_formatting_behave():
    """Run the real table-sort and format modules over the Inverter Health column readers."""
    script = """
      global.window = global;
      require('./assets/js/format.js');
      require('./assets/js/table-sort.js');
      const Sort = global.Solar91PortalSort, fmt = global.Solar91PortalFormat;
      const columns = [
        { key: 'plant', label: 'Plant', sort: (r) => r.plant.siteCode },
        { key: 'running', label: 'Running', align: 'num', sort: (r) => r.running },
        { key: 'down', label: 'Not running', align: 'num', sort: (r) => r.down }
      ];
      const rows = [
        { plant: { siteCode: 'C03' }, running: 8, down: 2 },
        { plant: { siteCode: 'A01' }, running: 10, down: 0 },
        { plant: { siteCode: 'B02' }, running: null, down: null }
      ];
      const codes = (state) => Sort.apply(rows, state, columns).map((r) => r.plant.siteCode).join(',');
      const fail = (m) => { console.error(m); process.exit(1); };

      if (codes({ key: 'running', dir: 'asc' }) !== 'C03,A01,B02') fail('running ascending: ' + codes({ key: 'running', dir: 'asc' }));
      if (codes({ key: 'running', dir: 'desc' }) !== 'A01,C03,B02') fail('running descending: ' + codes({ key: 'running', dir: 'desc' }));
      if (codes({ key: 'down', dir: 'desc' }) !== 'C03,A01,B02') fail('not-running descending: ' + codes({ key: 'down', dir: 'desc' }));
      if (codes({ key: 'plant', dir: 'asc' }) !== 'A01,B02,C03') fail('plant code ascending');
      if (codes({ key: 'plant', dir: 'desc' }) !== 'C03,B02,A01') fail('plant code descending');

      // Clicking the sorted column flips it; a new column starts ascending.
      const state = { key: '', dir: '' };
      Sort.next(state, 'down');
      if (state.dir !== 'asc') fail('a new column must start ascending');
      Sort.next(state, 'down');
      if (state.dir !== 'desc') fail('the sorted column must flip');

      // Capacity prints without trailing zeros, and a null is left to the caller as "".
      const shown = ['275.00', '295.00', 300, '275.50', null, undefined, ''].map(fmt.decimalText).join('|');
      if (shown !== '275|295|300|275.5|||') fail('capacity formatting: ' + shown);
    """
    run = subprocess.run(["node", "-e", script], cwd=ROOT, capture_output=True, text=True, timeout=30)
    assert run.returncode == 0, run.stderr or run.stdout