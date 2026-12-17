from pathlib import Path

import pytest
from tests.test_site_issue_responsibility_dialog import chromium


ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    ("vertical", "type_key", "label"),
    [("Inverter", "inverter", "Inverter"), ("String", "string", "String")],
)
def test_health_panel_removes_per_plant_table_and_adds_ticket_edit_column(
    chromium, vertical, type_key, label
):
    page = chromium.new_page()
    try:
        page.set_content('<main data-health></main>')
        page.evaluate(
            """({vertical, typeKey, label}) => {
              const plants = [
                {id:'p1',siteCode:'P1',displayCode:'P1',displayName:'Plant 1',plantName:'Plant 1'},
                {id:'p2',siteCode:'P2',displayCode:'P2',displayName:'Plant 2',plantName:'Plant 2'},
                {id:'p3',siteCode:'P3',displayCode:'P3',displayName:'Plant 3',plantName:'Plant 3'}
              ];
              const configs = plants.map((plant) => ({
                site_code:plant.siteCode,equipment_type:vertical,total_units:1,
                maker:'Test',capacity_kw:1,units_per_day:1
              }));
              // All three are breakdown tickets (equipment_running: false) -- this test is about the
              // per-plant table and the Edit column, not about which tickets the panel includes, so
              // it keeps every ticket inside the panel's own breakdown-only filter instead of relying
              // on a mix the panel would partly exclude (see the dedicated filter test below).
              const tickets = [
                {plant_id:'p1',status:'Open',equipment_running:false,ticket_no:'T1'},
                {plant_id:'p2',status:'Open',equipment_running:false,ticket_no:'T2'},
                {plant_id:'p3',status:'Open',equipment_running:false,ticket_no:'T3'}
              ];
              const state = {rows:plants.map(plant=>({plant})),allRows:plants.map(plant=>({plant}))};
              window.Solar91PortalFormat={
                escape:value=>String(value??''),
                formatNumber:value=>String(Number(value)||0),
                decimalText:value=>String(value??'')
              };
              window.Solar91PortalColumnFilter={headerHTML:header=>header,wire:()=>{}};
              window.Solar91PortalAPI={
                request:async url=>url.startsWith('/api/issues?')?tickets:
                  url.startsWith('/api/issues/equipment-summary')?{plants:[]}:{configs},
                session:async()=>({user:{role:'O&M Head'}})
              };
              window.Solar91EquipmentHealth=null;
              window.healthConfig={vertical,typeKey,label};
              window.healthContext={
                state:()=>state,
                filters:{plant:'__all',company:'__all',district:'__all',health:'__all'},
                equipmentCache:{loaded:true,units:configs,issues:[],unitsRestricted:false},
                isEquipmentType:row=>row.equipment_type===vertical,
                calculateTotals:()=>({total:3,running:2,down:1,affected:1,tickets:3,plants:1}),
                reloadTile:()=>Promise.resolve(),
                fmt:window.Solar91PortalFormat
              };
            }""",
            {"vertical": vertical, "typeKey": type_key, "label": label},
        )
        page.add_script_tag(path=str(ROOT / "assets" / "js" / "inverter-health.js"))
        page.evaluate(
            """() => Solar91EquipmentHealth.create({
              vertical:healthConfig.vertical,label:healthConfig.label,unitLabel:healthConfig.label,
              icon:'',historyKey:'test',mountAttr:'data-health',destination:'test',type:healthConfig.typeKey
            },healthContext).open()"""
        )
        assert page.locator('.ep-ih__plant-table').count() == 0
        assert page.get_by_text('Per-plant health', exact=True).count() == 0
        assert page.locator('.ep-ih__tickets tbody tr').count() == 3
        assert page.locator('.ep-ih__tickets thead th').all_inner_texts()[-1] == 'Edit'
        assert page.locator('.ep-ih__tickets tbody tr').first.locator('td').count() == 12
        assert page.locator('.ep-ih__tickets tbody tr [data-ih-edit]').count() == 3
        assert page.locator(".ep-ih__kpi").nth(1).locator("strong").inner_text() == "3"
    finally:
        page.close()


