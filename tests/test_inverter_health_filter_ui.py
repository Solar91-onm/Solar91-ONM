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
def test_the_ticket_table_only_ever_shows_breakdown_tickets(chromium, vertical, type_key, label):
    """The table under "Open <label> tickets" is a breakdown list, not every open ticket for the
    vertical -- a PM checklist item, an RCA follow-up, or a "no action" note on a unit that is
    still running belongs on the Site Issues page, never here, with no toggle to bring it back."""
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
        assert rows.count() == 1
        assert rows.first.locator('[data-ih-ticket]').inner_text() == 'T2'
        # No toggle to widen the list back to every open ticket -- this is the only mode.
        assert page.locator('[data-ih-clear-breakdown]').count() == 0
    finally:
        page.close()
