"""Workbook-derived templates, optional readings and backwards-compatible API payloads."""
from datetime import date
from urllib.parse import quote
from pathlib import Path
import pytest
from sqlalchemy import select, event
from app.core.models import Issue, SitePhoto
from app.photos.router import PM_CHECKPOINT_SLOTS
from app.pmplan import tracking
from app.pmplan.checklist_templates import (
    CHECKLISTS, GUIDANCE, HISTORICAL_CHECKLISTS, LEGACY_CHECKLISTS, guidance_for,
)
from tests.conftest import login_user
from tests.test_pm_tracking import setup_rows, engineer, submit, act, BASE, state, seed_pm_photos
from tests.test_site_issue_responsibility_dialog import chromium

COUNTS = {'Inverter':17, 'ACCB':24, 'IDT Transformer':25, 'VCB':22,
          '4 Pole + ACDB':26, 'Aux. Transformer':25, 'Transmission line':27,
          'GSS VCB & Kiosk':22, 'GSS Switchyard':27, 'Earth pit':1, 'Miscellaneous':4}
LEGACY_SOURCES = {
    '4 Pole + ACDB': '4 Pole + ACDB + Aux. TX',
    'Aux. Transformer': '4 Pole + ACDB + Aux. TX',
    'GSS VCB & Kiosk': 'GSS visit',
    'GSS Switchyard': 'GSS visit',
}
RETIRED_CHECKS = {
    'Inverter': [
        'Check/visually inspect the inverter-side MC4. Ensure all MC4 connectors are properly locked. '
        'Perform a string check to identify any cuts in the DC cable.',
        'Module cleanning robot inspection',
        'Modules physical inspection- For any Damage',
        'MMS check ( rusting, wending nut bolts lossing)',
        'Cleaning of fan filter units',
    ],
    'ACCB': [
        'Check Fan is working',
        'Check Door lock & Door working',
        'Check for any unwanted opening or Hole',
        'Check ACCB Rotary Switch is in ON condition',
        'Inspect MCBs, DPs, fuses, relays, and timers for abnormalities, burns, or overheating',
    ],
    'IDT Transformer': [
        'Check MOG Alarm',
        'Check IR Values of HT nad LT Winding',
        'Check WTI Alarm and Trip',
    ],
    '4 Pole + ACDB + Aux. TX': [
        'Auxiliary Transformer — Check MOG Alarm',
        'Auxiliary Transformer — Check IR Values of HT nad LT Winding',
        'Auxiliary Transformer — Check WTI Alarm and Trip',
    ],
}


def test_catalogue_uses_updated_sheet_and_drops_legacy_only_items():
    assert {k:len(v) for k,v in CHECKLISTS.items()} == COUNTS
    assert sum(COUNTS.values()) == 220
    for equipment, tasks in CHECKLISTS.items():
        assert len(tasks) == len(set(tasks)) <= 64
        source = LEGACY_SOURCES.get(equipment, equipment)
        source_tasks = set(LEGACY_CHECKLISTS[source])
        if source == '4 Pole + ACDB + Aux. TX':
            active_tasks = set(CHECKLISTS['4 Pole + ACDB']) | set(CHECKLISTS['Aux. Transformer'])
            retired = RETIRED_CHECKS[source]
        elif source == 'GSS visit':
            active_tasks = set(CHECKLISTS['GSS VCB & Kiosk']) | set(CHECKLISTS['GSS Switchyard'])
            retired = ()
        else:
            active_tasks = set(tasks)
            retired = RETIRED_CHECKS.get(equipment, ())
        assert source_tasks - set(retired) <= active_tasks
        assert set(guidance_for(equipment)) <= set(tasks)
    # ACCB has guidance for 23 of its 24 items: of its five retired checks only four carried
    # guidance ('Inspect MCBs, DPs, fuses...' never had any), and the new 24th item
    # ('Check All Mcccb on condition after Maintenance ON or OFF') has none either.
    assert [len(guidance_for(e)) for e in COUNTS] == [17,23,22,22,24,22,24,22,27,0,0]
    for equipment, retired in RETIRED_CHECKS.items():
        assert set(retired) <= set(LEGACY_CHECKLISTS[equipment])
        active = HISTORICAL_CHECKLISTS[equipment] if equipment in HISTORICAL_CHECKLISTS else CHECKLISTS[equipment]
        assert set(retired).isdisjoint(active)
        assert set(retired).isdisjoint(GUIDANCE.get(equipment, {}))
        assert set(retired).isdisjoint(guidance_for(equipment))
    assert guidance_for('Inverter')['Check inverter cleanliness']['parameters'] == 'Surface and vent cleanliness'
    assert guidance_for('Inverter')['Check inverter cleanliness']['source_item'] == 1
    assert 'Check IR Values of HT nad LT Winding' not in CHECKLISTS['IDT Transformer']
    assert 'Check OTI Alarm and Trip' in CHECKLISTS['IDT Transformer']
    assert all(t.startswith(('Four Pole — ', 'ACDB — ')) for t in CHECKLISTS['4 Pole + ACDB'])
    assert all(t.startswith('Auxiliary Transformer — ') for t in CHECKLISTS['Aux. Transformer'])
    assert all(t.startswith('GSS-side VCB & Kiosk — ') for t in CHECKLISTS['GSS VCB & Kiosk'])
    assert all(t.startswith('GSS-side Switchyard — ') for t in CHECKLISTS['GSS Switchyard'])
    assert len(guidance_for('4 Pole + ACDB + Aux. TX')) == 46
    assert len(guidance_for('GSS visit')) == 49


def test_accb_mccb_post_maintenance_checkpoint_is_an_active_item_not_legacy():
    new_task = 'Check All Mcccb on condition after Maintenance ON or OFF'
    assert new_task in CHECKLISTS['ACCB']
    assert new_task not in LEGACY_CHECKLISTS['ACCB']
    assert len(CHECKLISTS['ACCB']) == len(set(CHECKLISTS['ACCB'])) == 24


