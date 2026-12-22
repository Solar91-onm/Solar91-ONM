from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from uuid import UUID

from app.core.models import Notification, UserPlantAssignment, WashingDailyReport
from app.core.timeutil import business_today
from tests import conftest
from tests.conftest import grant_assignee_plants, login_user
from tests.conftest import tiny_png_bytes
from tests.test_washing_cycles import BASE, _plant, _setup_cycle_users, _stub_washing_storage, _upload_washing_photos

ROOT = Path(__file__).resolve().parents[1]


def _engineer(client, db, plant, email="sheet-engineer@example.com"):
    user = login_user(client, db, role="Site Engineer", name="Sheet Engineer", email=email)
    db.add(UserPlantAssignment(user_id=user.id, plant_id=plant.id, assignment_role="Site Engineer"))
    db.commit()
    return user


def _days(n, back=20):
    """n consecutive days in one calendar month, all at least `back` days ago (inside the 45-day limit)."""
    start = business_today() - timedelta(days=back)
    if start.day > n:
        return [start - timedelta(days=n - 1 - i) for i in range(n)]
    return [start + timedelta(days=i) for i in range(n)]


def _sheet(client, plant, entries):
    return client.post(f"{BASE}/daily-reports/sheet", json={"plant_id": str(plant.id), "entries": entries})


def _done(day, tables):
    return {"report_date": day.isoformat(), "job_status": "Done", "tables_cleaned": tables}


def test_engineer_sheet_saves_every_day_pending_with_one_notification(client, db):
    plant = _plant(db)
    head, assignee = _setup_cycle_users(client, db, plant)
    engineer = _engineer(client, db, plant)
    d1, d2, d3 = _days(3)
    before = db.query(Notification).filter_by(event_type="washing_daily_report").count()

    response = _sheet(client, plant, [
        _done(d2, 1),
        {"report_date": d3.isoformat(), "job_status": "Not done", "exception_reason": "Rain", "remarks": "Heavy rain"},
        _done(d1, 2),
    ])
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["saved"] == 3
    assert [r["report_date"] for r in body["reports"]] == [d1.isoformat(), d2.isoformat(), d3.isoformat()]
    assert {r["review_status"] for r in body["reports"]} == {"Pending"}
    assert all(r["reported_by_id"] == str(engineer.id) for r in body["reports"])
    # Back-filled and not-done rows do not require photos.
    assert all(r["backfilled"] for r in body["reports"])
    assert all(not r["photos_required"] for r in body["reports"])

    rows = db.query(Notification).filter_by(event_type="washing_daily_report").all()[before:]
    recipients = [n.user_id for n in rows]
    assert len(recipients) == len(set(recipients)), "one sheet must raise one notification per person, not one per day"
    assert head.id in recipients and assignee.id in recipients
    assert all("filled 3 days" in (n.message or "") for n in rows)


def test_sheet_is_all_or_nothing_and_rejects_a_second_regular_entry_for_a_date(client, db):
    """Regular entries cannot reopen a date; additional re-cleaning uses Extra Cleaning."""
    plant = _plant(db)
    _setup_cycle_users(client, db, plant)
    _engineer(client, db, plant)
    d1, d2 = _days(2)
    count = lambda: db.query(WashingDailyReport).filter_by(plant_id=plant.id).count()
    assert _sheet(client, plant, [_done(d1, 1)]).status_code == 200
    assert count() == 1

    again = _sheet(client, plant, [_done(d2, 1), _done(d1, 1)])
    assert again.status_code == 409
    assert "already exists" in again.json()["detail"]
    assert count() == 1, "the sheet is all-or-nothing when a date is already used"

    same_date_twice = _sheet(client, plant, [_done(d2, 1), _done(d2, 2)])
    assert same_date_twice.status_code == 409
    assert count() == 1, "a sheet cannot contain two regular entries for one date"

    valid = _sheet(client, plant, [_done(d2, 1)])
    assert valid.status_code == 200, valid.text
    assert count() == 2

    # All or nothing is unchanged: one bad day and the whole sheet is refused.
    too_old = _sheet(client, plant, [_done(d1 - timedelta(days=1), 1), _done(business_today() - timedelta(days=46), 1)])
    assert too_old.status_code == 422
    future = _sheet(client, plant, [_done(business_today() + timedelta(days=1), 1)])
    assert future.status_code == 422
    assert count() == 2, "a refused sheet saves nothing at all"


