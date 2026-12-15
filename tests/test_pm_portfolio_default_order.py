"""The PM portfolio opens with the month's best-performing plants at the top.

Driven through the real module in Node against a minimal DOM, the way the other PM frontend
behaviour in this suite is tested. What matters here: with no sort chosen, both the Matrix and
the Cards layout rank plants on the approved share of this month's assigned work -- the same
figure the PM Progress column shows -- and the explicit "A-Z by site code" and "recently
updated" options still order the table the way they always did.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

HARNESS = r"""
    // The fixtures describe November 2026; the page derives its month from the clock, so pin it.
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

    const CATEGORIES = ['Inverter', 'ACCB'];
    // Completion this month, by design:
    //   GUL01 2/2 = 100%   ALN01 3/4 = 75%   BBB01 2/4 = 50%   AAA01 1/2 = 50%
    //   ABH01 1/4 = 25%    ZZZ01 nothing assigned (no share to rank)
    // AAA01 and BBB01 share a percentage, so the plant that approved more work breaks the tie;
    // alphabetically AAA01 would come first, which is what makes the tie-break visible.
    const PLANTS = [
      { id: 'p1', site_code: 'ABH01', name: 'Abhaneri', district: 'Dausa', configured: true,
        last_pm_at: '2026-11-24T06:00:00Z' },
      { id: 'p2', site_code: 'ALN01', name: 'Alaniyawas', district: 'Ajmer', configured: true,
        last_pm_at: '2026-11-20T06:00:00Z' },
      { id: 'p3', site_code: 'GUL01', name: 'Gullana', district: 'Ajmer', configured: true,
        last_pm_at: '2026-11-10T06:00:00Z' },
      { id: 'p4', site_code: 'AAA01', name: 'Aardvark', district: 'Ajmer', configured: true,
        last_pm_at: '2026-11-05T06:00:00Z' },
      { id: 'p5', site_code: 'BBB01', name: 'Bharni', district: 'Ajmer', configured: true,
        last_pm_at: '2026-11-06T06:00:00Z' },
      { id: 'p6', site_code: 'ZZZ01', name: 'Zed', district: 'Ajmer', configured: true,
        last_pm_at: null }
    ];
    let seq = 0;
    function activity(plant, status) {
      seq += 1;
      return { id: 'a' + seq, plant_id: plant, equipment: 'Inverter', equipment_id: 'INV-0' + seq,
               date: '2026-11-04', status: status, permission: 'None',
               label: status === 'Approved' ? 'Approved' : 'Scheduled', late: false, blocker: null };
    }
    function spread(plant, approved, total) {
      const out = [];
      for (let i = 0; i < total; i++) out.push(activity(plant, i < approved ? 'Approved' : 'Scheduled'));
      return out;
    }
    const ACTIVITIES = [].concat(
      spread('p1', 1, 4), spread('p2', 3, 4), spread('p3', 2, 2),
      spread('p4', 1, 2), spread('p5', 2, 4));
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
    function chooseSort(host, value) {
      host.handlers.change({ target: { dataset: { pmxFilter: 'sort' }, value: value } });
    }
    // The order plants appear in, top to bottom: the plant links, not the per-equipment cells.
    function order(host) {
      return (host.html.match(/data-pmx="plant" data-code="[A-Z0-9]+"/g) || [])
        .map(m => m.slice(m.lastIndexOf('"', m.length - 2) + 1, -1));
    }
    const tick = () => new Promise(r => setTimeout(r, 0));
    const settle = async () => { for (let i = 0; i < 8; i++) await tick(); };
"""


def _run(script: str) -> None:
    run = subprocess.run(["node", "-e", HARNESS + script], cwd=ROOT,
                         capture_output=True, text=True, timeout=40)
    assert run.returncode == 0, run.stderr or run.stdout


def test_the_default_matrix_puts_the_most_completed_plant_on_top():
    _run(r"""
      (async () => {
        const host = makeHost();
        Solar91PMTracking.show(host, {});
        await settle();
        assert(host.html.indexOf('s91pm-matrix') !== -1, 'matrix is the default layout');
        const seen = order(host);
        assert(seen.join(',') === 'GUL01,ALN01,BBB01,AAA01,ABH01,ZZZ01',
               'default order is not most-completed-first: ' + seen.join(','));
        // The sort filter names the default and still offers the other two orders.
        assert(host.html.indexOf('value="progress" selected') !== -1, 'default sort not selected');
        assert(host.html.indexOf('Sort: A–Z by site code') !== -1, 'A-Z option is gone');
        assert(host.html.indexOf('Sort: recently updated') !== -1, 'recently-updated option is gone');
      })().then(() => process.exit(0)).catch(e => { console.error(e.message); process.exit(1); });
    """)


def test_the_cards_layout_follows_the_same_default_order():
    _run(r"""
      (async () => {
        const host = makeHost();
        Solar91PMTracking.show(host, {});
        await settle();
        click(host, { pmx: 'layout', layout: 'cards' });
        assert(host.html.indexOf('s91pm-cards') !== -1, 'cards layout did not render');
        const seen = order(host);
        assert(seen.join(',') === 'GUL01,ALN01,BBB01,AAA01,ABH01,ZZZ01',
               'cards ignore the default order: ' + seen.join(','));
      })().then(() => process.exit(0)).catch(e => { console.error(e.message); process.exit(1); });
    """)


def test_the_other_sorts_still_order_the_table_the_way_they_did():
    _run(r"""
      (async () => {
        const host = makeHost();
        Solar91PMTracking.show(host, {});
        await settle();

        chooseSort(host, 'code');
        let seen = order(host);
        assert(seen.join(',') === 'AAA01,ABH01,ALN01,BBB01,GUL01,ZZZ01',
               'A-Z by site code broke: ' + seen.join(','));

        chooseSort(host, 'updated');
        seen = order(host);
        assert(seen.join(',') === 'ABH01,ALN01,GUL01,BBB01,AAA01,ZZZ01',
               'recently updated broke: ' + seen.join(','));

        // Clearing the filters comes back to the default, not to A-Z.
        click(host, { pmx: 'clear' });
        await settle();
        seen = order(host);
        assert(seen.join(',') === 'GUL01,ALN01,BBB01,AAA01,ABH01,ZZZ01',
               'clearing filters did not restore the default order: ' + seen.join(','));
      })().then(() => process.exit(0)).catch(e => { console.error(e.message); process.exit(1); });
    """)