def test_guidance_is_role_gated_and_not_in_calendar_payload(client, db, monkeypatch):
    plant, _, rows = setup_rows(db, monkeypatch)
    engineer(client,db,plant)
    url = BASE + '/guidance/' + quote('4 Pole + ACDB + Aux. TX',safe='')
    resp=client.get(url);assert resp.status_code==200,resp.text
    # One fewer than before: the Aux. TX MOG Alarm check and its guidance are both retired.
    assert len(resp.json()['items']) == 46
    assert len(resp.content)<30_000
    assert client.get(BASE+'/guidance/not-a-category').status_code==404
    regular=client.get(BASE,params={'month':'2026-11','site_code':plant.site_code})
    assert regular.status_code==200
    assert 'parameters' not in regular.text and 'corrective_actions' not in regular.text
    login_user(client,db,role='Technician')
    assert client.get(url).status_code==403


def test_optional_measurements_are_saved_audited_and_in_corrective_ticket(client,db,monkeypatch):
    plant,_,rows=setup_rows(db,monkeypatch);row=rows[0]
    head=login_user(client,db,role='O&M Head',email='measure-head@test.example')
    engineer(client,db,plant)
    seed_pm_photos(db,row)
    checks=[{'result':'OK','item_id':tracking._checklist_item_id(row.id,t)} for t in CHECKLISTS[row.equipment]]
    checks[0].update(result='Not OK',note='Recorded abnormality',measurements=[{'value':0,'unit':'V','context':'L1'},{'value':1.25,'unit':'Ω','context':'Earth pit'}])
    bad=[dict(c) for c in checks];bad[0]['item_id']='wrong'
    assert submit(client,row,bad).status_code==409
    bad=[dict(c) for c in checks];bad[0]['measurements']=[{'value':1,'unit':'invalid'}]
    assert submit(client,row,bad).status_code==422
    resp=submit(client,row,checks);assert resp.status_code==200,resp.text
    saved=state(client)[row.equipment_id]['checklist'][0]
    assert saved['measurements']==checks[0]['measurements']
    assert db.scalar(select(Issue)) is None  # nothing is raised until the reviewer chooses
    login_user(client,db,role='O&M Head',email='measure-raise@test.example')
    raised=client.post(f"{BASE}/{row.id}/raise-issues",json={'item_ids':[checks[0]['item_id']]})
    assert raised.status_code==200,raised.text
    issue=db.scalar(select(Issue));assert '0.0 V' in issue.description and '1.25 Ω' in issue.description
    assert issue.legacy_payload['pm_source']['measurements']==checks[0]['measurements']
    login_user(client,db,role='O&M Head',email='measure-review@test.example')
    assert act(client,row,'return','Review').status_code==200
    engineer(client,db,plant,email='measure-return@test.example')
    # An old client without the new measurement field must not erase existing readings.
    checks[0].pop('measurements')
    resp=submit(client,row,checks);assert resp.status_code==200,resp.text
    assert state(client)[row.equipment_id]['checklist'][0]['measurements']==saved['measurements']
    assert len(list(db.scalars(select(Issue))))==1


def test_compact_plant_payload_keeps_history_and_query_budget(client,db,monkeypatch):
    plant,_,rows=setup_rows(db,monkeypatch)
    for j in range(5,17):
        db.add(tracking.PMTrackingActivity(plant_id=plant.id,equipment='Inverter',equipment_id=f'INV-{j}',scheduled_on=date(2026,11,5)))
    rows[0].checklist=[{'task':'Original task','result':'OK','note':'recorded'}];rows[0].status='Approved'
    db.commit();engineer(client,db,plant)
    params={'month':'2026-11','site_code':plant.site_code};calls=[]
    def capture(conn,cursor,stmt,*args):calls.append(stmt)
    bind=db.get_bind();event.listen(bind,'before_cursor_execute',capture)
    try:
        legacy=CHECKLISTS.copy()
        monkeypatch.setattr(tracking,'CHECKLISTS',LEGACY_CHECKLISTS)
        before=client.get(BASE,params=params);q_before=len(calls);calls.clear()
        monkeypatch.setattr(tracking,'CHECKLISTS',legacy)
        full=client.get(BASE,params=params);q_full=len(calls);calls.clear()
        compact=client.get(BASE,params={**params,'compact':True});q_compact=len(calls)
        assert before.status_code==full.status_code==compact.status_code==200
        f,c=full.json(),compact.json()
        for activity in c['activities']:
            if 'checks' not in activity:activity['checks']=c['templates'][activity['equipment']]
        assert c['activities']==f['activities']
        assert c['activities'][0]['checklist'][0]['task']=='Original task'
        assert q_before==q_full==q_compact
        assert len(compact.content)<len(full.content)
        assert len(compact.content)<=len(before.content)*1.15
        print('PM_V2_PAYLOAD',len(before.content),len(full.content),len(compact.content),q_before,q_compact)
    finally:event.remove(bind,'before_cursor_execute',capture)


