from pathlib import Path

from app.core.timeutil import business_today
from app.photos.router import WASHING_AFTER_SLOTS, WASHING_SLOTS
from tests.test_site_issue_responsibility_dialog import chromium


ROOT = Path(__file__).resolve().parents[1]

# The plant's Module Cleaning calendar has no date drawer and no "View details" overlay any more:
# a date is read on the card anchored beside it (tests/test_washing_calendar_hover_card.py), and
# that card carries the day's own actions -- "Record this date", and Approve / Reject for a day
# awaiting a decision. These drive the real workflow through it.


def test_site_engineer_can_open_and_submit_missing_current_day_from_the_date_card(chromium):
    today = business_today().isoformat()
    month = today[:7]
    page = chromium.new_page(viewport={"width": 430, "height": 900})
    page.set_default_timeout(5000)
    page_errors = []
    page.on("pageerror", lambda error: page_errors.append(str(error)))
    try:
        page.set_content('<main id="host"></main>')
        page.add_style_tag(path=str(ROOT / "assets" / "css" / "tokens.css"))
        page.add_style_tag(path=str(ROOT / "assets" / "css" / "calendar.css"))
        page.evaluate(
            """({today, month}) => {
              window.Solar91PortalFormat = {escape:value=>String(value??'')};
              window.Solar91PortalAPI = {
                currentUser:()=>({role:'Site Engineer'}),
                isPortalRoute:()=>true,
                plants:async()=>[{dbId:'plant-1',siteCode:'SITE1',plantName:'Test plant'}],
                request:async(url, options={})=>{
                  (window.calls||(window.calls=[])).push({url,method:options.method,body:options.body});
                  if(url.includes('/api/photos?link=washing_draft'))return {
                    items:window.draftPhotos||[],has_more:false,next_cursor:null
                  };
                  if(url.includes('/overview?'))return {
                    today,plants:[{plant_id:'plant-1',plant:'Test plant',site_code:'SITE1',table_count:2}]
                  };
                  if(url.includes('/cycles?'))return {
                    today,table_count:2,summary:{extra_tables:0},reports:window.savedReport?[window.savedReport]:[],
                    cycles:[{cycle_no:1,state:'In progress',start_date:month+'-01',
                      due_date:month+'-28',confirmed:0}]
                  };
                  if(url.endsWith('/daily-reports/report-1')&&options.method==='PATCH'){
                    window.editedRequest={method:options.method,body:options.body};
                    window.savedReport=Object.assign({},window.savedReport,{table_numbers:[2],
                      cleaned_table_codes:['Table 002'],remarks:options.body.remarks});
                    return window.savedReport;
                  }
                  if(url.endsWith('/daily-reports/sheet')){
                    window.submitted=options.body;
                    window.savedReport={id:'report-1',report_date:today,job_status:'Done',
                      review_status:'Pending',cycle_no:1,tables_cleaned:1,table_numbers:[1],
                      cycle_completed:false,can_edit:true,can_delete:true};
                    return {reports:[window.savedReport]};
                  }
                  throw new Error('Unexpected request: '+url);
                }
              };
              window.uploaded=[];
              window.uploadRefs=[];
              window.draftPhotos=[];
              window.Solar91PhotoEvidence={
                watch:()=>{},
                sourceControl:({label,attrs})=>'<label>'+label+'<input type="file" '+attrs+'></label>',
                submissionId:()=> 'photo-submission',
                upload:async options=>{
                  window.uploaded.push({phase:options.phase,slot:options.slot});
                  window.uploadRefs.push({linkType:options.linkType,linkId:options.linkId});
                  const record={id:'photo-'+window.uploaded.length,phase:options.phase,slot:options.slot,
                    linkType:options.linkType,linkId:options.linkId,thumbnailUrl:'',width:1,height:1,
                    uploader:'Field Engineer',uploadedAt:new Date().toISOString(),contentType:'image/webp'};
                  if(options.linkType==='washing_draft')window.draftPhotos=window.draftPhotos.filter(
                    item=>!(item.phase===options.phase&&item.slot===options.slot)).concat([record]);
                  return {records:[record]};
                }
              };
            }""",
            {"today": today, "month": month},
        )
        page.add_script_tag(path=str(ROOT / "assets" / "js" / "extra-cleaning.js"))
        page.add_script_tag(path=str(ROOT / "assets" / "js" / "operations-calendar.js"))
        page.evaluate(
            """({month})=>Solar91PortalCalendar.render(document.getElementById('host'),{
              type:'washing',plantCode:'SITE1',initialMonth:month
            })""",
            {"month": month},
        )
        page.locator(
            f'[data-calendar-action="open-date"][data-date="{today}"]'
        ).click()
        page.get_by_text("No Module Cleaning report has been saved for this date.").wait_for()
        assert page.locator(".ep-calendar__modal").count() == 0, "clicking a date opens no overlay"
        page.get_by_role("button", name="Record this date").click()
        row = page.locator(f'[data-record-date="{today}"]')
        photos = page.locator(f'[data-record-draft-photos="{today}"]')
        # Today's step is open on arrival: the Before photos are taken before there is any reason
        # to open the day's entry, so the engineer must not have to go looking for them.
        assert photos.evaluate("node=>node.open") is True
        assert (f"Before photos · 0/{WASHING_SLOTS} saved · After photos · 0/{WASHING_AFTER_SLOTS} saved"
                " · Staff entry · 0/1 saved · Staff exit · 0/1 saved"
                in photos.locator("summary").inner_text())
        assert photos.locator('[data-record-draft-photo][data-phase="before"]').count() == WASHING_SLOTS
        assert photos.locator('[data-record-draft-photo][data-phase="after"]').count() == 0,             "no After photo can be taken before its Before photo is saved"
        assert photos.inner_text().count("Save Before") == WASHING_SLOTS
        photos.locator('[data-record-draft-photo][data-phase="before"][data-slot="1"]').set_input_files({
            "name": "before.jpg", "mimeType": "image/jpeg", "buffer": b"before-photo"
        })
        page.wait_for_function(
            f"today=>document.querySelector('[data-record-draft-photos=\"'+today+'\"] summary').innerText.includes('1/{WASHING_SLOTS} saved')",
            arg=today,
        )
        assert f"Before photos · 1/{WASHING_SLOTS} saved" in page.locator(
            f'[data-record-draft-photos="{today}"] summary'
        ).inner_text()
        assert page.locator('[data-calendar-action="save-record"]').is_disabled()
        page.locator('[data-calendar-action="close-record"]').last.click()
        page.locator(
            f'[data-calendar-action="open-date"][data-date="{today}"]'
        ).click()
        page.get_by_text("No Module Cleaning report has been saved for this date.").wait_for()
        page.get_by_role("button", name="Record this date").click()
        photos = page.locator(f'[data-record-draft-photos="{today}"]')
        page.wait_for_function(
            f"today=>document.querySelector('[data-record-draft-photos=\"'+today+'\"] summary').innerText.includes('1/{WASHING_SLOTS} saved')",
            arg=today,
        )
        assert page.evaluate("window.calls.filter(call=>call.url.includes('/api/photos?link=washing_draft')).length") >= 2
        # The saved Before photo unlocks its own slot, and only its own.
        assert photos.locator('[data-record-draft-photo][data-phase="after"]').count() == 1
        assert photos.locator('[data-record-draft-photo][data-phase="after"][data-slot="1"]').count() == 1
        photos.locator('[data-record-draft-photo][data-phase="after"][data-slot="1"]').set_input_files({
            "name": "after.jpg", "mimeType": "image/jpeg", "buffer": b"after-photo"
        })
        # The After photo saves when it is taken, not when the entry is written.
        page.wait_for_function("window.uploaded.length===2")
        assert f"After photos · 1/{WASHING_AFTER_SLOTS} saved" in photos.locator("summary").inner_text()
        row.locator("[data-record-list]").fill("1")
        assert f"Before photos · 1/{WASHING_SLOTS} saved" in page.locator(
            f'[data-record-draft-photos="{today}"] summary'
        ).inner_text()
        photo_date = today[8:10] + "/" + today[5:7] + "/" + today[:4]
        tags = page.locator(f'[data-record-draft-photos="{today}"] .ep-calendar__photo-tag').all_inner_texts()
        # Every slot is captioned with its own number and date; the two that hold a photograph
        # also carry the time it was taken, and the staff slots are named by their row instead.
        assert len([tag for tag in tags if tag.startswith("Before ")]) == WASHING_SLOTS, tags
        assert len([tag for tag in tags if tag.startswith("After ")]) == WASHING_AFTER_SLOTS, tags
        assert len([tag for tag in tags if tag == photo_date]) == 2, tags
        assert "Before 2 · " + photo_date in tags, "an empty slot has no capture time"
        taken = [tag for tag in tags if tag.count(" · ") == 2]
        assert sorted(tag.split(" · ")[0] for tag in taken) == ["After 1", "Before 1"], tags
        assert all(tag.split(" · ")[1] == photo_date and tag.split(" · ")[2] for tag in taken), tags
        page.locator('[data-calendar-action="save-record"]').click()
        page.wait_for_timeout(250)
        assert page.evaluate("window.uploaded.length") == 2, "both photos were already saved before the entry"
        assert page.evaluate("window.submitted && window.submitted.entries.length===1"), (
            page.locator("[data-calendar-record-modal]").inner_text() +
            " calls=" + str(page.evaluate("window.calls")) +
            " diagnostics=" + str(page.evaluate("""today => ({
              input:document.querySelector('[data-record-date="'+today+'"] [data-record-list]')?.value,
              saveDisabled:document.querySelector('[data-calendar-action="save-record"]')?.disabled,
              summary:document.querySelector('.ep-calendar__record-tables')?.innerText,
              errors:Array.from(document.querySelectorAll('.ep-calendar__setup-error')).map(item=>item.innerText),
              parser:Solar91ExtraCleaning.parseTableList('1',2)
            })""", today)) +
            " pageErrors=" + str(page_errors)
        )
        assert page.evaluate("window.submitted.entries[0].report_date") == today
        assert page.evaluate("window.submitted.entries[0].table_numbers") == [1]
        assert page.evaluate("window.uploaded") == [
            {"phase": "before", "slot": 1}, {"phase": "after", "slot": 1}
        ]
        # Both photos were saved against the day itself, each as it was taken. The entry adopts
        # them server-side (_attach_washing_photo_drafts), so neither waits for it.
        assert page.evaluate("window.uploadRefs") == [
            {"linkType": "washing_draft", "linkId": "plant-1|" + today},
            {"linkType": "washing_draft", "linkId": "plant-1|" + today},
        ]
        edit_button = page.locator('[data-record-edit="report-1"]')
        edit_button.wait_for()
        edit_button.click()
        edit_row = page.locator('[data-record-edit-row="report-1"]')
        edit_row.locator("[data-record-edit-list]").fill("2")
        edit_row.locator("[data-record-edit-remarks]").fill("Corrected before approval")
        edit_row.locator("[data-record-edit-save]").click()
        page.wait_for_function("window.editedRequest !== undefined")
        assert page.evaluate("window.editedRequest") == {
            "method": "PATCH",
            "body": {"job_status": "Done", "remarks": "Corrected before approval", "table_numbers": [2]},
        }
    finally:
        page.close()


