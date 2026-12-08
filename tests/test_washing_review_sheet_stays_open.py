"""A reviewer works down a month's entries in one sitting.

Approving one date used to reload the calendar with the day sheet discarded, so the sheet
left the screen and had to be reopened for the next date. The decision is still sent per
entry -- nothing is held back for a later save -- but the sheet it was made in stays put.
"""
from datetime import timedelta
from pathlib import Path

from app.core.timeutil import business_today
from tests.test_site_issue_responsibility_dialog import chromium  # noqa: F401  (pytest fixture)

ROOT = Path(__file__).resolve().parents[1]

STUB = r"""({today, month, first, second}) => {
  window.Solar91PortalFormat = {escape: value => String(value ?? '')};
  window.calls = [];
  const report = (id, date, tables) => ({id, report_date: date, job_status: 'Done',
    review_status: 'Pending', cycle_no: 1, tables_cleaned: tables.length,
    table_numbers: tables, cycle_completed: false, is_extra: false,
    can_edit: false, can_delete: false, can_review: true, remarks: ''});
  window.reports = [report('report-a', first, [1, 2]), report('report-b', second, [3, 4])];
  window.Solar91PortalAPI = {
    currentUser: () => ({role: 'Assignee', id: 'u1', name: 'Owner'}),
    isPortalRoute: () => true,
    plants: async () => [{dbId: 'plant-1', siteCode: 'SITE1', plantName: 'Test plant'}],
    request: async (url, options = {}) => {
      window.calls.push({url, method: options.method, body: options.body});
      if (url.includes('/api/photos')) return {items: [], has_more: false, next_cursor: null};
      if (url.includes('/overview?')) return {today, plants: [{plant_id: 'plant-1',
        plant: 'Test plant', site_code: 'SITE1', table_count: 10,
        compliance_threshold_percent: 85, fast_window_days: 7}]};
      if (url.includes('/cycles?')) return {today, table_count: 10,
        summary: {extra_tables: 0},
        reports: window.reports.map(row => Object.assign({}, row)),
        cycles: [{cycle_no: 1, state: 'In progress', start_date: month + '-01',
          due_date: month + '-28', confirmed: 0}]};
      const decided = /\/daily-reports\/([^/]+)\/review$/.exec(url);
      if (decided) {
        const row = window.reports.find(item => item.id === decided[1]);
        row.review_status = options.body.decision === 'Confirm' ? 'Confirmed' : 'Rejected';
        row.can_review = false;
        return row;
      }
      throw new Error('Unexpected request: ' + url);
    }
  };
  window.Solar91PhotoEvidence = {watch: () => {}, sourceControl: () => '',
    submissionId: () => 'photo-submission', upload: async () => ({records: []})};
  // Anything that takes the sheet off the screen, even for one frame, is the defect.
  window.sheetGone = false;
  window.loadingShown = false;
  new MutationObserver(() => {
    if (!document.querySelector('[data-calendar-record-modal]')) window.sheetGone = true;
    if (document.body.innerText.indexOf('Loading saved records') !== -1) window.loadingShown = true;
  }).observe(document.body, {childList: true, subtree: true, characterData: true});
}"""


def _dates():
    """Two recorded days inside a cycle whose rows the sheet shows: both must be in the past."""
    today = business_today()
    if today.day >= 2:
        month = today.strftime("%Y-%m")
        return today.isoformat(), month, f"{month}-01", f"{month}-02"
    last = today.replace(day=1) - timedelta(days=1)
    month = last.strftime("%Y-%m")
    return today.isoformat(), month, f"{month}-01", f"{month}-02"


def test_approving_one_date_leaves_the_day_sheet_open_for_the_next(chromium):
    today, month, first, second = _dates()
    page = chromium.new_page(viewport={"width": 1280, "height": 900})
    page.set_default_timeout(5000)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    try:
        page.set_content('<main id="host"></main>')
        for name in ("tokens.css", "calendar.css"):
            page.add_style_tag(path=str(ROOT / "assets" / "css" / name))
        page.evaluate(STUB, {"today": today, "month": month, "first": first, "second": second})
        for name in ("extra-cleaning.js", "operations-calendar.js"):
            page.add_script_tag(path=str(ROOT / "assets" / "js" / name))
        page.evaluate(
            """month => Solar91PortalCalendar.render(document.getElementById('host'),
                 {type:'washing', plantCode:'SITE1', initialMonth:month})""", month)
        page.locator('[data-calendar-action="open-record"]').click()
        sheet = page.locator("[data-calendar-record-modal]")
        sheet.wait_for()
        approve = '[data-calendar-action="confirm-extra-review"][data-report-id="%s"]'
        page.locator(approve % "report-a").wait_for()
        page.locator(approve % "report-b").wait_for()
        # The watch starts now: before the sheet was opened there was nothing to lose.
        page.evaluate("window.sheetGone = false; window.loadingShown = false")

        page.locator(approve % "report-a").click()
        # The first decision is sent on its own, and the sheet it was made in is still open.
        page.locator(approve % "report-a").wait_for(state="detached")
        assert page.evaluate(
            "window.calls.filter(c => c.url.endsWith('/review')).map(c => [c.url, c.body.decision])"
        ) == [["/api/scheduled/washing/daily-reports/report-a/review", "Confirm"]]
        assert sheet.count() == 1 and sheet.is_visible()
        assert page.evaluate("window.sheetGone") is False, "the sheet left the screen"
        assert page.evaluate("window.loadingShown") is False, "the month blanked to a loading message"

        # The second date is approved straight away, with no reopening in between.
        page.locator(approve % "report-b").click()
        page.locator(approve % "report-b").wait_for(state="detached")
        assert page.evaluate(
            "window.calls.filter(c => c.url.endsWith('/review')).length") == 2
        assert sheet.count() == 1 and sheet.is_visible()
        assert page.evaluate("window.sheetGone") is False
        assert page.evaluate("window.loadingShown") is False
        # Both decisions persisted, and the reviewer closes the sheet when they are done.
        assert page.evaluate(
            "window.reports.map(r => r.review_status)") == ["Confirmed", "Confirmed"]
        page.locator('[data-calendar-action="close-record"]').last.click()
        sheet.wait_for(state="detached")
        assert errors == []
    finally:
        page.close()
