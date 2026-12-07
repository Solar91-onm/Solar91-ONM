"""The scoped read behind ``GET /api/portal/generation``.

This reads ``plant_daily_generation`` and nothing else — never SolarSmart. The daily job in
``app/generation/sync.py`` is the only thing that talks to the API.

Scope is the same boundary as the rest of the portal: ``user_scoped_plant_ids`` decides which
plants count, so a Site Engineer sees their plants' generation and not the portfolio's.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.models import Plant, PlantDailyGeneration, User
from app.core.security import user_scoped_plant_ids
from app.core.timeutil import business_today
from app.generation.calc import (
    GENERATION_UNIT,
    PlantGeneration,
    generation_window,
    portfolio_totals,
)


def generation_summary(
    db: Session,
    user: User,
    *,
    plant: Plant | None = None,
    today: date | None = None,
) -> dict:
    """Average daily and yesterday's generation for the caller's scope.

    ``plant`` narrows the answer to one plant (the caller's ``filters.plant``); without it the
    answer covers every plant the user may see. The per-plant breakdown is returned alongside
    the totals so the browser can follow a plant filter without a second request.

    Blank, not zero: a plant with no SolarSmart mapping and a day with no report contribute
    nothing and are not errors. ``null`` here renders as the tile's em-dash.
    """
    window = generation_window(today)
    allowed = user_scoped_plant_ids(db, user)

    scoped = select(Plant.id, Plant.site_code, Plant.plant_name, Plant.solarsmart_site_id)
    if allowed is not None:
        if not allowed:
            return _payload(window, [], mapped=0, scope="plants")
        scoped = scoped.where(Plant.id.in_(allowed))
    if plant is not None:
        scoped = scoped.where(Plant.id == plant.id)
    plants = db.execute(scoped).all()
    if not plants:
        return _payload(window, [], mapped=0, scope="plant" if plant is not None else "portfolio")

    by_id = {row.id: PlantGeneration(
        site_code=row.site_code,
        plant_name=row.plant_name,
        mapped=row.solarsmart_site_id is not None,
    )
             for row in plants}
    mapped = sum(1 for row in plants if row.solarsmart_site_id is not None)

    # One query, bounded by the window (31 days at most) and by the plants in scope.
    rows = db.execute(
        select(
            PlantDailyGeneration.plant_id,
            PlantDailyGeneration.report_date,
            PlantDailyGeneration.generation_kwh,
        ).where(
            PlantDailyGeneration.plant_id.in_(by_id.keys()),
            PlantDailyGeneration.report_date >= window.start,
            PlantDailyGeneration.report_date <= window.end,
            PlantDailyGeneration.generation_kwh.is_not(None),
        )
    ).all()

    daily_totals: dict[date, float] = {}
    for plant_id, report_date, generation in rows:
        bucket = by_id.get(plant_id)
        if bucket is None:
            continue
        value = float(generation if isinstance(generation, Decimal) else generation)
        bucket.total += value
        bucket.days += 1
        daily_totals[report_date] = daily_totals.get(report_date, 0.0) + value
        if report_date == window.end:
            bucket.yesterday = value

    scope = "plant" if plant is not None else ("plants" if allowed is not None else "portfolio")
    return _payload(
        window,
        list(by_id.values()),
        mapped=mapped,
        scope=scope,
        daily_totals=daily_totals,
    )


def _payload(
    window,
    plants: list[PlantGeneration],
    *,
    mapped: int,
    scope: str,
    daily_totals: dict[date, float] | None = None,
) -> dict:
    avg_daily, yesterday = portfolio_totals(plants, daily_totals or {})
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
            }
            for p in sorted(plants, key=lambda p: p.site_code)
        ],
    }


def _round(value: float | None) -> float | None:
    """Keep ``None`` as ``None``: the tile must show an em-dash, never a rounded zero."""
    return None if value is None else round(value, 2)


def plant_count_for_sync(db: Session) -> int:
    """How many plants are mapped to a SolarSmart site (for status and diagnostics)."""
    return int(db.scalar(
        select(func.count()).select_from(Plant).where(Plant.solarsmart_site_id.is_not(None))
    ) or 0)
