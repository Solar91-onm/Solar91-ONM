"""Browser regression for progress and activity-scoped private evidence."""
from pathlib import Path
import pytest
from tests.test_site_issue_responsibility_dialog import chromium

from app.photos.router import PM_CHECKPOINT_SLOTS

ROOT = Path(__file__).resolve().parents[1]
# The checkpoint slot rule is one number in the application; this stub is built from it so a
# change to the rule cannot leave the browser fixtures describing photos that cannot exist.
PM_SLOTS = list(range(1, PM_CHECKPOINT_SLOTS + 1))


def test_pm_evidence_gallery_and_progress(chromium):
    page = chromium.new_page(viewport={'width': 390, 'height': 844})
    page.set_default_timeout(5000)
    try:
        page.set_content('<main id="host"></main>')
        page.evaluate('''(slots) => {
          const saved=slots.length*2;
          window.Solar91PortalFormat={escape:v=>String(v??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;')};
          window.Solar91PortalNav={getState:()=>({activeView:'plant-sub',selectedPlant:'P1',selectedSubPage:'pm',pmCalendarOpen:true})};
          const a={id:'a1',plant_id:'p1',equipment:'Inverter',equipment_id:'INV 1',date:'2026-12-01',status:'Scheduled',label:'Due today',can_submit:true,photo_count:saved,photo_slots:[
            ...slots.map(slot=>({item_id:'id1',phase:'before',slot,photo_id:'before-'+slot})),
            ...slots.map(slot=>({item_id:'id1',phase:'after',slot,photo_id:'after-'+slot}))
          ],checklist:[],checklistItemIds:['id1','id2'],permission:'None'};
          const body={month:'2026-12',today:'2026-12-01',role:'Assignee',plants:[{id:'p1',site_code:'P1',name:'Test plant',configured:true}],activities:[a],templates:{Inverter:['Check cleanliness','Check fan']},legacy:[],categories:['Inverter'],covered:['Inverter']};
          window.reads=[];window.Solar91PortalAPI={request:async url=>{if(url.startsWith('/api/photos?')){reads.push(url);return {items:[{id:'p1',thumbnailUrl:'/private/1',uploader:'Engineer'},{id:'p2',thumbnailUrl:'/private/2',checklistItemId:'id1',phase:'before',slot:1}],has_more:false};}return body;}};
          window.uploadCount=0;window.Solar91PhotoEvidence={watch:()=>{},open:p=>{window.opened=p.id;},capture:async()=>({files:['mock'],confirmed:true}),submissionId:()=> 'submission',upload:async o=>{window.sent=o;window.uploadCount++;return {persisted:true,pm_photo_count:saved+window.uploadCount,records:[{id:'photo-'+window.uploadCount}]};}};
        }''', PM_SLOTS)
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
        after_button=form.locator('[data-item-id="id2"][data-phase="after"][data-slot="1"][data-pmx-photo-btn]')
        assert after_button.is_disabled()
        assert after_button.get_attribute('title') == 'Capture After photos only after rectification.'
        # Assignee role: the gallery/file picker is also present, same checkpoint and slot, and
        # equally blocked until a Before photo exists.
        after_pick=form.locator('[data-item-id="id2"][data-phase="after"][data-slot="1"][data-pmx-photo-pick]')
        assert after_pick.is_disabled()
        form.locator('[data-item-id="id2"][data-phase="before"][data-slot="1"][data-pmx-photo-btn]').click()
        page.wait_for_function("window.sent && window.sent.phase==='before'")
        assert after_button.is_disabled()
        assert after_pick.is_disabled()
        assert page.evaluate('sent.checklistItemId') == 'id2'
        assert page.evaluate('sent.phase') == 'before'
        assert page.evaluate('sent.slot') == 1
        for slot in PM_SLOTS[1:]:
            form.locator(f'[data-item-id="id2"][data-phase="before"][data-slot="{slot}"][data-pmx-photo-btn]').click()
            page.wait_for_function(f"window.uploadCount === {slot}")
        # id2's live answer is "Not OK": its After photo belongs to the separate rectification
        # flow, not this form, so both the camera and gallery buttons stay blocked here even
        # once every Before slot is filled.
        assert after_button.is_disabled()
        assert after_pick.is_disabled()
        assert form.locator('[data-pmx-photo-panel]').count() == 0
        assert form.locator('[data-pmx-point="id2"] [data-pmx-phase-count]').first.inner_text() == f'{PM_CHECKPOINT_SLOTS}/{PM_CHECKPOINT_SLOTS}'
        assert form.locator('button[type=submit]').is_enabled()
        assert form.locator('[name=note1]').input_value() == 'Fan abnormality'
    finally:
        page.close()


