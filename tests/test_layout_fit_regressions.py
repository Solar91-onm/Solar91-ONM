"""Four layout defects a person saw on screen, measured in a real browser.

Every one of these passed every static test in this suite while being plainly wrong in the
portal, because a stylesheet read as text cannot show that a button is 24px wider than the box
it sits in. They are kept together here because they share one cause: a box sized by a rule
that stopped describing the layout it was written for.

  1. The sidebar grew a horizontal scrollbar on every page. `.ep-nav-item` is `width: 100%`,
     and `.ep-nav-item--top` adds 12px of margin on each side, so the top-level buttons were
     24px wider than `.ep-sidebar__scroll` -- which sets `overflow-y: auto`, and therefore has
     `overflow-x: auto` too.
  2. The dashboard's filters each took the same width whatever they had to show, so on a
     1440-wide laptop "All conditions" and "All districts" were cut mid-word.
  3. On a phone the Record module cleaning header wraps its actions onto a second line, but the
     header was a shrinkable flex item squeezed back to its 58px minimum, so "+ Extra cleaning"
     was drawn on top of the "Cycle N · x of y tables · due …" line below it.
  4. The PM portfolio matrix becomes cards on a phone. Its desktop rule capping the plant
     column at 140px still applied, which left a 54px value column and broke "ABHANERI 01"
     into ABH / ANE / RI 01.

Running these alone:
    python -m pytest -q tests/test_layout_fit_regressions.py
Chromium is required: python -m playwright install chromium
"""
from __future__ import annotations

import pytest

from tests.mobile_portal import open_portal, select_plant_page, select_view
from tests.test_mobile_responsive import (PLANT_CODE, browser, portal,  # noqa: F401
                                          seed_portal)

LAPTOPS = [("1366x768", 1366, 768), ("1440x900", 1440, 900), ("1920x1080", 1920, 1080)]
PHONES = [("320x568", 320, 568), ("360x640", 360, 640), ("390x844", 390, 844)]


def _settle(page, wait=2500):
    if page.locator("[data-splash-skip]").count():
        page.locator("[data-splash-skip]").click(force=True)
    page.wait_for_timeout(wait)


# ── 1. the sidebar ──────────────────────────────────────────────────────────────

SIDEWAYS = """
() => {
  const out = [];
  document.querySelectorAll('.ep-sidebar, .ep-sidebar *').forEach((el) => {
    if (el.clientWidth <= 0) return;
    const over = el.scrollWidth - el.clientWidth;
    if (over > 1) out.push({el: el.className || el.tagName, over,
                            overflowX: getComputedStyle(el).overflowX});
  });
  return out;
}
"""


@pytest.mark.parametrize("label,width,height", LAPTOPS, ids=[row[0] for row in LAPTOPS])
def test_the_sidebar_never_scrolls_sideways(browser, portal, label, width, height):
    """Nothing in the sidebar may be wider than the box that holds it. The sidebar is one
    column of full-width rows: a horizontal scrollbar there is always a sizing mistake."""
    with open_portal(browser, portal, width, height) as (page, errors):
        _settle(page)
        # Open every collapsible group, so the plant list and its search are measured too.
        page.evaluate("""() => document.querySelectorAll('.ep-sidebar [aria-expanded=false]')
                                 .forEach((button) => button.click())""")
        page.wait_for_timeout(700)
        assert page.evaluate(SIDEWAYS) == [], f"the sidebar overflows sideways at {label}"


# ── 2. the dashboard filters ────────────────────────────────────────────────────

FILTER_TEXT = r"""
() => {
  const canvas = document.createElement('canvas');
  const ctx = canvas.getContext('2d');
  const cut = [];
  document.querySelectorAll('.ep-filterbar .ep-filter__select, .ep-filterbar .ep-filter__label')
    .forEach((el) => {
      if (!el.offsetParent) return;
      const text = el.tagName === 'SELECT'
        ? ((el.options[el.selectedIndex] || {}).text || '')
        : (el.textContent || '').trim();
      if (!text) return;
      const style = getComputedStyle(el);
      ctx.font = style.fontStyle + ' ' + style.fontWeight + ' ' + style.fontSize + ' ' +
                 style.fontFamily;
      // A select draws its own chevron in the padding, so only the content box carries text.
      const room = el.clientWidth - parseFloat(style.paddingLeft || 0) -
                   parseFloat(style.paddingRight || 0);
      const need = ctx.measureText(text).width;
      if (need > room + 1) cut.push({text, need: Math.round(need), room: Math.round(room)});
    });
  return cut;
}
"""


@pytest.mark.parametrize("label,width,height", LAPTOPS, ids=[row[0] for row in LAPTOPS])
def test_the_dashboard_filters_show_their_whole_value(browser, portal, label, width, height):
    """A filter that reads "All conditio" cannot be read at all: the word that was cut is the
    one that says what is being filtered."""
    with open_portal(browser, portal, width, height) as (page, errors):
        _settle(page)
        assert page.evaluate(FILTER_TEXT) == [], f"a filter's text is cut at {label}"
        if width >= 1200:
            row_tops = page.locator(".ep-filterbar").evaluate(
                "(bar) => [...bar.children].map((item) => Math.round(item.getBoundingClientRect().top))"
            )
            assert len(set(row_tops)) == 1, f"dashboard filters should stay on one row at {label}: {row_tops}"


# ── 3. the Record module cleaning header ────────────────────────────────────────

