from __future__ import annotations

from datetime import date, timedelta

from app.core.timeutil import business_today
from app.core.models import (
    Notification,
    Plant,
    User,
    UserPlantAssignment,
    WashingConfig,
    WashingDailyReport,
    WashingTable,
)
from app.scheduled.washing_cycles import (
    _cycle_grade,
    _cycle_grade_summary,
    _cycle_work_scores,
    cleaning_activity_metrics,
    check_cycle_compliance_alerts,
    check_missed_monthly_targets,
    _code_number,
    _cycle_sequence,
    _month_wash_summary,
    _SeqEntry,
    format_table_codes,
)
from tests.conftest import grant_assignee_plants, login_user, tiny_png_bytes
from tests import conftest


BASE = "/api/scheduled/washing"

def _act_as(user):
    conftest._CURRENT_USER = user


def _plant(db):
    plant = Plant(site_code="CYCLE01", plant_name="Cycle Test Plant")
    db.add(plant)
    db.commit()
    db.refresh(plant)
    return plant


def _setup_cycle_users(client, db, plant):
    head = login_user(client, db, role="O&M Head", name="Cycle Head", email="cycle-head@example.com")
    assignee = login_user(client, db, role="Assignee", name="Cycle Assignee", email="cycle-assignee@example.com")
    grant_assignee_plants(db, assignee.id)
    db.commit()
    login_user(client, db, role="O&M Head", name="Cycle Head", email="cycle-head-setup@example.com")
    setup = client.post(f"{BASE}/setup", json={
        "plant_id": str(plant.id),
        "table_count": 4,
        "assignee_user_id": str(assignee.id),
    })
    assert setup.status_code == 200, setup.text
    return head, assignee


def test_table_code_helpers_compress_contiguous_and_gapped_ranges():
    assert _code_number("Table 040") == 40
    assert _code_number("Legacy T-7") == 7
    assert _code_number("Table A") is None
    assert format_table_codes(["Table 001", "Table 002", "Table 003", "Table 007"]) == "1–3, 7"
    assert format_table_codes(["Table 001", "Table 003", "Table 004", "Table 007"]) == "1, 3–4, 7"
    assert format_table_codes([]) == ""
    assert format_table_codes(["Table 025", "Table 024", "Table 023"], preserve_order=True) == "25–23"


def test_summary_overview_includes_table_range_only_for_registered_codes(client, db):
    configured = _plant(db)
    unrecorded = Plant(site_code="CYCLE02", plant_name="Unrecorded Tables")
    db.add(unrecorded)
    head = login_user(client, db, role="O&M Head", name="Range Head", email="range-head@example.com")
    db.add_all([
        WashingConfig(plant_id=configured.id, tables_per_cycle=4),
        WashingConfig(plant_id=unrecorded.id, tables_per_cycle=4),
        WashingTable(legacy_id="RANGE-001", plant_id=configured.id, table_code="Table 001"),
        WashingTable(legacy_id="RANGE-002", plant_id=configured.id, table_code="Table 002"),
        WashingTable(legacy_id="RANGE-004", plant_id=configured.id, table_code="Table 004"),
    ])
    db.commit()
    _act_as(head)

    response = client.get(f"{BASE}/overview?include_reports=false&summary=true")
    assert response.status_code == 200, response.text
    rows = {row["site_code"]: row for row in response.json()["plants"]}
    assert rows["CYCLE01"]["table_range"] == "1–2, 4"
    assert rows["CYCLE02"]["table_range"] is None


def test_summary_overview_includes_saved_daily_and_cycle_table_ranges(client, db):
    plant = _plant(db)
    today = business_today()
    month = today.strftime("%Y-%m")
    head = login_user(client, db, role="O&M Head", name="Cleaning Data Head", email="cleaning-data@example.com")
    db.add(WashingConfig(plant_id=plant.id, tables_per_cycle=100))
    db.add_all([
        WashingDailyReport(
            plant_id=plant.id, cycle_month=month, cycle_no=1, report_date=today - timedelta(days=2),
            job_status="Done", tables_cleaned=3,
            cleaned_table_codes=["Table 025", "Table 024", "Table 023"],
            reported_by=head.display_name, review_status="Confirmed",
        ),
        WashingDailyReport(
            plant_id=plant.id, cycle_month=month, cycle_no=1, report_date=today - timedelta(days=1),
            job_status="Done", tables_cleaned=25,
            cleaned_table_codes=[f"Table {number:03d}" for number in range(100, 75, -1)],
            reported_by=head.display_name, review_status="Pending",
        ),
    ])
    db.commit()
    _act_as(head)

    response = client.get(f"{BASE}/overview?include_reports=false&summary=true")
    assert response.status_code == 200, response.text
    row = next(item for item in response.json()["plants"] if item["site_code"] == plant.site_code)
    assert row["cycle_table_data"] == [
        {"cycle_no": 1, "tables_cleaned": 28, "job_status": "Done",
         "table_range": "25–23 · 100–76"},
    ]
    day = today - timedelta(days=2)
    day_response = client.get(f"{BASE}/day-activity?day={day.isoformat()}")
    assert day_response.status_code == 200, day_response.text
    day_row = next(item for item in day_response.json()["plants"] if item["site_code"] == plant.site_code)
    assert day_row["table_data_by_cycle"] == [
        {"cycle_no": 1, "tables_cleaned": 3, "job_status": "Done", "table_range": "25–23"},
    ]


def _upload_every_washing_slot(client, report_id):
    """Fill every Before and After slot a cleaning day takes, before confirmation.

    Each phase has its own count -- two Before, three After -- so this walks the phase's own
    slots rather than one shared list.
    """
    from app.photos.router import washing_slot_tuple

    png = tiny_png_bytes()
    for kind in ("before", "after"):
        for index in washing_slot_tuple(kind):
            response = client.post(
                f"{BASE}/daily-reports/{report_id}/evidence",
                files=[("files", (f"{kind}-{index}.png", png, "image/png"))],
                data={"kind": kind},
            )
            assert response.status_code == 200, response.text


def test_cycle_requires_daily_reports_and_reviewer_confirmation(client, db, monkeypatch):
    _stub_washing_storage(monkeypatch)
    plant = _plant(db)
    _head, assignee = _setup_cycle_users(client, db, plant)
    # Every completed report requires its full Before/After photo set.
    conftest._CURRENT_USER = _head
    assert client.put(f"{BASE}/plants/{plant.id}/photo-policy",
                      json={"required": True}).status_code == 200
    engineer = login_user(client, db, role="Site Engineer", name="Cycle Engineer", email="cycle-engineer@example.com")
    db.add(UserPlantAssignment(user_id=engineer.id, plant_id=plant.id, assignment_role="Site Engineer"))
    db.commit()

    submitted = client.post(f"{BASE}/daily-reports", json={
        "plant_id": str(plant.id), "job_status": "Done", "tables_cleaned": 2,
        "cleaned_table_codes": ["Table 001", "Table 002"], "remarks": "First half cleaned",
    })
    assert submitted.status_code == 200, submitted.text
    first_report_id = submitted.json()["id"]
    assert submitted.json()["review_status"] == "Pending"
    assert submitted.json()["remarks"] == "First half cleaned"

    other_assignee = login_user(client, db, role="Assignee", name="Unassigned Reviewer", email="cycle-assignee-other@example.com")
    grant_assignee_plants(db, other_assignee.id)
    db.commit()
    # A different account with the Assignee role is not the configured Assignee.
    response = client.post(f"{BASE}/daily-reports/{first_report_id}/review", json={"decision": "Confirm"})
    assert response.status_code == 403

    # The configured Assignee confirms the first daily report.
    _act_as(assignee)
    confirmed = client.post(f"{BASE}/daily-reports/{first_report_id}/review", json={"decision": "Confirm"})
    # The refusal names every slot still missing.
    assert confirmed.status_code == 409
    from app.photos.router import washing_slot_tuple
    every_slot = " and ".join(f"{kind} {slot}" for kind in ("before", "after")
                              for slot in washing_slot_tuple(kind))
    assert every_slot in confirmed.json()["detail"]
    _act_as(engineer)
    _upload_every_washing_slot(client, first_report_id)
    _act_as(assignee)
    confirmed = client.post(f"{BASE}/daily-reports/{first_report_id}/review", json={"decision": "Confirm"})
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["review_status"] == "Confirmed"

    second = login_user(client, db, role="Site Engineer", name="Cycle Engineer 2", email="cycle-engineer-2@example.com")
    db.add(UserPlantAssignment(user_id=second.id, plant_id=plant.id, assignment_role="Site Engineer"))
    db.commit()
    last_report = client.post(f"{BASE}/daily-reports", json={
        "plant_id": str(plant.id), "job_status": "Done", "tables_cleaned": 2,
        "cleaned_table_codes": ["Table 003", "Table 004"], "remarks": "Remaining tables cleaned",
    })
    assert last_report.status_code == 200, last_report.text
    _act_as(second)
    _upload_every_washing_slot(client, last_report.json()["id"])

    head = db.query(User).filter_by(email="cycle-head-setup@example.com").one()
    _act_as(head)
    completion = client.post(f"{BASE}/daily-reports/{last_report.json()['id']}/review", json={"decision": "Confirm"})
    assert completion.status_code == 200, completion.text
    assert completion.json()["cycle_completed"] is True

    overview = client.get(f"{BASE}/overview").json()
    plant_row = next(row for row in overview["plants"] if row["plant_id"] == str(plant.id))
    assert plant_row["cycles_this_month"] == 1
    assert plant_row["confirmed_tables_cleaned"] == 0
    assert db.query(WashingDailyReport).filter_by(plant_id=plant.id, review_status="Confirmed").count() == 2


