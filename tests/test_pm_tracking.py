"""PM tracking security, independent inverter rows and approval sequence."""
from datetime import date
import uuid

import pytest
from sqlalchemy import select

from app.core.models import AuditLog, Plant, PlantResponsibility, PMCyclePlan, SitePhoto, UserPlantAssignment
from app.photos.router import PM_CHECKPOINT_SLOTS
from app.pmplan.tracking import CHECKLISTS, PMTrackingActivity, _checklist_item_id
from tests.conftest import login_user

# One number defines how many photos a checkpoint carries; the submission gate derives from
# it, so these tests do too rather than restating the rule in a message or a slot list.
PM_SLOTS = tuple(range(1, PM_CHECKPOINT_SLOTS + 1))

MONTH = "2026-11"
BASE = "/api/pm-plan/tracking"


def setup_rows(db, monkeypatch):
    monkeypatch.setattr("app.pmplan.tracking.business_today", lambda: date(2026, 11, 25))
    plant = Plant(site_code="ABH01", plant_name="ABHANERI", status="active")
    other = Plant(site_code="ALN01", plant_name="Alaniyawas", status="active")
    db.add_all([plant, other]); db.flush()
    rows = [PMTrackingActivity(plant_id=plant.id, equipment="Inverter", equipment_id=f"INV-{i:02d}", scheduled_on=date(2026,11,day))
            for i,day in [(1,1),(2,3),(3,5),(4,5)]]
    rows.append(PMTrackingActivity(plant_id=other.id, equipment="ACCB", equipment_id="ACCB-01", scheduled_on=date(2026,11,1)))
    db.add_all(rows); db.commit()
    return plant, other, rows


def submit(client, row, checks=None):
    return client.post(f"{BASE}/{row.id}/action",json={"action":"submit","inspected_on":"2026-11-25",
        "checks":checks if checks is not None else [{"result":"OK"} for _ in CHECKLISTS[row.equipment]]})


def seed_pm_photos(db, row, tasks=None, after_tasks=None):
    task_names = tasks or (
        [item["task"] for item in row.checklist if isinstance(item, dict) and item.get("task")]
        if row.checklist else CHECKLISTS[row.equipment]
    )
    after_names = task_names if after_tasks is None else after_tasks
    db.add_all([
        SitePhoto(plant_id=row.plant_id, uploader_name="Test Engineer", category="pm",
                  link_type="pm", link_id=str(row.id), storage_path=f"pm/{row.id}/{index}-{phase}-{slot}.webp",
                  file_name=f"{index}-{phase}-{slot}.webp", content_type="image/webp", size_bytes=100,
                  phase=phase, slot=slot, checklist_item_id=_checklist_item_id(row.id, task))
        for index, task in enumerate(task_names) for phase in ("before",) for slot in PM_SLOTS
    ] + [
        SitePhoto(plant_id=row.plant_id, uploader_name="Test Engineer", category="pm",
                  link_type="pm", link_id=str(row.id), storage_path=f"pm/{row.id}/{index}-after-{slot}.webp",
                  file_name=f"{index}-after-{slot}.webp", content_type="image/webp", size_bytes=100,
                  phase="after", slot=slot, checklist_item_id=_checklist_item_id(row.id, task))
        for index, task in enumerate(after_names) for slot in PM_SLOTS
    ])
    db.commit()


def act(client,row,action,reason=""):
    return client.post(f"{BASE}/{row.id}/action",json={"action":action,"reason":reason})


def state(client,code="ABH01"):
    r=client.get(BASE,params={"month":MONTH,"site_code":code}); assert r.status_code==200,r.text
    return {x["equipment_id"]:x for x in r.json()["activities"]}


def engineer(client,db,plant,email="se@example.com"):
    u=login_user(client,db,role="Site Engineer",email=email)
    db.add(UserPlantAssignment(user_id=u.id,plant_id=plant.id)); db.commit()
    return u


