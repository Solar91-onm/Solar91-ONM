"""Exercise the real register and Edit drawer with stubbed APIs at phone and desktop widths."""
from pathlib import Path
import pytest
from tests.test_site_issue_responsibility_dialog import chromium

root = Path(__file__).resolve().parents[1]

@pytest.mark.parametrize("role,width", [("O&M Head",1600),("O&M Head",390),("Assignee",390)])
def test_issue_editor_and_personal_register(chromium,role,width):
    page=chromium.new_page(viewport={'width':width,'height':844})
    try:
        errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
        page.set_content('<main id="host"></main>')
        page.evaluate('''role=>{
          window.Solar91PortalFormat={escape:v=>String(v==null?'':v).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;')};
          const user={id:'a',name:'Owner A',role}; const day=new Date().toISOString();
          const tickets=[{id:'i1',ticket_no:'ISS-0001',plant_id:'p',vertical:'Other',subcategory:'Other',description:'Camera bad',assigned_to:'a',assignee_text:'Owner A',status:'Assigned',created_at:day,occurred_at:day},{id:'i2',ticket_no:'ISS-0002',plant_id:'p',vertical:'Other',description:'Other owner',assigned_to:'b',assignee_text:'Owner B',status:'Assigned',created_at:day,occurred_at:day},{id:'i3',ticket_no:'ISS-0003',plant_id:'p',vertical:'Other',description:'Closed ticket',assigned_to:'a',assignee_text:'Owner A',status:'Closed',created_at:day,occurred_at:day}];
          window.calls=[];window.refreshes=[];window.Solar91PortalOverview={refreshInverterHealth:()=>{refreshes.push('inverter');return Promise.resolve()},refreshStringHealth:()=>{refreshes.push('string');return Promise.resolve()}};window.Solar91PortalAPI={currentUser:()=>user,session:()=>Promise.resolve({user}),plants:()=>Promise.resolve([{dbId:'p',siteCode:'COR01',plantName:'Plant'}]),isPortalRoute:()=>true,request:(url,opts)=>{calls.push([url,opts||null]);if(url.startsWith('/api/issues/status-counts'))return Promise.resolve({total:tickets.length,open:tickets.length,byStatus:{}});if(url==='/api/categories')return Promise.resolve({categories:[{name:'Other',sub_problems:['Other']},{name:'CCTV',sub_problems:['No video']}]});if(url==='/api/issues/assignees')return Promise.resolve([{id:'a',name:'Owner A'},{id:'b',name:'Owner B'}]);if(url.startsWith('/api/issues?')){const params=new URLSearchParams(url.split('?')[1]);let rows=params.get('mine')==='true'?tickets.filter(t=>t.assigned_to==='a'):tickets;const status=params.get('status');if(status==='open')rows=rows.filter(t=>t.status!=='Closed'&&t.status!=='Resolved');if(status==='closed')rows=rows.filter(t=>t.status==='Closed'||t.status==='Resolved');return Promise.resolve(rows);}if(url==='/api/issues/i1' && opts.method==='PATCH'){Object.assign(tickets[0],opts.body,{assigned_to:'b',assignee_text:'Owner B'});return Promise.resolve(tickets[0]);}if(url==='/api/issues/i1/deletion-request' && opts.method==='POST')return Promise.resolve({id:'dr1',ticket_no:'ISS-0001',review_state:'Pending'});if(url==='/api/issues/i1/activity')return Promise.resolve([{id:'dr1',action:'issue.deletion_requested',note:'Accidentally entered',actor:'Owner A',review_state:'Pending'}]);if(url.startsWith('/api/photos'))return Promise.resolve([]);return Promise.reject(new Error(url));}};
        }''',role)
        for name in ('tokens.css','site-issues.css'): page.add_style_tag(path=str(root/'assets/css'/name))
        # The edit drawer renders the evidence control from photo-evidence.js, which the portal
        # loads with the issues page; without it the whole drawer throws on sourceControl.
        for name in ('table-sort.js','table-column-filter.js','photo-evidence.js','site-issues.js'):page.add_script_tag(path=str(root/'assets/js'/name))
        page.evaluate("Solar91PortalIssues.render(document.getElementById('host'), {})")
        page.locator('[data-issue-open="ISS-0001"]').wait_for(timeout=5000)
        if role=='Assignee':
            assert page.locator('[data-issue-owner-view]').input_value()=='mine'
            assert page.evaluate("calls.filter(c=>c[0].startsWith('/api/issues?'))[0][0].includes('mine=true')")
            assert page.locator('[data-issue-open="ISS-0002"]').count()==0
            page.locator('[data-issue-owner-view]').select_option('all')
            page.locator('[data-issue-open="ISS-0002"]').wait_for(timeout=5000)
            assert page.locator('[data-issue-open="ISS-0003"]').count()==0
            page.locator('[data-issue-filter="sort"]').select_option('closed')
            page.locator('[data-issue-open="ISS-0003"]').wait_for(timeout=5000)
            page.locator('[data-issue-filter="sort"]').select_option('priority')
            page.wait_for_function("!document.querySelector('[data-issue-open=\"ISS-0003\"]')")
            assert page.locator('[data-issue-edit="ISS-0002"]').count()==0
            page.locator('[data-issue-edit="ISS-0001"]').click()
            assert page.locator('[name=equipment]').count()==0 and page.locator('[name=problem]').count()==0
            page.locator('[name=status]').select_option('__request_deletion__')
            assert page.locator('[data-issue-deletion-request]').is_visible()
            page.locator('[name=deletionReason]').fill('This issue was raised accidentally')
            page.locator('[name=confirmTicket]').fill('ISS-0001')
            page.locator('[data-issue-edit-form] button[type=submit]').click()
            page.get_by_text('Deletion request submitted; awaiting O&M Head approval.').wait_for(timeout=5000)
            assert page.locator('[data-issue-action=approve-deletion]').count()==0
            request_body=page.evaluate("calls.find(c=>c[0]==='/api/issues/i1/deletion-request')[1].body")
            assert request_body=={'reason':'This issue was raised accidentally','confirm_ticket':'ISS-0001'}
            page.locator('[data-issue-action=close].ep-issues__drawer-x').click()
            page.evaluate("Solar91PortalIssues.render(document.getElementById('host'), {resetOwnerView:true})")
            page.locator('[data-issue-open="ISS-0001"]').wait_for(timeout=5000)
            assert page.locator('[data-issue-owner-view]').input_value()=='mine'
            assert page.locator('[data-issue-open="ISS-0002"]').count()==0
            reads = page.evaluate("calls.filter(c=>c[0].startsWith('/api/issues?')).length")
            page.evaluate("Solar91PortalIssues.render(document.getElementById('host'), {resetOwnerView:true})")
            assert page.evaluate("calls.filter(c=>c[0].startsWith('/api/issues?')).length")==reads
            page.evaluate("const clock=Date.now;Date.now=()=>clock()+31000;Solar91PortalIssues.render(document.getElementById('host'), {resetOwnerView:true})")
            page.wait_for_function("n=>calls.filter(c=>c[0].startsWith('/api/issues?')).length===n",arg=reads+1)
            page.locator('[data-issue-open="ISS-0001"]').wait_for(timeout=5000)
        else:
            # Assignees are still only read when the drawer needs them. Categories are read
            # once, because the register's category filter is built from issue_group; the
            # list is cached for the page, so opening the drawer does not read it again.
            assert page.evaluate("calls.filter(c=>c[0]==='/api/issues/assignees').length") == 0
            assert page.evaluate("calls.filter(c=>c[0]==='/api/categories').length") == 1
            page.locator('[data-issue-edit="ISS-0001"]').click()
            page.locator('[name=equipment] option[value=CCTV]').wait_for(state='attached',timeout=5000)
            page.locator('[name=equipment]').select_option('CCTV')
            page.locator('[name=subpart]').select_option('No video')
            page.locator('[name=problem]').fill('')
            assert page.locator('[data-edit-manual-owner]').is_hidden()
            page.locator('[name=assignmentMode]').select_option('manual')
            assert page.locator('[data-edit-manual-owner]').is_visible()
            page.locator('[name=assignedTo]').select_option('b')
            page.locator('[name=assignmentMode]').select_option('on_change')
            page.locator('[data-issue-edit-form] button[type=submit]').click()
            page.get_by_text('ISS-0001 updated.').wait_for(timeout=5000)
            assert page.evaluate("refreshes") == ['inverter','string']
            payload=page.evaluate("calls.find(c=>c[0]==='/api/issues/i1')[1].body")
            assert payload=={'vertical':'CCTV','subcategory':'No video','description':'','assignment_mode':'auto'},payload
            page.locator('[data-issue-action=close].ep-issues__drawer-x').click()
            page.locator('[data-issue-open="ISS-0001"]').click()
            page.locator('[data-issue-action=approve-deletion]').wait_for(timeout=5000)
            assert page.locator('[data-issue-action=reject-deletion]').count()==1
        assert not errors,errors
    finally:
        page.close()


