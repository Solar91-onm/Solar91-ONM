"""What a PM portfolio matrix cell says, and what it keeps saying after being restyled.

Driven through the real module in Node against a minimal DOM, like the other PM frontend tests.
The cell now reads as a glyph plus "approved/total" over a status line that carries its own
count ("2 overdue", not just "Overdue"), and a category with nothing assigned is a real hatched
cell instead of a bare dash. What this guards: all six states survive with their tones, the
tooltip, the accessible sentence (percentage included) and the click attributes are untouched,
the percentage and progress bar are gone from the cell but not from the PM Progress column, and
the Cards layout is left exactly as it was.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

HARNESS = r"""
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
    global.document = { addEventListener: () => {}, visibilityState: 'visible',
                        createElement: () => ({ click() {}, setAttribute() {} }),
                        activeElement: null, contains: () => false };
    global.addEventListener = () => {};
    global.scrollTo = () => {};
    global.scrollY = 0;
    global.matchMedia = () => ({ matches: false });
    global.Solar91PortalNav = { getState: () => ({ activeView: 'view-sub', selectedViewPage: 'pm' }),
      selectPlantPage: () => {}, selectView: () => {}, openPMCalendar: () => {},
      closePMCalendar: () => {} };

    // One plant, one equipment category per state, so every cell on the row is a different
    // state: Complete, Overdue, Returned, Awaiting review, Locked, Pending, Not scheduled.
    // The real equipment names, as app/pmplan/tracking.py :: CHECKLISTS and pm-tracking.js's own
    // `short`/`shortCode` maps spell them. They were invented names here, which silently stopped
    // matching when the PM plan split "4 Pole + ACDB + Aux" and "GSS" into separate columns.
    const CATEGORIES = ['Inverter', 'ACCB', 'IDT Transformer', 'VCB',
                        '4 Pole + ACDB', 'Transmission line', 'GSS Switchyard'];
    const PLANTS = [{ id: 'p1', site_code: 'ABH01', name: 'Abhaneri', district: 'Dausa',
                      configured: true, last_pm_at: '2026-11-20T06:00:00Z' }];
    let seq = 0;
    function activity(equipment, over) {
      seq += 1;
      return Object.assign({ id: 'a' + seq, plant_id: 'p1', equipment: equipment,
        equipment_id: 'U-0' + seq, date: '2026-11-04', status: 'Scheduled', permission: 'None',
        label: 'Scheduled', late: false, blocker: null }, over || {});
    }
    const ACTIVITIES = [
      activity('Inverter', { status: 'Approved', label: 'Approved' }),
      activity('Inverter', { status: 'Approved', label: 'Approved' }),
      activity('ACCB', { status: 'Approved', label: 'Approved' }),
      activity('ACCB', { label: 'Overdue', late: true }),
      activity('IDT Transformer', { status: 'Returned', label: 'Returned' }),
      activity('VCB', { status: 'Pending approval', label: 'Pending approval' }),
      activity('4 Pole + ACDB', { label: 'Locked',
        blocker: { id: 'x', equipment_id: 'U-99', date: '2026-11-02' } }),
      activity('Transmission line', {}),
      activity('Transmission line', {})
      // 'GSS Switchyard' deliberately has nothing assigned.
    ];
    const BODY = {
      month: '2026-11', as_of: '2026-11-25T06:00:00Z', today: '2026-11-25', role: 'O&M Head',
      categories: CATEGORIES, covered: CATEGORIES, plants: PLANTS, activities: ACTIVITIES,
      legacy: [], legacy_truncated: false
    };
    global.Solar91PortalAPI = { request: () => Promise.resolve(JSON.parse(JSON.stringify(BODY))) };
    require('./assets/js/pm-tracking.js');

    function makeHost() {
      const el = { isConnected: true, offsetParent: {}, html: '', handlers: {} };
      Object.defineProperty(el, 'innerHTML', { get: () => el.html, set: v => { el.html = v; } });
      el.addEventListener = (type, fn) => { el.handlers[type] = fn; };
      el.querySelector = sel => (sel === '.s91pm' && el.html.indexOf('s91pm') !== -1 ? {} : null);
      el.querySelectorAll = () => [];
      return el;
    }
    function click(host, attrs) {
      const node = { dataset: attrs, getAttribute: key => attrs[key],
                     closest: sel => (sel === '[data-pmx]' ? node : null) };
      host.handlers.click({ target: { closest: sel => (sel === '[data-pmx]' ? node : null) },
                            stopPropagation() {} });
    }
    // Every equipment cell on the matrix, as its own chunk of HTML.
    function cells(host) {
      return (host.html.match(/<button[^>]*s91pm-matrix-cell[\s\S]*?<\/button>/g) || []);
    }
    function cellFor(host, cat) {
      return cells(host).find(c => c.indexOf('data-cat="' + cat.replace(/&/g, '&amp;') + '"') !== -1) || '';
    }
    const tick = () => new Promise(r => setTimeout(r, 0));
    const settle = async () => { for (let i = 0; i < 8; i++) await tick(); };
