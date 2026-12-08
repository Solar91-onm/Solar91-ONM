"""The same-day next-cycle button must be reachable on a phone, not only on a desktop.

A cycle can fill and the next one start on the same date. The record sheet offers that as
"Start Cycle N on <date>" in its header, beside Extra cleaning and the close button -- the
row most likely to overflow on a narrow screen. This drives the real sheet at phone widths.
"""
from datetime import timedelta
from pathlib import Path

from app.core.timeutil import business_today
from tests.test_site_issue_responsibility_dialog import chromium  # noqa: F401  (pytest fixture)

ROOT = Path(__file__).resolve().parents[1]

STUB = r"""({today, month, done}) => {
  window.Solar91PortalFormat = {escape: value => String(value ?? '')};
  window.calls = [];
  // Cycle 1 filled on `done`; nothing has been recorded for cycle 2 since.
  window.reports = [{id: 'r1', report_date: done, job_status: 'Done', review_status: 'Confirmed',
    cycle_no: 1, tables_cleaned: 10, table_numbers: [1,2,3,4,5,6,7,8,9,10], cycle_completed: true,
    is_extra: false, can_edit: false, can_delete: false, can_review: false, remarks: ''}];
  window.Solar91PortalAPI = {
    currentUser: () => ({role: 'O&M Head', id: 'u1', name: 'Head'}),
    isPortalRoute: () => true,
    plants: async () => [{dbId: 'plant-1', siteCode: 'ABH01',
      plantName: 'ABHANERI 01 SOLAR POWER PLANT'}],
    request: async (url, options = {}) => {
      window.calls.push(url);
      if (url.includes('/api/photos')) return {items: [], has_more: false, next_cursor: null};
      if (url.includes('/overview?')) return {today, plants: [{plant_id: 'plant-1',
        plant: 'ABHANERI 01 SOLAR POWER PLANT', site_code: 'ABH01', table_count: 10,
        assignee_user_id: 'u2', assignee_name: 'Ramesh Kumar',
        compliance_threshold_percent: 85, fast_window_days: 7}]};
      if (url.includes('/cycles?')) return {today, table_count: 10, summary: {extra_tables: 0},
        reports: window.reports.map(row => Object.assign({}, row)),
        cycles: [{cycle_no: 1, state: 'Completed', start_date: month + '-01',
                  due_date: month + '-10', confirmed: 10},
                 {cycle_no: 2, state: 'In progress', start_date: done,
                  due_date: month + '-20', confirmed: 0},
                 {cycle_no: 3, state: 'Upcoming', start_date: month + '-21',
                  due_date: month + '-28', confirmed: 0}]};
      throw new Error('Unexpected request: ' + url);
    }
  };
  window.Solar91PhotoEvidence = {watch: () => {}, sourceControl: () => '',
    submissionId: () => 'photo-submission', upload: async () => ({records: []})};
}"""


def _dates():
    """The offer is a same-day one, so the cycle must have been completed TODAY."""
    today = business_today()
    return today.isoformat(), today.strftime("%Y-%m"), today.isoformat()


def _open_sheet(chromium, width, done_on_an_earlier_day=False):
    today, month, done = _dates()
    if done_on_an_earlier_day:
        done = (business_today() - timedelta(days=2)).isoformat()
    page = chromium.new_page(viewport={"width": width, "height": 860})
    page.set_default_timeout(5000)
    page.errors = []
    page.on("pageerror", lambda error: page.errors.append(str(error)))
    page.set_content('<main id="host"></main>')
    for name in ("tokens.css", "calendar.css", "mobile-polish.css"):
        page.add_style_tag(path=str(ROOT / "assets" / "css" / name))
    page.evaluate(STUB, {"today": today, "month": month, "done": done})
    for name in ("extra-cleaning.js", "operations-calendar.js"):
        page.add_script_tag(path=str(ROOT / "assets" / "js" / name))
    page.evaluate(
        """month => Solar91PortalCalendar.render(document.getElementById('host'),
             {type:'washing', plantCode:'ABH01', initialMonth:month})""", month)
    page.locator('[data-calendar-action="open-record"]').click()
    page.locator("[data-calendar-record-modal]").wait_for()
    return page


def _fits(page, selector):
    """The control is laid out inside its dialog, not clipped off the edge of the screen."""
    return page.eval_on_selector(
        selector,
        """node => {
          const dialog = node.closest('.ep-calendar__dialog');
          const box = node.getBoundingClientRect(), frame = dialog.getBoundingClientRect();
          const style = getComputedStyle(node);
          return box.width > 0 && box.height > 0 &&
            style.display !== 'none' && style.visibility !== 'hidden' &&
            box.left >= frame.left - 0.5 && box.right <= frame.right + 0.5 &&
            box.right <= window.innerWidth + 0.5 && box.left >= -0.5;
        }""")


def test_the_same_day_next_cycle_button_is_offered_at_every_width(chromium):
    rollover = '[data-calendar-action="open-same-day-next-cycle"]'
    for width in (1280, 430, 390, 360):
        page = _open_sheet(chromium, width)
        try:
            assert page.locator(rollover).count() == 1, f"no same-day cycle button at {width}px"
            assert page.locator(rollover).is_visible(), f"button hidden at {width}px"
            assert _fits(page, rollover), f"button laid out off the dialog at {width}px"
            assert "Start Cycle 2 on " in page.locator(rollover).inner_text()
            # The other header actions must not be pushed off by it either.
            assert _fits(page, '[data-calendar-action="open-extra"]'), f"Extra cleaning off at {width}px"
            assert _fits(page, '[data-calendar-action="close-record"].ep-calendar__close'), (
                f"close button off at {width}px")
            assert page.errors == []
        finally:
            page.close()


def test_the_phone_can_actually_start_the_next_cycle_on_that_day(chromium):
    page = _open_sheet(chromium, 390)
    try:
        page.locator('[data-calendar-action="open-same-day-next-cycle"]').click()
        # The sheet switches to the next cycle on that date and offers the way back.
        cancel = page.locator('[data-calendar-action="cancel-same-day-next-cycle"]')
        cancel.wait_for()
        assert _fits(page, '[data-calendar-action="cancel-same-day-next-cycle"]')
        assert page.errors == []
    finally:
        page.close()


def test_a_completion_from_an_earlier_day_offers_nothing(chromium):
    """The button is for a cycle finished today whose successor starts this afternoon. Carried
    forward it appeared every time the sheet was opened, which is not what it means."""
    page = _open_sheet(chromium, 390, done_on_an_earlier_day=True)
    try:
        assert page.locator('[data-calendar-action="open-same-day-next-cycle"]').count() == 0
        # The sheet itself still works; only the offer is gone.
        assert page.locator('[data-calendar-action="open-extra"]').count() == 1
        assert page.errors == []
    finally:
        page.close()