def _pm_fixture(role):
    a = ("{id:'a1',plant_id:'p1',equipment:'Inverter',equipment_id:'INV 1',date:'2026-12-01',"
         "status:'Scheduled',label:'Due today',can_submit:true,photo_count:0,photo_slots:[],"
         "checklist:[],checklistItemIds:['id1'],permission:'None'}")
    return ("window.Solar91PortalFormat={escape:v=>String(v??'').replaceAll('&','&amp;')"
            ".replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('\"','&quot;')};"
            "window.Solar91PortalNav={getState:()=>({activeView:'plant-sub',selectedPlant:'P1',"
            "selectedSubPage:'pm',pmCalendarOpen:true})};"
            f"const a={a};"
            "const body={month:'2026-12',today:'2026-12-01',role:'" + role + "',"
            "plants:[{id:'p1',site_code:'P1',name:'Test plant',configured:true}],activities:[a],"
            "templates:{Inverter:['Check cleanliness']},legacy:[],categories:['Inverter'],covered:['Inverter']};"
            "window.Solar91PortalAPI={request:async()=>body};")


@pytest.mark.parametrize(
    "role,can_upload",
    [
        ("Assignee", True),
        ("O&M Head", True),
        ("Administration", False),
        ("Supervisor", False),
        ("Site Engineer", False),
        ("Viewer", False),
    ],
)
def test_recorded_pm_upload_controls_are_assignee_and_head_only(chromium, role, can_upload):
    page = chromium.new_page()
    try:
        page.set_content('<main id="host"></main>')
        page.evaluate(
            "() => { " + _pm_fixture(role) +
            "a.status='Approved';"
            "a.checklist=[{id:'id1',task:'Check cleanliness',result:'OK'}];"
            "a.checks=['Check cleanliness'];"
            "a.submitted_name='Engineer';"
            "a.inspected_on='2026-12-01';"
            "window.Solar91PhotoEvidence={watch:()=>{},open:()=>{}};"
            "}"
        )
        page.add_script_tag(path=str(ROOT / "assets" / "js" / "pm-tracking.js"))
        page.evaluate(
            "Solar91PMTracking.show(document.getElementById('host'),"
            "{siteCode:'P1',calendar:true,initialMonth:'2026-12',eventId:'a1'})"
        )
        page.get_by_role("button", name="View checklist & photos (1)").click()
        dialog = page.get_by_role("dialog", name="INV 1 · Recorded checklist")
        for name in ("Take Photo", "Add Photos"):
            button = dialog.get_by_role("button", name=name)
            assert button.count() == (1 if can_upload else 0), f"{role} visibility for {name}"
    finally:
        page.close()