ROOT=Path(__file__).resolve().parents[1]
@pytest.mark.parametrize('width',[320,390,1600])
def test_mobile_guidance_and_optional_readings_are_lazy_and_submit(chromium,width):
    page=chromium.new_page(viewport={'width':width,'height':900})
    page.set_default_timeout(5000)
    try:
        errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
        page.set_content('<main id="host"></main>')
        for css in ('tokens.css','pm-tracking.css'):
            page.add_style_tag(path=str(ROOT/'assets/css'/css))
        page.evaluate('''() => {
          window.Solar91PortalFormat={escape:v=>String(v??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;')};
          window.Solar91PortalNav={getState:()=>({activeView:'plant-sub',selectedPlant:'P1',selectedSubPage:'pm',pmCalendarOpen:true})};
          window.calls=[];window.saved=[];
          const activity={id:'a1',plant_id:'p1',equipment:'Inverter',equipment_id:'INV 1',date:'2026-12-01',status:'Scheduled',label:'Due today',can_submit:true,photo_count:0,checklist:[],checklistItemIds:['id1','id2'],permission:'None'};
          window.body={month:'2026-12',today:'2026-12-01',role:'Assignee',plants:[{id:'p1',site_code:'P1',name:'Test plant',configured:true}],activities:[activity],templates:{Inverter:['Check inverter cleanliness','Check cooling fan']},legacy:[],categories:['Inverter'],covered:['Inverter']};
          window.Solar91PortalAPI={request:(url,opt)=>{calls.push(url);if(opt?.method==='POST'){saved.push(opt.body);return Promise.resolve({status:'Approved',corrective_issues:[]});}if(url.includes('/guidance/'))return Promise.resolve({items:{'Check inverter cleanliness':{description:'Check inverter cleanliness',parameters:'Surface and vent cleanliness',abnormalities:'Dust',corrective_actions:'OEM approved procedure',source_sheet:'Inverter',source_item:1}}});return Promise.resolve(window.body);}};
        }''')
        page.add_script_tag(path=str(ROOT/'assets/js/pm-tracking.js'))
        page.evaluate("Solar91PMTracking.show(document.getElementById('host'),{siteCode:'P1',calendar:true,initialMonth:'2026-12',eventId:'a1'})")
        page.get_by_role('button',name='Record PM').click()
        assert page.evaluate("calls.filter(x=>x.includes('/guidance/')).length")==0
        form=page.locator('[data-pmx-submit-form]')
        assert form.locator('[data-pmx-photo-panel]').count()==0
        assert form.locator('[data-pmx-check] [data-pmx-photo-btn]').count()>0
        submit_button=form.get_by_role('button',name='Record and approve PM')
        assert submit_button.is_disabled()
        form.get_by_role('button',name='Cancel').click()
        page.evaluate("""() => {
          window.body.activities[0].photo_count=9;
          window.body.activities[0].photo_slots=[
            ...['id1','id2'].flatMap(item_id=>[1,2,3].map(slot=>({item_id,phase:'before',slot,photo_id:item_id+'-before-'+slot}))),
            ...[1,2,3].map(slot=>({item_id:'id2',phase:'after',slot,photo_id:'id2-after-'+slot}))
          ];
          Solar91PMTracking.show(document.getElementById('host'),{
            siteCode:'P1',calendar:true,initialMonth:'2026-12',eventId:'a1'
          });
        }""")
        page.get_by_role('button',name='Record PM').click()
        form=page.locator('[data-pmx-submit-form]')
        assert form.locator('[data-pmx-photo-panel]').count()==0
        assert form.locator('[name=result0]').count()==1
        form.locator('[name=result0]').select_option('Not OK')
        form.locator('[name=note0]').fill('Needs rectification')
        optional_after=form.locator('[data-item-id="id1"][data-phase="after"][data-slot="1"][data-pmx-photo-btn]')
        assert optional_after.is_disabled()
        assert optional_after.get_attribute('title') == 'Capture After photos only after rectification.'
        form.locator('[name=result1]').select_option('OK')
        first=form.locator('[data-pmx-guide="0"]');first.locator('summary').click()
        first.get_by_text('Surface and vent cleanliness').wait_for()
        form.locator('[data-pmx-guide="1"] summary').click()
        assert page.evaluate("calls.filter(x=>x.includes('/guidance/')).length")==1
        assert form.locator('[name=result0]').input_value()=='Not OK'
        readings=form.locator('[data-pmx-measure="0"]');readings.locator('summary').click()
        readings.locator('[name=mv0_0]').fill('0');readings.locator('[name=mu0_0]').select_option('V');readings.locator('[name=mc0_0]').fill('L1')
        box=readings.bounding_box();assert box['x']>=0 and box['x']+box['width']<=width+1
        form.get_by_role('button',name='Record and approve PM').click()
        page.wait_for_function('saved.length===1')
        page.get_by_text('PM recorded and approved.').wait_for()
        assert page.evaluate('saved[0].checks[0].measurements')==[{'value':0,'unit':'V','context':'L1'}]
        assert page.evaluate('saved[0].checks[1].measurements')==[]
        assert not errors,errors
    finally:page.close()


def test_site_engineer_can_submit_without_photos_when_pm_date_is_waived(chromium):
    page=chromium.new_page(viewport={'width':900,'height':900})
    page.set_default_timeout(5000)
    try:
        page.set_content('<main id="host"></main>')
        for css in ('tokens.css','pm-tracking.css'):
            page.add_style_tag(path=str(ROOT/'assets/css'/css))
        page.evaluate('''() => {
          window.Solar91PortalFormat={escape:v=>String(v??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;')};
          window.Solar91PortalNav={getState:()=>({activeView:'plant-sub',selectedPlant:'P1',selectedSubPage:'pm',pmCalendarOpen:true})};
          const activity={id:'a1',plant_id:'p1',equipment:'Inverter',equipment_id:'INV 1',date:'2026-12-01',
            status:'Scheduled',label:'Overdue',can_submit:true,photo_count:0,photo_slots:[],
            checklist:[],checks:['Inspect inverter','Check cooling fan'],checklistItemIds:['id1','id2'],
            permission:'None',photo_waiver:{from:'2026-12-01',to:'2026-12-05',reason:'Approved exception'}};
          window.body={month:'2026-12',today:'2026-12-10',role:'Site Engineer',
            plants:[{id:'p1',site_code:'P1',name:'Test plant',configured:true}],
            activities:[activity],templates:{},legacy:[],categories:['Inverter'],covered:['Inverter']};
          window.saved=[];window.confirms=[];
          window.confirm=text=>{confirms.push(text);return true;};
          window.Solar91PortalToast={success:()=>{},error:()=>{},info:()=>{}};
          window.Solar91PortalAPI={request:(url,opt)=>{
            if(opt?.method==='POST'&&url.endsWith('/action')){
              saved.push(opt.body);
              return Promise.resolve({status:'Pending approval',corrective_issues:[]});
            }
            return Promise.resolve(window.body);
          }};
        }''')
        page.add_script_tag(path=str(ROOT/'assets/js/pm-tracking.js'))
        page.evaluate("Solar91PMTracking.show(document.getElementById('host'),{siteCode:'P1',calendar:true,initialMonth:'2026-12',eventId:'a1'})")
        page.get_by_role('button',name='Record PM').click()
        form=page.locator('[data-pmx-submit-form]')
        form.locator('[name=result0]').select_option('OK')
        form.locator('[name=result1]').select_option('OK')
        submit=form.get_by_role('button',name='Submit for approval')
        assert submit.is_enabled()
        assert 'waived' in form.locator('[data-pmx-photo-progress]').inner_text().lower()
        submit.click()
        page.wait_for_function('saved.length===1')
        assert page.evaluate('saved[0].action')=='submit'
        assert len(page.evaluate('saved[0].checks'))==2
        assert 'waived' in page.evaluate('confirms[0]').lower()
    finally:page.close()