def test_not_done_exception_is_distinct_and_does_not_consume_cycle_tables(client, db):
    plant = _plant(db)
    _head, _assignee = _setup_cycle_users(client, db, plant)
    engineer = login_user(client, db, role="Site Engineer", name="Exception Engineer", email="exception-engineer@example.com")
    db.add(UserPlantAssignment(user_id=engineer.id, plant_id=plant.id, assignment_role="Site Engineer"))
    db.commit()

    exception = client.post(f"{BASE}/daily-reports", json={
        "plant_id": str(plant.id), "job_status": "Not done", "tables_cleaned": 0,
        "cleaned_table_codes": [], "exception_reason": "Rain", "remarks": "Heavy rain",
    })
    assert exception.status_code == 200, exception.text
    assert exception.json()["exception_reason"] == "Rain"

    done = client.post(f"{BASE}/daily-reports", json={
        "plant_id": str(plant.id), "job_status": "Done", "tables_cleaned": 4,
        "cleaned_table_codes": ["Table 001", "Table 002", "Table 003", "Table 004"],
    })
    assert done.status_code == 200, done.text
    assert done.json()["cycle_no"] == exception.json()["cycle_no"] == 1


def test_done_report_is_never_rejected_for_count_or_codes(client, db):
    plant = _plant(db)
    _setup_cycle_users(client, db, plant)
    engineer = login_user(client, db, role="Site Engineer", name="Invalid Table Engineer", email="invalid-table-engineer@example.com")
    db.add(UserPlantAssignment(user_id=engineer.id, plant_id=plant.id, assignment_role="Site Engineer"))
    db.commit()

    # The plant number is only a compliance target: any reported count is accepted.
    response = client.post(f"{BASE}/daily-reports", json={
        "plant_id": str(plant.id), "job_status": "Done", "tables_cleaned": 1,
        "cleaned_table_codes": ["Table 999"],
    })
    assert response.status_code == 200, response.text


def test_setup_holds_a_table_change_until_next_month_once_the_month_has_reports(client, db):
    """Renumbering a plant mid-month would strand that month's records on tables it no longer has,
    so a change made after cleaning was recorded this month takes over on the 1st of next month."""
    plant = _plant(db)
    _head, assignee = _setup_cycle_users(client, db, plant)
    db.add(WashingDailyReport(
        plant_id=plant.id, cycle_month=business_today().strftime("%Y-%m"), cycle_no=1,
        report_date=business_today(), job_status="Not done", tables_cleaned=0, reported_by="Field",
    ))
    db.commit()
    head = db.query(User).filter_by(email="cycle-head-setup@example.com").one()
    _act_as(head)
    response = client.post(f"{BASE}/setup", json={
        "plant_id": str(plant.id), "table_count": 2, "assignee_user_id": str(assignee.id),
    })
    assert response.status_code == 200, response.text
    body = response.json()
    today = business_today()
    next_month = f"{today.year + 1}-01" if today.month == 12 else f"{today.year}-{today.month + 1:02d}"
    # This month keeps the four tables its records were made under...
    assert body["table_count"] == 4
    assert body["pending_range"] == {
        "table_start": 1, "table_end": 2, "table_count": 2, "from_month": next_month,
    }
    db.expire_all()
    config = db.get(WashingConfig, plant.id)
    assert config.tables_per_cycle == 4
    # ...and the two-table numbering is waiting for the 1st of next month.
    assert (config.next_table_start_number, config.next_tables_per_cycle,
            config.next_range_from_month) == (1, 2, next_month)
    assert db.query(WashingTable).filter_by(plant_id=plant.id).count() == 0


def test_setup_changes_tables_at_once_when_the_month_has_no_reports(client, db):
    """Nothing recorded this month means nothing to strand, so the change is live immediately.
    This is every first-time setup."""
    plant = _plant(db)
    _head, assignee = _setup_cycle_users(client, db, plant)
    head = db.query(User).filter_by(email="cycle-head-setup@example.com").one()
    _act_as(head)
    response = client.post(f"{BASE}/setup", json={
        "plant_id": str(plant.id), "table_count": 2, "assignee_user_id": str(assignee.id),
    })
    assert response.status_code == 200, response.text
    assert response.json()["pending_range"] is None
    db.expire_all()
    config = db.get(WashingConfig, plant.id)
    assert (config.tables_per_cycle, config.table_start_number) == (2, 1)
    assert config.next_range_from_month is None


def test_setup_saves_a_table_range_that_does_not_start_at_one(client, db):
    """A plant whose tables are numbered 301-506 on site is recorded as 301-506, not as 1-206."""
    plant = _plant(db)
    _head, assignee = _setup_cycle_users(client, db, plant)
    head = db.query(User).filter_by(email="cycle-head-setup@example.com").one()
    _act_as(head)
    response = client.post(f"{BASE}/setup", json={
        "plant_id": str(plant.id), "table_count": 206, "table_start": 301,
        "assignee_user_id": str(assignee.id),
    })
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["table_start"], body["table_end"], body["table_count"]) == (301, 506, 206)
    db.expire_all()
    config = db.get(WashingConfig, plant.id)
    assert (config.table_start_number, config.tables_per_cycle) == (301, 206)

    month = business_today().strftime("%Y-%m")
    cycles = client.get(f"{BASE}/plants/{plant.id}/cycles", params={"month": month})
    assert cycles.status_code == 200, cycles.text
    assert cycles.json()["table_start"] == 301
    assert cycles.json()["table_end"] == 506

    # The portfolio overview carries it too: the Module Cleaning board reads the numbering there.
    overview = client.get(f"{BASE}/overview")
    assert overview.status_code == 200, overview.text
    row = next(r for r in overview.json()["plants"] if r["site_code"] == plant.site_code)
    assert (row["table_start"], row["table_end"], row["table_count"]) == (301, 506, 206)
    assert row["pending_range"] is None


def _setup_range_plant(client, db, start, count):
    """A plant whose tables are numbered `start` .. `start + count - 1`, set up before any report."""
    plant = _plant(db)
    head, assignee = _setup_cycle_users(client, db, plant)
    _act_as(db.query(User).filter_by(email="cycle-head-setup@example.com").one())
    saved = client.post(f"{BASE}/setup", json={
        "plant_id": str(plant.id), "table_count": count, "table_start": start,
        "assignee_user_id": str(assignee.id),
    })
    assert saved.status_code == 200, saved.text
    _act_as(head)
    return plant, head


def test_a_range_plant_records_cleaning_under_its_own_table_numbers(client, db):
    plant, _head = _setup_range_plant(client, db, 301, 6)
    day = business_today() - timedelta(days=3)
    saved = client.post(f"{BASE}/daily-reports/sheet", json={
        "plant_id": str(plant.id),
        "entries": [{"report_date": day.isoformat(), "job_status": "Done",
                     "tables_cleaned": 6, "table_numbers": [301, 302, 303, 304, 305, 306]}]})
    assert saved.status_code == 200, saved.text
    report = saved.json()["reports"][0]
    assert report["cleaned_table_codes"] == [f"Table {n}" for n in range(301, 307)]
    assert report["cycle_completed"] is True   # six tables is the whole cycle for this plant


def test_a_range_plant_refuses_tables_it_does_not_have(client, db):
    plant, _head = _setup_range_plant(client, db, 301, 6)
    day = business_today() - timedelta(days=3)
    for numbers in ([1, 2], [300], [307]):
        refused = client.post(f"{BASE}/daily-reports/sheet", json={
            "plant_id": str(plant.id),
            "entries": [{"report_date": day.isoformat(), "job_status": "Done",
                         "tables_cleaned": len(numbers), "table_numbers": numbers}]})
        assert refused.status_code == 422, (numbers, refused.text)
        assert "301–306" in refused.json()["detail"], refused.text