def test_checkpoint_slots_report_when_each_photo_was_captured(client,db,monkeypatch):
    """The recording screen has to show Before and After apart in time, not just that both exist."""
    plant, _, rows = setup_rows(db,monkeypatch)
    engineer(client,db,plant)
    seed_pm_photos(db, rows[1])
    slots = state(client)['INV-02']['photo_slots']
    assert slots, "the activity carries its checkpoint slots"
    assert all(entry.get('at') for entry in slots), "every slot says when its photo was captured"
    for entry in slots:
        photo = db.get(SitePhoto, uuid.UUID(entry['photo_id']))
        assert entry['at'].startswith(photo.created_at.isoformat()[:19])
        assert entry['at'].endswith(('+00:00', 'Z')), "an absolute time, so the browser can show plant time"


def test_assignee_my_pm_view_filters_plants_activities_and_summary_export(client, db, monkeypatch):
    plant, other, _ = setup_rows(db, monkeypatch)
    assignee = login_user(client, db, role="Assignee", email="pm-scope-assignee@example.com")
    db.add(PlantResponsibility(plant_id=plant.id, area="pm", assigned_user_id=assignee.id))
    # A generic plant access assignment must not determine PM responsibility.
    db.add(UserPlantAssignment(user_id=assignee.id, plant_id=other.id))
    db.commit()

    mine = client.get(BASE, params={"month": MONTH, "assigned_plants": "true"})
    assert mine.status_code == 200, mine.text
    assert {row["site_code"] for row in mine.json()["plants"]} == {plant.site_code}
    assert {row["plant_id"] for row in mine.json()["activities"]} == {str(plant.id)}
    cycles = client.get("/api/pm-plan/cycle-plans", params={"assigned_plants": "true"})
    assert cycles.status_code == 200, cycles.text
    assert {row["site_code"] for row in cycles.json()["plans"]} == {plant.site_code}

    all_plants = client.get(BASE, params={"month": MONTH})
    assert all_plants.status_code == 200, all_plants.text
    assert {row["site_code"] for row in all_plants.json()["plants"]} == {
        plant.site_code, other.site_code,
    }

    exported = client.get("/api/pm-plan/tracking/summary/export", params={
        "month": MONTH, "assigned_plants": "true",
    })
    assert exported.status_code == 200, exported.text
    from io import BytesIO
    from openpyxl import load_workbook

    sheet = load_workbook(BytesIO(exported.content), read_only=True)["Plant Summary"]
    assert {row[1] for row in sheet.iter_rows(min_row=2, values_only=True)} == {plant.site_code}


def test_only_assignees_can_request_the_my_pm_plant_scope(client, db, monkeypatch):
    setup_rows(db, monkeypatch)
    login_user(client, db, role="O&M Head", email="pm-scope-head@example.com")
    response = client.get(BASE, params={"month": MONTH, "assigned_plants": "true"})
    assert response.status_code == 403


def test_due_activities_unlock_without_earlier_approval(client,db,monkeypatch):
    plant, _, rows=setup_rows(db,monkeypatch)
    engineer(client,db,plant)
    seed_pm_photos(db, rows[1])
    s=state(client)
    assert s['INV-01']['status']=='Scheduled'
    assert s['INV-02']['can_submit'] and s['INV-02']['label']=='Overdue'
    assert s['INV-02']['blocker'] is None
    assert client.get(BASE,params={'month':MONTH,'site_code':'ALN01'}).status_code==404
    assert submit(client,rows[4]).status_code==404
    assert submit(client,rows[1],[]).status_code==422
    assert submit(client,rows[1],[{'result':'Not OK'}]*len(CHECKLISTS['Inverter'])).status_code==422
    assert submit(client,rows[1]).status_code==200
    s=state(client)
    assert s['INV-02']['status']=='Pending approval'
    assert s['INV-01']['status']=='Scheduled'
    assert s['INV-01']['can_submit']


def test_future_activity_unlocks_on_its_date_with_earlier_work_unfinished(client,db,monkeypatch):
    plant, _, rows=setup_rows(db,monkeypatch)
    later=PMTrackingActivity(plant_id=plant.id,equipment="Inverter",equipment_id="INV-05",
        scheduled_on=date(2026,11,30))
    rows[0].status="Returned"
    db.add(later);db.commit()

    engineer(client,db,plant,"advance-engineer@example.com")
    before=state(client)["INV-05"]
    assert before["label"]=="Locked" and before["blocker"]["id"]==str(rows[0].id)
    assert not before["can_submit"]

    monkeypatch.setattr("app.pmplan.tracking.business_today", lambda: date(2026,11,30))
    due=state(client)["INV-05"]
    assert due["label"]=="Due today" and due["blocker"] is None
    assert due["can_submit"]
    assert state(client)["INV-01"]["status"]=="Returned"


