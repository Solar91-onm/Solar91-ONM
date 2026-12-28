"""Issues have three levels (Critical, Medium, Low); old High reads as Critical; resolved tickets are "Solved".

Until 2026-12-28 there were two levels and "Low" was an alias for Medium. Low is now a level of
its own, surfaced in the register as the "Type" column. "High" is still folded into Critical: it
was never offered in the UI, only imported from older sheets, and folding it up keeps an urgent
ticket urgent. The tests below pin both halves of that -- the new level, and the alias that stays.
"""
from __future__ import annotations

import io

from openpyxl import load_workbook

from app.core.models import Issue, Plant
from app.field.router import run_operational_search
from app.issues.schemas import normalize_issue_severity
from tests.conftest import seed_work_categories, login_user


def _plant(db):
    plant = Plant(site_code="LVL01", plant_name="Level Plant")
    db.add(plant); db.commit(); db.refresh(plant)
    return plant


def test_old_values_map_to_the_three_levels():
    assert [normalize_issue_severity(v) for v in ("High", "critical", " low ", "Medium", "LOW")] == \
        ["Critical", "Critical", "Low", "Medium", "Low"]


def test_low_is_saved_as_low_and_unknown_levels_are_rejected(client, db):
    plant = _plant(db)
    login_user(client, db)
    base = {"plant_id": str(plant.id), "vertical": "Inverter", "description": "Fault"}
    low = client.post("/api/issues", json={**base, "severity": "Low"})
    assert low.status_code in (200, 201), low.text
    assert low.json()["severity"] == "Low", "Low is its own level now, not an alias for Medium"
    assert db.query(Issue).filter_by(ticket_no=low.json()["ticket_no"]).one().severity == "Low"
    high = client.post("/api/issues", json={**base, "severity": "High"})
    assert high.status_code in (200, 201), high.text
    assert high.json()["severity"] == "Critical", "High stays folded into Critical"
    bad = client.post("/api/issues", json={**base, "severity": "Minor"})
    assert bad.status_code == 422 and "Critical, Medium or Low" in bad.text


def test_each_level_shows_and_filters_as_itself(client, db):
    plant = _plant(db)
    login_user(client, db)
    db.add_all([
        Issue(ticket_no="OLD-LOW", plant_id=plant.id, vertical="Inverter", description="legacy", severity="Low", status="Open"),
        Issue(ticket_no="OLD-HIGH", plant_id=plant.id, vertical="Inverter", description="legacy", severity="High", status="Open"),
        Issue(ticket_no="OLD-MED", plant_id=plant.id, vertical="Inverter", description="legacy", severity="Medium", status="Open"),
    ]); db.commit()
    rows = {r["ticket_no"]: r["severity"] for r in client.get("/api/issues").json()}
    assert rows == {"OLD-LOW": "Low", "OLD-HIGH": "Critical", "OLD-MED": "Medium"}
    # Each filter returns its own level only -- Medium no longer sweeps up Low with it.
    assert [r["ticket_no"] for r in client.get("/api/issues", params={"severity": "Low"}).json()] == ["OLD-LOW"]
    assert [r["ticket_no"] for r in client.get("/api/issues", params={"severity": "Medium"}).json()] == ["OLD-MED"]
    # A stored "High" is still reachable through the Critical filter.
    assert [r["ticket_no"] for r in client.get("/api/issues", params={"severity": "Critical"}).json()] == ["OLD-HIGH"]


def test_upload_template_offers_three_levels_and_imports_low_as_low(client, db):
    _plant(db)
    seed_work_categories(db)
    login_user(client, db)
    wb = load_workbook(io.BytesIO(client.get("/api/issues/import/template").content))
    formulas = [dv.formula1 for ws in wb.worksheets for dv in ws.data_validations.dataValidation]
    assert '"Critical,Medium,Low"' in formulas
    csv_text = ("Site code,Issue category,Problem,Description,Severity,Occurred on,Target date,Assignee email\n"
                "LVL01,Inverter,,Old sheet row,Low,,,\n")
    r = client.post("/api/issues/import?dry_run=false", files={"file": ("i.csv", csv_text.encode(), "text/csv")})
    assert r.status_code == 200 and r.json()["saved"] == 1, r.text
    assert db.query(Issue).filter_by(description="Old sheet row").one().severity == "Low"


def test_search_shows_resolved_tickets_as_solved(client, db):
    plant = _plant(db)
    head = login_user(client, db)
    db.add_all([
        Issue(ticket_no="S-OPEN", plant_id=plant.id, vertical="Inverter", description="inverter trip", severity="Critical", status="Open"),
        Issue(ticket_no="S-DONE", plant_id=plant.id, vertical="Inverter", description="inverter trip", severity="Critical", status="Resolved"),
        Issue(ticket_no="S-OLD", plant_id=plant.id, vertical="Inverter", description="inverter trip", severity="Low", status="Open"),
    ]); db.commit()
    res = run_operational_search(db, head, "inverter trip")
    by_ticket = {r.get("ticket"): r["severity"] for r in res["records"] if r.get("ticket")}
    assert by_ticket == {"S-OPEN": "Critical", "S-DONE": "Solved", "S-OLD": "Low"}
    assert res["facets"]["severity"] == {"Critical": 1, "Solved": 1, "Low": 1}
    solved = run_operational_search(db, head, "inverter trip", severity="Solved")
    assert [r.get("ticket") for r in solved["records"]] == ["S-DONE"]
    assert [r.get("ticket") for r in run_operational_search(db, head, "solved inverter")["records"]] == ["S-DONE"]


# Removed with the frontend bundle they asserted on (the portal replaced it):
#   test_frontend_levels_show_solved_and_keep_old_low_tickets_at_medium
# The backend behaviour they sat beside is still covered by the tests above.
