"""Browser regression for progress and activity-scoped private evidence."""
from pathlib import Path
from tests.test_site_issue_responsibility_dialog import chromium

ROOT = Path(__file__).resolve().parents[1]


def test_pm_evidence_gallery_and_progress(chromium):
    page = chromium.new_page(viewport={'width': 390, 'height': 844})
    page.set_default_timeout(5000)
    try:
        page.set_content('<main id="host"></main>')
        page.evaluate('''() => {
          window.Solar91PortalFormat={escape:v=>String(v??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;')};
          window.Solar91PortalNav={getState:()=>({activeView:'plant-sub',selectedPlant:'P1',selectedSubPage:'pm',pmCalendarOpen:true})};
          const a={id:'a1',plant_id:'p1',equipment:'Inverter',equipment_id:'INV 1',date:'2026-12-01',status:'Scheduled',label:'Due today',can_submit:true,photo_count:3,checklist:[],checklistItemIds:['id1','id2'],permission:'None'};
          const body={month:'2026-12',today:'2026-12-01',role:'Assignee',plants:[{id:'p1',site_code:'P1',name:'Test plant',configured:true}],activities:[a],templates:{Inverter:['Check cleanliness','Check fan']},legacy:[],categories:['Inverter'],covered:['Inverter']};
          window.reads=[];window.Solar91PortalAPI={request:async url=>{if(url.startsWith('/api/photos?')){reads.push(url);return {items:[{id:'p1',thumbnailUrl:'/private/1',uploader:'Engineer'},{id:'p2',thumbnailUrl:'/private/2',checklistItemId:'id1',phase:'before',slot:1}],has_more:false};}return body;}};
          window.Solar91PhotoEvidence={watch:()=>{},open:p=>{window.opened=p.id;},capture:async()=>({files:['mock'],confirmed:true}),submissionId:()=> 'submission',upload:async o=>{window.sent=o;return {persisted:true,pm_photo_count:4};}};
        }''')
        page.add_script_tag(path=str(ROOT/'assets/js/pm-tracking.js'))
        page.evaluate("Solar91PMTracking.show(document.getElementById('host'),{siteCode:'P1',calendar:true,initialMonth:'2026-12',eventId:'a1'})")
        page.get_by_role('button',name='Record PM').wait_for()
        assert page.evaluate('reads.length') == 0
        page.locator('[data-pmx-gallery] summary').click()
        page.get_by_text('General PM Evidence',exact=True).wait_for()
        page.locator('[data-pmx-gallery-photo="p2"]').click()
        assert page.evaluate('opened') == 'p2'
        assert 'link_id=a1' in page.evaluate('reads[0]')
        page.get_by_role('button',name='Record PM').click()
        form=page.locator('[data-pmx-submit-form]')
        progress=form.locator('[data-pmx-check-progress] strong')
        assert progress.inner_text() == '0 / 2 checkpoints completed'
        form.locator('[name=result0]').select_option('OK')
        form.locator('[name=result1]').select_option('Not OK')
        assert progress.inner_text() == '1 / 2 checkpoints completed'
        assert form.locator('[name=note1]').get_attribute('required') is not None
        form.locator('[name=note1]').fill('Fan abnormality')
        assert progress.inner_text() == '2 / 2 checkpoints completed'
        form.locator('[data-item-id="id2"][data-phase="after"]').click()
        page.wait_for_function('window.sent !== undefined')
        assert page.evaluate('sent.checklistItemId') == 'id2'
        assert page.evaluate('sent.phase') == 'after'
        assert page.evaluate('sent.slot') == 2
        form.get_by_text('4 photos saved · 0/2 checkpoints complete',exact=True).wait_for()
        assert form.locator('button[type=submit]').is_disabled()
        assert form.locator('[name=note1]').input_value() == 'Fan abnormality'
    finally:
        page.close()