def test_head_can_approve_returned_activity_as_is_with_audited_reason(client,db,monkeypatch):
    plant, _, rows=setup_rows(db,monkeypatch)
    row=rows[0]
    original_checklist=[{"task":"Inspection recorded","result":"OK","note":""}]
    row.status="Returned"
    row.checklist=original_checklist
    row.inspected_on=date(2026,11,1)
    row.review_note="Returned in error"
    db.commit()

    engineer(client,db,plant,"returned-approval-engineer@example.com")
    assert not state(client)["INV-01"]["can_approve_returned"]
    denied=act(client,row,"approve_returned","The earlier decision was wrong")
    assert denied.status_code==409

    head=login_user(client,db,role="O&M Head",email="returned-approval-head@example.com")
    assert state(client)["INV-01"]["can_approve_returned"]
    missing_reason=act(client,row,"approve_returned")
    assert missing_reason.status_code==422
    approval=act(client,row,"approve_returned","Reviewed the original submission; approve as-is")
    assert approval.status_code==200,approval.text

    db.refresh(row)
    assert row.status=="Approved"
    assert row.checklist==original_checklist
    assert row.inspected_on==date(2026,11,1)
    assert row.reviewed_by==head.id
    assert row.review_note=="Reviewed the original submission; approve as-is"
    audit=db.scalar(select(AuditLog).where(
        AuditLog.action=="PM tracking: approve_returned",AuditLog.entity_id==str(row.id)))
    assert audit.before_state["status"]=="Returned"
    assert audit.before_state["review_note"]=="Returned in error"
    assert audit.after_state["status"]=="Approved"


def test_assignee_can_review_site_engineer_submission_for_assigned_plant(client, db, monkeypatch):
    plant, _, rows = setup_rows(db, monkeypatch)
    engineer(client, db, plant, "pm-review-engineer@example.com")
    seed_pm_photos(db, rows[0])
    assert submit(client, rows[0]).status_code == 200
    assert state(client)["INV-01"]["status"] == "Pending approval"

    assignee = login_user(client, db, role="Assignee", email="pm-review-assignee@example.com")
    db.add(PlantResponsibility(
        plant_id=plant.id, area="pm", assigned_user_id=assignee.id,
    ))
    db.commit()

    review = state(client)["INV-01"]
    assert review["can_review"] is True
    approval = act(client, rows[0], "approve", "Verified by plant PM Assignee")
    assert approval.status_code == 200, approval.text
    db.refresh(rows[0])
    assert rows[0].status == "Approved"
    assert rows[0].reviewed_by == assignee.id


@pytest.mark.parametrize("role", ["Assignee", "O&M Head"])
def test_assignee_and_head_submissions_are_auto_approved_and_unlock_next_activity(client,db,monkeypatch,role):
    _, _, rows=setup_rows(db,monkeypatch)
    actor=login_user(client,db,role=role,email=f"{role.replace('&','and').replace(' ','-').lower()}@example.com")
    seed_pm_photos(db, rows[0])

    before=state(client)
    assert before['INV-01']['can_submit']
    assert before['INV-02']['can_submit']
    assert submit(client,rows[0]).status_code==200

    after=state(client)
    assert after['INV-01']['status']=='Approved'
    assert after['INV-01']['reviewed_by']==str(actor.id)
    assert after['INV-01']['reviewed_name']==actor.display_name
    assert after['INV-01']['reviewed_at']
    assert after['INV-02']['can_submit']
    assert act(client,rows[0],'approve').status_code==409
    audit=db.scalar(select(AuditLog).where(
        AuditLog.action=='PM tracking: submit',AuditLog.entity_id==str(rows[0].id)))
    assert audit.after_state['status']=='Approved'