def test_a_range_plant_accepts_a_start_to_end_span_in_either_direction(client, db):
    plant, _head = _setup_range_plant(client, db, 301, 6)
    day = business_today() - timedelta(days=3)
    saved = client.post(f"{BASE}/daily-reports/sheet", json={
        "plant_id": str(plant.id),
        "entries": [{"report_date": day.isoformat(), "job_status": "Done",
                     "tables_cleaned": 3, "table_start": 306, "table_end": 304}]})
    assert saved.status_code == 200, saved.text
    assert saved.json()["reports"][0]["cleaned_table_codes"] == ["Table 306", "Table 305", "Table 304"]


def test_editing_a_report_on_a_range_plant_checks_the_plant_s_own_numbers(client, db):
    plant, _head = _setup_range_plant(client, db, 301, 6)
    day = business_today() - timedelta(days=3)
    saved = client.post(f"{BASE}/daily-reports/sheet", json={
        "plant_id": str(plant.id),
        "entries": [{"report_date": day.isoformat(), "job_status": "Done",
                     "tables_cleaned": 2, "table_numbers": [301, 302]}]})
    assert saved.status_code == 200, saved.text
    report_id = saved.json()["reports"][0]["id"]

    refused = client.patch(f"{BASE}/daily-reports/{report_id}", json={"table_numbers": [1, 2]})
    assert refused.status_code == 422, refused.text
    assert "301–306" in refused.json()["detail"]

    accepted = client.patch(f"{BASE}/daily-reports/{report_id}", json={"table_numbers": [303, 304]})
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["cleaned_table_codes"] == ["Table 303", "Table 304"]


def test_administration_reads_module_cleaning_setup_and_cannot_change_it(client, db):
    """Administration sees the plant's setup -- the "Set up module cleaning" dialog opens for it --
    and every way of changing module cleaning stays shut."""
    plant, _head = _setup_range_plant(client, db, 301, 6)
    admin = login_user(client, db, role="Administration", name="Back Office",
                       email="washing-admin@example.com")
    _act_as(admin)
    month = business_today().strftime("%Y-%m")

    cycles = client.get(f"{BASE}/plants/{plant.id}/cycles", params={"month": month})
    assert cycles.status_code == 200, cycles.text
    assert cycles.json()["table_start"] == 301
    assert cycles.json()["can_edit"] is False

    overview = client.get(f"{BASE}/overview")
    assert overview.status_code == 200, overview.text
    assert [row["site_code"] for row in overview.json()["plants"]] == [plant.site_code]

    # ...and nothing it could press actually works.
    assert client.get(f"{BASE}/assignees").status_code == 403
    assert client.post(f"{BASE}/setup", json={
        "plant_id": str(plant.id), "table_count": 9, "table_start": 1,
        "assignee_user_id": str(db.query(User).filter_by(email="cycle-assignee@example.com").one().id),
    }).status_code == 403
    assert client.post(f"{BASE}/daily-reports/sheet", json={
        "plant_id": str(plant.id),
        "entries": [{"report_date": business_today().isoformat(), "job_status": "Done",
                     "tables_cleaned": 1, "table_numbers": [301]}]}).status_code == 403
    assert client.post(f"{BASE}/plants/{plant.id}/recount", params={"month": month}).status_code == 403
    assert client.patch(f"{BASE}/plants/{plant.id}/cycle-date", json={
        "month": month, "cycle_no": 1, "field": "due", "due_date": None}).status_code == 403

    # Evidence is the one write that passes through the plant-scope check Administration now
    # satisfies, so the second guard on it is what keeps the role read-only.
    _act_as(db.query(User).filter_by(email="cycle-head-setup@example.com").one())
    saved = client.post(f"{BASE}/daily-reports/sheet", json={
        "plant_id": str(plant.id),
        "entries": [{"report_date": (business_today() - timedelta(days=2)).isoformat(),
                     "job_status": "Done", "tables_cleaned": 1, "table_numbers": [301]}]})
    assert saved.status_code == 200, saved.text
    report_id = saved.json()["reports"][0]["id"]
    _act_as(admin)
    upload = client.post(f"{BASE}/daily-reports/{report_id}/evidence",
                         files={"files": ("before.png", tiny_png_bytes(), "image/png")},
                         data={"kind": "before"})
    assert upload.status_code == 403, upload.text
    # ...but it may read the evidence and the report that carries it.
    assert client.get(f"{BASE}/plants/{plant.id}/cycles", params={"month": month}).status_code == 200

    db.expire_all()
    assert db.get(WashingConfig, plant.id).tables_per_cycle == 6


def test_a_held_numbering_goes_live_when_its_month_arrives(client, db):
    """Once the held month is here the new numbering is what the plant runs on, and re-saving it
    is a no-op rather than scheduling the same change all over again for the month after."""
    plant = _plant(db)
    _head, assignee = _setup_cycle_users(client, db, plant)
    config = db.get(WashingConfig, plant.id)
    # A change that was held for a month already behind us.
    config.next_table_start_number, config.next_tables_per_cycle = 301, 6
    config.next_range_from_month = "2020-01"
    db.add(WashingDailyReport(
        plant_id=plant.id, cycle_month=business_today().strftime("%Y-%m"), cycle_no=1,
        report_date=business_today(), job_status="Not done", tables_cleaned=0, reported_by="Field",
    ))
    db.commit()

    month = business_today().strftime("%Y-%m")
    cycles = client.get(f"{BASE}/plants/{plant.id}/cycles", params={"month": month})
    assert cycles.status_code == 200, cycles.text
    # It is already being served as the live numbering, and is no longer reported as pending.
    assert (cycles.json()["table_start"], cycles.json()["table_end"]) == (301, 306)
    assert cycles.json()["pending_range"] is None

    _act_as(db.query(User).filter_by(email="cycle-head-setup@example.com").one())
    again = client.post(f"{BASE}/setup", json={
        "plant_id": str(plant.id), "table_count": 6, "table_start": 301,
        "assignee_user_id": str(assignee.id),
    })
    assert again.status_code == 200, again.text
    assert again.json()["pending_range"] is None, "re-saving the live numbering must not schedule it again"
    db.expire_all()
    config = db.get(WashingConfig, plant.id)
    assert (config.table_start_number, config.tables_per_cycle) == (301, 6)
    assert config.next_range_from_month is None


def test_saving_the_running_numbering_cancels_a_held_change(client, db):
    plant = _plant(db)
    _head, assignee = _setup_cycle_users(client, db, plant)   # 4-table plant
    db.add(WashingDailyReport(
        plant_id=plant.id, cycle_month=business_today().strftime("%Y-%m"), cycle_no=1,
        report_date=business_today(), job_status="Not done", tables_cleaned=0, reported_by="Field",
    ))
    db.commit()
    _act_as(db.query(User).filter_by(email="cycle-head-setup@example.com").one())
    held = client.post(f"{BASE}/setup", json={
        "plant_id": str(plant.id), "table_count": 206, "table_start": 301,
        "assignee_user_id": str(assignee.id)})
    assert held.json()["pending_range"]["table_start"] == 301

    undone = client.post(f"{BASE}/setup", json={
        "plant_id": str(plant.id), "table_count": 4, "table_start": 1,
        "assignee_user_id": str(assignee.id)})
    assert undone.status_code == 200, undone.text
    assert undone.json()["pending_range"] is None
    db.expire_all()
    config = db.get(WashingConfig, plant.id)
    assert (config.table_start_number, config.tables_per_cycle) == (1, 4)
    assert config.next_range_from_month is None


def test_setup_refuses_a_range_that_runs_past_the_highest_table_number(client, db):
    plant = _plant(db)
    _head, assignee = _setup_cycle_users(client, db, plant)
    head = db.query(User).filter_by(email="cycle-head-setup@example.com").one()
    _act_as(head)
    response = client.post(f"{BASE}/setup", json={
        "plant_id": str(plant.id), "table_count": 600, "table_start": 4800,
        "assignee_user_id": str(assignee.id),
    })
    assert response.status_code == 422, response.text
    db.expire_all()
    assert db.get(WashingConfig, plant.id).tables_per_cycle == 4   # unchanged


def test_missed_monthly_target_notification_is_deduplicated(client, db):
    login_user(client, db, role="O&M Head", name="Target Head", email="target-head@example.com")
    plant = _plant(db)
    db.add(WashingConfig(plant_id=plant.id, team=[], frequency_days=14))
    db.add_all(WashingTable(legacy_id=f"CYCLE-T-{number}", plant_id=plant.id, table_code=f"Table {number}")
               for number in range(1, 3))
    db.commit()

    first_day = date(2026, 11, 1)
    assert check_missed_monthly_targets(db, first_day) == 1
    assert check_missed_monthly_targets(db, first_day) == 0
    alert = db.query(Notification).filter_by(event_type="washing_monthly_target_missed").one()
    assert "0 of 3 required cycles" in alert.message


