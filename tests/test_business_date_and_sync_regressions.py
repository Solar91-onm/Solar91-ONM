"""Regression tests for the October 2026 repair: business date, shared ops date,
notification read sync, and storage error mapping."""
from __future__ import annotations

import ast
from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
import shutil
import subprocess

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.core.models import AppSetting, Notification, Plant, UserPlantAssignment
from app.core.timeutil import BUSINESS_TZ, business_now, business_today, log_stamp
from tests import conftest
from tests.conftest import grant_assignee_plants, login_user

ROOT = Path(__file__).resolve().parents[1]
WASH = "/api/scheduled/washing"


# ---------------------------------------------------------------- business date

def test_business_timezone_is_india_standard_time():
    assert business_now().utcoffset() == timedelta(hours=5, minutes=30)
    # 20:00 UTC is 01:30 IST on the next calendar day; UTC date.today() would file it a day early.
    instant = datetime(2026, 10, 16, 20, 0, tzinfo=timezone.utc)
    assert instant.astimezone(BUSINESS_TZ).date() == date(2026, 10, 17)
    assert log_stamp().endswith("+05:30")


#: Calls that read the server's own clock or calendar instead of the business timezone.
#: ``datetime.now(timezone.utc)`` is fine and stays out of this set: it is explicit about
#: which clock it reads, which is the whole point.
_SERVER_LOCAL_CALLS = {("date", "today"), ("datetime", "now"), ("datetime", "utcnow")}


def _server_local_date_calls(path: Path) -> list[str]:
    """Names of no-argument clock calls actually made by this file.

    Parsed, not grepped. A substring scan also matches the rule written down in a comment or
    a docstring — ``app/generation/calc.py`` documents that the tile must never use
    ``date.today()`` on a UTC server, and saying so is not the same as doing it.
    """
    found = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        owner = node.func.value
        name = (owner.id if isinstance(owner, ast.Name)
                else owner.attr if isinstance(owner, ast.Attribute) else None)
        if (name, node.func.attr) in _SERVER_LOCAL_CALLS and not node.args and not node.keywords:
            found.append(f"{name}.{node.func.attr}()")
    return found


def test_application_code_has_no_server_local_date_calls():
    offenders = []
    for path in (ROOT / "app").rglob("*.py"):
        if path.name == "timeutil.py":
            continue
        offenders += [f"{path.relative_to(ROOT)}: {call}" for call in _server_local_date_calls(path)]
    assert offenders == []


def _washing_plant_for_engineer(client, db):
    plant = Plant(site_code="IST01", plant_name="IST Plant")
    db.add(plant)
    db.commit()
    washer = login_user(client, db, role="Assignee", name="IST Washer", email="ist-washer@example.com")
    grant_assignee_plants(db, washer.id)
    db.commit()
    login_user(client, db, role="O&M Head", name="IST Head", email="ist-head@example.com")
    setup = client.post(f"{WASH}/setup", json={"plant_id": str(plant.id), "table_count": 4,
                                               "assignee_user_id": str(washer.id)})
    assert setup.status_code == 200, setup.text
    engineer = login_user(client, db, role="Site Engineer", name="IST Engineer", email="ist-engineer@example.com")
    db.add(UserPlantAssignment(user_id=engineer.id, plant_id=plant.id, assignment_role="Site Engineer"))
    db.commit()
    return plant


def test_washing_report_uses_business_date_for_default_and_future_check(client, db, monkeypatch):
    import app.scheduled.washing_cycles as washing_cycles

    plant = _washing_plant_for_engineer(client, db)
    business_day = business_today()
    # Simulate the early-morning IST window: the business date is already "tomorrow" in UTC terms.
    monkeypatch.setattr(washing_cycles, "business_today", lambda: business_day + timedelta(days=1))
    ist_today = business_day + timedelta(days=1)

    defaulted = client.post(f"{WASH}/daily-reports", json={
        "plant_id": str(plant.id), "job_status": "Done", "tables_cleaned": 1,
    })
    assert defaulted.status_code == 200, defaulted.text
    assert defaulted.json()["report_date"] == ist_today.isoformat()

    explicit = client.post(f"{WASH}/daily-reports", json={
        "plant_id": str(plant.id), "job_status": "Done", "tables_cleaned": 1,
        "report_date": ist_today.isoformat(),
    })
    assert explicit.status_code == 200, explicit.text

    future = client.post(f"{WASH}/daily-reports", json={
        "plant_id": str(plant.id), "job_status": "Done", "tables_cleaned": 1,
        "report_date": (ist_today + timedelta(days=1)).isoformat(),
    })
    assert future.status_code == 422
    assert "future" in future.json()["detail"]