def test_unassigned_marker_and_future_activity(client,db,monkeypatch):
    plant, _, rows=setup_rows(db,monkeypatch)
    db.add(PMCyclePlan(plant_id=plant.id,phases=[{"phase":"ACCB","area":"Plant side","categories":["ACCB Panel"],"start_day":15,"days":1,"step_days":1}]))
    db.add(PMTrackingActivity(plant_id=plant.id,equipment="Earth pit",equipment_id="EARTH-01",scheduled_on=date(2026,11,27)))
    db.commit()
    engineer(client,db,plant)
    body=client.get(BASE,params={'month':MONTH}).json()
    assert len(body['plants'])==1 and body['plants'][0]['configured']
    assert any(x['source']=='cycle_plan' for x in body['legacy'])
    assert not state(client)['EARTH-01']['can_submit']
    assert len(CHECKLISTS['VCB']) == 22 and len(CHECKLISTS['IDT Transformer']) == 25
    assert 'Weather Station & UPS' not in CHECKLISTS and 'Fire & Safety' not in CHECKLISTS
    assert [len(CHECKLISTS[name]) for name in (
        '4 Pole + ACDB', 'Aux. Transformer', 'GSS VCB & Kiosk', 'GSS Switchyard'
    )] == [26,25,22,27]


def test_head_bulk_grant_is_atomic_and_scoped_to_selected_activities(client,db,monkeypatch):
    _, other, rows=setup_rows(db,monkeypatch)
    monkeypatch.setattr("app.pmplan.tracking.business_today", lambda: date(2026,11,1))
    other_target=PMTrackingActivity(plant_id=other.id,equipment="ACCB",equipment_id="ACCB-02",
        scheduled_on=date(2026,11,3))
    db.add(other_target);db.commit()
    ids=[rows[1].id,rows[2].id,other_target.id]

    login_user(client,db,role="Site Engineer",email="bulk-engineer@example.com")
    assert client.post(f"{BASE}/bulk-grant",json={"activity_ids":[str(ids[0])],"reason":"Testing"}).status_code==403
    assert client.get(f"{BASE}/bulk-grant-options",params={"month":MONTH}).status_code==403
    login_user(client,db,role="Assignee",email="bulk-assignee@example.com")
    assert client.post(f"{BASE}/bulk-grant",json={"activity_ids":[str(ids[0])],"reason":"Testing"}).status_code==403
    assert client.get(f"{BASE}/bulk-grant-options",params={"month":MONTH}).status_code==403

    login_user(client,db,role="O&M Head",email="bulk-head@example.com")
    options=client.get(f"{BASE}/bulk-grant-options",params={"month":MONTH})
    assert options.status_code==200,options.text
    option_ids={activity["id"] for activity in options.json()["activities"]}
    assert {str(rows[1].id),str(rows[2].id),str(rows[3].id),str(other_target.id)}.issubset(option_ids)
    assert str(rows[0].id) not in option_ids
    rejected=client.post(f"{BASE}/bulk-grant",json={
        "activity_ids":[str(rows[1].id),str(rows[0].id)],"reason":"Testing"})
    assert rejected.status_code==409
    db.refresh(rows[1])
    assert rows[1].permission=="None"

    response=client.post(f"{BASE}/bulk-grant",json={
        "activity_ids":[str(activity_id) for activity_id in ids],
        "reason":"Allow selected units to proceed during testing"})
    assert response.status_code==200,response.text
    assert response.json()["count"]==3
    all_activities=client.get(BASE,params={"month":MONTH}).json()["activities"]
    by_id={activity["id"]:activity for activity in all_activities}
    assert all(by_id[str(activity_id)]["permission"]=="Granted" for activity_id in ids)
    assert by_id[str(rows[0].id)]["status"]=="Scheduled"
    assert by_id[str(rows[0].id)]["permission"]=="None"
    assert by_id[str(rows[1].id)]["date"]=="2026-11-03"
    assert by_id[str(rows[3].id)]["blocker"]["id"]==str(rows[0].id)
    assert by_id[str(other_target.id)]["status"]=="Scheduled"
    assert db.scalar(select(AuditLog).where(
        AuditLog.action=="PM tracking: grant",
        AuditLog.entity_id==str(other_target.id))) is not None