def test_sheet_persists_inclusive_table_ranges_and_contiguous_days(client, db):
    plant = _plant(db)
    _setup_cycle_users(client, db, plant)
    _engineer(client, db, plant)
    d1, d2 = _days(2)

    response = _sheet(client, plant, [
        {**_done(d1, 2), "table_start": 1, "table_end": 2},
        {**_done(d2, 2), "table_start": 3, "table_end": 4},
    ])

    assert response.status_code == 200, response.text
    reports = response.json()["reports"]
    assert [report["cleaned_table_codes"] for report in reports] == [
        ["Table 001", "Table 002"],
        ["Table 003", "Table 004"],
    ]


def test_sheet_preserves_descending_range_order(client, db):
    plant = _plant(db)
    _setup_cycle_users(client, db, plant)
    _engineer(client, db, plant)
    day = _days(1)[0]

    response = _sheet(client, plant, [
        {**_done(day, 2), "table_start": 4, "table_end": 3},
    ])

    assert response.status_code == 200, response.text
    report = response.json()["reports"][0]
    assert report["tables_cleaned"] == 2
    assert report["cleaned_table_codes"] == ["Table 004", "Table 003"]


def test_sheet_rejects_invalid_or_out_of_configured_range(client, db):
    plant = _plant(db)
    _setup_cycle_users(client, db, plant)  # 4 configured tables
    _engineer(client, db, plant)
    d1, d2 = _days(2)

    mismatched = _sheet(client, plant, [
        {**_done(d1, 1), "table_start": 1, "table_end": 2},
    ])
    assert mismatched.status_code == 422
    assert db.query(WashingDailyReport).filter_by(plant_id=plant.id).count() == 0

    over_configured_count = _sheet(client, plant, [
        {**_done(d2, 1), "table_start": 5, "table_end": 5},
    ])
    assert over_configured_count.status_code == 422
    assert db.query(WashingDailyReport).filter_by(plant_id=plant.id).count() == 0


def test_sheet_requires_report_permission_and_plant_scope(client, db):
    plant = _plant(db)
    _setup_cycle_users(client, db, plant)
    login_user(client, db, role="Viewer", name="Sheet Viewer", email="sheet-viewer@example.com")
    assert _sheet(client, plant, [_done(_days(1)[0], 1)]).status_code == 403
    login_user(client, db, role="Site Engineer", name="Unscoped Engineer", email="sheet-unscoped@example.com")
    assert _sheet(client, plant, [_done(_days(1)[0], 1)]).status_code == 403
    assert db.query(WashingDailyReport).filter_by(plant_id=plant.id).count() == 0


def test_om_sheet_is_saved_confirmed_and_rolls_into_the_next_cycle(client, db):
    plant = _plant(db)
    head, _assignee = _setup_cycle_users(client, db, plant)  # 4 tables per cycle
    conftest._CURRENT_USER = head
    d1, d2, d3 = _days(3, back=90)  # the O&M team may back-fill beyond 45 days
    response = _sheet(client, plant, [_done(d1, 2), _done(d2, 2), _done(d3, 1)])
    assert response.status_code == 200, response.text
    reports = response.json()["reports"]
    assert {r["review_status"] for r in reports} == {"Confirmed"}
    assert [r["cycle_no"] for r in reports] == [1, 1, 2]
    assert reports[1]["cycle_completed"] is True

    month = client.get(f"{BASE}/plants/{plant.id}/cycles", params={"month": d1.strftime("%Y-%m")}).json()
    assert [c["state"] for c in month["cycles"][:2]] == ["Completed", "In progress"]
    assert sorted(r["report_date"] for r in month["reports"]) == [d.isoformat() for d in (d1, d2, d3)]