"""


def _run(script: str) -> None:
    run = subprocess.run(["node", "-e", HARNESS + script], cwd=ROOT,
                         capture_output=True, text=True, timeout=40)
    assert run.returncode == 0, run.stderr or run.stdout


def test_every_cell_state_keeps_its_tone_and_now_counts_its_own_work():
    _run(r"""
      (async () => {
        const host = makeHost();
        Solar91PMTracking.show(host, {});
        await settle();

        const expected = [
          ['Inverter', 'green', 'Complete', '2/2'],
          ['ACCB', 'red', '1 overdue', '1/2'],
          ['IDT Transformer', 'orange', '1 returned', '0/1'],
          ['VCB', 'amber', '1 approval', '0/1'],
          ['4 Pole + ACDB', 'purple', '1 locked', '0/1'],
          ['Transmission line', 'blue', '2 pending', '0/2']
        ];
        for (const [cat, tone, line, count] of expected) {
          const cell = cellFor(host, cat);
          assert(cell, 'no cell for ' + cat);
          assert(cell.indexOf('s91pm-cell-' + tone) !== -1, cat + ' lost its ' + tone + ' tone');
          assert(cell.indexOf('<span class="s91pm-matrix-cell-state">' + line + '</span>') !== -1,
                 cat + ' status line is not "' + line + '": ' + cell);
          assert(cell.indexOf('<strong>' + count + '</strong>') !== -1,
                 cat + ' does not show ' + count + ': ' + cell);
          assert(cell.indexOf('class="s91pm-cell-glyph"') !== -1, cat + ' has no status glyph');
        }
      })().then(() => process.exit(0)).catch(e => { console.error(e.message); process.exit(1); });
    """)


def test_the_cell_keeps_its_tooltip_sentence_and_click_attributes():
    _run(r"""
      (async () => {
        const host = makeHost();
        Solar91PMTracking.show(host, {});
        await settle();

        const inverter = cellFor(host, 'Inverter');
        // The accessible sentence still carries the percentage the cell no longer prints.
        assert(inverter.indexOf('aria-label="Inverter at Abhaneri: 2 of 2 approved, 100%, Done"') !== -1,
               'the accessible sentence changed: ' + inverter);
        assert(inverter.indexOf('title="2 Approved"') !== -1, 'the tooltip description changed: ' + inverter);
        assert(inverter.indexOf('data-pmx="equipment-detail"') !== -1, 'the drill-down action is gone');
        assert(inverter.indexOf('data-code="ABH01"') !== -1, 'the plant code is gone');
        assert(inverter.indexOf('data-status="Approved"') !== -1, 'the status this cell filters by is gone');

        const accb = cellFor(host, 'ACCB');
        assert(accb.indexOf('title="1 Approved · 1 Overdue · 1 past due (may overlap)"') !== -1,
               'the overdue tooltip changed: ' + accb);
        assert(accb.indexOf('data-status="Overdue"') !== -1, 'overdue cells no longer filter by Overdue');

        // Clicking a cell still drills into that equipment, as before.
        click(host, { pmx: 'equipment-detail', code: 'ABH01', cat: 'Inverter' });
        assert(host.html.indexOf('s91pm-matrix-detail') !== -1, 'the equipment drill-down stopped opening');
      })().then(() => process.exit(0)).catch(e => { console.error(e.message); process.exit(1); });
    """)


def test_a_category_with_nothing_assigned_is_a_cell_of_its_own():
    _run(r"""
      (async () => {
        const host = makeHost();
        Solar91PMTracking.show(host, {});
        await settle();

        const gss = cellFor(host, 'GSS Switchyard');
        assert(gss, 'the empty category has no cell at all');
        assert(gss.indexOf('s91pm-matrix-cell-empty') !== -1, 'the empty cell is not styled as one');
        assert(gss.indexOf('s91pm-cell-neutral') !== -1, 'the empty cell lost its neutral tone');
        assert(gss.indexOf('>Not scheduled</span>') !== -1, 'the empty cell does not say what it is');
        assert(gss.indexOf('title="Not planned"') !== -1, 'the empty cell tooltip changed: ' + gss);
        // No status to filter the board down to, exactly as before the restyle.
        assert(gss.indexOf('data-status=') === -1, 'the empty cell should carry no status filter');
        assert(gss.indexOf('data-cat="GSS Switchyard"') !== -1, 'the empty cell lost its category');
      })().then(() => process.exit(0)).catch(e => { console.error(e.message); process.exit(1); });
    """)


def test_the_percentage_and_bar_leave_the_cell_but_not_the_progress_column():
    _run(r"""
      (async () => {
        const host = makeHost();
        Solar91PMTracking.show(host, {});
        await settle();

        assert(host.html.indexOf('s91pm-matrix-cell-track') === -1,
               'the in-cell progress bar is still rendered');
        for (const cell of cells(host)) {
          assert(!/>\d+%</.test(cell), 'a cell still prints a percentage: ' + cell);
        }
        // The PM Progress column keeps both.
        assert(host.html.indexOf('class="s91pm-matrix-progress-track"') !== -1,
               'the plant progress bar is gone');
        assert(/<b>\d+%<\/b>/.test(host.html), 'the plant progress percentage is gone');
      })().then(() => process.exit(0)).catch(e => { console.error(e.message); process.exit(1); });
    """)


def test_equipment_headers_carry_a_short_code_under_the_name():
    """Every matrix column shows its shortened name with its code beneath.

    The pairs are read from the module's own `short` and `shortCode` maps rather than restated
    here: the PM plan's equipment list changes (this release split "4 Pole + ACDB + Aux" into
    "4 Pole + ACDB" and "Aux. Transformer", and "GSS" into two columns), and a second hardcoded
    copy of the names turns that into a failure of this test instead of a check on the header.
    """
    _run(r"""
      (async () => {
        const fs = require('fs');
        const source = fs.readFileSync('assets/js/pm-tracking.js', 'utf8');
        function map(name) {
          const m = source.match(new RegExp('const ' + name + '\\s*=\\s*(\\{.*?\\});'));
          assert(m, name + ' map not found in pm-tracking.js');
          return JSON.parse(m[1]);
        }
        const short = map('short'), shortCode = map('shortCode');

        const host = makeHost();
        Solar91PMTracking.show(host, {});
        await settle();
        for (const category of CATEGORIES) {
          // Every category this fixture renders must be one the module knows a code for: a
          // fixture name that drifts out of the real equipment list is caught here, not by a
          // header silently falling back to its full name.
          assert(shortCode[category], category + ' is not in the module\'s shortCode map');
          const label = short[category] || category;
          assert(host.html.indexOf('<b>' + esc(label) + '</b><i>' + esc(shortCode[category]) + '</i>') !== -1,
                 category + ' header has no ' + shortCode[category] + ' code');
        }
      })().then(() => process.exit(0)).catch(e => { console.error(e.message); process.exit(1); });
    """)


def test_the_cards_layout_is_untouched():
    _run(r"""
      (async () => {
        const host = makeHost();
        Solar91PMTracking.show(host, {});
        await settle();
        click(host, { pmx: 'layout', layout: 'cards' });
        assert(host.html.indexOf('s91pm-cards') !== -1, 'cards layout did not render');
        assert(host.html.indexOf('s91pm-matrix-cell') === -1, 'the matrix cell leaked into the cards');
        assert(host.html.indexOf('s91pm-cell-glyph') === -1, 'the matrix glyph leaked into the cards');
        assert(host.html.indexOf('class="s91pm-compact-cell"') !== -1, 'the card cell changed');
        assert(host.html.indexOf('<span class="s91pm-muted">—</span>') !== -1,
               'the card dash for an unassigned category changed');
      })().then(() => process.exit(0)).catch(e => { console.error(e.message); process.exit(1); });
    """)
