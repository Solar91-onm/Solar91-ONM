from datetime import date
from io import BytesIO

from openpyxl import load_workbook
from app.core.models import Plant, PlantResponsibility
from app.core.timeutil import business_today
from app.pmplan.tracking import PMTrackingActivity
from tests.conftest import login_user


def test_overview_checklist_counts_and_scope(client, db):
    login_user(client, db)
    today = business_today()
    p = Plant(site_code='PMA01', plant_name='A')
    q = Plant(site_code='PMB01', plant_name='B')
    db.add_all([p,q]); db.commit()
    a = PMTrackingActivity(plant_id=p.id,equipment='Inverter',equipment_id='INV1',scheduled_on=today,status='Pending approval')
    b = PMTrackingActivity(plant_id=q.id,equipment='Inverter',equipment_id='INV2',scheduled_on=today,status='Approved')
    db.add_all([a,b]); db.commit()
    r = client.get('/api/portal/overview/range?period=month')
    assert r.status_code == 200, r.text
    data = r.json()
    assert data['totals']['pmChecklist']['scheduled'] == 2
    assert data['totals']['pmChecklist']['approved'] == 1
    assert data['totals']['pmChecklist']['pendingApproval'] == 1
    assert data['totals']['pmCompleted'] == 0
    before = client.get('/api/portal/overview?version_only=true').json()['dataVersion']
    approved = client.post(f'/api/pm-plan/tracking/{a.id}/action', json={'action': 'approve'})
    assert approved.status_code == 200, approved.text
    after = client.get('/api/portal/overview?version_only=true').json()['dataVersion']
    assert before != after
    user = login_user(client, db, role='Assignee', email='checklist-scope@example.com')
    db.add(PlantResponsibility(plant_id=p.id, area="pm", assigned_user_id=user.id))
    db.commit()
    r = client.get('/api/portal/overview/range?period=month')
    assert r.status_code == 200, r.text
    assert r.json()['totals']['pmChecklist']['scheduled'] == 1
    assert r.json()['totals']['pmChecklist']['approved'] == 1
    assert next(x for x in r.json()['rows'] if x['plant']['site_code']=='PMB01')['profile']['pmChecklist'] is None


def test_split_activity_counts_are_in_portal_and_pm_month_views(client, db, monkeypatch):
    from app.pmplan.tracking import CATEGORIES
    from app.core.models import PMCyclePlan

    month_day = date(2026, 12, 10)
    monkeypatch.setattr("app.portal.service.business_today", lambda: month_day)
    monkeypatch.setattr("app.pmplan.tracking.business_today", lambda: month_day)
    login_user(client, db)
    plant = Plant(site_code="PMS01", plant_name="Split activity plant", status="active")
    db.add(plant)
    db.flush()
    categories = (
        "4 Pole + ACDB", "Aux. Transformer", "GSS VCB & Kiosk", "GSS Switchyard",
    )
    db.add_all([
        PMTrackingActivity(
            plant_id=plant.id, equipment=equipment,
            equipment_id=f"{equipment} — plant visit", scheduled_on=date(2026, 12, 5),
            status="Approved" if index == 0 else "Pending approval",
        )
        for index, equipment in enumerate(categories)
    ])
    db.add(PMCyclePlan(plant_id=plant.id, phases=[]))
    db.commit()

    overview = client.get("/api/portal/overview")
    assert overview.status_code == 200, overview.text
    totals = overview.json()["totals"]["pmChecklist"]
    assert totals["scheduled"] == 4
    assert totals["approved"] == 1
    assert totals["pendingApproval"] == 3

    tracking = client.get("/api/pm-plan/tracking", params={"month": "2026-12", "site_code": plant.site_code})
    assert tracking.status_code == 200, tracking.text
    body = tracking.json()
    assert set(categories).issubset(body["categories"])
    assert set(CATEGORIES) == set(body["covered"])
    assert sorted(activity["equipment"] for activity in body["activities"]) == sorted(categories)

    exported = client.get(
        "/api/pm-plan/tracking/summary/export", params={"month": "2026-12"},
    )
    assert exported.status_code == 200, exported.text
    workbook = load_workbook(BytesIO(exported.content), read_only=True, data_only=True)
    summary = workbook["Plant Summary"]
    assert summary.cell(2, 4).value == 4
    assert summary.cell(2, 5).value == 1
    matrix_headers = next(workbook["Equipment Matrix"].iter_rows(values_only=True))
    assert set(categories).issubset(matrix_headers)
    assert "4 Pole + ACDB + Aux. TX" not in matrix_headers

    for month in ("2026-12", "2027-01"):
        if month == "2027-01":
            db.add_all([
                PMTrackingActivity(
                    plant_id=plant.id, equipment=equipment, equipment_id=f"{equipment} — plant visit",
                    scheduled_on=date.fromisoformat(month + "-05"),
                )
                for equipment in categories
            ])
            db.commit()
        monthly = client.get(
            "/api/pm-plan/tracking",
            params={"month": month, "site_code": plant.site_code, "summary": True},
        )
        assert monthly.status_code == 200, monthly.text
        assert len(monthly.json()["activities"]) == 4