def test_portfolio_summary_omits_details_without_changing_status(client,db,monkeypatch):
    plant, _, rows = setup_rows(db,monkeypatch)
    engineer(client,db,plant)
    seed_pm_photos(db, rows[0])
    assert submit(client,rows[0]).status_code==200
    full=client.get(BASE,params={'month':MONTH}).json()
    lite=client.get(BASE,params={'month':MONTH,'summary':True}).json()
    assert lite['as_of'] and lite['plants']==full['plants']
    assert len(lite['activities'])==len(full['activities'])
    for a,b in zip(lite['activities'],full['activities']):
        assert a=={k:b[k] for k in a}
        assert 'checks' not in a and 'checklist' not in a
    assert not any(a['label']=='Locked' for a in lite['activities'])
    assert next(a for a in lite['activities'] if a['equipment_id']=='INV-02')['label']=='Overdue'


def test_portfolio_date_and_compliance_filters(client, db, monkeypatch):
    monkeypatch.setattr("app.pmplan.tracking.business_today", lambda: date(2026, 12, 7))
    lkt = Plant(site_code="LKT01", plant_name="LKT Plant", status="active")
    behind = Plant(site_code="BHD01", plant_name="Behind Plant", status="active")
    not_started = Plant(site_code="NST01", plant_name="Not Started Plant", status="active")
    not_planned = Plant(site_code="NPL01", plant_name="Not Planned Plant", status="active")
    no_activity_plants = [
        Plant(site_code=f"NPL{i:02d}", plant_name=f"Not Planned {i:02d}", status="active")
        for i in range(2, 10)
    ]
    db.add_all([lkt, behind, not_started, not_planned, *no_activity_plants]); db.flush()
    rows = [
        PMTrackingActivity(plant_id=lkt.id, equipment="Inverter", equipment_id="INV 1",
                           scheduled_on=date(2026, 12, 1), status="Approved"),
        PMTrackingActivity(plant_id=lkt.id, equipment="Inverter", equipment_id="INV 2",
                           scheduled_on=date(2026, 12, 1), status="Approved"),
        *[PMTrackingActivity(plant_id=lkt.id, equipment="Inverter", equipment_id=f"INV {i}",
                            scheduled_on=date(2026, 12, 8)) for i in (7, 8, 9)],
        PMTrackingActivity(plant_id=behind.id, equipment="ACCB", equipment_id="ACCB 1",
                           scheduled_on=date(2026, 12, 5), status="Scheduled"),
        PMTrackingActivity(plant_id=not_started.id, equipment="VCB", equipment_id="VCB 1",
                           scheduled_on=date(2026, 12, 15), status="Scheduled"),
    ]
    db.add_all(rows); db.commit()
    login_user(client, db, role="O&M Head", email="pm-filter-head@example.com")

    response_sizes = {}

    def get(**params):
        response = client.get(BASE, params={"month": "2026-12", "summary": True, **params})
        assert response.status_code == 200, response.text
        response_sizes[params.get("date", params.get("compliance", "month"))] = len(response.content)
        return response.json()

    month = get()
    first = get(date="2026-12-01")
    assert [plant["site_code"] for plant in first["plants"]] == ["LKT01"]
    assert [activity["equipment_id"] for activity in first["activities"]] == ["INV 1", "INV 2"]
    assert len(first["activities"]) < len(month["activities"])
    assert response_sizes["2026-12-01"] < response_sizes["month"]
    eighth = get(date="2026-12-08")
    assert [activity["equipment_id"] for activity in eighth["activities"]] == ["INV 7", "INV 8", "INV 9"]
    empty = get(date="2026-12-06")
    assert empty["plants"] == [] and empty["activities"] == []

    assert [plant["site_code"] for plant in get(compliance="on_schedule")["plants"]] == ["LKT01"]
    assert [plant["site_code"] for plant in get(compliance="behind")["plants"]] == ["BHD01"]
    assert [plant["site_code"] for plant in get(compliance="not_started")["plants"]] == ["NST01"]
    unplanned = get(compliance="not_planned")["plants"]
    assert len(unplanned) == 9
    assert all(plant["site_code"].startswith("NPL") for plant in unplanned)
    combined = get(date="2026-12-08", compliance="on_schedule")
    assert [plant["site_code"] for plant in combined["plants"]] == ["LKT01"]
    assert len(combined["activities"]) == 3
    assert get(date="2026-12-01", compliance="behind")["plants"] == []
    assert client.get(BASE, params={"month": "2026-12", "date": "2026-11-30"}).status_code == 422


