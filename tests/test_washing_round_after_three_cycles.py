"""The plant often starts the next pass the same afternoon the third cycle is achieved.

That day already carries the entry that completed cycle 3, and the sheet used to offer no row
for it, so the work had nowhere to go but "+ Extra cleaning", which the month is not credited
for. The backend already accepts a further ordinary entry on that date -- it derives it as the
last cycle's surplus and counts it -- so the sheet keeps one open row there.
"""
from pathlib import Path

from app.core.timeutil import business_today
from tests.test_site_issue_responsibility_dialog import chromium  # noqa: F401  (pytest fixture)

ROOT = Path(__file__).resolve().parents[1]

STUB = r"""({today, month, d1, d2, d3, repeat}) => {
  window.Solar91PortalFormat = {escape: value => String(value ?? '')};
  window.saved = null;
  const done = (id, date, cycle, tables) => ({id, report_date: date, job_status: 'Done',
    review_status: 'Confirmed', cycle_no: cycle, tables_cleaned: tables.length,
    table_numbers: tables, cycle_completed: true, is_extra: false,
    can_edit: true, can_delete: false, can_review: false, remarks: ''});
  // Two tables, so one entry fills a cycle. All three cycles are achieved; cycle 3 on d3.
  window.reports = [done('r1', d1, 1, [1, 2]), done('r2', d2, 2, [1, 2]), done('r3', d3, 3, [1, 2])];
  // The repeat pass the plant recorded that same afternoon, already saved.
  if (repeat) {
    const again = done('r4', d3, 3, [1, 2]);
    again.cycle_completed = false;
    window.reports.push(again);
  }
  window.Solar91PortalAPI = {
    currentUser: () => ({role: 'O&M Head', id: 'u1', name: 'Head'}),
    isPortalRoute: () => true,
    plants: async () => [{dbId: 'plant-1', siteCode: 'ABH01', plantName: 'Abhaneri 01'}],
    request: async (url, options = {}) => {
      if (url.includes('/api/photos')) return {items: [], has_more: false, next_cursor: null};
      if (url.includes('/overview?')) return {today, plants: [{plant_id: 'plant-1',
        plant: 'Abhaneri 01', site_code: 'ABH01', table_count: 2,
        compliance_threshold_percent: 85, fast_window_days: 7}]};
      if (url.includes('/cycles?')) return {today, table_count: 2, summary: {extra_tables: 0},
        reports: window.reports.map(row => Object.assign({}, row)),
        cycles: [{cycle_no: 1, state: 'Completed', start_date: month + '-01', due_date: d1, confirmed: 2},
                 {cycle_no: 2, state: 'Completed', start_date: d2, due_date: d2, confirmed: 2},
                 {cycle_no: 3, state: 'In progress', start_date: d3, due_date: month + '-28', confirmed: 2}]};
      if (url.endsWith('/daily-reports/sheet')) {
        window.saved = options.body;
        return {reports: []};
      }
      throw new Error('Unexpected request: ' + url);
    }
  };
  window.Solar91PhotoEvidence = {watch: () => {}, sourceControl: () => '',
    submissionId: () => 'photo-submission', upload: async () => ({records: []})};
}"""


def _dates():
    today = business_today()
    month = today.strftime("%Y-%m")
    day = today.day
    # Three past dates in this month, the last one the day cycle 3 was achieved.
    if day >= 4:
        return today.isoformat(), month, f"{month}-01", f"{month}-02", f"{month}-03"
    first = today.replace(day=1)
    last_month = (first - __import__("datetime").timedelta(days=1)).strftime("%Y-%m")
    return today.isoformat(), last_month, f"{last_month}-01", f"{last_month}-02", f"{last_month}-03"


def _sheet(chromium, repeat=False):
    today, month, d1, d2, d3 = _dates()
    page = chromium.new_page(viewport={"width": 1280, "height": 900})
    page.set_default_timeout(5000)
    page.errors = []
    page.on("pageerror", lambda error: page.errors.append(str(error)))
    page.set_content('<main id="host"></main>')
    for name in ("tokens.css", "calendar.css"):
        page.add_style_tag(path=str(ROOT / "assets" / "css" / name))
    page.evaluate(STUB, {"today": today, "month": month, "d1": d1, "d2": d2, "d3": d3,
                         "repeat": repeat})
    for name in ("extra-cleaning.js", "operations-calendar.js"):
        page.add_script_tag(path=str(ROOT / "assets" / "js" / name))
    page.evaluate(
        """month => Solar91PortalCalendar.render(document.getElementById('host'),
             {type:'washing', plantCode:'ABH01', initialMonth:month})""", month)
    page.locator('[data-calendar-action="open-record"]').click()
    page.locator("[data-calendar-record-modal]").wait_for()
    page.locator('[data-record-cycle="3"]').click()
    return page, d3


def test_the_day_cycle_three_was_achieved_still_takes_another_entry(chromium):
    page, d3 = _sheet(chromium)
    try:
        # The confirmed entry that completed cycle 3 is there, and an open row sits under it.
        assert page.locator(".ep-calendar__record-row--saved").count() == 1
        row = page.locator(f'[data-record-date="{d3}"]')
        assert row.count() == 1, "the day cycle 3 was achieved takes no further entry"
        # Every table is free again, so the row takes numbers rather than being disabled as
        # a filled cycle would be. That is what makes it a round, not cycle work.
        assert page.locator(f'[data-record-date="{d3}"] [data-record-list]').is_enabled()
        assert page.errors == []
    finally:
        page.close()


def test_that_entry_is_saved_as_ordinary_cleaning_the_month_is_credited_for(chromium):
    page, d3 = _sheet(chromium)
    try:
        page.locator(f'[data-record-date="{d3}"] [data-record-list]').fill("1-2")
        page.locator('[data-calendar-action="save-record"]').click()
        page.wait_for_function("window.saved !== null")
        entries = page.evaluate("window.saved.entries")
        assert len(entries) == 1, entries
        entry = entries[0]
        assert entry["report_date"] == d3
        assert entry["job_status"] == "Done"
        assert entry["tables_cleaned"] == 2
        # Not "extra": extra cleaning never counts, and this does. And not a next-cycle
        # roll-over either -- there is no cycle 4; the backend derives it as the surplus.
        assert entry.get("is_extra") in (None, False)
        assert entry.get("same_day_next_cycle") in (None, False)
        assert page.errors == []
    finally:
        page.close()


def test_the_day_is_not_offered_a_third_entry_once_its_repeat_pass_is_recorded(chromium):
    page, d3 = _sheet(chromium, repeat=True)
    try:
        assert page.locator(".ep-calendar__record-row--saved").count() == 2
        assert page.locator(f'[data-record-date="{d3}"]').count() == 0, (
            "one repeat pass per date, not an endless open row")
        assert page.errors == []
    finally:
        page.close()