@pytest.mark.parametrize('role,expect_gallery', [('Assignee', True), ('Site Engineer', False)])
def test_gallery_upload_is_assignee_only(chromium, role, expect_gallery):
    page = chromium.new_page(viewport={'width': 390, 'height': 844})
    page.set_default_timeout(5000)
    try:
        page.set_content('<main id="host"></main>')
        page.evaluate('() => { ' + _pm_fixture(role) +
            "window.calls=[];"
            "window.Solar91PhotoEvidence={watch:()=>{},open:()=>{},submissionId:()=>'submission',"
            "capture:async()=>{calls.push('capture');return {files:['mock'],confirmed:true};},"
            "pickFiles:async()=>{calls.push('pick');return {files:['mock'],confirmed:true};},"
            "upload:async o=>{window.sent=o;return {persisted:true,pm_photo_count:1,records:[{id:'photo-1'}]};}}; }")
        page.add_script_tag(path=str(ROOT/'assets/js/pm-tracking.js'))
        page.evaluate("Solar91PMTracking.show(document.getElementById('host'),{siteCode:'P1',calendar:true,initialMonth:'2026-12',eventId:'a1'})")
        page.get_by_role('button',name='Record PM').click()
        form=page.locator('[data-pmx-submit-form]')
        pick=form.locator('[data-item-id="id1"][data-phase="before"][data-slot="1"][data-pmx-photo-pick]')
        camera=form.locator('[data-item-id="id1"][data-phase="before"][data-slot="1"][data-pmx-photo-btn]')
        assert camera.count() == 1, 'the camera button must stay available for every role'
        if not expect_gallery:
            assert pick.count() == 0, 'Site Engineer must not see a gallery/file-picker option'
            return
        assert pick.count() == 1
        assert pick.text_content() == 'Choose from gallery'
        form.locator('[data-pmx-point="id1"] summary').click()   # the checkpoint photo controls
        pick.click()
        page.wait_for_function("window.sent && window.sent.checklistItemId==='id1'")
        assert page.evaluate("calls") == ['pick']
        assert page.evaluate("sent.phase") == 'before'
    finally:
        page.close()