def test_recurring_plan_start_and_explicit_dates(client, db, monkeypatch):
    plant=Plant(site_code="ABH01",plant_name="ABHANERI",status="active")
    db.add(plant); db.flush()
    db.add(PMCyclePlan(plant_id=plant.id,notes="Imported\n[PM_TRACKING_START=2026-12-01]",phases=[
        {"phase":"Inverter","area":"Plant side","categories":["Inverter"],"start_day":1,"days":None,"step_days":2},
        {"phase":"IDT Transformer","area":"Plant side","categories":["Transformer"],"start_day":17,"days":1,"step_days":1},
    ]))
    db.add(PMTrackingActivity(plant_id=plant.id,equipment="Inverter",equipment_id="INV 7",scheduled_on=date(2026,12,8)))
    db.commit(); engineer(client,db,plant)
    nov=client.get(BASE,params={"month":"2026-11"}).json()
    assert not nov["plants"][0]["configured"] and not nov["legacy"] and not nov["activities"]
    dec=client.get(BASE,params={"month":"2026-12"}).json()
    assert dec["plants"][0]["configured"]
    assert [(a["equipment_id"],a["date"]) for a in dec["activities"]]==[("INV 7","2026-12-08")]
    assert not any(a.get("planPhase")=="Inverter" for a in dec["legacy"])
    assert any(a.get("planPhase")=="IDT Transformer" and a["date"]=="2026-12-17" for a in dec["legacy"])


def test_cycle_plan_split_categories_are_effective_only_from_december(client, db):
    from app.portal.service import _cycle_plan_calendar

    plant = Plant(site_code="ABH01", plant_name="ABHANERI", status="active")
    db.add(plant); db.flush()
    db.add(PMCyclePlan(plant_id=plant.id, phases=[
        {
            "phase": "4 Pole + ACDB + Aux. TX", "area": "Plant side",
            "categories": ["4 Pole + ACDB + Aux. TX"], "tracking_categories": ["4 Pole + ACDB", "Aux. Transformer"],
            "start_day": 1, "days": 1, "step_days": 1,
        },
        {
            "phase": "GSS visit", "area": "GSS",
            "categories": ["GSS visit"], "tracking_categories": ["GSS VCB & Kiosk", "GSS Switchyard"],
            "start_day": 2, "days": 1, "step_days": 1,
        },
    ]))
    db.commit()
    user = engineer(client, db, plant)
    codes = {plant.id: plant.site_code}
    names = {plant.id: plant.plant_name}

    november = _cycle_plan_calendar(
        db, user, [plant.id], date(2026, 11, 1), date(2026, 11, 30), codes, names, 100,
    )
    assert {entry["planPhase"] for entry in november} == {
        "4 Pole + ACDB + Aux. TX", "GSS visit",
    }

    december = _cycle_plan_calendar(
        db, user, [plant.id], date(2026, 12, 1), date(2026, 12, 31), codes, names, 100,
    )
    assert {entry["planPhase"] for entry in december} == {
        "4 Pole + ACDB", "Aux. Transformer", "GSS VCB & Kiosk", "GSS Switchyard",
    }