def test_washing_overview_reports_business_today(client, db):
    _washing_plant_for_engineer(client, db)
    overview = client.get(f"{WASH}/overview")
    assert overview.status_code == 200, overview.text
    assert overview.json()["today"] == business_today().isoformat()


# ---------------------------------------------------------------- shared operations date

def test_operations_date_is_live_and_never_persisted(client, db):
    login_user(client, db)
    # A value saved by an older release must not freeze "today" for everyone.
    db.add(AppSetting(setting_key="opsDate", setting_value="2020-01-01"))
    db.commit()
    boot = client.get("/api/bootstrap").json()
    assert boot["state"]["opsDate"] == business_today().isoformat()

    synced = client.put("/api/state/sync", json={
        "collection_revisions": {"opsDate": boot["collection_revisions"].get("opsDate", 0)},
        "state": {"opsDate": "2021-02-02"},
    })
    assert synced.status_code == 200, synced.text
    db.expire_all()
    assert db.get(AppSetting, "opsDate").setting_value == "2020-01-01"  # untouched, not overwritten
    assert client.get("/api/bootstrap").json()["state"]["opsDate"] == business_today().isoformat()


# ---------------------------------------------------------------- notification read sync

def _sync_events(client, boot, events):
    return client.put("/api/state/sync", json={
        "revision": None,
        "collection_revisions": {"events": boot["collection_revisions"].get("events", 0)},
        "state": {"events": events},
    })


def test_marking_server_notification_read_does_not_duplicate_it(client, db):
    head = login_user(client, db, role="O&M Head", name="Bell Head", email="bell@example.com")
    db.add_all([
        Notification(user_id=head.id, title="Assigned", message="m1"),
        Notification(user_id=None, title="Broadcast", message="m2"),
    ])
    db.commit()
    boot = client.get("/api/bootstrap").json()
    events = boot["state"]["events"]
    assert len(events) == 2

    response = _sync_events(client, boot, [{**e, "read": True} for e in events])
    assert response.status_code == 200, response.text
    db.expire_all()
    rows = db.scalars(select(Notification)).all()
    assert len(rows) == 2
    assert all(row.read_at is not None for row in rows)
    assert all(row.legacy_id is None for row in rows)

    after = client.get("/api/bootstrap").json()["state"]["events"]
    assert len(after) == 2 and all(e["read"] for e in after)


def test_event_sync_cannot_change_another_users_notification(client, db):
    other = login_user(client, db, role="Assignee", name="Other", email="other@example.com")
    foreign = Notification(user_id=other.id, title="Private", message="only for other")
    db.add(foreign)
    db.commit()
    login_user(client, db, role="O&M Head", name="Head", email="head2@example.com")
    boot = client.get("/api/bootstrap").json()
    forged = {"id": str(foreign.id), "dbId": str(foreign.id), "title": "Hijacked", "read": True}
    assert _sync_events(client, boot, [forged]).status_code == 200
    db.expire_all()
    row = db.get(Notification, foreign.id)
    assert row.read_at is None and row.title == "Private"
    assert db.scalar(select(Notification).where(Notification.legacy_id == str(foreign.id))) is None


def test_client_created_events_still_persist_and_update(client, db):
    login_user(client, db, role="O&M Head", name="Head", email="head3@example.com")
    boot = client.get("/api/bootstrap").json()
    event = {"id": "EVT-1001", "key": "task_assigned:WO-1", "type": "task_assigned", "title": "Task assigned", "meta": "x", "read": False}
    assert _sync_events(client, boot, [event]).status_code == 200
    boot = client.get("/api/bootstrap").json()
    assert [e["id"] for e in boot["state"]["events"]] == ["EVT-1001"]
    stored = boot["state"]["events"][0]
    assert _sync_events(client, boot, [{**stored, "read": True}]).status_code == 200
    db.expire_all()
    rows = db.scalars(select(Notification)).all()
    assert len(rows) == 1 and rows[0].read_at is not None