def test_cycle_compliance_alert_uses_threshold_and_is_deduplicated(client, db):
    login_user(client, db, role="O&M Head", name="Compliance Head", email="compliance-head@example.com")
    plant = _plant(db)
    db.add(WashingConfig(plant_id=plant.id, team=[], frequency_days=14, compliance_threshold_percent=85))
    db.add_all(WashingTable(legacy_id=f"COMPLIANCE-T-{number}", plant_id=plant.id, table_code=f"Table {number}")
               for number in range(1, 11))
    db.commit()

    assert check_cycle_compliance_alerts(db, date(2026, 11, 8)) == 0      # cycle 1 (1-10 Nov) has not ended yet
    assert check_cycle_compliance_alerts(db, date(2026, 11, 11)) == 1     # the day after it ends
    assert check_cycle_compliance_alerts(db, date(2026, 11, 12)) == 0     # once per cycle
    notification = db.query(Notification).filter_by(event_type="washing_cycle_compliance_low").one()
    assert "Cycle 1 ended with 0 of 10 tables done (0.0%)" in notification.message
    assert notification.user_id is not None


def test_setup_lists_every_assignee_and_grants_the_washing_scope(client, db):
    plant = _plant(db)
    assignee = login_user(client, db, role="Assignee", name="Fresh Assignee", email="fresh-assignee@example.com")
    login_user(client, db, role="O&M Head", name="Setup Head", email="setup-head@example.com")
    listed = client.get(f"{BASE}/assignees").json()
    row = next(a for a in listed if a["id"] == str(assignee.id))
    assert row["has_washing_scope"] is False                 # listed even though they have no washing scope yet
    setup = client.post(f"{BASE}/setup", json={"plant_id": str(plant.id), "table_count": 6, "assignee_user_id": str(assignee.id)})
    assert setup.status_code == 200, setup.text
    assert db.query(UserPlantAssignment).filter_by(user_id=assignee.id, plant_id=plant.id).count() == 0
    again = client.get(f"{BASE}/assignees").json()
    assert next(a for a in again if a["id"] == str(assignee.id))["has_washing_scope"] is True


def test_setup_rejects_a_user_who_is_not_an_assignee(client, db):
    plant = _plant(db)
    engineer = login_user(client, db, role="Site Engineer", name="Not Assignee", email="not-assignee-wash@example.com")
    login_user(client, db, role="O&M Head", name="Setup Head 2", email="setup-head2@example.com")
    resp = client.post(f"{BASE}/setup", json={"plant_id": str(plant.id), "table_count": 6, "assignee_user_id": str(engineer.id)})
    assert resp.status_code in (404, 422)


def _engineer(client, db, plant, email="wash-eng@example.com"):
    engineer = login_user(client, db, role="Site Engineer", name="Wash Engineer", email=email)
    db.add(UserPlantAssignment(user_id=engineer.id, plant_id=plant.id, assignment_role="Site Engineer"))
    db.commit()
    return engineer


def test_site_engineer_reports_a_daily_count_with_no_upper_limit(client, db):
    plant = _plant(db)
    _head, assignee = _setup_cycle_users(client, db, plant)        # 4 tables in the plant
    _engineer(client, db, plant)
    first = client.post(f"{BASE}/daily-reports", json={"plant_id": str(plant.id), "job_status": "Done", "tables_cleaned": 3})
    assert first.status_code == 200, first.text
    assert first.json()["cleaned_table_codes"] == []                    # no individual tables are tracked
    second = client.post(f"{BASE}/daily-reports", json={"plant_id": str(plant.id), "job_status": "Done", "tables_cleaned": 1})
    assert second.status_code == 200, second.text
    too_many = client.post(f"{BASE}/daily-reports", json={"plant_id": str(plant.id), "job_status": "Done", "tables_cleaned": 1})
    assert too_many.status_code == 200                                   # above the target is still accepted
    zero = client.post(f"{BASE}/daily-reports", json={"plant_id": str(plant.id), "job_status": "Done", "tables_cleaned": 0})
    assert zero.status_code == 422


def test_completing_a_cycle_starts_the_next_one_and_is_listed_in_the_register(client, db):
    plant = _plant(db)
    head, assignee = _setup_cycle_users(client, db, plant)
    _engineer(client, db, plant)
    report = client.post(f"{BASE}/daily-reports", json={"plant_id": str(plant.id), "job_status": "Done", "tables_cleaned": 4}).json()
    _act_as(head)
    done = client.post(f"{BASE}/daily-reports/{report['id']}/review", json={"decision": "Confirm"})
    assert done.status_code == 200 and done.json()["cycle_completed"] is True
    note = db.query(Notification).filter(Notification.event_type == "washing_cycle_completed").first()
    assert note is not None and "Cycle 2 starts now" in note.message
    overview = client.get(f"{BASE}/overview").json()
    row = next(p for p in overview["plants"] if p["plant_id"] == str(plant.id))
    assert row["current_cycle"] == 2 and row["cycles_this_month"] == 1
    assert [c["state"] for c in row["cycles"]] == ["Completed", "In progress", "Upcoming"]
    event = overview["cycle_events"][0]
    assert event["cycle_no"] == 1 and event["next_cycle"] == 2 and event["site_code"] == "CYCLE01"
    assert overview["portfolio"]["cycles_completed_month"] == 1


def test_overdue_matrix_buckets_and_deadlines():
    from app.scheduled.washing_cycles import _cycle_due_dates, _overdue_info
    assert [d.day for d in _cycle_due_dates(date(2026, 10, 5))] == [10, 20, 31]
    assert _overdue_info(0, date(2026, 10, 9))["overdue_bucket"] == "on_track"
    assert _overdue_info(0, date(2026, 10, 11))["overdue_bucket"] == "1d"
    assert _overdue_info(0, date(2026, 10, 14)) ["overdue_bucket"] == "3d" and _overdue_info(0, date(2026, 10, 14))["overdue_days"] == 4
    assert _overdue_info(1, date(2026, 10, 14))["overdue_bucket"] == "on_track"      # cycle 1 done; cycle 2 due on the 20th
    late = _overdue_info(1, date(2026, 10, 27))
    assert late["overdue_bucket"] == "7d" and late["overdue_cycle"] == 2 and late["overdue_days"] == 7


def test_overdue_alerts_fire_once_per_level(client, db):
    from app.scheduled.washing_cycles import check_washing_overdue
    plant = _plant(db)
    _setup_cycle_users(client, db, plant)
    assert check_washing_overdue(db, date(2026, 10, 9)) == 0                  # nothing due yet
    assert check_washing_overdue(db, date(2026, 10, 11)) == 1                 # 1 day late
    assert check_washing_overdue(db, date(2026, 10, 11)) == 0                 # not repeated
    assert check_washing_overdue(db, date(2026, 10, 14)) == 1                 # now 3+ days late
    assert check_washing_overdue(db, date(2026, 10, 18)) == 1                 # 7+ days late
    titles = [n.title for n in db.query(Notification).filter(Notification.event_type == "washing_overdue")]
    assert any("overdue 8 days" in t for t in titles)


def test_overview_lists_unconfigured_plants_and_daily_status(client, db):
    configured = _plant(db)
    spare = Plant(site_code="SPARE01", plant_name="Spare Plant", district="Dausa")
    db.add(spare); db.commit()
    head, _assignee = _setup_cycle_users(client, db, configured)
    _act_as(head)
    overview = client.get(f"{BASE}/overview").json()
    assert [p["site_code"] for p in overview["unconfigured"]] == ["SPARE01"]
    assert overview["unconfigured"][0]["district"] == "Dausa"
    assert set(overview["overdue_matrix"]) == {"on_track", "1d", "3d", "7d"}
    row = overview["plants"][0]
    assert len(row["daily_status"]) == business_today().day and row["daily_status"][-1]["status"] in {"Not reported yet", "Awaiting review", "Confirmed", "Exception"}


def test_adding_a_plant_invalidates_cached_washing_overview(client, db):
    from app.scheduled import washing_cycles

    login_user(client, db, role="O&M Head", email="plant-wash-cache@example.com")
    key = ("stale plant list",)
    washing_cycles._OVERVIEW_CACHE[key] = (0, {"unconfigured": []})

    response = client.post("/api/plants", json={
        "site_code": "WASHNEW01",
        "plant_name": "New Washing Plant",
        "address": "New Washing Plant Road",
    })

    assert response.status_code == 201, response.text
    assert key not in washing_cycles._OVERVIEW_CACHE


