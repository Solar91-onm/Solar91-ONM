from datetime import datetime, timedelta, timezone

from app.core.models import Issue
from app.issues.repository import IssueRepository
from tests.conftest import grant_assignee_plants, login_user
from tests.test_issue_status_counts import make_plant


def test_equipment_order_before_pagination_and_scope(client, db):
    plant = make_plant(db, 'RANK-A')
    other = make_plant(db, 'RANK-B')
    now = datetime.now(timezone.utc)
    equipment = [' inverter ', 'Water Pump', 'Communication System', 'CCTV', 'MMS and Modules tightness', 'custom equipment', 'String']
    for i, name in enumerate(equipment):
        db.add(Issue(plant_id=plant.id, ticket_no=f'RANK-{i}', vertical=name,
                     severity='Medium', description='Test', status='Open', created_at=now+timedelta(minutes=i)))
    db.add(Issue(plant_id=other.id, ticket_no='RANK-OTHER', vertical='Inverter', severity='Critical', description='Outside scope', status='Open'))
    db.commit()
    engineer = login_user(client, db, role='Site Engineer', name='Rank Engineer')
    grant_assignee_plants(db, engineer.id, plant.id)
    # A Site Engineer may not read the register portfolio-wide (app/issues/router.py), so the read
    # names the plant. The point of the test is the ordering across pages, which is unaffected.
    assert client.get('/api/issues?limit=2').status_code == 403
    rows = []
    for offset in (0, 2, 4, 6):
        response = client.get(f'/api/issues?limit=2&offset={offset}&site_code={plant.site_code}')
        assert response.status_code == 200, response.text
        rows.extend(response.json())
    # Equipment priority first, then the oldest ticket inside each rank, so the longest
    # outstanding issue on the most critical equipment leads. Ranks here are inverter/String 1,
    # Water Pump 2, Communication System 3, CCTV 4, MMS 5; unrecognised equipment takes the
    # middle rank 4, which is why custom equipment sorts with CCTV and ahead of MMS.
    assert [r['ticket_no'] for r in rows] == ['RANK-0','RANK-6','RANK-1','RANK-2','RANK-3','RANK-5','RANK-4']
    assert all(r['severity']=='Medium' and r['status']=='Open' for r in rows)
    assert all('triage_priority' not in r and 'operational_priority' not in r for r in rows)
    # Existing repository callers keep chronological ordering unless they request priority.
    assert IssueRepository(db).list(plant_id=plant.id, limit=1)[0].ticket_no == 'RANK-6'
