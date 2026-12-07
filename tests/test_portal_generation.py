from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from uuid import uuid4

from app.core.models import Plant, PlantDailyGeneration, UserPlantAssignment
from app.core.timeutil import business_today
from app.generation.calc import Window, generation_window
from tests.conftest import login_user


def _plant(db, code: str, *, mapped: bool = True) -> Plant:
    plant = Plant(
        site_code=code,
        plant_name=f"Plant {code}",
        solarsmart_site_id=uuid4() if mapped else None,
    )
    db.add(plant)
    db.commit()
    db.refresh(plant)
    return plant


def _generation(db, plant: Plant, report_date, value: str) -> None:
    db.add(PlantDailyGeneration(
        plant_id=plant.id,
        report_date=report_date,
        generation_kwh=Decimal(value),
        solarsmart_site_id=plant.solarsmart_site_id,
    ))
    db.commit()


def test_generation_endpoint_returns_stored_values_and_plant_filter(client, db):
    window = generation_window(business_today())
    first = _plant(db, "GEN-A")
    second = _plant(db, "GEN-B")
    unmapped = _plant(db, "GEN-C", mapped=False)
    dates = [window.start]
    if window.end != window.start:
        dates.append(window.end)

    _generation(db, first, dates[0], "100")
    if len(dates) > 1:
        _generation(db, first, dates[1], "200")
    _generation(db, first, window.start - timedelta(days=1), "9999")
    _generation(db, second, window.end, "0")
    login_user(client, db, role="O&M Head", email="generation-head@example.com")

    response = client.get("/api/portal/generation")
    assert response.status_code == 200, response.text
    body = response.json()
    expected_first_average = 150 if len(dates) > 1 else 100
    expected_first_yesterday = 200 if len(dates) > 1 else 100
    assert body["scope"] == "portfolio"
    assert body["avgDaily"] == expected_first_average
    assert body["yesterday"] == expected_first_yesterday
    assert body["coverage"]["plantsInScope"] == 3
    assert body["coverage"]["mappedPlants"] == 2
    assert body["coverage"]["plantsWithData"] == 2

    rows = {row["siteCode"]: row for row in body["plants"]}
    assert rows[first.site_code]["avgDaily"] == expected_first_average
    assert rows[first.site_code]["yesterday"] == expected_first_yesterday
    assert rows[first.site_code]["mapped"] is True
    assert rows[second.site_code]["avgDaily"] == 0
    assert rows[second.site_code]["yesterday"] == 0
    assert rows[second.site_code]["mapped"] is True
    assert rows[unmapped.site_code]["avgDaily"] is None
    assert rows[unmapped.site_code]["yesterday"] is None
    assert rows[unmapped.site_code]["mapped"] is False

    selected = client.get("/api/portal/generation", params={"plant": second.site_code})
    assert selected.status_code == 200, selected.text
    assert selected.json()["scope"] == "plant"
    assert selected.json()["avgDaily"] == 0
    assert [row["siteCode"] for row in selected.json()["plants"]] == [second.site_code]