def test_summary_overview_includes_cycle_grades_from_distinct_non_rejected_codes(client, db):
    plant = _plant(db)
    head, _assignee = _setup_cycle_users(client, db, plant)
    today = business_today()
    db.add(WashingDailyReport(
        plant_id=plant.id, cycle_month=today.strftime("%Y-%m"), cycle_no=1, report_date=today,
        job_status="Done", tables_cleaned=2, cleaned_table_codes=["Table 001", "Table 002"],
        reported_by="Field", review_status="Confirmed",
    ))
    db.add(WashingDailyReport(
        plant_id=plant.id, cycle_month=today.strftime("%Y-%m"), cycle_no=1, report_date=today,
        job_status="Done", tables_cleaned=2, cleaned_table_codes=["Table 003"],
        reported_by="Field", review_status="Rejected",
    ))
    db.commit()
    _act_as(head)

    response = client.get(f"{BASE}/overview?include_reports=false&summary=true")
    assert response.status_code == 200, response.text
    row = next(item for item in response.json()["plants"] if item["plant_id"] == str(plant.id))
    grade = next(item for item in row["cycle_grades"] if item["cycle_no"] == 1)
    assert grade["coverage_count"] == 2
    assert grade["required_tables"] == 4
    assert len(row["cycle_grades"]) == 3
    assert row["cycle_grade_summary"]["running"] + row["cycle_grade_summary"]["due"] <= 3


def test_cycle_grades_use_threshold_timing_and_exclude_running_cycles():
    from types import SimpleNamespace

    start = date(2026, 11, 1)

    def report(day, codes, status="Confirmed"):
        return SimpleNamespace(
            cycle_no=1, report_date=date(2026, 11, day), review_status=status,
            cleaned_table_codes=codes,
        )

    on_target = _cycle_grade(
        1, [report(7, [f"T{i}" for i in range(1, 10)]), report(7, ["T1"])],
        10, 85, 7, start, date(2026, 11, 10), date(2026, 11, 10),
    )
    on_time = _cycle_grade(
        1, [report(10, [f"T{i}" for i in range(1, 10)])],
        10, 85, 7, start, date(2026, 11, 10), date(2026, 11, 10),
    )
    overdue = _cycle_grade(
        1, [report(13, [f"T{i}" for i in range(1, 10)])],
        10, 85, 7, start, date(2026, 11, 10), date(2026, 11, 13),
    )
    running = _cycle_grade(
        1, [report(9, [f"T{i}" for i in range(1, 10)], "Rejected")],
        10, 85, 7, start, date(2026, 11, 10), date(2026, 11, 9),
    )
    assert on_target["grade"] == "on_target" and on_target["coverage_count"] == 9
    assert on_time["grade"] == "on_time" and on_time["days_to_target"] == 9
    assert overdue["grade"] == "overdue" and overdue["coverage_percent"] == 90
    assert running["grade"] == "running" and running["coverage_count"] == 0
    upcoming = _cycle_grade(
        3, [], 10, 85, 7, date(2026, 11, 21), date(2026, 11, 30), date(2026, 11, 17),
    )
    assert upcoming["grade"] == "upcoming" and upcoming["compliance_percent"] is None

    summary = _cycle_grade_summary([on_target, on_time, overdue, running, upcoming])
    assert summary["due"] == 3 and summary["running"] == 1 and summary["upcoming"] == 1
    # Compliance is counted in tables, not in how many cycles earned a good grade, so grades
    # carrying no table counts contribute nothing.
    assert summary["compliance_percent"] == 0.0
    scored = _cycle_grade_summary([
        dict(on_target, tables_done=10, tables_due=10),
        dict(overdue, tables_done=5, tables_due=10),
        dict(upcoming, tables_done=0, tables_due=0),   # upcoming is left out entirely
    ])
    assert scored["compliance_percent"] == 75.0


def _work(day, tables, status="Confirmed", month=11, cycle=1, completed=False):
    from types import SimpleNamespace
    return SimpleNamespace(
        report_date=date(2026, month, day), cycle_month=f"2026-{month:02d}", cycle_no=cycle,
        tables_cleaned=tables, review_status=status, cycle_completed=completed, cleaned_table_codes=[],
    )


def test_cycle_work_scores_follow_the_owners_worked_example():
    """A 100-table plant: Cycle 1 and 2 fully cleaned on time, Cycle 3 only half.
    Month = (100 + 100 + 50) / 300 = 83%; each cycle scores its own work."""
    reports = [_work(5, 100, cycle=1), _work(15, 100, cycle=2), _work(25, 50, cycle=3)]
    result = _cycle_work_scores(reports, 100, date(2026, 11, 30), None, set())

    assert [result["cycles"][n]["score"] for n in (1, 2, 3)] == [100, 100, 50]
    assert result["month"] == {"tables_done": 250, "tables_due": 300, "percent": 83.3}


def test_catch_up_work_counts_in_the_cycle_it_is_done():
    """The rate uses dates, while a cycle's score uses its assigned cycle number. A cycle is a
    fixed amount of work, so its own score stops at 100% however much is done inside it."""
    reports = [_work(3, 50, month=12), _work(8, 100, month=12)]
    result = _cycle_work_scores(reports, 100, date(2026, 12, 10), None, set())

    assert result["cycles"][1]["score"] == 100
    assert result["month"]["tables_done"] == 150
    assert result["month"]["percent"] == 100      # the rate itself is capped


def test_extra_washing_after_all_three_cycles_raises_compliance_above_100():
    """Washing every table again after the three cycles are complete is more than the month
    asked for, so the plant's cleaning compliance goes past 100% instead of stopping there."""
    assert cleaning_activity_metrics(3, 3, allow_extra=True)["compliance_percent"] == 100.0
    # Three cycles done plus a further full wash of the plant = four of three planned.
    extra = cleaning_activity_metrics(4, 3, allow_extra=True)
    assert extra["compliance_percent"] == 133.3
    assert extra["completed"] == 4 and extra["pending"] == 0
    # Half an extra wash counts as half, so the score moves with the work.
    assert cleaning_activity_metrics(3.5, 3, allow_extra=True)["compliance_percent"] == 116.7
    # Only one plant may exceed 100%: across plants the same work is capped.
    assert cleaning_activity_metrics(4, 3)["compliance_percent"] == 100.0


def test_next_cycle_does_not_start_when_its_calendar_window_begins():
    """17 Nov: Cycle 1 is still active; the date alone must not start Cycle 2."""
    reports = [_work(4, 45, cycle=1), _work(14, 35, cycle=1), _work(16, 0, cycle=1)]
    result = _cycle_work_scores(reports, 100, date(2026, 11, 17), None, set())

    assert result["cycles"][1]["tables_done"] == 80
    assert result["cycles"][1]["tables_due"] == 100
    assert result["cycles"][1]["score"] == 80
    assert result["cycles"][1]["started"] is True
    assert result["cycles"][2]["score"] is None
    assert result["cycles"][2]["started"] is False
    assert result["cycles"][3]["score"] is None
    assert result["month"] == {"tables_done": 80, "tables_due": 170, "percent": 47.1}


def test_next_cycle_starts_only_after_all_tables_in_previous_cycle_are_cleaned():
    reports = [
        _work(16, 100, cycle=1, completed=True),
        _work(17, 35, cycle=2),
    ]
    result = _cycle_work_scores(reports, 100, date(2026, 11, 17), None, set())

    assert result["cycles"][1]["score"] == 100
    assert result["cycles"][2]["tables_done"] == 35
    assert result["cycles"][2]["tables_due"] == 100
    assert result["cycles"][2]["score"] == 35
    assert result["cycles"][2]["started"] is True
    assert result["cycles"][3]["started"] is False


def test_unconfirmed_and_future_work_is_not_counted():
    reports = [_work(5, 100, status="Pending"), _work(6, 100, status="Rejected"), _work(9, 30), _work(20, 99)]
    result = _cycle_work_scores(reports, 100, date(2026, 11, 10), None, set())

    assert result["cycles"][1]["tables_done"] == 30   # only confirmed, and nothing after today
    assert result["cycles"][2]["score"] is None


def test_cleaning_activity_metrics_counts_verified_completions_and_pending():
    assert cleaning_activity_metrics(85, 100, 5) == {
        "planned": 100, "completed": 85, "pending": 15, "overdue": 5,
        "compliance_percent": 85.0,
    }
    assert cleaning_activity_metrics(100, 100)["compliance_percent"] == 100.0
    # Capped by default, so a portfolio figure can never exceed 100%.
    assert cleaning_activity_metrics(150, 100)["compliance_percent"] == 100.0
    # A single plant's own row credits extra cleaning beyond its planned cycles.
    assert cleaning_activity_metrics(150, 100, allow_extra=True)["compliance_percent"] == 150.0
    assert cleaning_activity_metrics(150, 100, allow_extra=True)["pending"] == 0
    assert cleaning_activity_metrics(0, 0) == {
        "planned": 0, "completed": 0, "pending": 0, "overdue": 0,
        "compliance_percent": 0.0,
    }
    # Overdue is a subset of pending, never a second denominator item.
    assert cleaning_activity_metrics(7, 10, 5)["overdue"] == 3


