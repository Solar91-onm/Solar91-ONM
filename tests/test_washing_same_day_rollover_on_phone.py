"""The same-day next cycle starts by itself, on a phone, in the real sheet.

A cycle can fill and the next one begin on the same date. That used to be a button in the
record sheet's header -- "Start Cycle N on <date>" -- which the engineer had to notice and
press, with a second sheet behind it. By the O&M Head's instruction it is automatic now: the
engineer types the tables they cleaned, and a day whose fresh tables finish the running cycle
carries its repeated tables into the next cycle on that same date.

These drive the REAL sheet in a browser at phone widths, because that is where it is used and
because the split has to survive the layout, not only the planning function.
`tests/test_washing_sheet_rollover_ui.py` is the detailed spec for the rule itself.
"""
from datetime import timedelta
from pathlib import Path

from app.core.timeutil import business_today
from tests.test_site_issue_responsibility_dialog import chromium  # noqa: F401  (pytest fixture)

ROOT = Path(__file__).resolve().parents[1]

# Ten tables. Tables 1-5 were cleaned on an earlier day of cycle 1, so the cycle still needs
# 6-10. Nothing is recorded for today yet.
STUB = r"""({today, month, earlier}) => {
  window.Solar91PortalFormat = {escape: value => String(value ?? '')};
  window.calls = [];
  window.submitted = null;
  window.reports = [{id: 'r1', report_date: earlier, job_status: 'Done', review_status: 'Confirmed',
    cycle_no: 1, tables_cleaned: 5, table_numbers: [1,2,3,4,5],
    cleaned_table_codes: ['Table 001','Table 002','Table 003','Table 004','Table 005'],
    cycle_completed: false, is_extra: false, can_edit: false, can_delete: false,
    can_review: false, remarks: ''}];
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
      if (url.endsWith('/daily-reports/sheet')) {
        window.submitted = options.body;
        return {reports: []};
      }
      if (url.includes('/cycles?')) return {today, table_count: 10, summary: {extra_tables: 0},
        reports: window.reports.map(row => Object.assign({}, row)),
        cycles: [{cycle_no: 1, state: 'In progress', start_date: month + '-01',
                  due_date: month + '-10', confirmed: 5},
                 {cycle_no: 2, state: 'Upcoming', start_date: month + '-11',
                  due_date: month + '-20', confirmed: 0},
                 {cycle_no: 3, state: 'Upcoming', start_date: month + '-21',
                  due_date: month + '-28', confirmed: 0}]};
      throw new Error('Unexpected request: ' + url);
    }
  };
  window.Solar91PortalToast = {success: () => {}, error: () => {}, info: () => {}};
  window.Solar91PhotoEvidence = {watch: () => {}, sourceControl: () => '',
    submissionId: () => 'photo-submission', upload: async () => ({records: []})};
}"""


def _open_sheet(chromium, width):
    today = business_today()
    month = today.strftime("%Y-%m")
    earlier = (today - timedelta(days=2)).isoformat()
    page = chromium.new_page(viewport={"width": width, "height": 860})
    page.set_default_timeout(5000)
    page.errors = []
    page.on("pageerror", lambda error: page.errors.append(str(error)))
    page.set_content('<main id="host"></main>')
    for name in ("tokens.css", "calendar.css", "mobile-polish.css"):
        page.add_style_tag(path=str(ROOT / "assets" / "css" / name))
    page.evaluate(STUB, {"today": today.isoformat(), "month": month, "earlier": earlier})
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


def test_the_header_offers_no_manual_cycle_start_at_any_width(chromium):
    """Nothing to press. The header carries Extra cleaning and Close, and that is all."""
    for width in (1280, 430, 390, 360):
        page = _open_sheet(chromium, width)
        try:
            assert page.locator('[data-calendar-action="open-same-day-next-cycle"]').count() == 0, (
                f"the manual cycle-start button is back at {width}px")
            assert page.locator('[data-calendar-action="cancel-same-day-next-cycle"]').count() == 0
            assert "Start Cycle" not in page.locator("[data-calendar-record-modal]").inner_text()
            # The header the engineer does use must still fit.
            assert _fits(page, '[data-calendar-action="open-extra"]'), f"Extra cleaning off at {width}px"
            assert _fits(page, '[data-calendar-action="close-record"].ep-calendar__close'), (
                f"close button off at {width}px")
            assert page.errors == []
        finally:
            page.close()


def test_a_phone_entry_that_finishes_the_cycle_starts_the_next_one_by_itself(chromium):
    """Type 6-10, 1-5 on a 390px screen: 6-10 finish cycle 1, 1-5 begin cycle 2, same date."""
    page = _open_sheet(chromium, 390)
    today = business_today().isoformat()
    try:
        row = page.locator(f'[data-record-date="{today}"]')
        row.wait_for()
        row.locator("[data-record-list]").fill("6-10, 1-5")
        page.wait_for_function(
            "date => { const n = document.querySelector('[data-record-date=\"' + date + '\"]');"
            " return n && n.querySelector('[data-record-note]') &&"
            " !n.querySelector('[data-record-note]').hidden; }", arg=today)

        note = row.locator("[data-record-note]").inner_text()
        assert "complete cycle 1" in note and "start cycle 2" in note, note
        assert "on this same date" in note
        assert row.locator("[data-record-error]").is_hidden(), "a split day is not an error"
        # The whole day is counted on its row: five tables finish the cycle, five open the next.
        assert row.locator("[data-record-count]").inner_text().strip() == "10"
        assert _fits(page, f'[data-record-date="{today}"] [data-record-list]')

        page.locator('[data-calendar-action="save-record"]').click()
        page.wait_for_function("() => window.submitted !== null")
        entries = page.evaluate("window.submitted.entries")

        assert len(entries) == 2, entries
        assert [entry["report_date"] for entry in entries] == [today, today]
        assert entries[0]["table_numbers"] == [6, 7, 8, 9, 10], "the tables that finish cycle 1"
        assert entries[1]["table_numbers"] == [1, 2, 3, 4, 5], "the tables that start cycle 2"
        # Neither half is marked extra: the cycle number comes from the backend's resequencing,
        # and both halves are work the month is credited for.
        assert entries[1].get("is_extra") is False
        assert all("same_day_next_cycle" not in entry for entry in entries)
        assert page.errors == []
    finally:
        page.close()


def test_a_repeat_while_the_cycle_is_unfinished_is_refused_on_a_phone(chromium):
    """Only a cycle-finishing day rolls over. 6-9 leaves table 10 unwashed, so typing 1-5 with it
    is re-cleaning, and the sheet says so instead of quietly opening a cycle."""
    page = _open_sheet(chromium, 390)
    today = business_today().isoformat()
    try:
        row = page.locator(f'[data-record-date="{today}"]')
        row.wait_for()
        row.locator("[data-record-list]").fill("6-9, 1-5")
        page.wait_for_function(
            "date => { const n = document.querySelector('[data-record-date=\"' + date + '\"]');"
            " return n && n.querySelector('[data-record-error]') &&"
            " !n.querySelector('[data-record-error]').hidden; }", arg=today)

        error = row.locator("[data-record-error]").inner_text()
        assert "already cleaned in this cycle" in error
        assert "1 table is still to be cleaned in it" in error, error
        assert "starts on its own once this one is complete" in error
        assert "+ Extra cleaning" in error
        assert _fits(page, f'[data-record-date="{today}"] [data-record-error]')
        assert page.errors == []
    finally:
        page.close()