HEADER_OVERLAP = """
() => {
  const extra = document.querySelector('[data-calendar-record-modal] .ep-calendar__extra-open');
  if (!extra) return {missing: 'no + Extra cleaning button'};
  const rect = extra.getBoundingClientRect();
  const head = document.querySelector('[data-calendar-record-modal] .ep-calendar__dialog-head');
  const headRect = head.getBoundingClientRect();
  const covered = [];
  document.querySelectorAll('[data-calendar-record-modal] *').forEach((el) => {
    if (el === extra || extra.contains(el) || el.contains(extra)) return;
    if (!(el.textContent || '').trim()) return;
    const other = el.getBoundingClientRect();
    if (!other.width || !other.height) return;
    const x = Math.min(rect.right, other.right) - Math.max(rect.left, other.left);
    const y = Math.min(rect.bottom, other.bottom) - Math.max(rect.top, other.top);
    if (x > 2 && y > 2) covered.push({text: (el.textContent || '').trim().slice(0, 40),
                                      x: Math.round(x), y: Math.round(y)});
  });
  return {covered: covered.slice(0, 5),
          insideHeader: rect.top >= headRect.top - 1 && rect.bottom <= headRect.bottom + 1};
}
"""


@pytest.mark.parametrize("label,width,height", PHONES, ids=[row[0] for row in PHONES])
def test_the_record_sheet_header_never_covers_the_cycle_line(browser, portal, label, width,
                                                             height):
    with open_portal(browser, portal, width, height) as (page, errors):
        assert select_plant_page(page, PLANT_CODE, "washing") == "ok"
        page.wait_for_timeout(2200)
        page.evaluate(
            """() => document.querySelector('[data-calendar-action="open-record"]').click()""")
        page.wait_for_timeout(2000)
        # The real header is longer than this plant's: measure the layout a site gives it.
        page.evaluate("""() => {
          const title = document.querySelector('#washing-record-title');
          title.textContent = 'ABHANERI 01';
          title.nextElementSibling.textContent = 'ABH01 \\u00b7 352 tables \\u00b7 Nikhil sharma';
        }""")
        page.wait_for_timeout(300)
        measured = page.evaluate(HEADER_OVERLAP)
        assert not measured.get("missing"), measured
        assert measured["insideHeader"], (
            f"+ Extra cleaning is laid out outside its own header at {label}: {measured}")
        assert measured["covered"] == [], (
            f"+ Extra cleaning covers the text under it at {label}: {measured['covered']}")


# ── 4. the PM portfolio matrix in card form ─────────────────────────────────────

PLANT_CELL = """
() => {
  const cell = document.querySelector('.s91pm-matrix tbody th:first-child');
  if (!cell) return {missing: 'no plant cell'};
  const link = cell.querySelector('.s91pm-plant-link');
  const name = (link.childNodes[0].textContent || '').trim();
  const canvas = document.createElement('canvas');
  const ctx = canvas.getContext('2d');
  const style = getComputedStyle(link);
  ctx.font = style.fontStyle + ' ' + style.fontWeight + ' ' + style.fontSize + ' ' +
             style.fontFamily;
  return {name, needed: Math.round(ctx.measureText(name).width),
          linkWidth: Math.round(link.getBoundingClientRect().width),
          cellWidth: Math.round(cell.getBoundingClientRect().width),
          rowWidth: Math.round(cell.parentElement.getBoundingClientRect().width)};
}
"""


@pytest.mark.parametrize("label,width,height", PHONES, ids=[row[0] for row in PHONES])
def test_the_pm_matrix_card_gives_the_plant_name_its_cell(browser, portal, label, width, height):
    """In card form the plant cell is the card's full width, and the name is not broken up."""
    with open_portal(browser, portal, width, height) as (page, errors):
        assert select_view(page, "pm", None) == "ok"
        page.wait_for_timeout(2600)
        page.evaluate("""() => {
          const link = document.querySelector('.s91pm-plant-link');
          link.childNodes[0].textContent = 'ABHANERI 01';
          link.querySelector('small').textContent = 'ABH01 \\u00b7 Pranjal Dave';
        }""")
        page.wait_for_timeout(400)
        measured = page.evaluate(PLANT_CELL)
        assert not measured.get("missing"), measured
        # The cell fills its card rather than keeping the desktop table's column cap.
        assert measured["cellWidth"] > measured["rowWidth"] * 0.8, (
            f"the plant cell is still sized as a table column at {label}: {measured}")
        assert measured["linkWidth"] >= measured["needed"], (
            f"the plant name does not fit on one line at {label}: {measured}")


@pytest.mark.parametrize("label,width,height", [("1024x768", 1024, 768), ("1366x768", 1366, 768)])
def test_pm_portfolio_matrix_status_cells_fit_their_columns(browser, portal, label, width, height):
    with open_portal(browser, portal, width, height) as (page, errors):
        assert select_view(page, "pm", None) == "ok"
        page.wait_for_timeout(2600)
        measured = page.evaluate("""() => {
          const table = document.querySelector('.s91pm-portfolio-clean .s91pm-matrix');
          if (!table) return {missing: 'portfolio matrix'};
          const cells = [...table.querySelectorAll('.s91pm-matrix-cell')].map((cell) => ({
            label: cell.getAttribute('aria-label'),
            width: cell.clientWidth,
            content: cell.scrollWidth,
            parts: [...cell.children].map((part) => ({
              className: part.className,
              width: part.clientWidth,
              content: part.scrollWidth
            }))
          }));
          return {
            headers: [...table.querySelectorAll('thead th')].map((th) => th.textContent.trim()),
            progress: table.querySelectorAll('.s91pm-matrix-progress-track').length,
            cells
          };
        }""")
        assert not measured.get("missing"), measured
        assert "PM Progress" in measured["headers"] and "Overall Status" in measured["headers"], measured
        assert measured["progress"] > 0 and measured["cells"], measured
        overflowing = [cell for cell in measured["cells"] if cell["content"] > cell["width"] + 1]
        assert overflowing == [], f"equipment cell contents overflow at {label}: {overflowing}"
