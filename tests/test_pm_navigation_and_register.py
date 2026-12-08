"""The PM dashboard opens a plant's calendar directly, and the register is equipment-wise.

Driven through the real module in Node against a minimal DOM, the way the other frontend
behaviour in this suite is tested:

  All plants (Matrix or Cards) -> a plant -> THAT plant's PM calendar, same month, with
  "Back to all plants"; coming back restores the search, filters, layout and scroll position.

The plant page's Monthly activity register is one row per equipment category, counted from the
plant's own assigned activities, collapsed until asked to expand — not one row per inverter.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "assets"
TRACKING = ASSETS / "js" / "pm-tracking.js"
NAVIGATION = ASSETS / "js" / "navigation.js"
CSS = ASSETS / "css" / "pm-tracking.css"

HARNESS = r"""
    // Every fixture below describes November 2026 and says so in BODY (as_of / today). The page
    // derives the month it opens on from the clock, so pin the clock to that same business day:
    // unpinned, these tests only passed while the real date happened to fall in 2026-11.
    const RealDate = Date;
    const PINNED_MS = new RealDate('2026-11-25T06:00:00+05:30').getTime();
    globalThis.Date = class extends RealDate {
      constructor(...args) { if (args.length === 0) { super(PINNED_MS); } else { super(...args); } }
      static now() { return PINNED_MS; }
    };
    const assert = (cond, msg) => { if (!cond) { throw new Error(msg); } };
    global.window = global;
    const esc = v => String(v == null ? '' : v).replace(/[&<>"']/g,
      c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
    global.Solar91PortalFormat = { escape: esc };
    const docHandlers = {};
    global.document = {
      addEventListener: (t, f) => { docHandlers[t] = f; },
      visibilityState: 'visible',
      createElement: () => ({ click() {}, setAttribute() {}, set href(v) {}, set download(v) {} }),
      activeElement: null,
      contains: () => false
    };
    const scrolls = [];
    global.addEventListener = () => {};
    global.scrollTo = (x, y) => scrolls.push([x, y]);
    global.scrollY = 0;
    global.matchMedia = () => ({ matches: false });

    const navCalls = [];
    let routeState = { activeView: 'view-sub', selectedViewPage: 'pm', pmCalendarOpen: false };
    global.Solar91PortalNav = {
      getState: () => routeState,
      selectPlantPage: (code, page, range, record, opts) => {
        navCalls.push({ kind: 'plant-page', code, page, opts: opts || {} });
        routeState = { activeView: 'plant-sub', selectedPlant: code, selectedSubPage: page,
                       pmCalendarOpen: !!(opts && opts.pmCalendar) };
      },
      selectView: view => { navCalls.push({ kind: 'view', view }); },
      openPMCalendar: (month, id) => { navCalls.push({ kind: 'open-calendar', month, id }); },
      closePMCalendar: () => { navCalls.push({ kind: 'close-calendar' }); }
    };

    const CATEGORIES = ['Inverter', 'ACCB', 'IDT Transformer', 'VCB', '4 Pole + ACDB + Aux. TX',
                        'Transmission line', 'GSS visit', 'Earth pit', 'Miscellaneous'];
    const PLANTS = [
      { id: 'p1', site_code: 'ABH01', name: 'Abhaneri', district: 'Dausa', supervisor: 'S One', configured: true },
      { id: 'p2', site_code: 'ALN01', name: 'Alaniyawas', district: 'Ajmer', supervisor: 'S Two', configured: true },
      { id: 'p3', site_code: 'ZZZ01', name: 'Aardvark', district: 'Ajmer', supervisor: 'S Three', configured: true }
    ];
    function activity(over) {
      return Object.assign({
        id: 'a' + Math.random().toString(36).slice(2), plant_id: 'p1', equipment: 'Inverter',
        equipment_id: 'INV-01', date: '2026-11-04', status: 'Scheduled', permission: 'None',
        label: 'Scheduled', late: false, blocker: null, checks: ['Check one', 'Check two'],
        checklist: [], submitted_name: null, inspected_on: null,
        can_submit: false, can_review: false, can_request: false, can_grant: false
      }, over || {});
    }
    // Four inverters: one approved, one submitted, one overdue, one locked. Plus one ACCB.
    const PLANT_ACTIVITIES = [
      activity({ id: 'inv1', equipment_id: 'INV-01', date: '2026-11-02', status: 'Approved',
                 label: 'Approved', reviewed_name: 'Head', submitted_name: 'Engineer',
                 inspected_on: '2026-11-02' }),
      activity({ id: 'inv2', equipment_id: 'INV-02', date: '2026-11-04', status: 'Pending approval',
                 label: 'Pending approval', submitted_name: 'Engineer', inspected_on: '2026-11-04',
                 can_review: true }),
      activity({ id: 'inv3', equipment_id: 'INV-03', date: '2026-11-06', label: 'Overdue', late: true,
                 can_submit: true }),
      activity({ id: 'inv4', equipment_id: 'INV-04', date: '2026-11-08', label: 'Locked',
                 blocker: { id: 'inv3', equipment_id: 'INV-03', date: '2026-11-06' }, can_request: true }),
      activity({ id: 'accb1', equipment: 'ACCB', equipment_id: 'ACCB-01', date: '2026-11-10',
                 label: 'Scheduled' })
    ];
    const BODY = {
      month: '2026-11', as_of: '2026-11-25T06:00:00Z', today: '2026-11-25', role: 'O&M Head',
      categories: CATEGORIES, covered: CATEGORIES, plants: PLANTS, legacy: [], legacy_truncated: false
    };
    const urls = [];
    global.Solar91PortalAPI = {
      request: url => {
        urls.push(url);
        const scoped = url.indexOf('site_code=') !== -1;
        return Promise.resolve(Object.assign({}, BODY, {
          plants: scoped ? [PLANTS[0]] : PLANTS,
          activities: scoped ? PLANT_ACTIVITIES
            : PLANT_ACTIVITIES.map(a => ({ id: a.id, plant_id: a.plant_id, equipment: a.equipment,
                equipment_id: a.equipment_id, date: a.date, status: a.status, permission: a.permission,
                label: a.label, late: a.late, blocker: a.blocker }))
        }));
      }
    };
    require('./assets/js/pm-tracking.js');

    function makeHost() {
      const el = { isConnected: true, offsetParent: {}, html: '', handlers: {} };
      Object.defineProperty(el, 'innerHTML', { get: () => el.html, set: v => { el.html = v; } });
      el.addEventListener = (type, fn) => { el.handlers[type] = fn; };
      el.querySelector = sel => (sel === '.s91pm' && el.html.indexOf('s91pm') !== -1 ? {} : null);
      el.querySelectorAll = () => [];
      return el;
    }
    function fire(host, type, attrs) {
      const node = { dataset: attrs, getAttribute: key => attrs[key],
                     closest: sel => (sel === '[data-pmx]' ? node : null) };
      host.handlers[type]({ target: { closest: sel => (sel === '[data-pmx]' ? node : null) },
                            stopPropagation() {} });
    }
    // Only the Monthly activity register, so the page's other panels (Sequence control names
    // the first unresolved unit) cannot be mistaken for an expanded group.
    const register = host => {
      const at = host.html.indexOf('Monthly activity register');
      assert(at !== -1, 'the register is missing');
      return host.html.slice(at, host.html.indexOf('Existing schedule'));
    };
    const tick = () => new Promise(r => setTimeout(r, 0));
    const settle = async () => { for (let i = 0; i < 8; i++) await tick(); };
"""


def _run(script: str) -> None:
    run = subprocess.run(["node", "-e", HARNESS + script], cwd=ROOT,
                         capture_output=True, text=True, timeout=40)
    assert run.returncode == 0, run.stderr or run.stdout


def test_a_plant_on_the_all_plants_dashboard_opens_its_own_calendar_in_the_same_month():
    _run(r"""
      (async () => {
        const host = makeHost();
        Solar91PMTracking.show(host, {});                       // all plants, portfolio view
        await settle();
        assert(host.html.indexOf('Preventive Maintenance') !== -1, 'portfolio did not render');
        assert(host.html.indexOf('s91pm-matrix') !== -1, 'matrix is the default layout');

        // Matrix view: the plant link carries its site code.
        assert(/data-pmx="plant" data-code="ABH01"/.test(host.html), 'matrix plant link missing');
        // Cards view: the same action on every card.
        fire(host, 'click', { pmx: 'layout', layout: 'cards' });
        assert(host.html.indexOf('s91pm-cards') !== -1, 'cards layout did not render');
        assert((host.html.match(/data-pmx="plant"/g) || []).length === 3, 'every card is a plant link');

        // A month other than today's, then open a plant.
        fire(host, 'click', { pmx: 'prev' });
        await settle();
        fire(host, 'click', { pmx: 'plant', code: 'ALN01' });
        const call = navCalls.find(c => c.kind === 'plant-page');
        assert(call, 'no navigation happened');
        assert(call.page === 'pm', 'wrong page: ' + call.page);
        assert(call.code === 'ALN01', 'wrong plant: ' + call.code);
        assert(call.opts.pmCalendar === true, 'the calendar was not opened directly');
        assert(call.opts.pmCalendarMonth === '2026-10', 'the month was not carried: ' + call.opts.pmCalendarMonth);
        assert(call.opts.pmParent === 'overview', 'the way back to all plants was lost');
        assert(scrolls.some(s => s[1] === 0), 'the calendar should open at the top of the page');
      })().then(() => process.exit(0)).catch(e => { console.error(e.message); process.exit(1); });
    """)


def test_portfolio_uses_site_code_order_and_a_selected_date_carries_to_the_plant_calendar():
    _run(r"""
      (async () => {
        const host = makeHost();
        Solar91PMTracking.show(host, {});
        await settle();
        const codes = [...host.html.matchAll(/class="s91pm-plant-link" data-pmx="plant" data-code="([^"]+)"/g)]
          .map(match => match[1]);
        assert(JSON.stringify(codes) === JSON.stringify(['ABH01', 'ALN01', 'ZZZ01']),
          'portfolio rows are not ordered by plant code: ' + JSON.stringify(codes));

        host.handlers.change({ target: { dataset: { pmxFilter: 'selectedDate' }, value: '2026-11-04' } });
        await settle();
        const selectedCodes = [...host.html.matchAll(/class="s91pm-plant-link" data-pmx="plant" data-code="([^"]+)"/g)]
          .map(match => match[1]);
        assert(JSON.stringify(selectedCodes) === JSON.stringify(['ABH01']),
          'the date filter should show only plants with scheduled activity on that date');
        fire(host, 'click', { pmx: 'plant', code: 'ABH01' });
        const call = navCalls.find(c => c.kind === 'plant-page');
        assert(call && call.opts.pmCalendarDate === '2026-11-04',
          'the selected scheduled date was not carried into the plant calendar');
      })().then(() => process.exit(0)).catch(e => { console.error(e.message); process.exit(1); });
    """)


def test_plant_calendar_applies_the_date_carried_from_the_portfolio():
    _run(r"""
      (async () => {
        routeState = { activeView: 'plant-sub', selectedPlant: 'ABH01', selectedSubPage: 'pm', pmCalendarOpen: true };
        const host = makeHost();
        Solar91PMTracking.show(host, { siteCode: 'ABH01', calendar: true, calendarParent: 'overview',
          initialMonth: '2026-11', initialDate: '2026-11-04', parent: 'overview' });
        await settle();
        assert(host.html.includes('<option value="2026-11-04" selected>'),
          'the plant calendar did not select the portfolio scheduled date');
      })().then(() => process.exit(0)).catch(e => { console.error(e.message); process.exit(1); });
    """)


def test_the_calendar_offers_back_to_all_plants_and_restores_the_dashboard_as_it_was():
    _run(r"""
      (async () => {
        const host = makeHost();
        Solar91PMTracking.show(host, {});
        await settle();
        // Narrow the dashboard, switch to cards, and scroll down.
        host.handlers.input({ target: { dataset: { pmxFilter: 'query' }, value: 'Alan', selectionStart: 4 } });
        host.handlers.change({ target: { dataset: { pmxFilter: 'status' }, value: 'Overdue' } });
        fire(host, 'click', { pmx: 'layout', layout: 'cards' });
        global.scrollY = 640;
        fire(host, 'click', { pmx: 'plant', code: 'ALN01' });

        // The plant's calendar: its back button names the page it returns to.
        routeState = { activeView: 'plant-sub', selectedPlant: 'ABH01', selectedSubPage: 'pm', pmCalendarOpen: true };
        const calendar = makeHost();
        Solar91PMTracking.show(calendar, { siteCode: 'ABH01', calendar: true, calendarParent: 'overview',
                                           initialMonth: '2026-11', parent: 'overview' });
        await settle();
        assert(calendar.html.indexOf('Back to all plants') !== -1, 'the Back to all plants button is missing');
        assert(calendar.html.indexOf('s91pm-cal-grid') !== -1, 'the existing calendar component was not reused');
        fire(calendar, 'click', { pmx: 'back-calendar' });
        assert(navCalls.some(c => c.kind === 'close-calendar'), 'back did not close the calendar');

        // Back on the dashboard: same search, same filter, same layout, same scroll position.
        routeState = { activeView: 'view-sub', selectedViewPage: 'pm', pmCalendarOpen: false };
        scrolls.length = 0;
        const again = makeHost();
        Solar91PMTracking.show(again, {});
        await settle();
        assert(again.html.indexOf('value="Alan"') !== -1, 'the search was not restored');
        assert(again.html.indexOf('<option value="Overdue" selected>') !== -1, 'the status filter was not restored');
        assert(again.html.indexOf('data-layout="cards" aria-pressed="true"') !== -1, 'the cards layout was not restored');
        assert(scrolls.some(s => s[1] === 640), 'the scroll position was not restored: ' + JSON.stringify(scrolls));

        // A later, unrelated visit opens clean rather than re-applying old filters.
        const fresh = makeHost();
        Solar91PMTracking.show(fresh, {});
        await settle();
        assert(fresh.html.indexOf('value="Alan"') === -1, 'the one-shot restore leaked into a new visit');
      })().then(() => process.exit(0)).catch(e => { console.error(e.message); process.exit(1); });
    """)


def test_the_register_is_one_row_per_equipment_category_counted_from_the_records():
    _run(r"""
      (async () => {
        routeState = { activeView: 'plant-sub', selectedPlant: 'ABH01', selectedSubPage: 'pm', pmCalendarOpen: false };
        const host = makeHost();
        Solar91PMTracking.show(host, { siteCode: 'ABH01', parent: 'overview' });
        await settle();
        const html = host.html;
        assert(html.indexOf('Monthly activity register') !== -1, 'the register is missing');
        assert(html.indexOf('Equipment-wise summary') !== -1, 'the register is not equipment-wise');

        // Nine category rows, and the columns the register promises.
        const rows = html.match(/data-pmx="expand" data-cat="[^"]+"/g) || [];
        const cats = new Set(rows.map(r => r.match(/data-cat="([^"]+)"/)[1]));
        assert(cats.size === 9, 'expected nine equipment rows, got ' + cats.size);
        ['Inverter', 'ACCB', 'IDT Transformer', 'VCB', '4 Pole + ACDB + Aux. TX',
         'Transmission line', 'GSS visit', 'Earth pit', 'Miscellaneous'].forEach(c => {
          assert(cats.has(c), 'missing equipment row: ' + c);
        });
        ['Approved / Scheduled', 'Completion', 'Pending approval', 'Overdue', 'Locked',
         'Next scheduled', 'Status', 'Details'].forEach(h => {
          assert(html.indexOf('<th>' + h + '</th>') !== -1, 'missing column: ' + h);
        });

        // Counted from the activities themselves: 1 of 4 approved, 1 pending, 1 overdue, 1 locked.
        assert(html.indexOf('>1 / 4</b>') !== -1, 'inverter approved/scheduled count is wrong');
        assert(html.indexOf('<b>25%</b>') !== -1, 'completion percentage is wrong');
        assert(html.indexOf('4 activities') !== -1, 'the inverter row should count four units');
        assert(html.indexOf('No assigned activity') !== -1, 'a category with nothing scheduled should say so');

        // A submitted checklist is NOT counted as completed.
        const inverterRow = html.slice(html.indexOf('data-cat="Inverter"'));
        assert(inverterRow.indexOf('>1 / 4</b>') < inverterRow.indexOf('>0 / 1</b>'),
               'the inverter row must come first');
        assert(html.indexOf('>2 / 4<') === -1, 'a pending submission must not count as approved');

        // Collapsed by default: no unit rows until a row is expanded.
        assert(register(host).indexOf('s91pm-subtable') === -1, 'equipment groups must start collapsed');
        assert(register(host).indexOf('INV-02') === -1, 'individual units must not render until expanded');
        assert((html.match(/>View details</g) || []).length === 9, 'every row offers View details');
      })().then(() => process.exit(0)).catch(e => { console.error(e.message); process.exit(1); });
    """)


def test_expanding_one_equipment_shows_its_units_and_only_that_one():
    _run(r"""
      (async () => {
        routeState = { activeView: 'plant-sub', selectedPlant: 'ABH01', selectedSubPage: 'pm', pmCalendarOpen: false };
        const host = makeHost();
        Solar91PMTracking.show(host, { siteCode: 'ABH01', parent: 'overview' });
        await settle();

        fire(host, 'click', { pmx: 'expand', cat: 'Inverter' });
        let html = register(host);
        assert(html.indexOf('s91pm-subtable') !== -1, 'the expanded group did not render');
        ['INV-01', 'INV-02', 'INV-03', 'INV-04'].forEach(unit => {
          assert(html.indexOf(unit) !== -1, 'missing unit: ' + unit);
        });
        assert(html.indexOf('ACCB-01') === -1, 'expanding one group must not expand the others');
        assert(html.indexOf('>Engineer<') !== -1, 'the engineer who inspected it is shown');
        assert(html.indexOf('Review') !== -1, 'the review action is offered on the submitted unit');
        assert(html.indexOf('Collapse all') !== -1, 'a way to collapse is offered');

        // An activity's action opens that activity in the calendar: the existing checklist UI.
        fire(host, 'click', { pmx: 'event', id: 'inv2' });
        const opened = navCalls.filter(c => c.kind === 'open-calendar').pop();
        assert(opened && opened.id === 'inv2', 'the unit did not open in the calendar');
        assert(opened.month === '2026-11', 'the calendar was opened in the wrong month');

        // Collapsing puts it back.
        fire(host, 'click', { pmx: 'expand', cat: 'Inverter' });
        assert(register(host).indexOf('INV-02') === -1, 'the group did not collapse');
        fire(host, 'click', { pmx: 'expand', cat: 'ACCB' });
        fire(host, 'click', { pmx: 'collapse-all' });
        assert(register(host).indexOf('s91pm-subtable') === -1, 'Collapse all left a group open');
      })().then(() => process.exit(0)).catch(e => { console.error(e.message); process.exit(1); });
    """)


# ── routing and styling, read from the source ───────────────────────────────


def test_navigation_opens_the_calendar_without_a_second_page_or_a_reload():
    navigation = NAVIGATION.read_text(encoding="utf-8")

    # One PM module for both screens (the existing calendar component is reused).
    assert 'if (pageId === "pm") return ["pm-tracking"];' in navigation
    assert "Solar91PMTracking.show" in navigation
    # The plant route can open straight on the calendar, with its month and activity.
    assert 'var openCalendar = navState.selectedSubPage === "pm" && !!(options && options.pmCalendar);' in navigation
    assert "options.pmCalendarMonth" in navigation and "options.pmCalendarEventId" in navigation
    assert "options.pmCalendarDate" in navigation
    assert "initialDate: navState.pmCalendarOpen ? navState.pmCalendarDate : null" in navigation
    assert "calendarParent: navState.pmCalendarParent," in navigation
    # Which page Back returns to travels with the history entry.
    assert "pmCalendarParent: navState.pmCalendarParent" in navigation
    assert 'navState.pmCalendarParent = snapshot.pmCalendarParent === "overview" ? "overview" : "plant";' in navigation
    # Back pops the pushed entry when there is one, and otherwise closes by state.
    assert "if (pmCalendarPushed) {" in navigation
    assert 'if (navState.pmCalendarParent === "overview" && !restrictedPages()) {' in navigation
    # Role guards are untouched: a role without the PM page cannot be routed to its calendar.
    assert "enforceRolePages" in navigation
    assert "function isPlantPageAllowed(pageId)" in navigation


def test_the_individual_plant_pm_page_is_still_reachable_from_the_plants_tab():
    navigation = NAVIGATION.read_text(encoding="utf-8")
    tracking = TRACKING.read_text(encoding="utf-8")

    # The Plants tab opens the plant's PM page itself: no pmCalendar option, so no calendar.
    assert '{ id: "pm",              label: "Preventive Maintenance" }' in navigation
    assert "navState.pmCalendarOpen = openCalendar;" in navigation
    # That page still carries its own calendar button and its tracker sections.
    assert 'btn("Open PM calendar →","calendar","",true)' in tracking
    assert "Equipment-wise progress" in tracking and "Sequence control" in tracking


def test_the_register_keeps_the_filters_and_the_portals_own_design():
    tracking = TRACKING.read_text(encoding="utf-8")
    css = CSS.read_text(encoding="utf-8")

    register = tracking[tracking.index("function registerPanel("):tracking.index("function rowTable(")]
    assert "filters(s,false)" in register, "search, equipment, status and date filters are kept"
    assert "legend()" in register
    assert "stats(all)" in register, "the counts come from the plant's own activity records"
    assert "s.open.has(c)" in register, "each group's state is its own"
    # Sticky heading, the matrix's gradient tones, compact progress bars, no nested scroller.
    assert ".s91pm-reg thead th{position:sticky;top:0" in css
    assert ".s91pm-reg .s91pm-reg-row{cursor:pointer;background:linear-gradient(" in css
    assert "border-left:3px solid var(--pm-edge" in css
    assert ".s91pm-mini{display:flex" in css
    units = tracking[tracking.index("function unitRows("):tracking.index("/**\n   * Monthly activity register")]
    assert "s91pm-scroll" not in units, "the expanded units must not add a second scrolling box"
    # Phones and tablets: the register's own narrow rules, and the shared breakpoints.
    assert "@media(max-width:760px){.s91pm-reg th:first-child" in css


def test_the_calendar_stays_in_frame_while_a_long_checklist_is_read():
    """A 32-check sheet must scroll inside its own box, not push the calendar off the page."""
    css = CSS.read_text(encoding="utf-8")
    tracking = TRACKING.read_text(encoding="utf-8")

    # The preview list and the recorded results are boxes with their own scrollbar.
    assert ".s91pm-check-preview,.s91pm-results{max-height:290px;overflow-y:auto" in css
    assert 'class="s91pm-check-preview"' in tracking
    # On a desktop the side panel holds its place beside the calendar and scrolls internally.
    sticky = css[css.index("@media(min-width:951px){"):]
    assert ".s91pm-cal-layout>.s91pm-detail{position:sticky" in sticky
    assert "max-height:calc(100vh - 34px);overflow-y:auto" in sticky
    # And the form itself is a dialog with its own scrolling body, not part of the column.
    assert ".s91pm-modal{position:fixed" in css
    assert ".s91pm-modal-body{min-height:0;flex:1 1 auto;overflow-y:auto" in css
    assert ".s91pm-modal-foot{flex:none" in css, "the submit button must stay in view"


def test_approved_is_the_only_completion_the_register_counts():
    tracking = TRACKING.read_text(encoding="utf-8")

    assert 'approved:count(r,a=>a.status==="Approved")' in tracking
    assert 'pending:count(r,a=>a.status==="Pending approval")' in tracking
    assert "approved completion only" in tracking
    status = tracking[tracking.index("function catStatus("):tracking.index("/** The activity this equipment")]
    assert 'if(n.approved===n.total)return "Completed";' in status
    assert 'if(n.late)return "Overdue";' in status
    assert 'if(n.pending)return "Pending approval";' in status


def test_no_walkthrough_is_offered_and_the_preview_form_still_cannot_record_an_entry():
    """The read-only walkthrough is gone from the panel; opening it anyway still saves nothing.

    "Open checklist (preview)" was removed on request. The checks of an unrecorded activity are
    still listed in the detail panel, so nothing is hidden. Preview mode itself is kept and still
    tested here: it is the safety net behind the Record PM button, and a form that could quietly
    save would be far worse than one nobody can reach.
    """
    _run(r"""
      (async () => {
        routeState = { activeView: 'plant-sub', selectedPlant: 'ABH01', selectedSubPage: 'pm', pmCalendarOpen: true };
        const host = makeHost();
        Solar91PMTracking.show(host, { siteCode: 'ABH01', calendar: true, calendarParent: 'overview',
                                       initialMonth: '2026-11', parent: 'overview' });
        await settle();

        // INV-04 is locked behind an earlier activity: this user may not record it, and is no
        // longer offered a walkthrough of it either. Its checks are still named on the panel.
        fire(host, 'click', { pmx: 'select', id: 'inv4' });
        assert(host.html.indexOf('Open checklist (preview)') === -1, 'the preview button is still offered');
        assert(host.html.indexOf('s91pm-check-preview') !== -1, 'the checks are no longer listed at all');

        fire(host, 'click', { pmx: 'record', id: 'inv4' });
        const html = host.html;
        // It opens as its own box over the page, not as a column that stretches it.
        assert(html.indexOf('s91pm-modal-card') !== -1, 'the checklist did not open in a dialog box');
        assert(html.indexOf('s91pm-modal-body') !== -1, 'the dialog has no scrolling body');
        assert(html.indexOf('s91pm-cal-grid') !== -1, 'the page behind the dialog is gone');
        const aside = html.slice(html.indexOf('s91pm-detail'), html.indexOf('s91pm-modal'));
        assert(aside.indexOf('data-pmx-submit-form') === -1, 'the form is still inline in the detail panel');
        assert(html.indexOf('data-pmx-preview') !== -1, 'the form did not open in preview mode');
        assert(html.indexOf('Preview only') !== -1, 'the form does not say that nothing is saved');
        // A preview does not render a submit button at all, which is stronger than rendering a
        // disabled one. Scoped to the checklist form, because the Raise-issues form on the page
        // behind it legitimately has its own submit button.
        const previewForm = html.slice(html.indexOf('data-pmx-submit-form'));
        assert(previewForm.slice(0, previewForm.indexOf('</form>')).indexOf('type="submit"') === -1,
          'a preview must not offer a submit button at all');
        assert(html.indexOf('Check one') !== -1, 'the real checklist items are shown');
        assert(html.indexOf('Close preview') !== -1, 'there is no way out of the preview');

        // Even if the disabled button is bypassed, nothing is sent.
        const before = urls.length;
        host.handlers.submit({
          preventDefault() {},
          target: { matches: sel => sel === '[data-pmx-submit-form],[data-pmx-submit-form]' ||
                                    sel === '[data-pmx-action-form],[data-pmx-submit-form]' ||
                                    sel === '[data-pmx-submit-form]',
                    querySelector: () => null, querySelectorAll: () => [] }
        });
        await settle();
        assert(urls.length === before, 'a preview must never reach the API');

        // A click inside the box must not close it; the backdrop must.
        fire(host, 'click', { pmx: 'dialog' });
        assert(host.html.indexOf('s91pm-modal-card') !== -1, 'a click inside the box closed it');
        fire(host, 'click', { pmx: 'cancel-record' });
        assert(host.html.indexOf('s91pm-modal-card') === -1, 'the box did not close');

        // The one the user may record still offers the real button.
        fire(host, 'click', { pmx: 'select', id: 'inv3' });
        assert(host.html.indexOf('s91pm-primary" data-pmx="record"') !== -1, 'the real Record PM button is gone');
      })().then(() => process.exit(0)).catch(e => { console.error(e.message); process.exit(1); });
    """)


def test_portfolio_date_and_compliance_controls_request_filtered_data_and_clear():
    _run(r"""
      (async () => {
        const daily = ['INV 1', 'INV 2'].map((id, i) => ({
          id: 'dec' + i, plant_id: 'p1', equipment: 'Inverter', equipment_id: id,
          date: '2026-12-01', status: 'Scheduled', permission: 'None',
          label: 'Scheduled', late: false, blocker: null
        }));
        Solar91PortalAPI.request = url => {
          urls.push(url);
          const base = Object.assign({}, BODY, { month: '2026-12', legacy: [], legacy_truncated: false });
          if (url.indexOf('date=2026-12-01') !== -1 && url.indexOf('compliance=behind') === -1) {
            return Promise.resolve(Object.assign(base, { plants: [PLANTS[0]], activities: daily }));
          }
          if (url.indexOf('date=') !== -1 || url.indexOf('compliance=behind') !== -1) {
            return Promise.resolve(Object.assign(base, { plants: [], activities: [] }));
          }
          return Promise.resolve(Object.assign(base, { plants: PLANTS, activities: [] }));
        };
        const host = makeHost();
        Solar91PMTracking.show(host, {});
        await settle();

        host.handlers.change({ target: { dataset: { pmxFilter: 'month' }, value: '2026-12' } });
        await settle();
        const beforeInvalid = urls.length;
        host.handlers.change({ target: { dataset: { pmxFilter: 'selectedDate' }, value: '2026-11-30' } });
        await settle();
        assert(urls.length === beforeInvalid, 'out-of-period date triggered a request');
        host.handlers.change({ target: { dataset: { pmxFilter: 'selectedDate' }, value: '2026-12-01' } });
        await settle();
        assert(urls[urls.length - 1].indexOf('month=2026-12') !== -1, 'selected period not retained');
        assert(urls[urls.length - 1].indexOf('date=2026-12-01') !== -1, 'the selected date was not sent to the API');
        assert(host.html.indexOf('value="2026-12"') !== -1, 'the selected period was not retained');
        // The matrix draws compact cells: the selected day's work reads as a count and status
        // dots, and the equipment IDs themselves are one click away in the equipment detail.
        // (The inline s91pm-day-units list belongs to the non-compact cell.)
        const invCell = host.html.slice(host.html.indexOf('data-cat="Inverter"'));
        const invBody = invCell.slice(0, invCell.indexOf('</td>'));
        assert(invBody.indexOf('0/2') !== -1, 'the selected day two activities are not counted');
        assert(invBody.indexOf('2 Scheduled') !== -1, 'the selected day statuses are not shown');
        assert(host.html.indexOf('Clear date') !== -1, 'there is no one-click way back to the full month');

        host.handlers.change({ target: { dataset: { pmxFilter: 'compliance' }, value: 'behind' } });
        await settle();
        const combinedUrl = urls[urls.length - 1];
        assert(combinedUrl.indexOf('date=2026-12-01') !== -1 && combinedUrl.indexOf('compliance=behind') !== -1,
               'date and compliance were not sent together');
        assert(host.html.indexOf('No plants have work scheduled') !== -1, 'the combined empty state is unclear');
        assert(host.html.indexOf('s91pm-matrix') === -1, 'an empty grid is rendered when no plants match');

        fire(host, 'click', { pmx: 'clear' });
        await settle();
        const clearedUrl = urls[urls.length - 1];
        assert(clearedUrl.indexOf('date=') === -1 && clearedUrl.indexOf('compliance=') === -1,
               'Clear filters did not remove the date and compliance parameters');
        assert(host.html.indexOf('data-pmx-filter="selectedDate" value=""') !== -1, 'the date control was not cleared');
        assert(host.html.indexOf('<option value="behind" selected>') === -1, 'the compliance control was not cleared');
      })().then(() => process.exit(0)).catch(e => { console.error(e.message); process.exit(1); });
    """)


def test_manage_schedule_is_portfolio_only_and_restricted_to_schedule_managers():
    _run(r"""
      (async () => {
        let dialogs = 0;
        const createElement = document.createElement;
        document.createElement = tag => {
          if (tag === 'dialog') dialogs++;
          return createElement(tag);
        };
        for (const role of ['O&M Head', 'Assignee', 'Site Engineer', 'Technician']) {
          BODY.role = role;
          docHandlers['portal:data-invalidated']();
          const allowed = ['O&M Head', 'Assignee'].includes(role);
          for (const page of ['portfolio', 'plant', 'calendar']) {
            const portfolio = page === 'portfolio';
            routeState = portfolio
              ? {activeView: 'view-sub', selectedViewPage: 'pm', pmCalendarOpen: false}
              : {activeView: 'plant-sub', selectedPlant: 'ABH01', selectedSubPage: 'pm',
                 pmCalendarOpen: page === 'calendar'};
            const host = makeHost();
            Solar91PMTracking.show(host, portfolio ? {} : {siteCode: 'ABH01', calendar: page === 'calendar'});
            await settle();
            const show = portfolio && allowed;
            const count = (host.html.match(/data-pmx="schedule-editor"/g) || []).length;
            assert(count === Number(show), role + ' / ' + page + ': incorrect schedule action visibility');
            if (!show) {
              const requests = urls.length;
              const previousDialogs = dialogs;
              fire(host, 'click', {pmx: 'schedule-editor'});
              await settle();
              assert(dialogs === previousDialogs && urls.length === requests,
                role + ' / ' + page + ': hidden action opened the editor');
            }
            if (page === 'plant') assert(host.html.includes('Open PM calendar'), 'calendar navigation removed');
            if (page === 'calendar') assert(host.html.includes('s91pm-cal-grid'), 'calendar removed');
          }
        }
      })().then(() => process.exit(0)).catch(e => { console.error(e.message); process.exit(1); });
    """)