def test_om_head_can_set_future_photo_waiver_dates_in_schedule_editor(chromium):
    page=chromium.new_page(viewport={'width':1000,'height':900})
    page.set_default_timeout(5000)
    try:
        page.set_content('<main id="host"></main>')
        for css in ('tokens.css','pm-tracking.css'):
            page.add_style_tag(path=str(ROOT/'assets/css'/css))
        page.evaluate('''() => {
          window.Solar91PortalFormat={escape:v=>String(v??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;')};
          window.Solar91PortalNav={getState:()=>({activeView:'view-sub',selectedViewPage:'pm',pmCalendarOpen:false})};
          window.savedWaiver=null;window.calls=[];
          window.body={month:'2026-12',today:'2026-12-10',role:'O&M Head',categories:['Inverter'],covered:['Inverter'],
            plants:[{id:'p1',site_code:'P1',name:'Test plant',configured:true}],activities:[],legacy:[]};
          window.Solar91PortalAPI={request:(url,opt)=>{
            calls.push({url,opt:opt||{}});
            if(url==='/api/pm-plan/schedules')return Promise.resolve([{site_code:'P1',name:'Test plant'}]);
            if(url.includes('/api/pm-plan/schedules/P1?'))return Promise.resolve({site_code:'P1',name:'Test plant',
              inverter_count:0,exists:false,items:[],effective_month:'2026-12'});
            if(url.endsWith('/photo-waivers')&&opt?.method==='POST'){
              savedWaiver=opt.body;
              return Promise.resolve({waivers:[{from:opt.body.start,to:opt.body.end,reason:opt.body.reason}],
                canEdit:true,maxWaivers:24,maxWindowDays:92,today:'2026-12-10'});
            }
            if(url.endsWith('/photo-waivers'))return Promise.resolve({waivers:[],canEdit:true,
              maxWaivers:24,maxWindowDays:92,today:'2026-12-10'});
            return Promise.resolve(body);
          }};
        }''')
        page.add_script_tag(path=str(ROOT/'assets/js/pm-tracking.js'))
        page.evaluate("Solar91PMTracking.show(document.getElementById('host'),{initialMonth:'2026-12'})")
        page.get_by_role('button',name='Manage PM schedule').click()
        dialog=page.locator('dialog.s91pm-editor')
        dialog.locator('[data-ed="plant"]').select_option('P1')
        dialog.locator('[data-ed-wv-panel] summary').click()
        from_date=dialog.locator('[data-ed-wv-from]')
        to_date=dialog.locator('[data-ed-wv-to]')
        assert from_date.get_attribute('max') is None
        assert to_date.get_attribute('max') is None
        from_date.fill('2027-01-01')
        to_date.fill('2027-01-05')
        dialog.locator('[data-ed-wv-reason]').fill('Planned maintenance photo exception')
        button=dialog.get_by_role('button',name='Waive photos for these PM dates')
        assert button.is_enabled()
        button.click()
        page.wait_for_function('savedWaiver!==null')
        assert page.evaluate('savedWaiver')=={
          'start':'2027-01-01','end':'2027-01-05','reason':'Planned maintenance photo exception'}
    finally:page.close()


def test_returned_engineer_can_resubmit_after_all_required_checkpoint_photos(chromium):
    page=chromium.new_page(viewport={'width':900,'height':900})
    page.set_default_timeout(5000)
    try:
        errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
        page.set_content('<main id="host"></main>')
        for css in ('tokens.css','pm-tracking.css'):
            page.add_style_tag(path=str(ROOT/'assets/css'/css))
        # The slot count is the API's, passed in rather than written again here: this test is
        # about the gate -- one required photograph short keeps Submit disabled -- not about how
        # many photographs a checkpoint takes.
        page.evaluate('''(slots) => {
          const slotList=Array.from({length:slots},(_,i)=>i+1);
          window.Solar91PortalFormat={escape:v=>String(v??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;')};
          window.Solar91PortalNav={getState:()=>({activeView:'plant-sub',selectedPlant:'P1',selectedSubPage:'pm',pmCalendarOpen:true})};
          const checklist=[
            {id:'id1',task:'Check inverter cleanliness',result:'OK',note:''},
            {id:'id2',task:'Check cooling fan',result:'Not OK',note:'Fan noise recorded'}
          ];
          // id1 (OK) is complete in both phases; id2 (Not OK) is one Before photo short.
          const activity={id:'a1',plant_id:'p1',equipment:'Inverter',equipment_id:'INV 1',date:'2026-12-01',
            status:'Returned',label:'Returned',can_submit:true,photo_count:slots*3-1,permission:'None',
            checklist,checks:checklist.map(c=>c.task),checklistItemIds:['id1','id2'],
            inspected_on:'2026-12-01',photo_slots:[
              ...['before','after'].flatMap(phase=>slotList.map(slot=>({item_id:'id1',phase,slot,photo_id:`id1-${phase}-${slot}`}))),
              ...slotList.slice(0,-1).map(slot=>({item_id:'id2',phase:'before',slot,photo_id:`id2-before-${slot}`}))
            ]};
          window.body={month:'2026-12',today:'2026-12-03',role:'Site Engineer',
            plants:[{id:'p1',site_code:'P1',name:'Test plant',configured:true}],
            activities:[activity],templates:{},legacy:[],categories:['Inverter'],covered:['Inverter']};
          window.saved=[];window.uploads=[];
          window.Solar91PortalAPI={request:(url,opt)=>{
            if(opt?.method==='POST'&&url.endsWith('/action')){
              saved.push(opt.body);activity.status='Pending approval';activity.label='Pending approval';activity.can_submit=false;
              return Promise.resolve({status:'Pending approval',corrective_issues:[]});
            }
            return Promise.resolve(window.body);
          }};
          window.Solar91PhotoEvidence={
            watch:()=>{},submissionId:()=>`photo-${uploads.length+1}`,
            capture:async()=>({files:['mock-image'],confirmed:true}),
            upload:async request=>{
              uploads.push(request);
              activity.photo_count++;
              return {persisted:true,pm_photo_count:activity.photo_count,records:[{id:`uploaded-${uploads.length}`}]};
            }
          };
          window.Solar91PortalToast={success:()=>{},error:()=>{},info:()=>{}};
        }''', PM_CHECKPOINT_SLOTS)
        page.add_script_tag(path=str(ROOT/'assets/js/pm-tracking.js'))
        page.evaluate("Solar91PMTracking.show(document.getElementById('host'),{siteCode:'P1',calendar:true,initialMonth:'2026-12',eventId:'a1'})")
        page.get_by_role('button',name='Record PM').click()
        form=page.locator('[data-pmx-submit-form]')
        submit_button=form.get_by_role('button',name='Submit for approval')
        assert submit_button.is_disabled()
        required=PM_CHECKPOINT_SLOTS*3
        progress=form.locator('[data-pmx-photo-progress]')
        assert f'{required-1}/{required}' in progress.inner_text()

        missing=form.locator(f'[data-item-id="id2"][data-phase="before"]'
                             f'[data-slot="{PM_CHECKPOINT_SLOTS}"][data-pmx-photo-btn]')
        missing.click()
        page.wait_for_function('uploads.length===1')
        page.wait_for_function("progress => document.querySelector('[data-pmx-photo-progress]')"
                               ".textContent.includes(progress)", arg=f'{required}/{required}')
        assert submit_button.is_enabled()
        form.get_by_role('button',name='Submit for approval').click()
        page.wait_for_function('saved.length===1')
        page.get_by_text('Checklist submitted for O&M Head or plant PM Assignee approval.').wait_for()
        assert page.evaluate("saved[0].action")=='submit'
        assert len(page.evaluate("saved[0].checks"))==2
        assert not errors,errors
    finally:page.close()