def test_same_day_next_cycle_is_explicit_and_waits_for_site_engineer_review(client, db):
    plant = _plant(db)
    _head, assignee = _setup_cycle_users(client, db, plant)
    engineer = _engineer(client, db, plant)
    (day,) = _days(1, back=20)

    not_completed = _sheet(client, plant, [{
        **_done(day, 1), "table_start": 1, "table_end": 1, "same_day_next_cycle": True,
    }])
    assert not_completed.status_code == 409
    assert "confirmed cycle" in not_completed.json()["detail"]

    completed = _sheet(client, plant, [{
        **_done(day, 4), "table_start": 1, "table_end": 4,
    }])
    assert completed.status_code == 200, completed.text
    first_cycle_report = completed.json()["reports"][0]
    conftest._CURRENT_USER = assignee
    confirmed = client.post(
        f"{BASE}/daily-reports/confirm",
        json={"plant_id": str(plant.id), "report_ids": [first_cycle_report["id"]]},
    )
    assert confirmed.status_code == 200, confirmed.text

    conftest._CURRENT_USER = engineer
    rollover = _sheet(client, plant, [{
        **_done(day, 2), "table_start": 1, "table_end": 2, "same_day_next_cycle": True,
    }])
    assert rollover.status_code == 200, rollover.text
    second_cycle_report = rollover.json()["reports"][0]
    assert second_cycle_report["cycle_no"] == 2
    assert second_cycle_report["review_status"] == "Pending"
    assert second_cycle_report["cycle_completed"] is False

    duplicate = _sheet(client, plant, [{
        **_done(day, 1), "table_start": 3, "table_end": 3, "same_day_next_cycle": True,
    }])
    assert duplicate.status_code == 409

    conftest._CURRENT_USER = assignee
    confirmed_rollover = client.post(
        f"{BASE}/daily-reports/confirm",
        json={"plant_id": str(plant.id), "report_ids": [second_cycle_report["id"]]},
    )
    assert confirmed_rollover.status_code == 200, confirmed_rollover.text
    saved = db.query(WashingDailyReport).filter_by(id=UUID(second_cycle_report["id"])).one()
    assert saved.review_status == "Confirmed" and saved.cycle_no == 2


def test_om_head_same_day_next_cycle_entry_saves_confirmed(client, db):
    plant = _plant(db)
    head, _assignee = _setup_cycle_users(client, db, plant)
    _engineer(client, db, plant)
    (day,) = _days(1, back=20)
    conftest._CURRENT_USER = head

    completed = _sheet(client, plant, [{
        **_done(day, 4), "table_start": 1, "table_end": 4,
    }])
    assert completed.status_code == 200, completed.text
    rollover = _sheet(client, plant, [{
        **_done(day, 2), "table_start": 1, "table_end": 2, "same_day_next_cycle": True,
    }])
    assert rollover.status_code == 200, rollover.text
    assert rollover.json()["reports"][0]["cycle_no"] == 2
    assert rollover.json()["reports"][0]["review_status"] == "Confirmed"


def test_same_day_next_cycle_requires_the_next_cycle_not_to_have_started_later(client, db):
    plant = _plant(db)
    head, _assignee = _setup_cycle_users(client, db, plant)
    engineer = _engineer(client, db, plant)
    day, later = _days(2, back=20)
    conftest._CURRENT_USER = head
    completed = _sheet(client, plant, [{
        **_done(day, 4), "table_start": 1, "table_end": 4,
    }])
    assert completed.status_code == 200, completed.text

    conftest._CURRENT_USER = engineer
    started = _sheet(client, plant, [{
        **_done(later, 1), "table_start": 1, "table_end": 1,
    }])
    assert started.status_code == 200, started.text
    rollover = _sheet(client, plant, [{
        **_done(day, 1), "table_start": 1, "table_end": 1, "same_day_next_cycle": True,
    }])
    assert rollover.status_code == 409
    assert "already started" in rollover.json()["detail"]


def _upload_every_slot(client, report_id):
    """Fill every Before and After slot a daily cleaning report takes.

    Before and After hold DIFFERENT numbers of photographs -- a washing day takes more After
    shots than Before ones -- so the count comes from washing_slot_set(), the one helper the API
    itself asks, rather than from one phase's tuple used for both.
    """
    from app.photos.router import WASHING_SITE_PHASES, washing_slot_set

    png = tiny_png_bytes()
    for kind in WASHING_SITE_PHASES:
        for index in sorted(washing_slot_set(kind)):
            response = client.post(
                f"{BASE}/daily-reports/{report_id}/evidence",
                files=[("files", (f"{kind}-{index}.png", png, "image/png"))],
                data={"kind": kind},
            )
            assert response.status_code == 200, response.text


