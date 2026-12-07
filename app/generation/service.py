"""The scoped read behind ``GET /api/portal/generation``.

This reads ``plant_daily_generation`` and nothing else — never SolarSmart. The daily job in
``app/generation/sync.py`` is the only thing that talks to the API.

Scope is the same boundary as the rest of the portal: ``user_scoped_plant_ids`` decides which
plants count, so a Site Engineer sees their plants' generation and not the portfolio's.
"""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.models import Plant, PlantDailyGeneration, User
from app.core.security import user_scoped_plant_ids
from app.core.timeutil import business_today
from app.generation.calc import (
    GENERATION_UNIT,
    PlantGeneration,
    Window,
    generation_window,
    percent_change,
    portfolio_totals,
    previous_window,
)


def generation_summary(
    db: Session,
    user: User,
    *,
    plant: Plant | None = None,
    today: date | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
) -> dict:
    """Average daily and yesterday's generation for the caller's scope.

    ``plant`` narrows the answer to one plant (the caller's ``filters.plant``); without it the
    answer covers every plant the user may see. The per-plant breakdown is returned alongside
    the totals so the browser can follow a plant filter without a second request.

    Blank, not zero: a plant with no SolarSmart mapping and a day with no report contribute
    nothing and are not errors. ``null`` here renders as the tile's em-dash.
    """
    if start_date is not None and end_date is not None:
        window = Window(start=start_date, end=end_date, basis="selected-range")
    else:
        window = generation_window(today)
    earlier = previous_window(window)
    allowed = user_scoped_plant_ids(db, user)

    scoped = select(Plant.id, Plant.site_code, Plant.plant_name, Plant.solarsmart_site_id)
    if allowed is not None:
        if not allowed:
            return _payload(window, earlier, [], mapped=0, scope="plants")
        scoped = scoped.where(Plant.id.in_(allowed))
    if plant is not None:
        scoped = scoped.where(Plant.id == plant.id)
    plants = db.execute(scoped).all()
    if not plants:
        return _payload(window, earlier, [], mapped=0,
                        scope="plant" if plant is not None else "portfolio")

    by_id = {row.id: PlantGeneration(
        site_code=row.site_code,
        plant_name=row.plant_name,
        mapped=row.solarsmart_site_id is not None,
    )
             for row in plants}
    mapped = sum(1 for row in plants if row.solarsmart_site_id is not None)
    mapped_plant_ids = [row.id for row in plants if row.solarsmart_site_id is not None]

    # One query bounded by the selected dates and one equally long comparison window before it.
    # The earlier half is read only to answer "against what?" for the two percentages; a second
    # request for it would double the round trips for one small number.
    day_before = window.end - timedelta(days=1)
    rows = db.execute(
        select(
            PlantDailyGeneration.plant_id,
            PlantDailyGeneration.report_date,
            PlantDailyGeneration.generation_kwh,
        ).where(
            PlantDailyGeneration.plant_id.in_(mapped_plant_ids),
            PlantDailyGeneration.report_date >= earlier.start,
            PlantDailyGeneration.report_date <= window.end,
            PlantDailyGeneration.generation_kwh.is_not(None),
        )
    ).all()

    daily_totals: dict[date, float] = {}
    earlier_totals: dict[date, float] = {}
    for plant_id, report_date, generation in rows:
        bucket = by_id.get(plant_id)
        if bucket is None:
            continue
        value = float(generation if isinstance(generation, Decimal) else generation)
        if earlier.contains(report_date):
            bucket.previous_total += value
            bucket.previous_days += 1
            earlier_totals[report_date] = earlier_totals.get(report_date, 0.0) + value
            continue
        if not window.contains(report_date):
            continue
        bucket.total += value
        bucket.days += 1
        bucket.daily[report_date] = value
        daily_totals[report_date] = daily_totals.get(report_date, 0.0) + value
        if report_date == window.end:
            bucket.yesterday = value
        elif report_date == day_before:
            bucket.day_before = value

    scope = "plant" if plant is not None else ("plants" if allowed is not None else "portfolio")
    return _payload(
        window,
        earlier,
        list(by_id.values()),
        mapped=mapped,
        scope=scope,
        daily_totals=daily_totals,
        earlier_totals=earlier_totals,
    )


def _payload(
    window,
    earlier,
    plants: list[PlantGeneration],
    *,
    mapped: int,
    scope: str,
    daily_totals: dict[date, float] | None = None,
    earlier_totals: dict[date, float] | None = None,
) -> dict:
    daily_totals = daily_totals or {}
    earlier_totals = earlier_totals or {}
    avg_daily, yesterday = portfolio_totals(plants, daily_totals)
    # Same rule as the current window's average: the divisor is dates that reported.
    earlier_avg = sum(earlier_totals.values()) / len(earlier_totals) if earlier_totals else None
    day_befores = [p.day_before for p in plants if p.day_before is not None]
    day_before_total = sum(day_befores) if day_befores else None
    with_data = [p for p in plants if p.days > 0]
    return {
        "unit": GENERATION_UNIT,
        "scope": scope,
        "window": {
            "start": window.start.isoformat(),
            "end": window.end.isoformat(),
            "basis": window.basis,
            "elapsedDays": window.elapsed_days,
        },
        "avgDaily": _round(avg_daily),
        "yesterday": _round(yesterday),
        # Each figure against the same figure one period earlier. Either may be null, which the
        # tile renders as no arrow at all rather than as a flat 0 %.
        "change": {
            "avgDaily": percent_change(avg_daily, earlier_avg),
            "yesterday": percent_change(yesterday, day_before_total),
        },
        # The window's reported days, oldest first, for the tile's trend line. Only days that
        # have a report appear: a gap is a gap, not a dip to zero.
        "series": _series(daily_totals),
        # Elapsed days against dates with data: the portfolio average uses dates with at least
        # one reported generation value, so this is where a sync gap shows.
        "coverage": {
            "plantsInScope": len(plants),
            "mappedPlants": mapped,
            "plantsWithData": len(with_data),
            "elapsedDays": window.elapsed_days,
            "maxDaysWithData": max((p.days for p in with_data), default=0),
        },
        "plants": [
            {
                "siteCode": p.site_code,
                "mapped": p.mapped,
                "avgDaily": _round(p.avg_daily),
                "yesterday": _round(p.yesterday),
                "days": p.days,
                "total": _round(p.total) if p.days else None,
                "change": {
                    "avgDaily": percent_change(p.avg_daily, p.previous_avg_daily),
                    "yesterday": percent_change(p.yesterday, p.day_before),
                },
                "series": _series(p.daily),
            }
            for p in sorted(plants, key=lambda p: p.site_code)
        ],
    }


def _series(totals: dict[date, float]) -> list[dict]:
    """Reported days oldest first, as ``{"date": ISO, "value": kWh}``."""
    return [{"date": day.isoformat(), "value": _round(totals[day])} for day in sorted(totals)]


def _round(value: float | None) -> float | None:
    """Keep ``None`` as ``None``: the tile must show an em-dash, never a rounded zero."""
    return None if value is None else round(value, 2)


def plant_count_for_sync(db: Session) -> int:
    """How many plants are mapped to a SolarSmart site (for status and diagnostics)."""
    return int(db.scalar(
        select(func.count()).select_from(Plant).where(Plant.solarsmart_site_id.is_not(None))
    ) or 0)
