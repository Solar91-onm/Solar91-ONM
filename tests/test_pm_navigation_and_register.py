"""The PM dashboard opens a plant's calendar directly, and plant tracker panels stay focused.

Driven through the real module in Node against a minimal DOM, the way the other frontend
behaviour in this suite is tested:

  All plants (Matrix or Cards) -> a plant -> THAT plant's PM calendar, same month, with
  "Back to all plants"; coming back restores the search, filters, layout and scroll position.

The Plants-tab tracker keeps its progress and sequence panels and omits the activity register and
existing schedule/work-order panels.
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
      setPMPlantView: view => { navCalls.push({ kind: 'pm-plant-view', view }); },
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
      currentUser: () => ({ role: BODY.role }),
      request: url => {
        urls.push(url);
        const scoped = url.indexOf('site_code=') !== -1;
        const assignedOnly = url.indexOf('assigned_plants=true') !== -1;
        const selectedPlants = scoped || assignedOnly ? [PLANTS[0]] : PLANTS;
        return Promise.resolve(Object.assign({}, BODY, {
          role: BODY.role,
          plants: selectedPlants,
          activities: scoped ? PLANT_ACTIVITIES
            : assignedOnly ? PLANT_ACTIVITIES.filter(a => a.plant_id === PLANTS[0].id)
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


def test_portfolio_kpi_cards_filter_the_plant_register():
    _run(r"""
      (async () => {
        const host = makeHost();
        Solar91PMTracking.show(host, {});
        await settle();
        assert((host.html.match(/<button class="s91pm-kpi/g) || []).length === 6,
          'all portfolio KPI cards should be keyboard-accessible buttons');
        assert(host.html.includes('data-filter="Pending approval" aria-pressed="false"'),
          'pending approval card is missing its filter');

        fire(host, 'click', { pmx: 'kpi-filter', filter: 'Pending approval' });
        assert(host.html.includes('data-filter="Pending approval" aria-pressed="true"'),
          'selected KPI card is not shown as active');
        assert(host.html.includes('<option value="Pending approval" selected>Pending approval</option>'),
          'the status filter did not follow the KPI selection');
        let visiblePlants = [...host.html.matchAll(/class="s91pm-plant-link" data-pmx="plant" data-code="([^"]+)"/g)]
          .map(match => match[1]);
        assert(JSON.stringify(visiblePlants) === JSON.stringify(['ABH01']),
          'pending approval should filter the plant register to matching activities');

        fire(host, 'click', { pmx: 'kpi-filter', filter: 'Pending approval' });
        visiblePlants = [...host.html.matchAll(/class="s91pm-plant-link" data-pmx="plant" data-code="([^"]+)"/g)]
          .map(match => match[1]);
        assert(visiblePlants.length === 3, 'clicking the active KPI should clear its filter');

        fire(host, 'click', { pmx: 'kpi-filter', filter: 'scheduled' });
        visiblePlants = [...host.html.matchAll(/class="s91pm-plant-link" data-pmx="plant" data-code="([^"]+)"/g)]
          .map(match => match[1]);
        assert(JSON.stringify(visiblePlants) === JSON.stringify(['ABH01']),
          'scheduled activities should show only plants with assigned activities');
      })().then(() => process.exit(0)).catch(e => { console.error(e.message); process.exit(1); });
    """)


def test_assignee_pm_scope_switch_updates_server_scope_and_calendar_state():
    _run(r"""
      (async () => {
        BODY.role = 'Assignee';
        const host = makeHost();
        Solar91PMTracking.show(host, {});
        await settle();
        assert(host.html.includes('data-pmx-filter="pmPlantView"'), 'Assignee PM view selector is missing');
        assert(host.html.includes('<option value="mine" selected>My PM Plants</option>'),
          'Assignee should default to My PM Plants');
        assert(urls[0].includes('assigned_plants=true'), 'My PM Plants was not requested from the server');
        let visibleCodes = [...host.html.matchAll(/class="s91pm-plant-link" data-pmx="plant" data-code="([^"]+)"/g)]
          .map(match => match[1]);
        assert(JSON.stringify(visibleCodes) === JSON.stringify(['ABH01']),
          'My PM Plants should contain only the server-assigned plant');

        host.handlers.change({ target: {
          dataset: { pmxFilter: 'pmPlantView' }, value: 'all'
        } });
        await settle();
        assert(urls[urls.length - 1].indexOf('assigned_plants=true') === -1,
          'All PM Plants must use the existing full authorized scope');
        visibleCodes = [...host.html.matchAll(/class="s91pm-plant-link" data-pmx="plant" data-code="([^"]+)"/g)]
          .map(match => match[1]);
        assert(JSON.stringify(visibleCodes) === JSON.stringify(['ABH01', 'ALN01', 'ZZZ01']),
          'All PM Plants did not restore the full authorized plant list');
        assert(navCalls.some(call => call.kind === 'pm-plant-view' && call.view === 'all'),
          'the selected view was not preserved for PM calendar navigation');

        routeState = { activeView: 'view-sub', selectedViewPage: 'pm', pmCalendarOpen: true };
        const calendarHost = makeHost();
        Solar91PMTracking.show(calendarHost, {
          calendar: true, pmPlantView: 'mine', initialMonth: '2026-10'
        });
        await settle();
        assert(urls[urls.length - 1].includes('assigned_plants=true'),
          'PM calendar did not keep the My PM Plants scope');
      })().then(() => process.exit(0)).catch(e => { console.error(e.message); process.exit(1); });
    """)


def test_pm_tracking_uses_server_assignee_role_when_client_identity_is_unavailable():
    _run(r"""
      (async () => {
        BODY.role = 'Assignee';
        Solar91PortalAPI.currentUser = undefined;
        const host = makeHost();
        Solar91PMTracking.show(host, {});
        await settle();
        assert(urls.some(url => url.includes('assigned_plants=true')),
          'server-confirmed Assignee did not retry with PM responsibility scope');
        const visibleCodes = [...host.html.matchAll(/class="s91pm-plant-link" data-pmx="plant" data-code="([^"]+)"/g)]
          .map(match => match[1]);
        assert(JSON.stringify(visibleCodes) === JSON.stringify(['ABH01']),
          'the final server response was not scoped to the PM Assignee');
      })().then(() => process.exit(0)).catch(e => { console.error(e.message); process.exit(1); });
    """)


def test_portfolio_matrix_uses_progress_cells_and_overall_status_column():
    _run(r"""
      (async () => {
        const host = makeHost();
        Solar91PMTracking.show(host, {});
        await settle();
        assert(host.html.includes('<th>PM Progress</th>'), 'PM progress column is missing');
        assert(host.html.includes('class="s91pm-matrix-category"'), 'equipment headers are not grouped');
        assert(host.html.includes('class="s91pm-matrix-progress-track"'), 'plant completion bar is missing');
        assert(host.html.includes('class="s91pm-matrix-cell-count"'), 'equipment completion counts are missing');
        assert(host.html.includes('class="s91pm-matrix-cell-state"'), 'equipment status lines are missing');
        assert(host.html.includes('Overall Status'), 'overall status column is missing');
        assert(host.html.includes('aria-label="Plant maintenance matrix, scroll for more columns"'),
          'the matrix scroll region lost its accessible label');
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


def test_plant_tracker_omits_the_two_panels_for_each_plant():
    _run(r"""
      (async () => {
        for (const plant of PLANTS) {
          routeState = { activeView: 'plant-sub', selectedPlant: plant.site_code,
                         selectedSubPage: 'pm', pmCalendarOpen: false };
          Solar91PortalAPI.request = () => Promise.resolve(Object.assign({}, BODY, {
            plants: [plant],
            activities: PLANT_ACTIVITIES.map(a => Object.assign({}, a, { plant_id: plant.id }))
          }));
          const host = makeHost();
          Solar91PMTracking.show(host, { siteCode: plant.site_code, parent: 'overview' });
          await settle();
          assert(host.html.indexOf('Monthly activity register') === -1,
                 plant.site_code + ' still shows the monthly activity register');
          assert(host.html.indexOf('Existing schedule & work orders') === -1,
                 plant.site_code + ' still shows the existing schedule/work-orders panel');
          assert(host.html.indexOf('Equipment-wise progress') !== -1,
                 plant.site_code + ' lost equipment progress');
          assert(host.html.indexOf('Sequence control') !== -1,
                 plant.site_code + ' lost sequence control');
        }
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


def test_the_calendar_stays_in_frame_while_a_long_checklist_is_read():
    """Recorded results and the form stay contained without a checklist preview in the detail panel."""
    css = CSS.read_text(encoding="utf-8")
    tracking = TRACKING.read_text(encoding="utf-8")

    # Recorded results remain boxed; unrecorded checkpoints are no longer listed in the detail panel.
    assert ".s91pm-results{max-height:290px;overflow-y:auto" in css
    assert "s91pm-check-preview" not in tracking
    # On a desktop the side panel holds its place beside the calendar and scrolls internally.
    sticky = css[css.index("@media(min-width:951px){"):]
    assert ".s91pm-cal-layout>.s91pm-detail{position:sticky" in sticky
    assert "max-height:calc(100vh - 34px);overflow-y:auto" in sticky
    # And the form itself is a dialog with its own scrolling body, not part of the column.
    assert ".s91pm-modal{position:fixed" in css
    assert ".s91pm-modal-body{min-height:0;flex:1 1 auto;overflow-y:auto" in css
    assert ".s91pm-modal-foot{flex:none" in css, "the submit button must stay in view"


def test_approved_activities_alone_determine_plant_progress():
    tracking = TRACKING.read_text(encoding="utf-8")

    assert 'approved:count(r,a=>a.status==="Approved")' in tracking
    assert 'pending:count(r,a=>a.status==="Pending approval")' in tracking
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

        // INV-04 is locked behind an earlier activity: no checklist preview is shown in its detail.
        fire(host, 'click', { pmx: 'select', id: 'inv4' });
        assert(host.html.indexOf('Open checklist (preview)') === -1, 'the preview button is still offered');
        const detailStart = host.html.indexOf('s91pm-detail');
        const detailEnd = host.html.indexOf('</aside>', detailStart);
        const detail = host.html.slice(detailStart, detailEnd);
        assert(detail.indexOf('Monthly checklist') === -1, 'the checklist panel is still shown');
        assert(detail.indexOf('Check one') === -1, 'unrecorded checks are still listed in the detail');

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
        assert(html.indexOf('Check one') !== -1, 'the read-only form preview lost its checklist');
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
        // The matrix keeps the count and selected-day status visible; equipment IDs remain
        // available from the clickable equipment detail.
        const invCell = host.html.slice(host.html.indexOf('data-cat="Inverter"'));
        const invBody = invCell.slice(0, invCell.indexOf('</td>'));
        // The restyled matrix cell writes the count tight ("0/2"), not spaced; the spaced form
        // is the PM Progress column's (matrixProgress). See test_pm_matrix_cell_style.py.
        assert(invBody.indexOf('0/2') !== -1, 'the selected day two activities are not counted');
        // The status line under the count now names a number too ("2 pending", not bare
        // "Pending"), so an operator reads how much work it is without the tooltip.
        assert(invBody.indexOf('>2 pending</span>') !== -1, 'the selected day status is not shown');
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
        // Every role the portal actually issues, plus an unknown one. Managing the schedule is
        // for an O&M Head or an Assignee and nobody else -- on the portfolio tool and equally on
        // a plant's own calendar, which is only another way into the same editor.
        for (const role of ['O&M Head', 'Assignee', 'Administration', 'Supervisor',
                            'Site Engineer', 'Viewer', 'Technician']) {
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
            // Additive: the action is also available on a plant's own PM calendar (that plant
            // only, pre-selected), not just the portfolio-wide tool below -- but not on that
            // plant's plain, non-calendar PM page.
            const show = allowed && (portfolio || page === 'calendar');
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