def test_head_can_approve_returned_activity_as_is_from_calendar(chromium):
    page=chromium.new_page(viewport={'width':900,'height':900})
    page.set_default_timeout(5000)
    try:
        errors=[];page.on('pageerror',lambda error:errors.append(str(error)))
        page.set_content('<main id="host"></main>')
        for css in ('tokens.css','pm-tracking.css'):
            page.add_style_tag(path=str(ROOT/'assets/css'/css))
        page.evaluate('''() => {
          window.Solar91PortalFormat={escape:v=>String(v??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;')};
          window.Solar91PortalNav={getState:()=>({activeView:'plant-sub',selectedPlant:'P1',selectedSubPage:'pm',pmCalendarOpen:true})};
          const activity={id:'a1',plant_id:'p1',equipment:'Inverter',equipment_id:'INV 1',date:'2026-12-01',
            status:'Returned',label:'Returned',permission:'None',can_submit:false,can_review:false,
            can_approve_returned:true,checks:['Inspect inverter'],checklist:[{id:'item1',task:'Inspect inverter',result:'OK',note:''}],
            checklistItemIds:['item1'],review_note:'Returned in error',submitted_name:'Engineer',
            inspected_on:'2026-12-01'};
          window.body={month:'2026-12',today:'2026-12-03',role:'O&M Head',
            plants:[{id:'p1',site_code:'P1',name:'Test plant',configured:true}],
            activities:[activity],templates:{},legacy:[],categories:['Inverter'],covered:['Inverter']};
          window.saved=[];window.Solar91PortalToast={success:()=>{},error:()=>{},info:()=>{}};
          window.Solar91PortalAPI={request:(url,opt)=>{
            if(opt?.method==='POST'&&url.endsWith('/action')){
              saved.push(opt.body);activity.status='Approved';activity.label='Approved';activity.can_approve_returned=false;
              return Promise.resolve({status:'Approved'});
            }
            return Promise.resolve(window.body);
          }};
        }''')
        page.add_script_tag(path=str(ROOT/'assets/js/pm-tracking.js'))
        page.evaluate("Solar91PMTracking.show(document.getElementById('host'),{siteCode:'P1',calendar:true,initialMonth:'2026-12',eventId:'a1'})")
        form=page.locator('[data-pmx-action-form]')
        form.wait_for()
        assert form.locator('textarea[name="reason"]').get_attribute('required') is not None
        form.locator('textarea[name="reason"]').fill('Reviewed the original submission; approve as-is')
        form.get_by_role('button',name='Approve returned activity as-is').click()
        page.wait_for_function('saved.length===1')
        assert page.evaluate('saved[0]')=={
          'action':'approve_returned','reason':'Reviewed the original submission; approve as-is'}
        page.get_by_text('Returned PM approved as-is. The original submission and return history are preserved.').wait_for()
        assert not errors,errors
    finally:page.close()


def test_non_head_cannot_see_returned_activity_approval_button(chromium):
    page=chromium.new_page(viewport={'width':900,'height':900})
    page.set_default_timeout(5000)
    try:
        page.set_content('<main id="host"></main>')
        page.evaluate('''() => {
          window.Solar91PortalFormat={escape:v=>String(v??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;')};
          window.Solar91PortalNav={getState:()=>({activeView:'plant-sub',selectedPlant:'P1',selectedSubPage:'pm',pmCalendarOpen:true})};
          const activity={id:'a1',plant_id:'p1',equipment:'Inverter',equipment_id:'INV 1',date:'2026-12-01',
            status:'Returned',label:'Returned',permission:'None',can_submit:false,can_review:false,
            can_approve_returned:true,checks:['Inspect inverter'],checklist:[{id:'item1',task:'Inspect inverter',result:'OK',note:''}],
            checklistItemIds:['item1'],review_note:'Returned in error',submitted_name:'Engineer',
            inspected_on:'2026-12-01'};
          window.body={month:'2026-12',today:'2026-12-03',role:'Site Engineer',
            plants:[{id:'p1',site_code:'P1',name:'Test plant',configured:true}],
            activities:[activity],templates:{},legacy:[],categories:['Inverter'],covered:['Inverter']};
          window.Solar91PortalAPI={request:()=>Promise.resolve(window.body)};
        }''')
        page.add_script_tag(path=str(ROOT/'assets/js/pm-tracking.js'))
        page.evaluate("Solar91PMTracking.show(document.getElementById('host'),{siteCode:'P1',calendar:true,initialMonth:'2026-12',eventId:'a1'})")
        page.get_by_text('Returned in error').wait_for()
        assert page.get_by_role('button',name='Approve returned activity as-is').count()==0
        assert page.locator('[data-pmx-action-form]').count()==0
    finally:page.close()