def test_split_equipment_and_historical_combined_checklist(client, db, monkeypatch):
    from app.pmplan.checklist_templates import HISTORICAL_CHECKLISTS
    from app.pmplan.tracking import CATEGORIES
    assert set(CATEGORIES) == set(CHECKLISTS)
    combined=HISTORICAL_CHECKLISTS['4 Pole + ACDB + Aux. TX']
    assert len(CHECKLISTS['4 Pole + ACDB']) == 26
    assert len(CHECKLISTS['Aux. Transformer']) == 25
    assert len(CHECKLISTS['GSS VCB & Kiosk']) == 22
    assert len(CHECKLISTS['GSS Switchyard']) == 27
    assert len(combined)==51 and len(HISTORICAL_CHECKLISTS['GSS visit'])==49
    monkeypatch.setattr('app.pmplan.tracking.business_today', lambda: date(2026,11,25))
    plant=Plant(site_code='ABH01',plant_name='ABHANERI',status='active'); db.add(plant); db.flush()
    row=PMTrackingActivity(plant_id=plant.id,equipment='4 Pole + ACDB + Aux. TX',equipment_id='4 Pole — structure inspection',scheduled_on=date(2026,11,1))
    db.add(row); db.commit(); engineer(client,db,plant)
    seed_pm_photos(db, row, combined)
    assert len(state(client)[row.equipment_id]['checks'])==51
    data=[{'result':'OK'} for _ in combined]; data[-1]={'result':'N/A'}
    assert submit(client,row,data).status_code==422
    data[-1]['note']='This measurement is not applicable to the installed transformer; approved site procedure verified.'
    assert submit(client,row,[{'result':'N/A','note':'not applicable'} for _ in combined]).status_code==422
    assert submit(client,row,data).status_code==200
    saved=state(client)[row.equipment_id]['checklist']
    assert len(saved)==51 and saved[-1]['result']=='N/A'
    login_user(client,db,role='O&M Head',email='reviewer@example.com')
    assert act(client,row,'approve').status_code==200


def test_returned_legacy_checklist_keeps_original_task_version(client,db,monkeypatch):
    plant,_,rows=setup_rows(db,monkeypatch)
    row=rows[0]; row.status='Returned'; row.checklist=[{'task':'Original monthly task','result':'Not OK','note':'Review requested'}]; db.commit()
    engineer(client,db,plant)
    seed_pm_photos(db, row)
    assert state(client)[row.equipment_id]['checks']==['Original monthly task']
    assert submit(client,row,[{'result':'OK'}]).status_code==200
    assert state(client)[row.equipment_id]['checklist'][0]['task']=='Original monthly task'


def test_returned_checklist_can_resubmit_after_all_required_photos_are_present(client, db, monkeypatch):
    plant, _, rows = setup_rows(db, monkeypatch)
    row = rows[0]
    row.status = "Returned"
    row.checklist = [
        {"id": _checklist_item_id(row.id, task), "task": task, "result": "OK", "note": ""}
        for task in CHECKLISTS[row.equipment]
    ]
    db.commit()
    engineer(client, db, plant, "pm-resubmit@example.com")

    checks = [{"result": "OK", "item_id": _checklist_item_id(row.id, task)}
              for task in CHECKLISTS[row.equipment]]
    missing_photos = submit(client, row, checks)
    assert missing_photos.status_code == 422
    assert "Before photo" in missing_photos.json()["detail"]
    db.refresh(row)
    assert row.status == "Returned"

    seed_pm_photos(db, row)
    resubmitted = submit(client, row, checks)
    assert resubmitted.status_code == 200, resubmitted.text
    db.refresh(row)
    assert row.status == "Pending approval"


def test_pm_submission_requires_before_photo_for_every_checkpoint(client, db, monkeypatch):
    monkeypatch.setattr("app.pmplan.tracking.business_today", lambda: date(2026, 11, 25))
    plant = Plant(site_code="PHOTO01", plant_name="PM Photo Plant", status="active")
    db.add(plant); db.flush()
    row = PMTrackingActivity(plant_id=plant.id, equipment="Inverter",
                             equipment_id="INV-01", scheduled_on=date(2026, 11, 1))
    db.add(row); db.commit()
    engineer(client, db, plant, "pm-photo@example.com")
    seed_pm_photos(db, row, CHECKLISTS["Inverter"][:-1])

    response = submit(client, row)
    assert response.status_code == 422
    assert "Before photo" in response.json()["detail"]
    db.refresh(row)
    assert row.status == "Scheduled"


