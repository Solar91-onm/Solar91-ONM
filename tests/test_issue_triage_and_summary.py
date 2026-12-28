"""The register triage is ordered before pagination and is scoped to authorized plants."""
from datetime import datetime, date, timezone, timedelta
from app.core.models import Issue, IssueHistory
from tests.test_issue_status_counts import make_plant
from tests.conftest import login_user, grant_assignee_plants


def test_priority_order_and_action_summary_are_scoped(client, db):
    mine = make_plant(db, 'TRIAGE-A')
    other = make_plant(db, 'TRIAGE-B')
    login_user(client, db, role='O&M Head', name='Triage Head')
    now = datetime.now(timezone.utc)
    rows = []
    for i, (equipment, severity) in enumerate([
        ('Grid side tripping and voltage issue', 'Medium'), ('Inverter', 'Medium'),
        ('MMS', 'Medium'), ('Modules cleaning', 'Medium'), ('CCTV', 'Critical'),
        ('Inverter', 'Medium')]):
        row = Issue(plant_id=mine.id, ticket_no=f'TR-{i}', vertical=equipment,
                    severity=severity, description='Fault', status='In Progress',
                    equipment_running=False if i == 5 else None,
                    created_at=now+timedelta(minutes=i))
        rows.append(row)
        db.add(row)
    db.add(Issue(plant_id=other.id,ticket_no='TR-OTHER',vertical='Inverter',severity='Critical',description='Other plant',status='Open'))
    db.flush()
    for i in range(2):
        db.add(IssueHistory(issue_id=rows[0].id,action='issue.progress',note='Private action text',
                           day_status='Waiting for parts' if i else 'Worked',
                           work_date=date(2026,12,1),next_expected_on=date(2026,12,3),
                           created_at=now+timedelta(minutes=i)))
    db.add(IssueHistory(issue_id=rows[0].id,action='issue.created',note='Not a work action'))
    db.commit()
    engineer = login_user(client, db, role='Site Engineer', name='Triage Engineer')
    grant_assignee_plants(db, engineer.id, mine.id)
    # A Site Engineer may not read the register portfolio-wide (app/issues/router.py), so the read
    # names the plant. The last assertion below still proves the other plant stays out of it.
    assert client.get('/api/issues?action_summary=true&limit=2').status_code == 403
    url='/api/issues?action_summary=true&site_code='+mine.site_code
    response=client.get(url+'&limit=2')
    assert response.status_code==200,response.text
    items=response.json()
    # The Critical ticket leads the first page even though CCTV ranks low; the rest keep the
    # equipment priority order.
    assert [r['equipment_rank'] for r in items]==[4,1]
    assert [r['ticket_no'] for r in items]==['TR-4','TR-0']
    action=next(r for r in client.get(url+'&limit=20').json() if r['ticket_no']=='TR-0')
    assert action['action_count']==2 and action['latest_action']['day_status']=='Waiting for parts'
    assert action['latest_action']['next_expected_on']=='2026-12-03'
    assert action['latest_action']['note']=='Private action text'
    assert action['severity']=='Medium'
    all_rows=client.get(url+'&limit=20').json()
    assert [r['equipment_rank'] for r in all_rows]==[4,1,1,1,3,5]
    assert all(r['ticket_no']!='TR-OTHER' for r in all_rows)
    assert all(r['action_count']==0 for r in all_rows if r['ticket_no']!='TR-0')