def test_head_bulk_unlock_is_inside_manage_schedule_and_uses_its_own_month(chromium):
    page=chromium.new_page(viewport={'width':1000,'height':900})
    page.set_default_timeout(5000)
    try:
        errors=[];page.on('pageerror',lambda error:errors.append(str(error)))
        page.set_content('<main id="host"></main>')
        for css in ('tokens.css','pm-tracking.css'):
            page.add_style_tag(path=str(ROOT/'assets/css'/css))
        page.evaluate('''() => {
          window.Solar91PortalFormat={escape:v=>String(v??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;')};
          window.Solar91PortalNav={getState:()=>({activeView:'view-sub',selectedViewPage:'pm',pmCalendarOpen:false})};
          window.confirm=()=>true;
          window.calls=[];
          window.body={month:'2026-11',today:'2026-11-25',role:'O&M Head',categories:['Inverter'],covered:['Inverter'],
            plants:[{id:'p1',site_code:'P1',name:'Plant One',configured:true,compliance:'behind',pm_assignee:'Test Assignee'},
              {id:'p2',site_code:'P2',name:'Plant Two',configured:true,compliance:'behind',pm_assignee:'Test Assignee'}],
            activities:[],legacy:[]};
          window.blocked=[
            {id:'a2',plant_id:'p1',equipment:'Inverter',equipment_id:'INV 2',date:'2026-11-03',
              status:'Scheduled',permission:'None',blocker:{id:'a1',equipment_id:'INV 1',date:'2026-11-01'}},
            {id:'b2',plant_id:'p2',equipment:'ACCB',equipment_id:'ACCB 2',date:'2026-11-03',
              status:'Returned',permission:'Denied',blocker:{id:'b1',equipment_id:'ACCB 1',date:'2026-11-01'}}
          ];
          window.Solar91PortalAPI={request:(url,opt)=>{
            calls.push({url,opt:opt||{}});
            if(url==='/api/pm-plan/schedules')return Promise.resolve([{site_code:'P1',name:'Plant One'},{site_code:'P2',name:'Plant Two'}]);
            if(url.includes('/bulk-grant-options'))return Promise.resolve({month:'2026-11',
              plants:[{id:'p1',site_code:'P1',name:'Plant One'},{id:'p2',site_code:'P2',name:'Plant Two'}],activities:blocked});
            if(url.endsWith('/bulk-grant')&&opt?.method==='POST')return Promise.resolve({count:2,granted:[{id:'a2'},{id:'b2'}]});
            if(url.includes('/tracking'))return Promise.resolve(body);
            return Promise.resolve({});
          }};
        }''')
        page.add_script_tag(path=str(ROOT/'assets/js/pm-tracking.js'))
        page.evaluate("Solar91PMTracking.show(document.getElementById('host'),{initialMonth:'2026-11'})")
        page.get_by_role('button',name='Manage PM schedule').click()
        dialog=page.locator('dialog.s91pm-editor')
        dialog.wait_for()
        assert page.locator('#host [data-pmx="schedule-editor"]').count()==1
        assert page.locator('#host [data-ed="bulk-grant"]').count()==0
        dialog.locator('[data-ed-bulk-panel] summary').click()
        page.wait_for_function("calls.some(call=>call.url.includes('/bulk-grant-options'))")
        assert dialog.locator('[data-ed-bulk-period]').input_value()=='2026-11'
        assert dialog.locator('[data-ed-bulk-row]').count()==2

        # The search narrows the list in place. A `display:flex!important` on the rows used to
        # beat the `hidden` attribute this sets, so every row stayed on screen while the count
        # above the list reported the filtered number -- hence "the search does nothing".
        dialog.locator('[data-ed-bulk-search]').fill('Plant Two')
        assert dialog.locator('[data-ed-bulk-check][value="b2"]').is_visible()
        assert not dialog.locator('[data-ed-bulk-check][value="a2"]').is_visible()
        assert '1 shown' in dialog.locator('[data-ed-bulk-count]').inner_text()

        # Select-all takes exactly what the search left on screen, not the whole list.
        dialog.get_by_role('button',name='Select all 1 shown').click()
        assert dialog.locator('[data-ed-bulk-check][value="b2"]').is_checked()
        assert not dialog.locator('[data-ed-bulk-check][value="a2"]').is_checked()

        # Widening the search brings the other row back: every eligible activity stays in the
        # markup, so this is a re-show rather than a re-render.
        dialog.locator('[data-ed-bulk-search]').fill('')
        assert dialog.locator('[data-ed-bulk-check][value="a2"]').is_visible()
        assert '2 shown' in dialog.locator('[data-ed-bulk-count]').inner_text()

        dialog.locator('[data-ed-bulk-check][value="a2"]').check()
        dialog.locator('[data-ed-bulk-check][value="b2"]').check()
        dialog.locator('[data-ed-bulk-reason]').fill('Testing authorization')
        dialog.get_by_role('button',name='Authorize 2 selected activities').click()
        page.wait_for_function("calls.some(call=>call.url.endsWith('/bulk-grant')&&call.opt.method==='POST')")
        request=page.evaluate("calls.find(call=>call.url.endsWith('/bulk-grant')).opt.body")
        assert request=={'activity_ids':['a2','b2'],'reason':'Testing authorization'}
        assert not errors,errors
    finally:page.close()


def test_manage_schedule_from_plant_calendar_opens_locked_to_that_plant(chromium):
    page=chromium.new_page(viewport={'width':1000,'height':900})
    page.set_default_timeout(5000)
    try:
        errors=[];page.on('pageerror',lambda error:errors.append(str(error)))
        page.set_content('<main id="host"></main>')
        for css in ('tokens.css','pm-tracking.css'):
            page.add_style_tag(path=str(ROOT/'assets/css'/css))
        page.evaluate('''() => {
          window.Solar91PortalFormat={escape:v=>String(v??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;')};
          window.Solar91PortalNav={getState:()=>({activeView:'plant-sub',selectedSubPage:'pm',selectedPlant:'P1',pmCalendarOpen:true})};
          window.calls=[];
          window.body={month:'2026-12',today:'2026-12-16',role:'O&M Head',categories:['Inverter'],covered:['Inverter'],
            plants:[{id:'p1',site_code:'P1',name:'Plant One',configured:true}],activities:[],legacy:[]};
          window.Solar91PortalAPI={request:(url,opt)=>{
            calls.push({url,opt:opt||{}});
            if(url==='/api/pm-plan/schedules')return Promise.resolve([{site_code:'P1',name:'Plant One'},{site_code:'P2',name:'Plant Two'}]);
            if(url.startsWith('/api/pm-plan/schedules/P1'))return Promise.resolve({site_code:'P1',name:'Plant One',
              inverter_count:1,exists:true,items:[{equipment:'Inverter',inverter_no:1,rule_day:5,day:5,protected:false,equipment_id:'INV 1'}],
              start_month:'2026-12',effective_month:'2026-12'});
            if(url.includes('/tracking'))return Promise.resolve(body);
            return Promise.resolve({});
          }};
        }''')
        page.add_script_tag(path=str(ROOT/'assets/js/pm-tracking.js'))
        page.evaluate("Solar91PMTracking.show(document.getElementById('host'),{siteCode:'P1',calendar:true,initialMonth:'2026-12'})")
        page.get_by_role('button',name='Manage PM schedule').click()
        dialog=page.locator('dialog.s91pm-editor')
        dialog.wait_for()
        # The plant is pre-selected and cannot be swapped out from a plant's own calendar: this
        # editor can never drift into scheduling a different plant by accident.
        plant_select=dialog.locator('[data-ed="plant"]')
        assert plant_select.input_value()=='P1'
        assert plant_select.is_disabled()
        page.wait_for_function("calls.some(call=>call.url==='/api/pm-plan/schedules/P1?month=2026-12')")
        dialog.locator('strong',has_text='Plant One').wait_for()
        assert not errors,errors
    finally:page.close()