def test_cleaning_compliance_follows_the_agreed_rules():
    """Compliance = completed / planned x 100, one decimal, overdue inside pending, and above
    100% only for a single plant that cleaned beyond its plan."""
    assert cleaning_activity_metrics(85, 100)["compliance_percent"] == 85.0
    assert cleaning_activity_metrics(100, 100)["compliance_percent"] == 100.0
    assert cleaning_activity_metrics(0, 0)["compliance_percent"] == 0.0        # never divides by zero
    assert cleaning_activity_metrics(0, 4)["compliance_percent"] == 0.0

    # Overdue is a subset of pending, so it is never a second item in the denominator.
    counted = cleaning_activity_metrics(85, 100, 5)
    assert counted["pending"] == 15 and counted["overdue"] == 5
    assert counted["completed"] + counted["pending"] == counted["planned"]

    # A part-finished activity is not a completed one: half a wash counts as half.
    assert cleaning_activity_metrics(2.5, 3, allow_extra=True)["compliance_percent"] == 83.3

    # Only one plant may pass 100%.
    assert cleaning_activity_metrics(4, 3, allow_extra=True)["compliance_percent"] == 133.3
    assert cleaning_activity_metrics(4, 3)["compliance_percent"] == 100.0


def test_a_part_finished_cycle_counts_towards_compliance():
    """Half of cycle 1 cleaned is half a cycle achieved, not nothing. A plant cleaning every day
    used to read 0% until the moment a cycle closed, which hid all the work in flight."""
    # 178 of 352 tables = 0.506 of one cycle, against the month's three planned cycles.
    assert cleaning_activity_metrics(0.506, 3, 1, allow_extra=True)["compliance_percent"] == 16.9
    # The displayed count stays whole: no cycle is finished yet.
    assert cleaning_activity_metrics(0.506, 3, 1, allow_extra=True)["completed"] == 0.5
    # Precision is kept for the percentage, so the browser's own aggregate agrees to the decimal.
    assert cleaning_activity_metrics(1.0 / 3, 1)["compliance_percent"] == 33.3


def test_one_plants_extra_cleaning_cannot_hide_another_plants_shortfall():
    from app.portal.service import aggregate

    def row(completed, planned):
        activities = cleaning_activity_metrics(completed, planned, allow_extra=True)
        return {
            "plant": {"dc_capacity_kw": None, "ac_capacity_kw": None, "commissioned_on": None},
            "profile": {"derivedCondition": "unknown", "washing": {
                "completed": activities["completed"], "pending": activities["pending"],
                "overdue": activities["overdue"], "compliancePercent": activities["compliance_percent"],
                "monthlyActivities": activities, "cycleGrades": []}},
        }

    # Alone, the plant that did a fourth wash reads above 100%.
    assert aggregate([row(4, 3)])["washingCompliancePercent"] == 133.3
    # Beside a plant that did nothing, its surplus is not lent out: 3 of 6, not 4 of 6.
    together = aggregate([row(4, 3), row(0, 3)])
    assert together["washingCompliancePercent"] == 50.0
    assert together["washingWork"]["done"] == 3 and together["washingWork"]["due"] == 6


def test_portfolio_cleaning_compliance_aggregates_activity_counts():
    from app.portal.service import aggregate

    def row(done, pending, overdue=0, cycles=()):
        activities = cleaning_activity_metrics(done, done + pending, overdue)
        return {
            "plant": {"dc_capacity_kw": None, "ac_capacity_kw": None, "commissioned_on": None},
            "profile": {
                "derivedCondition": "unknown",
                "washing": {
                    "completed": activities["completed"], "pending": activities["pending"],
                    "overdue": activities["overdue"], "compliancePercent": activities["compliance_percent"],
                    "monthlyActivities": activities,
                    "cycleGrades": [
                        {"cycleNo": n, "compliancePercent": None if d is None else 0,
                         "tablesDone": c, "tablesDue": d}
                        for n, (c, d) in enumerate(cycles, 1)
                    ],
                },
            },
        }

    one = aggregate([row(85, 15, 5)])
    assert one["washingCompliancePercent"] == 85.0
    assert one["washingCompleted"] == 85
    assert one["washingPending"] == 15
    assert one["washingOverdue"] == 5
    assert one["washingWork"] == {"done": 85, "completed": 85, "due": 100, "pending": 15, "overdue": 5, "plants": 1}

    both = aggregate([row(10, 0), row(10, 80)])
    assert both["washingCompliancePercent"] == 20.0         # (10 + 10) / (10 + 90), not a mean
    assert both["washingWork"] == {"done": 20, "completed": 20, "due": 100, "pending": 80, "overdue": 0, "plants": 2}

    by_cycle = aggregate([row(0, 0, cycles=[(45, 100), (35, 70), (0, None)])])
    assert by_cycle["washingCycleCompliancePercentByCycle"] == {"1": 45, "2": 50, "3": None}
    assert aggregate([{"plant": row(0, 0)["plant"], "profile": {"derivedCondition": "unknown"}}])[
        "washingCompliancePercent"] == 0.0


def test_portal_overview_uses_table_progress_before_any_cycle_is_completed(client, db):
    plant = _plant(db)
    head, _assignee = _setup_cycle_users(client, db, plant)
    today = business_today()
    db.add(WashingDailyReport(
        plant_id=plant.id, cycle_month=today.strftime("%Y-%m"), cycle_no=1, report_date=today,
        job_status="Done", tables_cleaned=2, cleaned_table_codes=["Table 001", "Table 002"],
        reported_by="Field", review_status="Confirmed", cycle_completed=False,
    ))
    db.commit()
    _act_as(head)

    dashboard = client.get("/api/portal/overview/range?period=month")
    module = client.get(f"{BASE}/overview?include_reports=false&summary=true")
    assert dashboard.status_code == module.status_code == 200
    profile = next(row["profile"] for row in dashboard.json()["rows"] if row["plant"]["id"] == str(plant.id))
    module_row = next(row for row in module.json()["plants"] if row["plant_id"] == str(plant.id))
    # No cycle is finished, so the activity count is still 0 ...
    assert profile["washing"]["completed"] == 0
    # ... but the tables already cleaned count towards the score: work in flight is not invisible.
    assert profile["washing"]["compliancePercent"] > 0
    assert module_row["monthly_cycle_progress"] > 0
    # How many cycles are planned depends on where in the month today falls, so compare the two
    # views against each other rather than hard-coding a number that only holds on some days.
    assert profile["washing"]["pending"] == module_row["monthly_activities_pending"]
    assert profile["washing"]["compliancePercent"] == module_row["monthly_compliance_percent"]
    assert dashboard.json()["totals"]["washingCompliancePercent"] == profile["washing"]["compliancePercent"]


def test_overview_version_check_returns_only_a_scoped_token(client, db):
    head, _assignee = _setup_cycle_users(client, db, _plant(db))
    _act_as(head)

    response = client.get("/api/portal/overview?version_only=true")

    assert response.status_code == 200
    assert set(response.json()) == {"dataVersion"}
    assert isinstance(response.json()["dataVersion"], str)


def test_photo_kind_is_stored_for_before_and_after(client, db, monkeypatch):
    storage = _stub_washing_storage(monkeypatch)
    plant = _plant(db)
    _setup_cycle_users(client, db, plant)
    _engineer(client, db, plant)
    report = client.post(f"{BASE}/daily-reports", json={"plant_id": str(plant.id), "job_status": "Done", "tables_cleaned": 2}).json()
    png = tiny_png_bytes()
    before = client.post(f"{BASE}/daily-reports/{report['id']}/evidence", files=[("files", ("b.png", png, "image/png"))], data={"kind": "before"})
    after = client.post(f"{BASE}/daily-reports/{report['id']}/evidence", files=[("files", ("a.png", png, "image/png"))], data={"kind": "after"})
    assert before.status_code == 200 and before.json()[0]["kind"] == "before"
    assert after.status_code == 200 and after.json()[0]["kind"] == "after"
    saved_photo = client.get(f"{BASE}/daily-reports/{report['id']}/evidence/{before.json()[0]['id']}")
    assert saved_photo.status_code == 200 and saved_photo.content[:4] == b"RIFF" and saved_photo.content[8:12] == b"WEBP"
    assert len(storage.objects) == 4  # original + thumbnail for each of the two photos
    bad = client.post(f"{BASE}/daily-reports/{report['id']}/evidence", files=[("files", ("x.png", png, "image/png"))], data={"kind": "selfie"})
    assert bad.status_code == 422
    overview = client.get(f"{BASE}/overview").json()
    rep = next(r for r in overview["reports"] if r["id"] == report["id"])
    assert rep["has_before"] and rep["has_after"]


def _stub_washing_storage(monkeypatch):
    import app.scheduled.router as scheduled_router
    import app.photos.router as photos_router

    class FakeStorage:
        objects = {}
        base = "https://storage.test"
        bucket = "photos"

        def upload(self, path, data, content_type):
            self.objects[path] = (data, content_type)

        def download(self, path):
            return self.objects[path]

        def usage_bytes(self):
            return sum(len(data) for data, _content_type in self.objects.values())

        def remove(self, paths):
            for path in paths:
                self.objects.pop(path, None)

        def remove_strict(self, paths):
            self.remove(paths)

    monkeypatch.setattr(scheduled_router, "SupabaseStorage", FakeStorage)
    monkeypatch.setattr(photos_router, "SupabaseStorage", FakeStorage)
    from app.storage.usage import clear_bucket_usage_cache
    clear_bucket_usage_cache()
    return FakeStorage()


