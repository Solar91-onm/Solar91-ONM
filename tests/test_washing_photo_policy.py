from datetime import date, timedelta

from app.photos.router import WASHING_SLOTS
from tests import conftest
from tests.test_washing_cycles import BASE, _plant, _setup_cycle_users
from tests.test_washing_day_evidence import _engineer, _photo
from tests.test_washing_cycles import _stub_washing_storage


def test_plant_photo_policy_is_optional_and_when_enabled_requires_every_slot(client, db, monkeypatch):
    _stub_washing_storage(monkeypatch)
    plant = _plant(db)
    head, assignee = _setup_cycle_users(client, db, plant)
    url = f"{BASE}/plants/{plant.id}/photo-policy"
    conftest._CURRENT_USER = assignee
    assert client.put(url, json={"required": True}).status_code == 403
    conftest._CURRENT_USER = head
    assert client.get(f"{BASE}/overview").json()["plants"][0]["photo_required"] is False
    response = client.put(url, json={"required": True})
    assert response.status_code == 200, response.text
    assert response.json()["photo_required"] is True
    assert client.get(f"{BASE}/overview").json()["plants"][0]["photo_required"] is True
    engineer = _engineer(client, db, plant)
    report = client.post(f"{BASE}/daily-reports", json={"plant_id": str(plant.id), "job_status": "Done", "tables_cleaned": 1})
    assert report.status_code == 200, report.text
    row = report.json()
    assert row["photos_required"] is True
    assert len(row["missing_photo_slots"]) == WASHING_SLOTS * 2
    conftest._CURRENT_USER = head
    review = f"{BASE}/daily-reports/{row['id']}/review"
    assert client.post(review, json={"decision": "Confirm"}).status_code == 409
    for kind in ("before", "after"):
        for _ in range(WASHING_SLOTS):
            assert _photo(client, row["id"], kind).status_code == 200
    assert client.post(review, json={"decision": "Confirm"}).status_code == 200
    assert client.put(url, json={"required": False}).status_code == 200
    assert client.get(f"{BASE}/overview").json()["plants"][0]["photo_required"] is False
    conftest._CURRENT_USER = engineer
    optional = client.post(f"{BASE}/daily-reports", json={
        "plant_id": str(plant.id), "job_status": "Done", "tables_cleaned": 1,
        "report_date": (date.today() - timedelta(days=1)).isoformat(),
    })
    assert optional.status_code == 200, optional.text
    assert optional.json()["photos_required"] is False
    conftest._CURRENT_USER = head
    assert client.post(
        f"{BASE}/daily-reports/{optional.json()['id']}/review", json={"decision": "Confirm"}
    ).status_code == 200