def test_saved_before_opens_checkpoint_controls_and_after_photo_is_viewable(chromium):
    page = chromium.new_page(viewport={'width': 390, 'height': 844})
    page.set_default_timeout(5000)
    try:
        page.set_content('<main id="host"></main>')
        page.evaluate('''() => {
          window.Solar91PortalFormat={escape:v=>String(v??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;')};
          window.Solar91PortalNav={getState:()=>({activeView:'plant-sub',selectedPlant:'P1',selectedSubPage:'pm',pmCalendarOpen:true})};
          const a={id:'a1',plant_id:'p1',equipment:'Inverter',equipment_id:'INV 1',date:'2026-12-01',status:'Scheduled',label:'Due today',can_submit:true,photo_count:3,photo_slots:[1,2,3].map(slot=>({item_id:'id1',phase:'before',slot,photo_id:'before-'+slot})),checklist:[],checklistItemIds:['id1','id2'],permission:'None'};
          const body={month:'2026-12',today:'2026-12-01',role:'Assignee',plants:[{id:'p1',site_code:'P1',name:'Test plant',configured:true}],activities:[a],templates:{Inverter:['Check cleanliness','Check fan']},legacy:[],categories:['Inverter'],covered:['Inverter']};
          window.Solar91PortalAPI={request:async url=>{
            if(url.startsWith('/api/photos/photo-'))return {id:'photo-1',phase:'after',checklistItemId:'id1',thumbnailUrl:'/private/after'};
            return body;
          }};
          window.Solar91PhotoEvidence={watch:()=>{},open:p=>{window.opened=p;},capture:async()=>({files:['mock'],confirmed:true}),submissionId:()=> 'submission',upload:async o=>{window.sent=o;return {persisted:true,pm_photo_count:4,records:[{id:'photo-1'}]};}};
        }''')
        page.add_script_tag(path=str(ROOT/'assets/js/pm-tracking.js'))
        page.evaluate("Solar91PMTracking.show(document.getElementById('host'),{siteCode:'P1',calendar:true,initialMonth:'2026-12',eventId:'a1'})")
        page.get_by_role('button',name='Record PM').click()
        checkpoint=page.locator('[data-pmx-check] [data-pmx-point-count]').first.locator('xpath=..')
        assert checkpoint.locator('xpath=..').evaluate('(el)=>el.open') is True
        after=page.locator('[data-item-id="id1"][data-phase="after"][data-slot="1"][data-pmx-photo-btn]')
        assert after.is_visible() and after.is_enabled()
        after.click()
        page.wait_for_function("window.sent && window.sent.phase==='after'")
        assert page.evaluate("sent.checklistItemId") == 'id1'
        assert page.evaluate("sent.slot") == 1
        # The one-slot PM grid reads "View": the "After photos" heading names the phase.
        # The full wording stays on aria-label, which is what a screen reader announces.
        page.wait_for_function("document.querySelector('[data-item-id=\"id1\"][data-phase=\"after\"][data-slot=\"1\"]')?.textContent.trim()==='View'")
        assert after.get_attribute('aria-label') == 'View after photo'
        after.click()
        page.wait_for_function("window.opened && window.opened.phase==='after'")
        assert page.evaluate("opened.checkpoint") == 'Check cleanliness'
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
          const a={id:'a1',plant_id:'p1',equipment:'Inverter',equipment_id:'INV 1',date:'2026-12-01',status:'Approved',label:'Approved',can_submit:false,photo_count:5,checklist:[
            {id:'id1',task:'Module cleanning robot inspection',result:'OK',note:'Cleaned'},
            {id:'id2',task:'Check AC termination',result:'Not OK',note:'Loose termination'}
          ],checklistItemIds:['id1','id2'],checks:['Module cleanning robot inspection','Check AC termination'],permission:'None',submitted_name:'Engineer',inspected_on:'2026-12-01'};
          const body={month:'2026-12',today:'2026-12-02',role:'O&M Head',plants:[{id:'p1',site_code:'P1',name:'Test plant',configured:true}],activities:[a],templates:{Inverter:['Check inverter cleanliness','Check AC termination']},legacy:[],categories:['Inverter'],covered:['Inverter']};
          window.pmPhotos=[
            {id:'linked-after-1',thumbnailUrl:'/private/after-1',uploader:'Engineer',checklistItemId:'id1',phase:'after',slot:1},
            {id:'linked-before-1',thumbnailUrl:'/private/before-1',uploader:'Engineer',checklistItemId:'id1',phase:'before',slot:1},
            {id:'linked-after-2',thumbnailUrl:'/private/after-2',uploader:'Engineer',checklistItemId:'id1',phase:'after',slot:2},
            {id:'linked-before-2',thumbnailUrl:'/private/before-2',uploader:'Engineer',checklistItemId:'id1',phase:'before',slot:2},
            {id:'legacy-1',thumbnailUrl:'/private/legacy',uploader:'Engineer'}
          ];
          window.patchCalls=[];
          window.Solar91PortalAPI={request:async (url,opts={})=>{
            if(url.startsWith('/api/photos?'))return {items:window.pmPhotos,has_more:false};
            if(url.endsWith('/checkpoint')){window.patchCalls.push(opts.body);const photo=window.pmPhotos.find(x=>x.id===url.split('/')[3]);photo.checklistItemId=opts.body.checklist_item_id;photo.phase=opts.body.phase;return photo;}
            return body;
          }};
          window.Solar91PhotoEvidence={watch:()=>{},open:p=>{window.opened=p;}};
          window.Solar91PortalToast={success:()=>{},error:()=>{},info:()=>{}};
        }''')
        page.add_script_tag(path=str(ROOT/'assets/js/pm-tracking.js'))
        page.evaluate("Solar91PMTracking.show(document.getElementById('host'),{siteCode:'P1',calendar:true,initialMonth:'2026-12',eventId:'a1'})")
        page.get_by_role('button', name='View checklist & photos (2)').click()
        dialog=page.get_by_role('dialog', name='INV 1 · Recorded checklist')
        dialog.wait_for()
        page.wait_for_function(
            "document.querySelector('.s91pm-recorded-card')?.getAnimations().every(animation => animation.playState === 'finished')"
        )
        photo_status = dialog.locator('.s91pm-recorded-photo-status')
        assert photo_status.evaluate('(node) => getComputedStyle(node).position') != 'sticky'
        mobile_bounds = dialog.evaluate('''(node) => {
          const box = node.getBoundingClientRect();
          return {left: box.left, top: box.top, right: box.right, bottom: box.bottom,
            width: box.width, height: box.height, viewportWidth: window.innerWidth,
            viewportHeight: window.innerHeight};
        }''')
        assert mobile_bounds['left'] >= 0 and mobile_bounds['top'] >= 0
        assert mobile_bounds['right'] <= mobile_bounds['viewportWidth']
        assert mobile_bounds['bottom'] <= mobile_bounds['viewportHeight'], mobile_bounds
        page.set_viewport_size({'width': 1280, 'height': 900})
        assert dialog.evaluate('(node) => node.getBoundingClientRect().width') > 900
        assert dialog.evaluate('''(node) => {
          const box = node.getBoundingClientRect();
          return box.left >= 0 && box.top >= 0 &&
            box.right <= window.innerWidth && box.bottom <= window.innerHeight;
        }''')
        page.set_viewport_size({'width': 430, 'height': 900})
        dialog.locator('.s91pm-recorded-point b').filter(has_text='Module cleanning robot inspection').wait_for()
        dialog.locator('[data-pmx-point="id1"] [data-pmx-recorded-photo="linked-before-1"]').wait_for()
        dialog.locator('[data-pmx-point="id1"] [data-pmx-recorded-photo="linked-after-1"]').wait_for()
        displayed = dialog.locator('[data-pmx-point="id1"] [data-pmx-recorded-photo]').evaluate_all(
            "(nodes) => nodes.map(node => node.getAttribute('data-pmx-recorded-photo'))"
        )
        assert displayed == [
            'linked-before-1', 'linked-after-1', 'linked-before-2', 'linked-after-2',
        ]
        dialog.locator('[data-pmx-recorded-stage]').select_option('after')
        assert dialog.locator('[data-pmx-point="id1"] [data-pmx-recorded-photo]').count()==2
        dialog.locator('[data-pmx-point="id1"] [data-pmx-recorded-photo="linked-after-1"]').click()
        assert page.evaluate('opened.phase') == 'after'
        assert page.evaluate('opened.checkpoint') == 'Module cleanning robot inspection'
        assert page.evaluate('opened.pmEquipment') == 'Inverter'
        assert page.evaluate('opened.pmEquipmentId') == 'INV 1'
        assert page.evaluate('opened.pmDate') == '2026-12-01'
        assert page.evaluate('opened.pmDateLabel') == 'Inspection date'
        after_card = dialog.locator('[data-pmx-point="id1"] [data-pmx-recorded-photo="linked-after-1"]').locator('xpath=ancestor::figure')
        after_caption = after_card.locator('figcaption').inner_text()
        assert 'After' in after_caption
        assert 'Equipment: Inverter · INV 1' in after_caption
        assert 'Checkpoint: Module cleanning robot inspection' in after_caption
        assert 'Inspection date:' in after_caption
        dialog.locator('[data-pmx-recorded-stage]').select_option('before')
        assert dialog.locator('[data-pmx-point="id1"] [data-pmx-recorded-photo]').count()==2
        dialog.locator('[data-pmx-recorded-stage]').select_option('all')
        dialog.get_by_text('General PM Evidence · 1 unassigned', exact=True).wait_for()
        card=dialog.locator('[data-pmx-recorded-photo="legacy-1"]').locator('xpath=ancestor::figure')
        card.locator('[data-pmx-assign-checkpoint]').select_option('id2')
        assert card.locator('[data-pmx-assign-phase]').input_value() == ''
        card.locator('[data-pmx-assign-phase]').select_option('after')
        card.get_by_role('button', name='Assign photo').click()
        page.wait_for_function("window.patchCalls.length===1 && window.pmPhotos.find(p=>p.id==='legacy-1').checklistItemId==='id2'")
        assert page.evaluate('patchCalls[0].phase') == 'after'
        dialog.locator('[data-pmx-point="id2"] [data-pmx-recorded-photo="legacy-1"]').wait_for()
        assert dialog.locator('[data-pmx-general-evidence] figure').count()==0
        page.keyboard.press('Escape')
        assert page.get_by_role('dialog').count()==0
    finally:
        page.close()


@pytest.mark.parametrize("tagged", [False, True], ids=["untagged", "tagged"])
def test_recorded_pm_view_lets_only_an_untagged_photo_be_removed(chromium, tagged):
    page = chromium.new_page(viewport={"width": 430, "height": 900})
    page.set_default_timeout(5000)
    try:
        page.set_content('<main id="host"></main>')
        page.evaluate("""() => {
          window.Solar91PortalFormat={escape:v=>String(v??'').replaceAll('&','&amp;')
            .replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;')};
          window.Solar91PortalNav={getState:()=>({activeView:'plant-sub',selectedPlant:'P1',
            selectedSubPage:'pm',pmCalendarOpen:true})};
          const activity={id:'a1',plant_id:'p1',equipment:'Inverter',equipment_id:'INV 1',
            date:'2026-12-01',status:'Approved',label:'Approved',can_submit:false,photo_count:1,
            checklist:[{id:'cp1',task:'Check inverter',result:'OK'}],checklistItemIds:['cp1'],
            checks:['Check inverter'],permission:'None',submitted_name:'Engineer',
            inspected_on:'2026-12-01'};
          window.activity=activity;
          const body={month:'2026-12',today:'2026-12-02',role:'Assignee',
            plants:[{id:'p1',site_code:'P1',name:'Test plant',configured:true}],
            activities:[activity],templates:{Inverter:['Check inverter']},legacy:[],
            categories:['Inverter'],covered:['Inverter']};
          window.pmPhotos=[{id:'supplement-1',thumbnailUrl:'/private/supplement',
            uploader:'PM Photo Assignee',uploadedAt:'2026-12-02T10:00:00Z',canDelete:true,
            checklistItemId:TAGGED?'cp1':null,phase:TAGGED?'after':null,slot:TAGGED?1:null}];
          window.deleteCalls=[];
          window.Solar91PortalAPI={currentUser:()=>({role:'Assignee'}),request:async (url,options={})=>{
            if(url.startsWith('/api/photos?'))return {items:window.pmPhotos,has_more:false};
            if(url.startsWith('/api/photos/gallery/')&&options.method==='DELETE'){
              window.deleteCalls.push(url);window.pmPhotos=[];return {deleted:true,pm_photo_count:0};
            }
            return body;
          }};
          window.Solar91PhotoEvidence={watch:()=>{},open:()=>{}};
          window.Solar91PortalToast={success:()=>{},error:()=>{},info:()=>{}};
        }""".replace("TAGGED", str(tagged).lower()))
        page.add_script_tag(path=str(ROOT / "assets" / "js" / "pm-tracking.js"))
        page.evaluate("Solar91PMTracking.show(document.getElementById('host'),"
                      "{siteCode:'P1',calendar:true,initialMonth:'2026-12',eventId:'a1'})")
        page.get_by_role("button", name="View checklist & photos (1)").click()
        dialog = page.get_by_role("dialog", name="INV 1 · Recorded checklist")
        if tagged:
            # Once a photo is assigned to a checkpoint it is saved evidence: no Remove button.
            dialog.locator('[data-pmx-recorded-photo="supplement-1"]').wait_for()
            assert dialog.locator('[data-pmx-delete-photo]').count() == 0
            return
        photo = dialog.locator('[data-pmx-delete-photo="supplement-1"]')
        photo.wait_for()
        page.on("dialog", lambda browser_dialog: browser_dialog.accept())
        photo.click()
        page.wait_for_function("window.deleteCalls.length === 1")
        assert page.evaluate("window.deleteCalls[0]") == "/api/photos/gallery/supplement-1"
        assert dialog.locator('[data-pmx-photo-count="a1"]').inner_text() == "0 saved photos"
        assert page.evaluate("window.pmPhotos.length") == 0
        assert page.evaluate("window.activity.status") == "Approved"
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


def test_photo_viewer_shows_pm_stage_context_and_date_safely(chromium):
    page = chromium.new_page()
    try:
        page.set_content('<main></main>')
        page.evaluate('''() => {
          window.s91AuthToken=()=>Promise.resolve('token');
          window.fetch=()=>Promise.resolve(new Response(new Blob(['image']),{status:200}));
        }''')
        page.add_script_tag(path=str(ROOT/'assets/js/photo-evidence.js'))
        page.evaluate("""() => Solar91PhotoEvidence.open({
          phase:'after',checkpoint:'Check AC termination <script>',originalUrl:'/private/photo',
          linkType:'pm',pmEquipment:'Inverter',pmEquipmentId:'INV 1',pmDate:'2026-12-01',
          pmDateLabel:'Inspection date',thumbnailUrl:'/private/thumb',contentType:'image/webp',width:1,height:1
        })""")
        caption=page.locator('[data-photo-caption]')
        assert caption.is_visible()
        assert caption.inner_text() == 'After · Equipment: Inverter · INV 1 · Checkpoint: Check AC termination <script> · Inspection date: 01/12/2026'
        assert page.locator('[data-photo-caption] script').count() == 0
    finally:
        page.close()


def test_photo_viewer_shows_module_cleaning_stage_and_date(chromium):
    page = chromium.new_page()
    try:
        page.set_content('<main></main>')
        page.evaluate('''() => {
          window.s91AuthToken=()=>Promise.resolve('token');
          window.fetch=()=>Promise.resolve(new Response(new Blob(['image']),{status:200}));
        }''')
        page.add_script_tag(path=str(ROOT/'assets/js/photo-evidence.js'))
        page.evaluate("""() => Solar91PhotoEvidence.open({
          linkType:'washing',phase:'before',reportDate:'2026-12-03',
          originalUrl:'/private/photo',thumbnailUrl:'/private/thumb',
          contentType:'image/webp',width:1,height:1
        })""")
        caption=page.locator('[data-photo-caption]')
        assert caption.is_visible()
        assert caption.inner_text() == 'Before · Cleaning date: 03/12/2026'
    finally:
        page.close()


def test_pick_files_opens_the_native_picker_and_returns_chosen_files(chromium):
    """The gallery/file alternative to the camera: the device's own picker, same result shape."""
    page = chromium.new_page()
    try:
        page.set_content('<main></main>')
        page.add_script_tag(path=str(ROOT/'assets/js/photo-evidence.js'))
        with page.expect_file_chooser() as chooser_info:
            page.evaluate("""() => {
              window.picked = null;
              Solar91PhotoEvidence.pickFiles({multiple:true,maxFiles:2,accept:'image/*'})
                .then(result => { window.picked = {confirmed:result.confirmed,
                  names:result.files.map(f=>f.name), types:result.files.map(f=>f.type)}; });
            }""")
        chooser = chooser_info.value
        assert chooser.is_multiple()
        chooser.set_files([
            {"name": "gallery-1.jpg", "mimeType": "image/jpeg", "buffer": b"one"},
            {"name": "gallery-2.jpg", "mimeType": "image/jpeg", "buffer": b"two"},
        ])
        page.wait_for_function("window.picked")
        assert page.evaluate("picked") == {
            "confirmed": True,
            "names": ["gallery-1.jpg", "gallery-2.jpg"],
            "types": ["image/jpeg", "image/jpeg"],
        }
        # The throwaway input never stays behind in the document.
        assert page.evaluate("document.querySelectorAll('input[type=file]').length") == 0
    finally:
        page.close()


def test_pick_files_caps_the_selection_at_max_files(chromium):
    page = chromium.new_page()
    try:
        page.set_content('<main></main>')
        page.add_script_tag(path=str(ROOT/'assets/js/photo-evidence.js'))
        with page.expect_file_chooser() as chooser_info:
            page.evaluate("""() => {
              window.picked = null;
              Solar91PhotoEvidence.pickFiles({multiple:true,maxFiles:1})
                .then(result => { window.picked = result.files.map(f=>f.name); });
            }""")
        chooser_info.value.set_files([
            {"name": "a.jpg", "mimeType": "image/jpeg", "buffer": b"a"},
            {"name": "b.jpg", "mimeType": "image/jpeg", "buffer": b"b"},
        ])
        page.wait_for_function("window.picked")
        assert page.evaluate("picked") == ["a.jpg"]
    finally:
        page.close()