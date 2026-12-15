"""The PM Overview "all plants" table's default order and its "Recently updated" sort.

Covers only the backend's `last_pm_at` field (one timestamp per plant, used by the frontend's
sort), not the sort itself, which is plain JS array sorting already covered by hand-testing in
the browser. What matters here: the stamp reflects the latest submission *or* review, it is
scoped to the activities the request actually read (the month, or a single day when `date` is
given), and reading it never costs an extra query per activity.
"""
from datetime import date, datetime, timezone

from sqlalchemy import event

from app.core.models import Plant
from app.pmplan import tracking
from tests.conftest import login_user

BASE = "/api/pm-plan/tracking"


def _plant(db, code):
    p = Plant(site_code=code, plant_name=f"Plant {code}", status="active")
    db.add(p)
    db.flush()
    return p


def test_a_plant_with_no_pm_movement_has_no_stamp(client, db, monkeypatch):
    monkeypatch.setattr(tracking, "business_today", lambda: date(2026, 11, 25))
    login_user(client, db, role="O&M Head", email="pm-sort-a@example.com")
    plant = _plant(db, "SRT01")
    # Only scheduled -- never submitted or reviewed.
    db.add(tracking.PMTrackingActivity(plant_id=plant.id, equipment="Inverter",
                                        equipment_id="INV-01", scheduled_on=date(2026, 11, 10)))
    db.commit()

    r = client.get(BASE, params={"month": "2026-11", "summary": True})
    assert r.status_code == 200, r.text
    row = next(p for p in r.json()["plants"] if p["site_code"] == "SRT01")
    assert "last_pm_at" in row
    assert row["last_pm_at"] is None


def test_the_stamp_follows_the_latest_submission_or_review(client, db, monkeypatch):
    monkeypatch.setattr(tracking, "business_today", lambda: date(2026, 11, 25))
    login_user(client, db, role="O&M Head", email="pm-sort-b@example.com")
    early = _plant(db, "SRT02")
    late = _plant(db, "SRT03")
    submitted_early = datetime(2026, 11, 5, 9, 0, tzinfo=timezone.utc)
    submitted_late = datetime(2026, 11, 20, 9, 0, tzinfo=timezone.utc)
    db.add_all([
        tracking.PMTrackingActivity(plant_id=early.id, equipment="Inverter", equipment_id="INV-01",
                                     scheduled_on=date(2026, 11, 5), status="Pending approval",
                                     submitted_at=submitted_early),
        tracking.PMTrackingActivity(plant_id=late.id, equipment="Inverter", equipment_id="INV-01",
                                     scheduled_on=date(2026, 11, 20), status="Pending approval",
                                     submitted_at=submitted_late),
    ])
    db.commit()

    # SQLite (the test database) drops the UTC offset it was given on a DateTime(timezone=True)
    # column, so the stamp round-trips naive; compare the naive stamp, not the "+00:00" suffix
    # Postgres would keep in production.
    r = client.get(BASE, params={"month": "2026-11", "summary": True})
    rows = {p["site_code"]: p for p in r.json()["plants"]}
    assert rows["SRT02"]["last_pm_at"].startswith("2026-11-05T09:00:00")
    assert rows["SRT03"]["last_pm_at"].startswith("2026-11-20T09:00:00")

    # A later review of the earlier-submitted plant is "movement" too, and should overtake it.
    row = next(a for a in db.query(tracking.PMTrackingActivity).all() if a.plant_id == early.id)
    row.reviewed_at = datetime(2026, 11, 22, 9, 0, tzinfo=timezone.utc)
    db.commit()
    r = client.get(BASE, params={"month": "2026-11", "summary": True})
    rows = {p["site_code"]: p for p in r.json()["plants"]}
    assert rows["SRT02"]["last_pm_at"].startswith("2026-11-22T09:00:00")


def test_the_stamp_is_scoped_to_the_month_being_viewed(client, db, monkeypatch):
    monkeypatch.setattr(tracking, "business_today", lambda: date(2026, 12, 10))
    login_user(client, db, role="O&M Head", email="pm-sort-c@example.com")
    plant = _plant(db, "SRT04")
    db.add(tracking.PMTrackingActivity(
        plant_id=plant.id, equipment="Inverter", equipment_id="INV-01",
        scheduled_on=date(2026, 11, 28), status="Pending approval",
        submitted_at=datetime(2026, 11, 28, 9, 0, tzinfo=timezone.utc)))
    db.commit()

    december = client.get(BASE, params={"month": "2026-12", "summary": True})
    row = next(p for p in december.json()["plants"] if p["site_code"] == "SRT04")
    assert row["last_pm_at"] is None

    november = client.get(BASE, params={"month": "2026-11", "summary": True})
    row = next(p for p in november.json()["plants"] if p["site_code"] == "SRT04")
    assert row["last_pm_at"].startswith("2026-11-28T09:00:00")


def test_reading_the_stamp_adds_no_query_per_activity(client, db, monkeypatch):
    """N+1 regression guard: 33 activities across plants must not cost 33 extra reads."""
    monkeypatch.setattr(tracking, "business_today", lambda: date(2026, 11, 25))
    login_user(client, db, role="O&M Head", email="pm-sort-d@example.com")
    for i in range(33):
        p = _plant(db, f"SRT{10 + i:02d}")
        db.add(tracking.PMTrackingActivity(
            plant_id=p.id, equipment="Inverter", equipment_id="INV-01",
            scheduled_on=date(2026, 11, 1 + i % 28), status="Pending approval",
            submitted_at=datetime(2026, 11, 1 + i % 28, 9, 0, tzinfo=timezone.utc)))
    db.commit()

    bind = db.get_bind()
    statements = []

    def capture(conn, cursor, statement, *args):
        if "pm_tracking_activities" in statement:
            statements.append(statement)

    event.listen(bind, "before_cursor_execute", capture)
    try:
        r = client.get(BASE, params={"month": "2026-11", "summary": True})
    finally:
        event.remove(bind, "before_cursor_execute", capture)
    assert r.status_code == 200, r.text
    assert len(statements) <= 3, (
        f"expected the activity table read at most a few times, not once per row: "
        f"{len(statements)} reads for 33 activities"
    )
    assert all(p.get("last_pm_at") for p in r.json()["plants"] if p["site_code"].startswith("SRT1"))