def test_om_head_can_confirm_pending_module_cleaning_report(chromium):
    today = business_today().isoformat()
    month = today[:7]
    page = chromium.new_page(viewport={"width": 430, "height": 900})
    page.set_default_timeout(5000)
    try:
        page.set_content('<main id="host"></main>')
        page.add_style_tag(path=str(ROOT / "assets" / "css" / "tokens.css"))
        page.add_style_tag(path=str(ROOT / "assets" / "css" / "calendar.css"))
        page.evaluate(
            """({today, month}) => {
              window.Solar91PortalFormat = {escape:value=>String(value??'')};
              window.Solar91PortalAPI = {
                currentUser:()=>({role:'O&M Head'}),
                isPortalRoute:()=>true,
                plants:async()=>[{dbId:'plant-1',siteCode:'SITE1',plantName:'Test plant'}],
                request:async(url, options={})=>{
                  if(url.includes('/overview?'))return {
                    today,plants:[{plant_id:'plant-1',plant:'Test plant',site_code:'SITE1',table_count:2}]
                  };
                  if(url.includes('/cycles?'))return {
                    today,table_count:2,summary:{extra_tables:0},
                    reports:[{id:'report-1',report_date:today,job_status:'Done',
                      review_status:window.confirmed?'Confirmed':'Pending',cycle_no:1,
                      tables_cleaned:1,table_numbers:[1],reported_by:'Site Engineer',
                      can_review:!window.confirmed,can_edit:false,can_delete:false}],
                    cycles:[{cycle_no:1,state:'In progress',start_date:month+'-01',
                      due_date:month+'-28',confirmed:window.confirmed?1:0}]
                  };
                  if(url.endsWith('/daily-reports/report-1/review')){
                    window.reviewRequest={method:options.method,body:options.body};
                    window.confirmed=options.body.decision==='Confirm';
                    return {review_status:'Confirmed'};
                  }
                  throw new Error('Unexpected request: '+url);
                }
              };
              window.Solar91PhotoEvidence={watch:()=>{},sourceControl:()=>'<span></span>'};
            }""",
            {"today": today, "month": month},
        )
        page.add_script_tag(path=str(ROOT / "assets" / "js" / "extra-cleaning.js"))
        page.add_script_tag(path=str(ROOT / "assets" / "js" / "operations-calendar.js"))
        page.evaluate(
            """({month})=>Solar91PortalCalendar.render(document.getElementById('host'),{
              type:'washing',plantCode:'SITE1',initialMonth:month
            })""",
            {"month": month},
        )
        page.locator(
            f'[data-calendar-action="open-date"][data-date="{today}"]'
        ).click()
        card = page.locator("[data-calendar-hover-card]")
        card.wait_for(state="visible")
        assert page.locator(".ep-calendar__modal").count() == 0, "no drawer, and no overlay inside one"
        assert "Awaiting review" in card.inner_text()
        card.get_by_role("button", name="Approve").click()
        page.wait_for_function("window.confirmed === true")
        assert page.evaluate("window.reviewRequest") == {
            "method": "POST",
            "body": {"decision": "Confirm", "remarks": None},
        }
    finally:
        page.close()
