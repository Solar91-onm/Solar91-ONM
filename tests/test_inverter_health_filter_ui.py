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
              const tickets = [
                {plant_id:'p1',status:'Open',equipment_running:true,ticket_no:'T1'},
                {plant_id:'p2',status:'Open',equipment_running:false,ticket_no:'T2'},
                {plant_id:'p3',status:'Open',equipment_running:null,ticket_no:'T3'}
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