def test_pm_submission_requires_both_phase_photo_sets_for_ok_but_not_for_na(client, db, monkeypatch):
    monkeypatch.setattr("app.pmplan.tracking.business_today", lambda: date(2026, 11, 25))
    plant = Plant(site_code="PHOTO03", plant_name="PM Photo Sets", status="active")
    db.add(plant); db.flush()
    row = PMTrackingActivity(plant_id=plant.id, equipment="Inverter",
                             equipment_id="INV-03", scheduled_on=date(2026, 11, 1))
    db.add(row); db.commit()
    engineer(client, db, plant, "pm-photo-sets@example.com")
    task = CHECKLISTS["Inverter"][0]
    item_id = _checklist_item_id(row.id, task)
    checks = [
        {"result": "OK"} if index == 0 else {"result": "N/A", "note": "Not applicable"}
        for index, _ in enumerate(CHECKLISTS["Inverter"])
    ]

    db.add(SitePhoto(plant_id=plant.id, uploader_name="Test Engineer", category="pm",
                     link_type="pm", link_id=str(row.id), storage_path="pm/before-1.webp",
                     file_name="before-1.webp", content_type="image/webp", size_bytes=100,
                     phase="before", slot=1, checklist_item_id=item_id))
    db.commit()
    response = submit(client, row, checks)
    assert response.status_code == 422 and "After photo" in response.json()["detail"]

    db.add_all([
        SitePhoto(plant_id=plant.id, uploader_name="Test Engineer", category="pm",
                  link_type="pm", link_id=str(row.id), storage_path=f"pm/after-{slot}.webp",
                  file_name=f"after-{slot}.webp", content_type="image/webp", size_bytes=100,
                  phase="after", slot=slot, checklist_item_id=item_id)
        for slot in PM_SLOTS
    ])
    db.commit()
    response = submit(client, row, checks)
    assert response.status_code == 200, response.text


def test_pm_submission_allows_after_photos_to_be_captured_after_rectification(client, db, monkeypatch):
    monkeypatch.setattr("app.pmplan.tracking.business_today", lambda: date(2026, 11, 25))
    plant = Plant(site_code="PHOTO02", plant_name="PM After Plant", status="active")
    db.add(plant); db.flush()
    row = PMTrackingActivity(plant_id=plant.id, equipment="Inverter",
                             equipment_id="INV-02", scheduled_on=date(2026, 11, 1))
    db.add(row); db.commit()
    engineer(client, db, plant, "pm-after@example.com")
    seed_pm_photos(db, row, after_tasks=CHECKLISTS["Inverter"][1:])

    response = submit(client, row, [
        {"result": "Not OK", "note": "Loose termination"}
        if index == 0 else {"result": "OK"}
        for index, _ in enumerate(CHECKLISTS["Inverter"])
    ])
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "Pending approval"


def test_daily_filter_keeps_legacy_only_work_and_cycle_markers(client, db, monkeypatch):
    from app.core.models import OMTask
    monkeypatch.setattr("app.pmplan.tracking.business_today", lambda: date(2026, 12, 5))
    login_user(client, db, role="O&M Head", email="legacy-daily@example.com")
    legacy = Plant(site_code="LEG01", plant_name="Legacy only", status="active")
    marker = Plant(site_code="PLN01", plant_name="Plan only", status="active")
    empty = Plant(site_code="EMP01", plant_name="No work", status="active")
    db.add_all([legacy, marker, empty]); db.flush()
    db.add(OMTask(plant_id=legacy.id, work_order_no="LEG-DAY-01", task_name="Inverter PM", task_type="Inverter", due_on=date(2026,12,5), status="Scheduled"))
    db.add(PMCyclePlan(plant_id=marker.id, phases=[{"phase":"ACCB","area":"Plant side","categories":["ACCB Panel"],"start_day":5,"days":1,"step_days":1}]))
    db.commit()
    r = client.get(BASE, params={"month":"2026-12","date":"2026-12-05"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert {p["site_code"] for p in body["plants"]} == {"LEG01", "PLN01"}
    assert {x["source"] for x in body["legacy"]} == {"database", "cycle_plan"}
    assert not body["activities"]
    assert all(x["date"] == "2026-12-05" for x in body["legacy"])
    assert client.get(BASE, params={"month":"2026-12","date":"2026-12-06"}).json()["plants"] == []
    engineer(client, db, legacy, "legacy-daily-se@example.com")
    scoped = client.get(BASE, params={"month":"2026-12","date":"2026-12-05"}).json()
    assert {p["site_code"] for p in scoped["plants"]} == {"LEG01"}
