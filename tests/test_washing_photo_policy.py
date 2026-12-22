from datetime import date, timedelta

from app.photos.router import WASHING_AFTER_SLOTS, WASHING_SLOTS

# Before and After do NOT hold the same number of photos: a washing day takes more
# After shots than Before ones, so the required set is the SUM of the two phases,
# never one phase doubled.
WASHING_PHASE_SLOTS = {"before": WASHING_SLOTS, "after": WASHING_AFTER_SLOTS}
WASHING_REQUIRED_PHOTOS = WASHING_SLOTS + WASHING_AFTER_SLOTS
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
    assert len(row["missing_photo_slots"]) == WASHING_REQUIRED_PHOTOS
    conftest._CURRENT_USER = head
    review = f"{BASE}/daily-reports/{row['id']}/review"
    assert client.post(review, json={"decision": "Confirm"}).status_code == 409
    for kind, slots in WASHING_PHASE_SLOTS.items():
        for _ in range(slots):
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


def test_changing_the_policy_governs_entries_already_awaiting_review(client, db, monkeypatch):
    """The policy is read live when a decision is made, not frozen onto the report when it was
    recorded -- so toggling it governs every report still Pending at that moment, not only ones
    recorded afterwards. Checked in both directions."""
    _stub_washing_storage(monkeypatch)
    plant = _plant(db)
    head, assignee = _setup_cycle_users(client, db, plant)
    engineer = _engineer(client, db, plant)
    url = f"{BASE}/plants/{plant.id}/photo-policy"
    conftest._CURRENT_USER = head
    assert client.put(url, json={"required": True}).status_code == 200

    # Recorded while Required, with no photos: still Pending, still missing its evidence.
    conftest._CURRENT_USER = engineer
    strict = client.post(f"{BASE}/daily-reports", json={"plant_id": str(plant.id), "job_status": "Done", "tables_cleaned": 1})
    assert strict.status_code == 200, strict.text
    strict_id = strict.json()["id"]

    # Switched to Optional -- with the report still sitting Pending and still photo-less -- and
    # it now confirms on the first try, with no evidence ever uploaded for it.
    conftest._CURRENT_USER = head
    assert client.put(url, json={"required": False}).status_code == 200
    assert client.post(f"{BASE}/daily-reports/{strict_id}/review", json={"decision": "Confirm"}).status_code == 200

    # Recorded while Optional, with no photos: Pending, and not missing anything yet.
    conftest._CURRENT_USER = engineer
    lenient = client.post(f"{BASE}/daily-reports", json={
        "plant_id": str(plant.id), "job_status": "Done", "tables_cleaned": 1,
        "report_date": (date.today() - timedelta(days=1)).isoformat(),
    })
    assert lenient.status_code == 200, lenient.text
    lenient_id = lenient.json()["id"]

    # Switched back to Required before anyone reviews it: the same still-Pending report now
    # needs its evidence, with no change made to the report itself in between.
    conftest._CURRENT_USER = head
    assert client.put(url, json={"required": True}).status_code == 200
    blocked = client.post(f"{BASE}/daily-reports/{lenient_id}/review", json={"decision": "Confirm"})
    assert blocked.status_code == 409, blocked.text
    for kind, slots in WASHING_PHASE_SLOTS.items():
        for _ in range(slots):
            assert _photo(client, lenient_id, kind).status_code == 200
    assert client.post(f"{BASE}/daily-reports/{lenient_id}/review", json={"decision": "Confirm"}).status_code == 200