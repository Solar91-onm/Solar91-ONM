"""Equipment ranking is internal and never modifies ticket severity."""
import pytest
from sqlalchemy import select
from app.core.models import Issue
from app.issues.repository import equipment_priority_rank

@pytest.mark.parametrize('equipment,expected', [('Inverter',1),(' VCB ',1),('Transmission Line',1),('Water Pump',2),('LA',2),('Communication System',3),('Modules cleaning',3),('CCTV',4),('Street light',4),('Other',4),('MMS',5),('MMS and Modules tightness',5),('Foundation',5)])
def test_equipment_rank(db,equipment,expected):
    issue=Issue(ticket_no='RANK-1',vertical=equipment,severity='Medium',description='Test',status='Open')
    db.add(issue);db.flush()
    assert db.scalar(select(equipment_priority_rank()).where(Issue.id==issue.id))==expected
    assert issue.severity=='Medium'
