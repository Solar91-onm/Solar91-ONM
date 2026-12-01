from __future__ import annotations

import io
from datetime import date

from openpyxl import load_workbook

from app.core.models import Issue, Plant
from app.issues.importer import EXPORT_HEADERS
from tests.conftest import login_user


def test_issue_export_has_one_status_appropriate_resolution_date(client, db):
    login_user(client, db, role="O&M Head", email="issue-export-date-head@example.com")
    plant = Plant(site_code="EXD01", plant_name="Export Date Plant")
    db.add(plant)
    db.flush()
    rows = [
        Issue(ticket_no="EXD-RESOLVED", plant_id=plant.id, description="Fixed issue",
              severity="Medium", status="Resolved", vertical="Inverter",
              fixed_on=date(2026, 3, 4)),
        Issue(ticket_no="EXD-CLOSED", plant_id=plant.id, description="Verified issue",
              severity="Medium", status="Closed", vertical="Inverter",
              fixed_on=date(2026, 3, 4), closed_on=date(2026, 3, 7)),
        Issue(ticket_no="EXD-DIRECT", plant_id=plant.id, description="Directly closed issue",
              severity="Medium", status="Closed", vertical="Inverter",
              closed_on=date(2026, 3, 8)),
        Issue(ticket_no="EXD-LEGACY", plant_id=plant.id, description="Legacy fixed issue",
              severity="Medium", status="Resolved", vertical="Inverter",
              closed_on=date(2025, 11, 12)),
        Issue(ticket_no="EXD-OPEN", plant_id=plant.id, description="Open issue with stale dates",
              severity="Medium", status="Open", vertical="Inverter",
              fixed_on=date(2026, 3, 4), closed_on=date(2026, 3, 7)),
    ]
    db.add_all(rows)
    db.commit()

    response = client.get("/api/issues/export")
    assert response.status_code == 200, response.text
    workbook = load_workbook(io.BytesIO(response.content), data_only=True)
    sheet = workbook["Site issues"]
    headers = [cell.value for cell in sheet[1]]
    assert headers == list(EXPORT_HEADERS)
    assert headers.count("Fixed / Closed On") == 1
    assert "Fixed on" not in headers and "Closed on" not in headers

    date_index = headers.index("Fixed / Closed On")
    ticket_index = headers.index("Ticket")
    records = {
        row[ticket_index]: row
        for row in sheet.iter_rows(min_row=2, values_only=True)
    }
    def as_date(value):
        return value.date() if hasattr(value, "date") else value

    assert as_date(records["EXD-RESOLVED"][date_index]) == date(2026, 3, 4)
    assert as_date(records["EXD-CLOSED"][date_index]) == date(2026, 3, 7)
    assert as_date(records["EXD-DIRECT"][date_index]) == date(2026, 3, 8)
    assert as_date(records["EXD-LEGACY"][date_index]) == date(2025, 11, 12)
    assert records["EXD-OPEN"][date_index] is None
    assert sheet.cell(row=2, column=date_index + 1).number_format == "DD-MM-YYYY"
    assert len(records) == len(rows)
