"""Giving a PM schedule to the plants that have none, from the editor, in a real browser.

A plant added to the portfolio starts with no recurring rules and usually no saved inverter
count, so its whole row on the PM matrix reads "Not planned". These tests cover the two ways
out of that: the batch that sets up every such plant at once, and the single new plant whose
inverter count nobody has entered yet.

The API is stubbed, so this is about what an O&M Head sees and what the page sends.
"""
from pathlib import Path

from tests.test_site_issue_responsibility_dialog import chromium  # noqa: F401  (fixture)

ROOT = Path(__file__).resolve().parents[1]

SINGLE = ['ACCB', 'IDT Transformer', 'VCB', 'GSS VCB & Kiosk', 'GSS Switchyard',
          '4 Pole + ACDB', 'Aux. Transformer', 'Transmission line', 'Earth pit', 'Miscellaneous']

STUB = """(single) => {
  window.calls=[];window.posted=[];
  window.Solar91PortalFormat={escape:v=>String(v??'').replaceAll('&','&amp;').replaceAll('<','&lt;')
    .replaceAll('>','&gt;').replaceAll('"','&quot;')};
  window.Solar91PortalNav={getState:()=>({activeView:'view-sub',selectedViewPage:'pm',pmCalendarOpen:false})};
  const body={month:'2026-12',today:'2026-12-10',role:'O&M Head',categories:['Inverter'],
    covered:['Inverter'],plants:[{id:'p1',site_code:'OLD01',name:'Old plant',configured:true}],
    activities:[],legacy:[]};
  const unplanned={max:25,equipment:single,labels:Object.fromEntries(single.map(k=>[k,k+' \u2014 plant visit'])),
    plants:[{site_code:'BAN01',name:'bana ka bas',inverter_count:0},
            {site_code:'BAN02',name:'bana ka bas',inverter_count:0},
            {site_code:'GBR01',name:'Gobbur',inverter_count:9}]};
  window.Solar91PortalAPI={request:(url,opt)=>{
    calls.push(url);
    if(url==='/api/pm-plan/schedules')return Promise.resolve([{site_code:'OLD01',name:'Old plant'}]);
    if(url==='/api/pm-plan/schedules/bulk/unplanned')return Promise.resolve(unplanned);
    if(url==='/api/pm-plan/schedules/bulk/preview'){
      posted.push({url,body:opt.body});
      return Promise.resolve({equipment:opt.body.changes.reduce((a,c)=>(a[c.equipment]=c.day,a),{}),
        months:['2026-12','2027-01'],
        plants:opt.body.site_codes.map(code=>({site_code:code,name:code,inverter_count:0,
          activities:20,months:['2026-12','2027-01']})),
        skipped:[],token:'tok-1'});
    }
    if(url==='/api/pm-plan/schedules/bulk/save'){
      posted.push({url,body:opt.body});
      return Promise.resolve({equipment:{},months:['2026-12'],
        plants:opt.body.site_codes.map(code=>({site_code:code,name:code,activities:20})),
        skipped:[],token:'tok-1'});
    }
    if(url.includes('/api/pm-plan/schedules/BAN02?'))return Promise.resolve({site_code:'BAN02',
      name:'bana ka bas',inverter_count:0,exists:false,month_generated:true,
      start_month:'2026-12',effective_month:'2026-12',
      items:single.map(k=>({equipment:k,inverter_no:null,rule_day:null,day:null,protected:false,
        protected_code:null,protected_reason:null,equipment_id:k}))});
    if(url.endsWith('/photo-waivers'))return Promise.resolve({waivers:[],canEdit:true,
      maxWaivers:24,maxWindowDays:92,today:'2026-12-10'});
    return Promise.resolve(body);
  }};
}"""


