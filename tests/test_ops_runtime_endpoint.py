"""`/api/ops/runtime` exposes saturation, and only to an O&M Head.

Queue depth, pool occupancy and slow-request counts say when the portal is under strain and how
hard it can be pushed. `/health` and `/health/ready` must stay reachable without a session so the
host can call them, which is exactly why this is a separate, authenticated route.
"""
from __future__ import annotations

import pytest

import tests.conftest as conftest
from tests.conftest import login_user

URL = "/api/ops/runtime"


def test_an_om_head_sees_the_runtime_picture(client, db):
    login_user(client, db, role="O&M Head", name="Head", email="head-ops@example.com")
    response = client.get(URL)
    assert response.status_code == 200, response.text[:300]
    body = response.json()
    assert set(body) == {"admission", "threadpool", "db_pool", "counters", "slow_request_ms"}
    assert set(body["counters"]) == {
        "slow_requests", "queued_requests", "queue_wait_ms_mean", "queue_wait_ms_max"}
    assert isinstance(body["slow_request_ms"], int)


def test_it_is_refused_without_a_session(client, db):
    conftest._CURRENT_USER = None
    try:
        assert client.get(URL).status_code == 401
    finally:
        conftest._CURRENT_USER = None


@pytest.mark.parametrize("role", ["Assignee", "Administration", "Supervisor", "Site Engineer", "Viewer"])
def test_every_other_role_is_refused(client, db, role):
    login_user(client, db, role=role, name=role, email=f"{role.replace(' ', '')}-ops@example.com")
    assert client.get(URL).status_code == 403


def test_it_names_no_person_plant_or_path(client, db):
    """Counters only: nothing here may identify a record or a user."""
    plant_code = "OPS001"
    from app.core.models import Plant
    db.add(Plant(site_code=plant_code, plant_name="Ops Plant"))
    db.commit()
    head = login_user(client, db, role="O&M Head", name="Ops Head", email="opshead@example.com")
    client.get("/api/portal/plants")
    text = client.get(URL).text
    for secret in (plant_code, "Ops Plant", "opshead@example.com", "Ops Head", str(head.id), "/api/portal"):
        assert secret not in text, secret


def test_the_response_is_never_cached(client, db):
    login_user(client, db, role="O&M Head", name="Head", email="head-ops2@example.com")
    response = client.get(URL)
    assert "no-store" in response.headers.get("Cache-Control", "")