def test_bulk_confirm_checks_reviewer_photos_and_completes_the_cycle(client, db, monkeypatch):
    _stub_washing_storage(monkeypatch)
    plant = _plant(db)
    head, assignee = _setup_cycle_users(client, db, plant)
    # The legacy plant setting remains readable, but no longer controls required evidence.
    conftest._CURRENT_USER = head
    assert client.put(f"{BASE}/plants/{plant.id}/photo-policy",
                      json={"required": True}).status_code == 200
    engineer = _engineer(client, db, plant)
    d1, d2 = _days(2)
    old = _sheet(client, plant, [_done(d1, 2), _done(d2, 2)]).json()["reports"]
    today = _sheet(client, plant, [_done(business_today(), 1)]).json()["reports"][0]
    assert today["photos_required"] is True and today["backfilled"] is False
    ids = [r["id"] for r in old]

    def confirm(report_ids):
        return client.post(f"{BASE}/daily-reports/confirm", json={"plant_id": str(plant.id), "report_ids": report_ids})

    assert confirm(ids).status_code == 403  # the engineer cannot confirm their own days
    other = login_user(client, db, role="Assignee", name="Other Sheet Assignee", email="sheet-other-assignee@example.com")
    grant_assignee_plants(db, other.id)
    db.commit()
    assert confirm(ids).status_code == 403  # washing scope, but not this plant's Assignee

    conftest._CURRENT_USER = assignee
    blocked = confirm(ids + [today["id"]])
    assert blocked.status_code == 409 and "photos" in blocked.json()["detail"]
    assert db.query(WashingDailyReport).filter_by(plant_id=plant.id, review_status="Confirmed").count() == 0

    # Backfilled reports remain exempt; the recent report needs every slot.
    conftest._CURRENT_USER = engineer
    _upload_every_slot(client, today["id"])
    conftest._CURRENT_USER = head
    before = db.query(Notification).filter_by(event_type="washing_cycle_completed").count()
    done = confirm(ids)
    assert done.status_code == 200, done.text
    assert done.json()["confirmed"] == 2
    assert done.json()["cycles_completed"] == [{"cycle_month": d1.strftime("%Y-%m"), "cycle_no": 1}]
    assert db.query(Notification).filter_by(event_type="washing_cycle_completed").count() > before
    engineer_notes = db.query(Notification).filter_by(user_id=engineer.id, event_type="washing_report_reviewed").all()
    assert len(engineer_notes) == 1 and "2 days" in engineer_notes[0].title
    assert confirm(ids).status_code == 409  # already reviewed
    assert confirm([today["id"]]).status_code == 200


def test_single_review_keeps_backfill_exemption_and_requires_recent_photos(client, db, monkeypatch):
    _stub_washing_storage(monkeypatch)
    plant = _plant(db)
    head, assignee = _setup_cycle_users(client, db, plant)
    conftest._CURRENT_USER = head
    assert client.put(f"{BASE}/plants/{plant.id}/photo-policy",
                      json={"required": True}).status_code == 200
    engineer = _engineer(client, db, plant)
    recent = client.post(f"{BASE}/daily-reports", json={"plant_id": str(plant.id), "job_status": "Done", "tables_cleaned": 1,
                                                       "report_date": (business_today() - timedelta(days=2)).isoformat()}).json()
    backfilled = client.post(f"{BASE}/daily-reports", json={"plant_id": str(plant.id), "job_status": "Done", "tables_cleaned": 1,
                                                           "report_date": (business_today() - timedelta(days=3)).isoformat()}).json()
    conftest._CURRENT_USER = assignee
    assert client.post(f"{BASE}/daily-reports/{recent['id']}/review", json={"decision": "Confirm"}).status_code == 409
    assert client.post(f"{BASE}/daily-reports/{backfilled['id']}/review", json={"decision": "Confirm"}).status_code == 200
    conftest._CURRENT_USER = engineer
    _upload_every_slot(client, recent["id"])
    conftest._CURRENT_USER = assignee
    assert client.post(f"{BASE}/daily-reports/{recent['id']}/review", json={"decision": "Confirm"}).status_code == 200


def test_sheet_saves_a_zero_day_as_not_done_with_remarks(client, db):
    """The sheet has no reason column: typing 0 tables saves a not-done day (reason "Other") with the remarks."""
    plant = _plant(db)
    _setup_cycle_users(client, db, plant)
    _engineer(client, db, plant)
    (d1,) = _days(1)
    response = _sheet(client, plant, [
        {"report_date": d1.isoformat(), "job_status": "Not done", "tables_cleaned": 0, "exception_reason": "Other", "remarks": "Pump down"},
    ])
    assert response.status_code == 200, response.text
    saved = db.query(WashingDailyReport).filter_by(plant_id=plant.id, report_date=d1).one()
    assert saved.job_status == "Not done" and saved.tables_cleaned == 0
    assert saved.exception_reason == "Other" and saved.remarks == "Pump down"


# Removed with the frontend bundle they asserted on (the portal replaced it):
#   test_record_tab_uses_the_cycle_sheet
#   test_record_sheet_has_no_reason_column_and_accepts_zero
#   test_command_center_hub_shows_the_operations_donut_cards
#   test_washing_forms_and_views_ask_only_for_remarks_not_a_reason
#   test_not_reported_view_can_check_any_of_the_last_ten_days
#   test_washing_filters_are_for_the_om_team_only
#   test_cycle_bars_count_untouched_cycles_as_not_started_and_hero_is_monthly_cycles
# The backend behaviour they sat beside is still covered by the tests above.
