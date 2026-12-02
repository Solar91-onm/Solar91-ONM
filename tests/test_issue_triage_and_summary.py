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
        ('String', 'Medium'), ('Modules cleaning', 'Medium'), ('CCTV', 'Medium'),
        ('CCTV', 'Critical')]):
        row = Issue(plant_id=mine.id, ticket_no=f'TR-{i}', vertical=equipment,
                    severity=severity, description='Fault', status='In Progress',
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
    url='/api/issues?triage_order=true&action_summary=true'
    response=client.get(url+'&limit=2')
    assert response.status_code==200,response.text
    items=response.json()
    assert [r['triage_priority'] for r in items]==[1,1]
    assert {r['ticket_no'] for r in items}=={'TR-0','TR-5'}
    action=next(r for r in items if r['ticket_no']=='TR-0')
    assert action['action_count']==2 and action['latest_action']['day_status']=='Waiting for parts'
    assert action['latest_action']['next_expected_on']=='2026-12-03'
    assert 'note' not in action['latest_action']
    assert action['severity']=='Medium'
    for rank in range(2,6):
        filtered=client.get(url+f'&triage_priority={rank}').json()
        assert len(filtered)==1 and filtered[0]['triage_priority']==rank
        assert filtered[0]['action_count']==0 and filtered[0]['latest_action'] is None