def _upload_washing_photos(client, report_id):
    png = tiny_png_bytes()
    before = client.post(
        f"{BASE}/daily-reports/{report_id}/evidence",
        files=[("files", ("before.png", png, "image/png"))],
        data={"kind": "before"},
    )
    after = client.post(
        f"{BASE}/daily-reports/{report_id}/evidence",
        files=[("files", ("after.png", png, "image/png"))],
        data={"kind": "after"},
    )
    assert before.status_code == 200, before.text
    assert after.status_code == 200, after.text


def _engineer(client, db, plant, email="ov-engineer@example.com"):
    engineer = login_user(client, db, role="Site Engineer", name="Overlay Engineer", email=email)
    db.add(UserPlantAssignment(user_id=engineer.id, plant_id=plant.id, assignment_role="Site Engineer"))
    db.commit()
    return engineer


def test_engineer_can_backdate_edit_and_delete_own_pending_report(client, db):
    from datetime import timedelta
    plant = _plant(db)
    _setup_cycle_users(client, db, plant)
    engineer = _engineer(client, db, plant)
    _act_as(engineer)
    yesterday = business_today() - timedelta(days=1)
    made = client.post(f"{BASE}/daily-reports", json={
        "plant_id": str(plant.id), "job_status": "Done", "tables_cleaned": 1, "report_date": yesterday.isoformat(),
    })
    assert made.status_code == 200, made.text
    body = made.json()
    assert body["report_date"] == yesterday.isoformat() and body["can_edit"] and body["can_delete"]
    future = client.post(f"{BASE}/daily-reports", json={
        "plant_id": str(plant.id), "job_status": "Done", "tables_cleaned": 1,
        "report_date": (business_today() + timedelta(days=1)).isoformat(),
    })
    assert future.status_code == 422
    edited = client.patch(f"{BASE}/daily-reports/{body['id']}", json={"tables_cleaned": 3, "remarks": "fixed count"})
    assert edited.status_code == 200, edited.text
    assert edited.json()["tables_cleaned"] == 3 and edited.json()["remarks"] == "fixed count"
    assert client.patch(f"{BASE}/daily-reports/{body['id']}", json={"tables_cleaned": 99}).status_code == 200
    assert client.delete(f"{BASE}/daily-reports/{body['id']}").status_code == 200


def test_head_changes_cycle_deadline_and_edits_reviewed_report(client, db):
    plant = _plant(db)
    head, _assignee = _setup_cycle_users(client, db, plant)
    month = business_today().strftime("%Y-%m")
    target = business_today().replace(day=28)
    _act_as(head)
    changed = client.patch(f"{BASE}/plants/{plant.id}/cycle-date", json={"month": month, "cycle_no": 1, "due_date": target.isoformat()})
    assert changed.status_code == 200, changed.text
    assert changed.json()["due_dates"][0] == target.isoformat()
    overview = client.get(f"{BASE}/overview").json()
    row = next(p for p in overview["plants"] if p["plant_id"] == str(plant.id))
    assert row["cycles"][0]["due_date"] == target.isoformat() and row["cycles"][0]["due_overridden"] is True
    # outside the month is refused; reset restores the default
    other_month = (business_today().replace(day=1) - __import__("datetime").timedelta(days=1)).isoformat()
    assert client.patch(f"{BASE}/plants/{plant.id}/cycle-date", json={"month": month, "cycle_no": 1, "due_date": other_month}).status_code == 422
    reset = client.patch(f"{BASE}/plants/{plant.id}/cycle-date", json={"month": month, "cycle_no": 1, "due_date": None})
    assert reset.json()["due_dates"][0].endswith("-10")

    # O&M back-fills an older report (auto-confirmed), edits its date, then deletes it
    old = (business_today().replace(day=1))
    made = client.post(f"{BASE}/daily-reports", json={"plant_id": str(plant.id), "job_status": "Done", "tables_cleaned": 4, "report_date": old.isoformat()})
    assert made.status_code == 200, made.text
    assert made.json()["review_status"] == "Confirmed" and made.json()["cycle_completed"] is True
    moved = client.patch(f"{BASE}/daily-reports/{made.json()['id']}", json={"report_date": old.replace(day=min(5, business_today().day)).isoformat()})
    assert moved.status_code == 200 and moved.json()["cycle_completed"] is True
    assert client.delete(f"{BASE}/daily-reports/{made.json()['id']}").status_code == 200
    row = next(p for p in client.get(f"{BASE}/overview").json()["plants"] if p["plant_id"] == str(plant.id))
    assert row["cycles_this_month"] == 0


def test_site_engineer_report_counts_can_vary_by_day_without_daily_target(client, db):
    plant = _plant(db)
    _head, _assignee = _setup_cycle_users(client, db, plant)
    engineer = _engineer(client, db, plant, "variable-count-engineer@example.com")
    _act_as(engineer)
    first = client.post(f"{BASE}/daily-reports", json={
        "plant_id": str(plant.id), "job_status": "Done", "tables_cleaned": 3,
    })
    assert first.status_code == 200, first.text
    second = client.post(f"{BASE}/daily-reports", json={
        "plant_id": str(plant.id), "job_status": "Done", "tables_cleaned": 1,
    })
    assert second.status_code == 200, second.text
    overview = client.get(f"{BASE}/overview").json()
    plant_row = next(row for row in overview["plants"] if row["plant_id"] == str(plant.id))
    assert "cycle_compliance_percent" not in plant_row and "cycle_compliance" not in plant_row
    # The per-cycle work scores are compliance figures too: a Site Engineer keeps the grades only.
    assert plant_row.get("cycle_grades"), "the grades themselves stay visible"
    for grade in plant_row["cycle_grades"]:
        assert "grade" in grade
        assert not {"compliance_percent", "tables_done", "tables_due"} & set(grade)
    assert all("target" not in day for day in plant_row["daily_status"])
    assert "cycle_compliance" not in overview["portfolio"]


def test_engineer_cannot_change_cycle_dates_or_confirmed_reports(client, db):
    plant = _plant(db)
    head, _assignee = _setup_cycle_users(client, db, plant)
    engineer = _engineer(client, db, plant, "ov-engineer-2@example.com")
    _act_as(head)
    made = client.post(f"{BASE}/daily-reports", json={"plant_id": str(plant.id), "job_status": "Done", "tables_cleaned": 1})
    _act_as(engineer)
    month = business_today().strftime("%Y-%m")
    assert client.patch(f"{BASE}/plants/{plant.id}/cycle-date", json={"month": month, "cycle_no": 1, "due_date": business_today().isoformat()}).status_code == 403
    assert client.patch(f"{BASE}/daily-reports/{made.json()['id']}", json={"tables_cleaned": 2}).status_code == 403
    assert client.delete(f"{BASE}/daily-reports/{made.json()['id']}").status_code == 403

# ── Extra cleaning (migration 048) and more than one entry on a date ──────────
#
# These test the cycle engine directly: a wrong answer here is invisible until
# someone's month is wrong.

def _entry(tables, numbers, counts=True, extra=False):
    """One entry as _cycle_sequence reads it.

    _SeqEntry, not a plain tuple: the extra flag is read by name because a 4th POSITIONAL slot
    already means "entered by O&M" to other callers (the CSV daily import passes it).
    """
    return _SeqEntry(tables, counts, frozenset(numbers), extra)


def test_two_entries_on_one_date_split_across_the_cycle_they_complete():
    """91-100 completes the cycle and belongs to it; 1-10 recorded the same day opens the next."""
    sequence = _cycle_sequence([
        _entry(90, range(1, 91)),      # tables 1-90
        _entry(10, range(91, 101)),    # completes cycle 1
        _entry(10, range(1, 11)),      # same date, next cycle
    ], 100)
    assert sequence[0] == (1, False)
    assert sequence[1] == (1, False), "the entry that completes a cycle belongs to it"
    assert sequence[2] == (2, False), "the next entry rolls to the next cycle"


def test_an_extra_entry_mid_cycle_changes_no_cycle_and_no_count():
    """Re-cleaning 11-20 while cycle 1 is half done is tagged to cycle 1 and moves nothing."""
    without = _cycle_sequence([
        _entry(50, range(1, 51)),
        _entry(50, range(51, 101)),
    ], 100)
    with_extra = _cycle_sequence([
        _entry(50, range(1, 51)),
        _entry(10, range(11, 21), extra=True),   # repeats tables already cleaned
        _entry(50, range(51, 101)),
    ], 100)
    assert with_extra[1] == (1, True), "tagged to the cycle that was running"
    # Every ordinary entry lands on exactly the cycle it would have without the extra one.
    assert [with_extra[0], with_extra[2]] == [without[0], without[1]]