def test_assignee_can_request_unresolved_closure_from_edit_status(chromium):
    page=chromium.new_page(viewport={'width':390,'height':844})
    try:
        page.set_content('<main id="host"></main>')
        page.evaluate('''() => {
          window.Solar91PortalFormat={escape:v=>String(v==null?'':v).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;')};
          const user={id:'a',name:'Owner A',role:'Assignee'};
          const ticket={id:'i1',ticket_no:'ISS-0001',plant_id:'p',vertical:'Inverter',subcategory:'Other',
            description:'Unresolved fault',assigned_to:'a',assignee_text:'Owner A',status:'Assigned',
            created_at:new Date().toISOString(),occurred_at:new Date().toISOString()};
          window.calls=[];
          window.Solar91PortalAPI={currentUser:()=>user,session:()=>Promise.resolve({user}),
            plants:()=>Promise.resolve([{dbId:'p',siteCode:'COR01',plantName:'Plant'}]),isPortalRoute:()=>true,
            request:(url,opts)=>{calls.push([url,opts||null]);
              if(url.startsWith('/api/issues/status-counts'))return Promise.resolve({total:1,open:1,byStatus:{'In Progress':1}});
              if(url==='/api/categories')return Promise.resolve({categories:[]});
              if(url.startsWith('/api/issues?'))return Promise.resolve([ticket]);
              if(url==='/api/issues/i1/close'&&opts.method==='POST'){
                ticket.status='Pending Closure';
                ticket.closure={closure_request:{remark:opts.body.remark,requested_by:'Owner A'}};
                return Promise.resolve(ticket);
              }
              if(url.startsWith('/api/photos'))return Promise.resolve([]);
              return Promise.reject(new Error(url));
            }};
        }''')
        for name in ('tokens.css','site-issues.css'): page.add_style_tag(path=str(root/'assets/css'/name))
        for name in ('table-sort.js','table-column-filter.js','photo-evidence.js','site-issues.js'):
            page.add_script_tag(path=str(root/'assets/js'/name))
        page.evaluate("Solar91PortalIssues.render(document.getElementById('host'), {})")
        page.locator('[data-issue-edit="ISS-0001"]').wait_for(timeout=5000)
        page.locator('[data-issue-edit="ISS-0001"]').click()
        page.locator('[name=status]').select_option('__request_closure__')
        assert page.locator('[data-issue-closure-request]').is_visible()
        page.locator('[name=closureRemark]').fill('Raised in error; please review before closing.')
        page.locator('[data-issue-edit-form] button[type=submit]').click()
        page.get_by_text('Closure request sent to the O&M Head.').wait_for(timeout=5000)
        request=page.evaluate("calls.find(c=>c[0]==='/api/issues/i1/close')[1]")
        assert request['method']=='POST'
        assert request['body']=={'resolved':False,'remark':'Raised in error; please review before closing.'}
        assert 'Pending Closure' in page.locator('[data-issue-overlay]').inner_text()
    finally:
        page.close()