def open_editor(chromium):
    page = chromium.new_page(viewport={"width": 1200, "height": 900})
    page.set_default_timeout(7000)
    page.set_content('<main id="host"></main>')
    for css in ("tokens.css", "pm-tracking.css"):
        page.add_style_tag(path=str(ROOT / "assets/css" / css))
    page.evaluate(STUB, SINGLE)
    page.add_script_tag(path=str(ROOT / "assets/js/pm-tracking.js"))
    page.evaluate("Solar91PMTracking.show(document.getElementById('host'),{initialMonth:'2026-12'})")
    page.get_by_role("button", name="Manage PM schedule").click()
    return page, page.locator("dialog.s91pm-editor")


def test_the_editor_offers_the_plants_that_have_no_schedule(chromium):
    page, dialog = open_editor(chromium)
    try:
        options = dialog.locator('[data-ed="plant"] option').all_text_contents()
        assert "All plants with no PM schedule yet" in options
        dialog.locator('[data-ed="plant"]').select_option("__unplanned__")
        dialog.get_by_text("3 plants have no PM schedule.").wait_for()
        # Every one of them starts ticked, and each says where its inverters stand.
        assert dialog.locator("[data-ed-setup-plant]").count() == 3
        assert all(box.is_checked() for box in dialog.locator("[data-ed-setup-plant]").all())
        panel = dialog.locator(".s91pm-editor-setup-plants").inner_text()
        assert "No inverter count saved yet" in panel and "9 inverters configured" in panel
        # A day is needed for each of the ten types before anything can be previewed.
        assert dialog.locator("[data-ed-setup-day]").count() == 10
        assert dialog.get_by_role("button", name="Preview changes").is_disabled()
        assert "0 of 10 equipment types \u00b7 3 plants selected" in dialog.locator("footer").inner_text()
    finally:
        page.close()


def test_the_batch_sends_one_day_per_equipment_for_every_ticked_plant(chromium):
    page, dialog = open_editor(chromium)
    try:
        dialog.locator('[data-ed="plant"]').select_option("__unplanned__")
        dialog.get_by_text("3 plants have no PM schedule.").wait_for()
        for index, name in enumerate(SINGLE):
            dialog.locator(f'[data-ed-setup-day="{name}"]').select_option(str(index + 2))
        dialog.locator('[data-ed-setup-plant="GBR01"]').uncheck()
        preview = dialog.get_by_role("button", name="Preview changes")
        assert preview.is_enabled()
        preview.click()
        dialog.get_by_text("Confirm batch").wait_for()
        sent = page.evaluate("posted")[0]
        assert sent["url"] == "/api/pm-plan/schedules/bulk/preview"
        assert sent["body"]["site_codes"] == ["BAN01", "BAN02"]
        assert sent["body"]["month"] == "2026-12"
        assert {c["equipment"]: c["day"] for c in sent["body"]["changes"]} == \
            {name: index + 2 for index, name in enumerate(SINGLE)}
        # No inverter is ever part of a batch.
        assert all(c["inverter_no"] is None for c in sent["body"]["changes"])

        dialog.get_by_role("button", name="Confirm & save").click()
        page.wait_for_function("posted.length>1")
        saved = page.evaluate("posted")[1]
        assert saved["url"] == "/api/pm-plan/schedules/bulk/save"
        assert saved["body"]["token"] == "tok-1"
        assert saved["body"]["site_codes"] == ["BAN01", "BAN02"]
    finally:
        page.close()


def test_a_new_plant_with_no_inverter_count_can_still_be_scheduled(chromium):
    """The ten single-visit types are offered, and the missing count is explained, not hidden."""
    page, dialog = open_editor(chromium)
    try:
        page.evaluate("""() => {
          const select=document.querySelector('dialog.s91pm-editor [data-ed="plant"]');
          select.insertAdjacentHTML('beforeend','<option value="BAN02">bana ka bas</option>');
        }""")
        dialog.locator('[data-ed="plant"]').select_option("BAN02")
        dialog.get_by_text("Create recurring schedule").wait_for()
        body = dialog.locator(".s91pm-editor-body").inner_text()
        assert "No inverter count is saved for this plant" in body
        assert "PM unit configuration" in body
        assert dialog.locator(".s91pm-editor-items label").count() == 10
    finally:
        page.close()