def test_bootstrap_folds_duplicates_created_by_the_old_sync(client, db):
    head = login_user(client, db, role="O&M Head", name="Head", email="head4@example.com")
    original = Notification(user_id=head.id, title="Original")
    db.add(original)
    db.commit()
    duplicate = Notification(user_id=head.id, title="Original", legacy_id=str(original.id),
                             read_at=datetime.now(timezone.utc))
    db.add(duplicate)
    db.commit()
    events = client.get("/api/bootstrap").json()["state"]["events"]
    assert len(events) == 1
    assert events[0]["dbId"] == str(original.id) and events[0]["read"] is True
    assert db.scalar(select(Notification).where(Notification.id == duplicate.id)) is not None  # nothing deleted


# ---------------------------------------------------------------- storage errors

class _Resp:
    def __init__(self, status, body=b"img", payload=None):
        self.status_code = status
        self.content = body
        self.headers = {"content-type": "image/png"}
        self._payload = payload

    def json(self):
        if self._payload is None:
            raise ValueError("no JSON body")
        return self._payload


class _Client:
    def __init__(self, outcome):
        self.outcome = outcome

    def get(self, *args, **kwargs):
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome

    def post(self, *args, **kwargs):
        return self.get(*args, **kwargs)


@pytest.mark.parametrize("outcome,status", [
    (_Resp(200), None),
    (_Resp(404), 404),
    (_Resp(400), 404),
    (_Resp(503), 502),
    (httpx.ConnectTimeout("timed out"), 502),
])
def test_storage_download_distinguishes_missing_from_outage(monkeypatch, outcome, status):
    from app.core.config import Settings
    import app.storage.service as storage_service

    monkeypatch.setattr(storage_service, "get_storage_http_client", lambda: _Client(outcome))
    storage = storage_service.SupabaseStorage(Settings(
        supabase_url="https://example.supabase.co", supabase_service_role_key="test-key",
        supabase_storage_bucket="bucket", database_url="sqlite://",
    ))
    if status is None:
        assert storage.download("a/b.png") == (b"img", "image/png")
        return
    with pytest.raises(HTTPException) as caught:
        storage.download("a/b.png")
    assert caught.value.status_code == status


def _signing_storage(monkeypatch, outcome):
    from app.core.config import Settings
    import app.storage.service as storage_service

    monkeypatch.setattr(storage_service, "get_storage_http_client", lambda: _Client(outcome))
    return storage_service.SupabaseStorage(Settings(
        supabase_url="https://example.supabase.co", supabase_service_role_key="test-key",
        supabase_storage_bucket="bucket", database_url="sqlite://",
    ))


def test_a_signed_thumbnail_url_is_absolute_and_carries_no_credential(monkeypatch):
    """Supabase signs relative to the Storage root; the browser needs the whole URL."""
    signed = _signing_storage(monkeypatch, _Resp(
        200, payload={"signedURL": "/object/sign/bucket/a/b.png?token=a.signature"},
    )).signed_url("a/b.png", 3600)
    assert signed == "https://example.supabase.co/storage/v1/object/sign/bucket/a/b.png?token=a.signature"
    assert "test-key" not in signed and "apikey" not in signed


@pytest.mark.parametrize("outcome,status", [
    (_Resp(404), 404),
    (_Resp(400), 404),
    (_Resp(503), 502),
    (httpx.ConnectTimeout("timed out"), 502),
    (_Resp(200, payload={"message": "no url here"}), 502),
    (_Resp(200, payload={"signedURL": "https://elsewhere.example/leak"}), 502),
    (_Resp(200), 502),
])
def test_storage_signing_distinguishes_missing_from_outage(monkeypatch, outcome, status):
    """The same split download() makes, plus: an answer this cannot trust is an outage, never a URL."""
    with pytest.raises(HTTPException) as caught:
        _signing_storage(monkeypatch, outcome).signed_url("a/b.png", 3600)
    assert caught.value.status_code == status


# ---------------------------------------------------------------- browser date helpers



# Removed with the frontend bundle they asserted on (the portal replaced it):
#   test_frontend_calendar_helpers_are_timezone_independent
#   test_frontend_never_syncs_operations_date
# The backend behaviour they sat beside is still covered by the tests above.
