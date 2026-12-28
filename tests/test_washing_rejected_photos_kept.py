"""A rejected module cleaning entry loses its table count, never its photographs.

Reported on the Record Module Cleaning sheet: rejecting a day made that day's photos vanish. The
server never deleted them -- rejection only changes ``review_status`` -- but the sheet skipped
Rejected reports entirely, so the date showed as a blank row with no gallery. These tests pin both
halves: the evidence survives a rejection on the server, and the sheet draws a rejected entry's
gallery (read-only) on its date while leaving its count out.
"""
from __future__ import annotations

import uuid
from datetime import timedelta
from pathlib import Path

from app.core.models import WashingDailyReport
from app.core.timeutil import business_today
from tests import conftest
from tests.test_washing_cycles import BASE, _plant, _setup_cycle_users, _stub_washing_storage
from tests.test_washing_day_evidence import _engineer, _photo

ROOT = Path(__file__).resolve().parents[1]
CAL_JS = (ROOT / "assets/js/operations-calendar.js").read_text(encoding="utf-8")


def test_rejecting_a_day_keeps_its_photos_on_the_report(client, db, monkeypatch):
    _stub_washing_storage(monkeypatch)
    plant = _plant(db)
    head, _assignee = _setup_cycle_users(client, db, plant)
    _engineer(client, db, plant)
    day = (business_today() - timedelta(days=2)).isoformat()
    report = client.post(f"{BASE}/daily-reports", json={
        "plant_id": str(plant.id), "job_status": "Done", "tables_cleaned": 2, "report_date": day,
    }).json()
    assert _photo(client, report["id"], "before").status_code == 200
    assert _photo(client, report["id"], "after").status_code == 200

    conftest._CURRENT_USER = head
    rejected = client.post(f"{BASE}/daily-reports/{report['id']}/review",
                           json={"decision": "Reject", "remarks": "Wrong tables"})
    assert rejected.status_code == 200, rejected.text
    body = rejected.json()
    assert body["review_status"] == "Rejected"
    # The photos are still listed on the report the sheet reads ...
    assert body["has_before"] is True and body["has_after"] is True
    assert {e["kind"] for e in body["evidence"]} >= {"before", "after"}
    # ... and are still stored on the row itself.
    db.expire_all()
    stored = db.get(WashingDailyReport, uuid.UUID(report["id"]))
    assert len([e for e in stored.evidence if e.get("kind") in {"before", "after"}]) == 2
    # The rejected entry stays in the overview the sheet is built from, so its gallery can be drawn.
    rows = client.get(f"{BASE}/overview").json()["reports"]
    assert any(r["id"] == report["id"] and r["review_status"] == "Rejected" for r in rows)


def test_the_sheet_draws_a_rejected_entrys_photos_on_its_date():
    assert "function renderRejectedEntries(state, row)" in CAL_JS
    assert 'if (report.review_status !== "Rejected") return;' in CAL_JS
    # Attached to both an open (re-enterable) date and a date that already holds the corrected entry.
    assert "rejected: takeRejected(date) });" in CAL_JS
    assert "numbers: plan.numbers, rejected: takeRejected(date)," in CAL_JS
    assert CAL_JS.count("renderRejectedEntries(state, row)") == 3  # definition + two call sites
    # The gallery is the ordinary one, which takes its upload/remove rights from the server
    # (can_add_evidence is false on a Rejected report), so the photos are read-only.
    block = CAL_JS[CAL_JS.index("function renderRejectedEntries"):]
    block = block[:block.index("function renderRecordPhotos")]
    assert "renderRecordPhotos(state, report)" in block


def test_a_rejected_entry_still_contributes_no_count_to_the_sheet():
    # The count stays out: saved rows and the cycle ledger both still skip Rejected reports.
    assert 'if (report.review_status === "Rejected") return;' in CAL_JS
    assert 'report.review_status !== "Rejected" && !isExtraReport(report);' in CAL_JS