def test_recorded_checklist_opens_overlay_and_legacy_photos_can_be_assigned(chromium):
    page = chromium.new_page(viewport={'width': 430, 'height': 900})
    page.set_default_timeout(5000)
    try:
        page.set_content('<main id="host"></main>')
        for css in ('tokens.css','pm-tracking.css'):
            page.add_style_tag(path=str(ROOT/'assets/css'/css))
        page.evaluate('''() => {
          window.Solar91PortalFormat={escape:v=>String(v??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;')};
          window.Solar91PortalNav={getState:()=>({activeView:'plant-sub',selectedPlant:'P1',selectedSubPage:'pm',pmCalendarOpen:true})};
          const a={id:'a1',plant_id:'p1',equipment:'Inverter',equipment_id:'INV 1',date:'2026-12-01',status:'Approved',label:'Approved',can_submit:false,photo_count:2,checklist:[
            {id:'id1',task:'Check inverter cleanliness',result:'OK',note:'Cleaned'},
            {id:'id2',task:'Check AC termination',result:'Not OK',note:'Loose termination'}
          ],checklistItemIds:['id1','id2'],checks:['Check inverter cleanliness','Check AC termination'],permission:'None',submitted_name:'Engineer',inspected_on:'2026-12-01'};
          const body={month:'2026-12',today:'2026-12-02',role:'O&M Head',plants:[{id:'p1',site_code:'P1',name:'Test plant',configured:true}],activities:[a],templates:{Inverter:['Check inverter cleanliness','Check AC termination']},legacy:[],categories:['Inverter'],covered:['Inverter']};
          window.pmPhotos=[
            {id:'linked-1',thumbnailUrl:'/private/linked',uploader:'Engineer',checklistItemId:'id1',phase:'before',slot:1},
            {id:'legacy-1',thumbnailUrl:'/private/legacy',uploader:'Engineer'}
          ];
          window.patchCalls=[];
          window.Solar91PortalAPI={request:async (url,opts={})=>{
            if(url.startsWith('/api/photos?'))return {items:window.pmPhotos,has_more:false};
            if(url.endsWith('/checkpoint')){window.patchCalls.push(opts.body);const photo=window.pmPhotos.find(x=>x.id===url.split('/')[3]);photo.checklistItemId=opts.body.checklist_item_id;return photo;}
            return body;
          }};
          window.Solar91PhotoEvidence={watch:()=>{},open:p=>{window.opened=p.id;}};
          window.Solar91PortalToast={success:()=>{},error:()=>{},info:()=>{}};
        }''')
        page.add_script_tag(path=str(ROOT/'assets/js/pm-tracking.js'))
        page.evaluate("Solar91PMTracking.show(document.getElementById('host'),{siteCode:'P1',calendar:true,initialMonth:'2026-12',eventId:'a1'})")
        page.get_by_role('button', name='View checklist & photos (2)').click()
        dialog=page.get_by_role('dialog', name='INV 1 · Recorded checklist')
        dialog.wait_for()
        dialog.locator('.s91pm-recorded-point b').filter(has_text='Check inverter cleanliness').wait_for()
        dialog.locator('[data-pmx-point="id1"] [data-pmx-recorded-photo="linked-1"]').wait_for()
        dialog.get_by_text('General PM Evidence · 1 unassigned', exact=True).wait_for()
        card=dialog.locator('[data-pmx-recorded-photo="legacy-1"]').locator('xpath=ancestor::figure')
        card.locator('[data-pmx-assign-checkpoint]').select_option('id2')
        card.get_by_role('button', name='Assign photo').click()
        page.wait_for_function("window.patchCalls.length===1 && window.pmPhotos.find(p=>p.id==='legacy-1').checklistItemId==='id2'")
        dialog.locator('[data-pmx-point="id2"] [data-pmx-recorded-photo="legacy-1"]').wait_for()
        assert dialog.locator('[data-pmx-general-evidence] figure').count()==0
        page.keyboard.press('Escape')
        assert page.get_by_role('dialog').count()==0
    finally:
        page.close()


def test_pm_assignee_can_see_legacy_photo_checkpoint_assignment_controls(chromium):
    page = chromium.new_page(viewport={'width': 430, 'height': 900})
    page.set_default_timeout(5000)
    try:
        page.set_content('<main id="host"></main>')
        for css in ('tokens.css', 'pm-tracking.css'):
            page.add_style_tag(path=str(ROOT / 'assets/css' / css))
        page.evaluate('''() => {
          window.Solar91PortalFormat={escape:v=>String(v??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;')};
          window.Solar91PortalNav={getState:()=>({activeView:'plant-sub',selectedPlant:'P1',selectedSubPage:'pm',pmCalendarOpen:true})};
          const a={id:'a1',plant_id:'p1',equipment:'Inverter',equipment_id:'INV 1',date:'2026-12-01',status:'Approved',can_submit:false,photo_count:1,checklist:[{id:'id1',task:'Check inverter cleanliness',result:'OK'}],checklistItemIds:['id1'],checks:['Check inverter cleanliness'],permission:'None'};
          const body={month:'2026-12',today:'2026-12-02',role:'Assignee',plants:[{id:'p1',site_code:'P1',name:'Test plant',configured:true}],activities:[a],templates:{Inverter:['Check inverter cleanliness']},legacy:[],categories:['Inverter'],covered:['Inverter']};
          window.Solar91PortalAPI={request:async url=>url.startsWith('/api/photos?')?{items:[{id:'legacy-1',thumbnailUrl:'/private/legacy',uploader:'Engineer'}],has_more:false}:body};
          window.Solar91PhotoEvidence={watch:()=>{},open:()=>{}};
        }''')
        page.add_script_tag(path=str(ROOT / 'assets/js' / 'pm-tracking.js'))
        page.evaluate("Solar91PMTracking.show(document.getElementById('host'),{siteCode:'P1',calendar:true,initialMonth:'2026-12',eventId:'a1'})")
        page.get_by_role('button', name='View checklist & photos (1)').click()
        dialog = page.get_by_role('dialog', name='INV 1 · Recorded checklist')
        dialog.wait_for()
        card = dialog.locator('[data-pmx-recorded-photo="legacy-1"]').locator('xpath=ancestor::figure')
        card.locator('[data-pmx-assign-checkpoint]').select_option('id1')
        assert card.get_by_role('button', name='Assign photo').is_enabled()
    finally:
        page.close()
