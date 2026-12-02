from tests import conftest
from tests.test_washing_cycles import BASE, _plant, _setup_cycle_users
from tests.test_washing_day_evidence import _engineer, _photo
from tests.test_washing_cycles import _stub_washing_storage


def test_plant_photo_policy_optional_and_head_only(client, db, monkeypatch):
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
    _engineer(client, db, plant)
    report = client.post(f"{BASE}/daily-reports", json={"plant_id": str(plant.id), "job_status": "Done", "tables_cleaned": 1})
    assert report.status_code == 200, report.text
    row = report.json()
    assert row["photos_required"] is True
    assert len(row["missing_photo_slots"]) == 4
    conftest._CURRENT_USER = head
    review = f"{BASE}/daily-reports/{row['id']}/review"
    assert client.post(review, json={"decision": "Confirm"}).status_code == 409
    assert client.put(url, json={"required": False}).status_code == 200
    assert client.post(review, json={"decision": "Confirm"}).status_code == 200