def test_an_extra_entry_can_never_complete_a_cycle():
    """Even when its own table count exceeds the plant total, it must not roll the cycle."""
    sequence = _cycle_sequence([
        _entry(10, range(1, 11)),
        _entry(500, range(1, 501), extra=True),   # far more than the 100 tables configured
        _entry(10, range(11, 21)),
    ], 100)
    assert sequence[1] == (1, True)
    assert sequence[2] == (1, False), "the cycle is still cycle 1 after a huge extra entry"


def test_a_rejected_extra_entry_counts_nowhere():
    rejected = _cycle_sequence([
        _entry(50, range(1, 51)),
        _entry(50, range(11, 61), counts=False, extra=True),
        _entry(50, range(51, 101)),
    ], 100)
    assert rejected[2] == (1, False)
    assert rejected[1][1] is True


class _Row:
    """A saved day, as the summary helpers read one."""
    def __init__(self, cycle_no, tables, numbers, *, status="Confirmed",
                 is_extra=False, completed=False, day=1, job_status="Done"):
        self.cycle_no = cycle_no
        self.cycle_month = "2026-01"
        self.tables_cleaned = tables
        self.cleaned_table_codes = [f"Table {n:03d}" for n in numbers]
        self.review_status = status
        self.is_extra = is_extra
        self.cycle_completed = completed
        self.report_date = date(2026, 1, day)
        self.job_status = job_status


def _full_month_rows():
    """Three complete cycles of a 10-table plant."""
    return [
        _Row(1, 10, range(1, 11), completed=True, day=1),
        _Row(2, 10, range(1, 11), completed=True, day=2),
        _Row(3, 10, range(1, 11), completed=True, day=3),
    ]


def test_extra_cleaning_leaves_the_month_figures_identical():
    """The compliance-bearing figures must not move by a single table."""
    rows = [_Row(1, 5, range(1, 6), day=1)]
    without = _month_wash_summary(rows, 10)
    with_extra = _month_wash_summary(
        rows + [_Row(1, 3, range(1, 4), is_extra=True, day=2)], 10)
    for key in ("cycles_completed", "confirmed_tables", "pending_tables", "times_washed"):
        assert with_extra[key] == without[key], key


def test_extra_total_includes_confirmed_cleaning_before_three_cycles_are_complete():
    """The month-sheet activity summary includes mid-cycle extras as recorded work."""
    extra = _Row(1, 4, range(1, 5), is_extra=True, day=4)

    open_month = _month_wash_summary([_Row(1, 5, range(1, 6), day=1), extra], 10)
    assert open_month["cycles_completed"] < 3
    assert open_month["extra_tables"] == 4

    done_month = _month_wash_summary(_full_month_rows() + [extra], 10)
    assert done_month["cycles_completed"] == 3
    assert done_month["extra_tables"] == 4, "the extra cleaning is counted once"
    assert done_month["extra_times"] == 0.4


def test_a_rejected_extra_entry_reaches_no_total():
    rejected = _Row(1, 4, range(1, 5), is_extra=True, status="Rejected", day=4)
    summary = _month_wash_summary(_full_month_rows() + [rejected], 10)
    assert summary["extra_tables"] == 0
    assert summary["confirmed_tables"] == _month_wash_summary(_full_month_rows(), 10)["confirmed_tables"]


def test_a_regular_second_entry_on_the_same_date_is_rejected_but_extra_is_allowed(client, db):
    """Between-cycle re-cleaning uses Extra Cleaning, which can share a date with the regular report."""
    plant = _plant(db)
    head, _assignee = _setup_cycle_users(client, db, plant)   # 4-table plant
    _act_as(head)
    day = business_today() - timedelta(days=3)

    first = client.post(f"{BASE}/daily-reports/sheet", json={
        "plant_id": str(plant.id),
        "entries": [{"report_date": day.isoformat(), "job_status": "Done",
                     "tables_cleaned": 4, "table_numbers": [1, 2, 3, 4]}]})
    assert first.status_code == 200, first.text
    assert first.json()["reports"][0]["cycle_completed"] is True

    second = client.post(f"{BASE}/daily-reports/sheet", json={
        "plant_id": str(plant.id),
        "entries": [{"report_date": day.isoformat(), "job_status": "Done",
                     "tables_cleaned": 2, "table_numbers": [1, 2]}]})
    assert second.status_code == 409
    assert "already exists" in second.json()["detail"]

    db.expire_all()
    rows = db.query(WashingDailyReport).filter_by(plant_id=plant.id).order_by(
        WashingDailyReport.created_at).all()
    assert len(rows) == 1

    extra = client.post(f"{BASE}/daily-reports", json={
        "plant_id": str(plant.id), "report_date": day.isoformat(), "job_status": "Done",
        "tables_cleaned": 2, "cleaned_table_codes": ["Table 001", "Table 002"],
        "is_extra": True,
    })
    assert extra.status_code == 200, extra.text
    assert extra.json()["is_extra"] is True
    db.expire_all()
    rows = db.query(WashingDailyReport).filter_by(plant_id=plant.id).order_by(
        WashingDailyReport.created_at).all()
    assert len(rows) == 2
    assert sum(row.is_extra for row in rows) == 1


def test_mid_cycle_extra_entry_saves_repeats_tables_and_moves_no_cycle(client, db):
    """The whole point: tables already cleaned this cycle can be recorded again as extra."""
    plant = _plant(db)
    head, _assignee = _setup_cycle_users(client, db, plant)   # 4-table plant
    _act_as(head)
    first, second = business_today() - timedelta(days=4), business_today() - timedelta(days=3)

    ordinary = client.post(f"{BASE}/daily-reports/sheet", json={
        "plant_id": str(plant.id),
        "entries": [{"report_date": first.isoformat(), "job_status": "Done",
                     "tables_cleaned": 2, "table_numbers": [1, 2]}]})
    assert ordinary.status_code == 200, ordinary.text

    # An ORDINARY repeat of table 1 is still refused -- the once-per-cycle rule is intact.
    repeat = client.post(f"{BASE}/daily-reports/sheet", json={
        "plant_id": str(plant.id),
        "entries": [{"report_date": second.isoformat(), "job_status": "Done",
                     "tables_cleaned": 1, "table_numbers": [1]}]})
    assert repeat.status_code == 409 and "already recorded in cycle 1" in repeat.json()["detail"]

    # The same repeat recorded as EXTRA is accepted.
    extra = client.post(f"{BASE}/daily-reports", json={
        "plant_id": str(plant.id), "report_date": second.isoformat(), "job_status": "Done",
        "tables_cleaned": 2, "cleaned_table_codes": ["Table 001", "Table 002"],
        "remarks": "Bird droppings, re-cleaned", "is_extra": True})
    assert extra.status_code == 200, extra.text
    body = extra.json()
    assert body["is_extra"] is True
    assert body["cycle_no"] == 1, "tagged to the cycle that was running"

    db.expire_all()
    rows = db.query(WashingDailyReport).filter_by(plant_id=plant.id).all()
    assert len(rows) == 2
    # The cycle has NOT advanced and has NOT been completed by the extra entry.
    assert all(not r.cycle_completed for r in rows), "extra cleaning cannot complete a cycle"
    assert {r.cycle_no for r in rows} == {1}


def test_a_stored_cycle_number_past_the_monthly_target_does_not_break_the_overview():
    """`washing_daily_reports.cycle_no` carries no CHECK constraint.

    The writer caps it at MONTHLY_CYCLE_TARGET, but an import or a hand fix can store 4. The
    cycle ledger only holds cycles 1..target, and `_closed_incomplete` used to index it with the
    stored maximum -- raising KeyError and returning 500 for that plant's whole washing overview.
    """
    from types import SimpleNamespace

    from app.scheduled.washing_cycles import MONTHLY_CYCLE_TARGET, _closed_incomplete

    def report(cycle_no, day, codes):
        return SimpleNamespace(cycle_no=cycle_no, review_status="Confirmed",
                               report_date=date(2026, 12, day), created_at=None,
                               cleaned_table_codes=codes, tables_cleaned=len(codes))

    rows = [report(1, 2, ["T1"]), report(2, 12, ["T1", "T2"]),
            report(MONTHLY_CYCLE_TARGET + 1, 25, ["T1", "T2"])]
    # The call is what matters: before the fix this raised KeyError.
    incomplete = _closed_incomplete(rows, 2)
    # Cycle 1 cleaned one of two tables; cycle 2 cleaned both; cycle 3 recorded nothing yet has
    # work filed after it, so it is owed too. The out-of-range row contributes no cycle of its own.
    assert incomplete == {1, 3}
    # Nothing beyond the real cycle count is ever reported as a cycle.
    assert all(n <= MONTHLY_CYCLE_TARGET for n in incomplete)