def test_generation_endpoint_uses_selected_date_range(client, db):
    start = date(2026, 12, 1)
    end = date(2026, 12, 2)
    first = _plant(db, "GEN-RANGE-A")
    second = _plant(db, "GEN-RANGE-B")
    unmapped = _plant(db, "GEN-RANGE-UNMAPPED", mapped=False)
    _generation(db, first, start, "100")
    _generation(db, second, start, "100")
    _generation(db, unmapped, start, "90000")
    _generation(db, first, end, "1000")
    _generation(db, second, end - timedelta(days=2), "50000")
    _generation(db, first, end + timedelta(days=1), "90000")
    login_user(client, db, role="O&M Head", email="generation-range@example.com")

    response = client.get(
        "/api/portal/generation",
        params={"start_date": start.isoformat(), "end_date": end.isoformat()},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["window"]["start"] == start.isoformat()
    assert body["window"]["end"] == end.isoformat()
    assert body["window"]["basis"] == "selected-range"
    assert body["avgDaily"] == 600
    assert body["yesterday"] == 1000
    assert [row["date"] for row in body["series"]] == [start.isoformat(), end.isoformat()]
    unmapped_row = next(row for row in body["plants"] if row["siteCode"] == unmapped.site_code)
    assert unmapped_row["avgDaily"] is None


def test_generation_endpoint_requires_both_valid_dates(client, db):
    login_user(client, db, role="O&M Head", email="generation-range-validation@example.com")

    assert client.get(
        "/api/portal/generation",
        params={"start_date": "2026-12-01"},
    ).status_code == 422
    assert client.get(
        "/api/portal/generation",
        params={"start_date": "2026-12-02", "end_date": "2026-12-01"},
    ).status_code == 422


def test_portfolio_average_is_daily_plant_total_divided_by_reported_days(
    client, db, monkeypatch
):
    window = Window(
        start=date(2026, 12, 1),
        end=date(2026, 12, 2),
        basis="test",
    )
    monkeypatch.setattr(
        "app.generation.service.generation_window",
        lambda _today=None: window,
    )
    first = _plant(db, "GEN-DAILY-A")
    second = _plant(db, "GEN-DAILY-B")
    _generation(db, first, window.start, "100")
    _generation(db, second, window.start, "100")
    _generation(db, first, window.end, "1000")
    login_user(client, db, role="O&M Head", email="generation-daily-total@example.com")

    response = client.get("/api/portal/generation")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["avgDaily"] == 600
    assert body["yesterday"] == 1000


def test_generation_endpoint_limits_site_engineer_to_assigned_plants(client, db):
    assigned = _plant(db, "GEN-SCOPE-A")
    other = _plant(db, "GEN-SCOPE-B")
    yesterday = generation_window(business_today()).end
    _generation(db, assigned, yesterday, "125")
    _generation(db, other, yesterday, "900")
    engineer = login_user(
        client, db, role="Site Engineer", email="generation-engineer@example.com"
    )
    db.add(UserPlantAssignment(
        user_id=engineer.id,
        plant_id=assigned.id,
        assignment_role="Site Engineer",
    ))
    db.commit()

    response = client.get("/api/portal/generation")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["scope"] == "plants"
    assert body["avgDaily"] == 125
    assert [row["siteCode"] for row in body["plants"]] == [assigned.site_code]
    assert client.get(
        "/api/portal/generation", params={"plant": other.site_code}
    ).status_code == 404


def test_generation_endpoint_requires_plant_view_permission(client, db):
    _plant(db, "GEN-VIEWER")
    login_user(client, db, role="Viewer", email="generation-viewer@example.com")

    assert client.get("/api/portal/generation").status_code == 403


def test_the_tile_gets_its_trend_line_and_a_change_against_the_period_before(client, db):
    """``series`` and ``change`` carry the two things the tile draws beside the figures.

    The comparison window is the same length as the current one, immediately before it, so a
    partial month is never measured against a whole one. Both percentages are null whenever
    there is nothing to compare with — the tile shows no arrow rather than a misleading zero.
    """
    from app.generation.calc import previous_window

    window = generation_window(business_today())
    earlier = previous_window(window)
    assert earlier.elapsed_days == window.elapsed_days
    assert earlier.end == window.start - timedelta(days=1)

    plant = _plant(db, "GEN-TREND")
    bare = _plant(db, "GEN-BARE")          # current window only: nothing to compare against
    for offset in range(window.elapsed_days):
        _generation(db, plant, window.start + timedelta(days=offset), "100")
        _generation(db, plant, earlier.start + timedelta(days=offset), "50")
        _generation(db, bare, window.start + timedelta(days=offset), "10")
    login_user(client, db, role="O&M Head", email="generation-trend@example.com")

    body = client.get("/api/portal/generation").json()

    # Oldest first, one entry per reported day, and only days inside the window.
    assert [row["date"] for row in body["series"]] == [
        (window.start + timedelta(days=offset)).isoformat()
        for offset in range(window.elapsed_days)
    ]
    assert {row["value"] for row in body["series"]} == {110.0}

    # 110 a day against 50 a day: the bare plant contributes to neither side of its own change.
    assert body["change"]["avgDaily"] == 120.0
    by_code = {row["siteCode"]: row for row in body["plants"]}
    assert by_code["GENTREND"]["change"]["avgDaily"] == 100.0
    assert by_code["GENBARE"]["change"]["avgDaily"] is None
    assert len(by_code["GENTREND"]["series"]) == window.elapsed_days

    # Yesterday against the day before it, which only exists once the window has two days.
    expected = 0.0 if window.elapsed_days >= 2 else None
    assert body["change"]["yesterday"] == expected
    assert by_code["GENTREND"]["change"]["yesterday"] == expected


def test_a_plant_with_no_report_has_no_trend_and_no_change(client, db):
    _plant(db, "GEN-NONE")
    login_user(client, db, role="O&M Head", email="generation-none@example.com")

    body = client.get("/api/portal/generation").json()

    assert body["series"] == []
    assert body["change"] == {"avgDaily": None, "yesterday": None}
    row = next(row for row in body["plants"] if row["siteCode"] == "GENNONE")
    assert row["series"] == [] and row["change"] == {"avgDaily": None, "yesterday": None}