def _schedule_editor_page(chromium,*,protected,refused,rule_day=5,day=5):
    """The schedule editor open on one plant whose only item may be protected or drifted."""
    page=chromium.new_page(viewport={'width':1000,'height':900})
    page.set_default_timeout(5000)
    page.set_content('<main id="host"></main>')
    for css in ('tokens.css','pm-tracking.css'):
        page.add_style_tag(path=str(ROOT/'assets/css'/css))
    page.evaluate('''([protectedItem,refusedRows,ruleDay,activityDay]) => {
      window.Solar91PortalFormat={escape:v=>String(v??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;')};
      window.Solar91PortalNav={getState:()=>({activeView:'view-sub',selectedViewPage:'pm',pmCalendarOpen:false})};
      window.calls=[];
      window.body={month:'2026-12',today:'2026-12-16',role:'O&M Head',categories:['Inverter'],covered:['Inverter'],
        plants:[{id:'p1',site_code:'P1',name:'Plant One',configured:true}],activities:[],legacy:[]};
      window.Solar91PortalAPI={request:(url,opt)=>{
        calls.push({url,opt:opt||{}});
        if(url==='/api/pm-plan/schedules')return Promise.resolve([{site_code:'P1',name:'Plant One'}]);
        if(url.endsWith('/preview'))return Promise.resolve({months:['2026-12'],changes:[],rule_changes:[],
          refused:refusedRows,scope:'future',token:'tok'});
        if(url.startsWith('/api/pm-plan/schedules/P1'))return Promise.resolve({site_code:'P1',name:'Plant One',
          inverter_count:1,exists:true,month_generated:true,
          items:[{equipment:'Inverter',inverter_no:1,rule_day:ruleDay,day:activityDay,
          protected:protectedItem,protected_code:protectedItem?'photos':null,protected_reason:protectedItem?'has PM photographs attached':null,equipment_id:'INV 1'}],start_month:'2026-12',effective_month:'2026-12'});
        if(url.includes('/tracking'))return Promise.resolve(body);
        return Promise.resolve({});
      }};
    }''',[protected,refused,rule_day,day])
    page.add_script_tag(path=str(ROOT/'assets/js/pm-tracking.js'))
    page.evaluate("Solar91PMTracking.show(document.getElementById('host'),{initialMonth:'2026-12'})")
    page.get_by_role('button',name='Manage PM schedule').click()
    dialog=page.locator('dialog.s91pm-editor')
    dialog.wait_for()
    # Opened from the portfolio overview, so no plant is pre-selected: choose one, which is what
    # triggers the model load the assertions below read.
    dialog.locator('[data-ed="plant"]').select_option('P1')
    page.wait_for_function("calls.some(c=>c.url.startsWith('/api/pm-plan/schedules/P1'))")
    dialog.locator('strong',has_text='Plant One').wait_for()
    return page,dialog


def test_the_editor_opens_on_this_month_so_a_save_lands_on_the_month_on_screen(chromium):
    """PM is managed one month at a time; a change should affect the month being looked at."""
    page,dialog=_schedule_editor_page(chromium,protected=False,refused=[],rule_day=16,day=15)
    try:
        assert dialog.locator('[data-ed="scope"]').input_value()=='month'
        # It edits the activity the calendar shows, not the recurring rule.
        assert dialog.locator('[data-ed-item="0"]').input_value()=='15'
    finally:page.close()


def test_a_plant_with_no_schedule_yet_still_opens_recurring_because_create_requires_it(chromium):
    """The server refuses "this month only" for a first-time create, so the editor must not ask."""
    page=chromium.new_page(viewport={'width':1000,'height':900})
    page.set_default_timeout(5000)
    try:
        page.set_content('<main id="host"></main>')
        for css in ('tokens.css','pm-tracking.css'):
            page.add_style_tag(path=str(ROOT/'assets/css'/css))
        page.evaluate('''() => {
          window.Solar91PortalFormat={escape:v=>String(v??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;')};
          window.Solar91PortalNav={getState:()=>({activeView:'view-sub',selectedViewPage:'pm',pmCalendarOpen:false})};
          window.body={month:'2026-12',today:'2026-12-16',role:'O&M Head',categories:['Inverter'],covered:['Inverter'],
            plants:[{id:'p1',site_code:'P1',name:'Plant One',configured:true}],activities:[],legacy:[]};
          window.Solar91PortalAPI={request:url=>{
            if(url==='/api/pm-plan/schedules')return Promise.resolve([{site_code:'P1',name:'Plant One'}]);
            if(url.startsWith('/api/pm-plan/schedules/P1'))return Promise.resolve({site_code:'P1',name:'Plant One',
              inverter_count:1,exists:false,month_generated:false,
              items:[{equipment:'Inverter',inverter_no:1,rule_day:null,day:null,protected:false,equipment_id:'INV 1'}],
              start_month:'2026-12',effective_month:'2026-12'});
            if(url.includes('/tracking'))return Promise.resolve(body);
            return Promise.resolve({});
          }};
        }''')
        page.add_script_tag(path=str(ROOT/'assets/js/pm-tracking.js'))
        page.evaluate("Solar91PMTracking.show(document.getElementById('host'),{initialMonth:'2026-12'})")
        page.get_by_role('button',name='Manage PM schedule').click()
        dialog=page.locator('dialog.s91pm-editor')
        dialog.wait_for()
        dialog.locator('[data-ed="plant"]').select_option('P1')
        dialog.locator('strong',has_text='Plant One').wait_for()
        # No scope control is offered at all for a plant with no rules yet: there is nothing to
        # choose between, and the one valid mode is the recurring create.
        assert dialog.locator('[data-ed="scope"]').count()==0
        assert 'Create recurring schedule' in dialog.inner_text()
    finally:page.close()