@pytest.mark.parametrize(
    ("vertical", "type_key", "label"),
    [("Inverter", "inverter", "Inverter"), ("String", "string", "String")],
)
def test_the_ticket_table_shows_what_the_header_counted(chromium, vertical, type_key, label):
    """The table under "Open <label> tickets" must list exactly what the header counted.

    The two figures come from different places -- the header from
    /api/issues/equipment-summary, the rows from /api/issues -- so they only agree if both
    apply the same rule, and that rule is not the same for the two verticals:

    * **Inverter** -- it can keep running with a reported fault, so only a recorded breakdown
      (``equipment_running`` false) counts. A PM checklist item, an RCA follow-up or a
      "no action" note on a running inverter belongs on the Site Issues page, never here.
    * **String** -- there is no "running with a fault" state for a string: it either produces
      or it does not, so every open String ticket is a string that is not working. The raise
      form does not even ask the question for strings, so ``equipment_running`` is normally
      null on them.

    This previously applied the inverter rule to both. On real data that emptied the String
    table completely -- the header read "Not working 9 / Open tickets 8" above a list showing
    two rows -- because almost no string ticket carries ``equipment_running === false``.
    """
    page = chromium.new_page()
    try:
        page.set_content('<main data-health></main>')
        page.evaluate(
            """({vertical, typeKey, label}) => {
              const plants = [{id:'p1',siteCode:'P1',displayCode:'P1',displayName:'Plant 1',plantName:'Plant 1'}];
              const configs = plants.map((plant) => ({
                site_code:plant.siteCode,equipment_type:vertical,total_units:1,
                maker:'Test',capacity_kw:1,units_per_day:1
              }));
              // Only T2 is a breakdown (equipment_running:false). T1 is still running (a PM /
              // RCA / "no action" style ticket); T3's running state was never recorded at all.
              // Neither T1 nor T3 belongs in the table.
              const tickets = [
                {plant_id:'p1',status:'Open',equipment_running:true,ticket_no:'T1'},
                {plant_id:'p1',status:'Open',equipment_running:false,ticket_no:'T2'},
                {plant_id:'p1',status:'Open',equipment_running:null,ticket_no:'T3'}
              ];
              const state = {rows:plants.map(plant=>({plant})),allRows:plants.map(plant=>({plant}))};
              window.Solar91PortalFormat={
                escape:value=>String(value??''),
                formatNumber:value=>String(Number(value)||0),
                decimalText:value=>String(value??'')
              };
              window.Solar91PortalColumnFilter={headerHTML:header=>header,wire:()=>{}};
              window.Solar91PortalAPI={
                request:async url=>url.startsWith('/api/issues?')?tickets:
                  url.startsWith('/api/issues/equipment-summary')?{plants:[]}:{configs},
                session:async()=>({user:{role:'O&M Head'}})
              };
              window.Solar91EquipmentHealth=null;
              window.healthConfig={vertical,typeKey,label};
              window.healthContext={
                state:()=>state,
                filters:{plant:'__all',company:'__all',district:'__all',health:'__all'},
                equipmentCache:{loaded:true,units:configs,issues:[],unitsRestricted:false},
                isEquipmentType:row=>row.equipment_type===vertical,
                calculateTotals:()=>({total:1,running:0,down:1,affected:1,tickets:1,plants:1}),
                reloadTile:()=>Promise.resolve(),
                fmt:window.Solar91PortalFormat
              };
            }""",
            {"vertical": vertical, "typeKey": type_key, "label": label},
        )
        page.add_script_tag(path=str(ROOT / "assets" / "js" / "inverter-health.js"))
        page.evaluate(
            """() => Solar91EquipmentHealth.create({
              vertical:healthConfig.vertical,label:healthConfig.label,unitLabel:healthConfig.label,
              icon:'',historyKey:'test',mountAttr:'data-health',destination:'test',type:healthConfig.typeKey
            },healthContext).open()"""
        )
        rows = page.locator('.ep-ih__tickets tbody tr')
        shown = [rows.nth(i).locator('[data-ih-ticket]').inner_text() for i in range(rows.count())]
        if type_key == "string":
            # T1 (running true) and T3 (never recorded) are still strings that are not
            # producing, and the header counts all three, so all three must be listed.
            assert sorted(shown) == ["T1", "T2", "T3"], shown
        else:
            assert shown == ["T2"], shown
        # No toggle to widen the list back to every open ticket -- this is the only mode.
        assert page.locator('[data-ih-clear-breakdown]').count() == 0
    finally:
        page.close()