def test_an_activity_with_history_is_movable_and_says_what_it_carries(chromium):
    """An activity with a record against it is still movable, and the editor says what it has.

    Nothing is deleted by a move: the activity keeps its id, so its evidence and approval
    travel with it. What the editor must not do is move it silently.
    """
    page,dialog=_schedule_editor_page(chromium,protected=True,refused=[])
    try:
        day=dialog.locator('[data-ed-item="0"]')
        assert dialog.locator('[data-ed="scope"]').input_value()=='month'
        # An O&M Head or Assignee may re-date anything: the control stays usable, and the note
        # warns what the visit is carrying rather than refusing the move.
        assert not day.is_disabled()
        label=dialog.locator('.s91pm-editor-items label').first
        assert 'Carries history' in label.text_content()
        assert 'has PM photographs attached' in label.text_content()
        assert 're-dating it moves that record too' in label.text_content()

        dialog.locator('[data-ed="scope"]').select_option('future')
        assert not day.is_disabled()
        label=dialog.locator('.s91pm-editor-items label').first
        assert 'applies from next month' in label.text_content()
        assert 'has PM photographs attached' in label.text_content()
    finally:page.close()


def test_an_activity_with_no_history_carries_no_note_at_all(chromium):
    page,dialog=_schedule_editor_page(chromium,protected=False,refused=[])
    try:
        day=dialog.locator('[data-ed-item="0"]')
        assert not day.is_disabled()
        assert 'Carries history' not in dialog.locator('.s91pm-editor-items label').first.text_content()
        dialog.locator('[data-ed="scope"]').select_option('month')
        assert not day.is_disabled()
    finally:page.close()


def test_the_editor_admits_when_the_rule_day_and_this_months_activity_disagree(chromium):
    """"From now on" edits the recurring rule, not this month's activity.

    After a save that moved the rule but could not move the activity, the editor shows the rule
    (Day 16) while the plant calendar shows the activity (Dec 15). Nothing used to say the two
    had diverged, so the editor looked like it had saved and the calendar looked broken.
    """
    page,dialog=_schedule_editor_page(chromium,protected=False,refused=[],rule_day=16,day=15)
    try:
        day=dialog.locator('[data-ed-item="0"]')
        # The editor opens on this month, so it shows the date the plant calendar shows: Dec 15.
        # There is nothing to warn about, because this scope edits exactly that activity.
        assert day.input_value()=='15'
        assert dialog.locator('.s91pm-editor-drift').count()==0

        # Switch to the recurring rule and the two numbers part company -- say so, naming the
        # real date, instead of silently showing 16 while the calendar shows 15.
        dialog.locator('[data-ed="scope"]').select_option('future')
        assert day.input_value()=='16'
        drift=dialog.locator('.s91pm-editor-drift')
        assert drift.count()==1
        text=drift.text_content()
        assert '15' in text and 'still on' in text
        assert 'applies from next month' in text
        # The grid beside it is drawn from the same rule value, so it says what it is showing.
        assert 'recurring rule' in dialog.inner_text()
    finally:page.close()


def test_no_drift_note_when_the_rule_and_the_activity_already_agree(chromium):
    page,dialog=_schedule_editor_page(chromium,protected=False,refused=[],rule_day=9,day=9)
    try:
        assert dialog.locator('[data-ed-item="0"]').input_value()=='9'
        assert dialog.locator('.s91pm-editor-drift').count()==0
    finally:page.close()


def test_preview_spells_out_refusals_before_the_save_button_is_offered(chromium):
    """A refusal must be visible while it can still change the decision -- not after saving."""
    refused=[{'month':'2026-12','equipment':'Inverter 1','from':'2026-12-03','to':'2026-12-25',
              'reason':'Activity already started, reviewed, permitted or has evidence'}]
    page,dialog=_schedule_editor_page(chromium,protected=False,refused=refused)
    try:
        dialog.locator('[data-ed-item="0"]').select_option('25')
        dialog.locator('[data-ed="preview"]').click()
        alert=dialog.locator('[role="alert"]')
        alert.wait_for()
        assert '1 requested change will NOT be applied' in alert.text_content()
        # Every requested change was refused, so saving changes nothing at all. Say that.
        assert 'saving now changes no activity' in alert.text_content()
        assert 'Activity already started' in dialog.locator('.s91pm-editor-waiver-list').text_content()
        # The save button is still offered -- the rule change may still be wanted -- but nobody
        # can now press it believing this month's activity is about to move.
        assert dialog.locator('[data-ed="save"]').count()==1
    finally:page.close()

def test_the_schedule_editors_day_list_scrolls_so_the_whole_month_stays_in_frame():
    """A 24-inverter plant used to push the calendar off the bottom of the dialog.

    The day list is one row per inverter, each with a warning note, so it is several times
    taller than the calendar beside it. It now scrolls inside its own column and the calendar
    sticks to the top of its own, which is what keeps every date of the month on screen while
    the operator works down the list.
    """
    css = (ROOT / "assets/css/pm-tracking.css").read_text(encoding="utf-8-sig")
    items = css[css.index(".s91pm-editor-items{"):].split("}")[0]
    assert "overflow-y:auto" in items and "max-height:52dvh" in items
    assert ".s91pm-editor-calendar{position:sticky;top:0}" in css
    assert "align-items:start" in css[css.index(".s91pm-editor-layout{"):].split("}")[0]
    # Stacked on a phone, a pinned calendar would sit on top of the list it belongs beside.
    phone = css[css.index("@media(max-width:760px)"):]
    assert ".s91pm-editor-calendar{position:static}" in phone
    # The calendar column needs the class the stylesheet hangs all of this on.
    pm = (ROOT / "assets/js/pm-tracking.js").read_text(encoding="utf-8-sig")
    assert '<div class="s91pm-editor-calendar"><div class="s91pm-editor-grid">' in pm
