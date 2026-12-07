"""The daily job that fills ``plant_daily_generation`` from the SolarSmart API.

Why a job and not a request: the API identifies sites one at a time, so "All plants" would be
one HTTP round trip per mapped plant. Doing that in a request handler would make the dashboard
take tens of seconds and would call SolarSmart every time anyone opened it. This runs once a day
and the portal reads the local table.

Shape of a run:

* Only plants with a ``solarsmart_site_id`` are contacted. An unmapped plant is not an error.
* Each plant costs one request, because ``site_data`` takes a date range. A plant that already
  has stored days is re-read over a short trailing window (``GENERATION_SYNC_DAYS``) so a DGR
  corrected after the fact is picked up; a plant with nothing stored is backfilled over
  ``GENERATION_BACKFILL_DAYS`` ending yesterday, which always covers the current month-to-date.
* ``GENERATION_SYNC_MAX_PLANTS`` caps one run, so a mapping mistake cannot turn into an
  unbounded fan-out.
* A timeout or a 500 is retried for that site only. A 404 skips the site and points at a stale
  mapping. A 401/403 aborts the run: the key is the problem and the other 42 calls would fail
  the same way.
* When the API is not configured the job returns ``{"skipped": "not_configured"}`` and writes
  nothing, so a deployment without a key degrades to the tile's em-dash.
"""
from __future__ import annotations

import logging
import time
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.models import Plant, PlantDailyGeneration
from app.core.timeutil import business_today, utc_now
from app.generation.calc import Window, backfill_window, generation_window
from app.generation.client import SolarSmartClient, SolarSmartError, SolarSmartNotFoundError

logger = logging.getLogger("solar91.generation")

RETRY_BACKOFF_SECONDS = 2.0


def sync_generation(
    db: Session,
    *,
    today: date | None = None,
    client: SolarSmartClient | None = None,
    sleep=time.sleep,
) -> dict[str, Any]:
    """Pull recent days for every mapped plant and upsert them. Returns a run summary."""
    settings = get_settings()
    if not settings.generation_configured:
        return {"skipped": "not_configured"}

    today = today or business_today()

    # Link any still-unmapped plants to SolarSmart sites (coordinates only, unambiguous only).
    try:
        from app.generation.automap import automap_plants
        automap_client = client or SolarSmartClient()
        try:
            automap = automap_plants(db, automap_client)
        finally:
            if client is None:
                automap_client.close()
        logger.info("Generation automap: %s", automap)
    except Exception as exc:  # automap must never stop the sync itself
        logger.warning("Generation automap skipped: %s", exc)

    mapped = db.execute(
        select(Plant.id, Plant.site_code, Plant.solarsmart_site_id)
        .where(Plant.solarsmart_site_id.is_not(None))
        .order_by(Plant.site_code)
        .limit(settings.generation_sync_max_plants)
    ).all()
    if not mapped:
        logger.warning("Generation sync: no plant is mapped to a SolarSmart site and automap "
                       "found no unambiguous coordinate match. Map plants by hand.")
        return {"skipped": "no_mapped_plants", "mappedPlants": 0}

    backfill = backfill_window(today, settings.generation_backfill_days)
    routine = backfill_window(today, settings.generation_sync_days)
    # One query for which plants already hold a day inside the backfill window: a plant that
    # does only needs the short trailing window, which is the normal daily case.
    plant_ids = [row.id for row in mapped]
    has_history = {
        plant_id
        for (plant_id,) in db.execute(
            select(PlantDailyGeneration.plant_id)
            .where(
                PlantDailyGeneration.plant_id.in_(plant_ids),
                PlantDailyGeneration.report_date >= backfill.start,
                PlantDailyGeneration.report_date <= backfill.end,
            )
            .group_by(PlantDailyGeneration.plant_id)
            .having(func.count() > 0)
        ).all()
    }

    summary: dict[str, Any] = {
        "mappedPlants": len(mapped),
        "plantsSynced": 0,
        "daysWritten": 0,
        "daysUpdated": 0,
        "backfilled": 0,
        "skippedSites": [],
        "failures": [],
    }

    owns_client = client is None
    try:
        client = client or SolarSmartClient()
    except SolarSmartError as exc:
        logger.warning("Generation sync could not start: %s", exc)
        return {"skipped": "client_unavailable", "error": str(exc)}

    try:
        for row in mapped:
            window = routine if row.id in has_history else backfill
            if window is backfill:
                summary["backfilled"] += 1
            try:
                reports = _fetch_with_retries(
                    client, row.solarsmart_site_id, window,
                    retries=settings.generation_sync_retries, sleep=sleep,
                )
            except SolarSmartNotFoundError as exc:
                # The mapping points at a site this key cannot see any more. One plant goes
                # blank; the rest of the portfolio is unaffected.
                logger.warning("Generation sync skipped %s: %s", row.site_code, exc)
                summary["skippedSites"].append({"siteCode": row.site_code, "reason": "not_found"})
                continue
            except SolarSmartError as exc:
                if exc.fatal:
                    # A revoked key or a withdrawn permission: the remaining plants would all
                    # fail the same way, so stop rather than make 42 more pointless calls.
                    logger.error("Generation sync aborted at %s: %s", row.site_code, exc)
                    summary["aborted"] = str(exc)
                    break
                logger.warning("Generation sync failed for %s: %s", row.site_code, exc)
                summary["failures"].append({"siteCode": row.site_code, "error": str(exc)})
                continue

            written, updated = _upsert_reports(
                db, plant_id=row.id, site_id=row.solarsmart_site_id, window=window, reports=reports
            )
            db.commit()  # per plant: one bad site cannot roll back the plants already pulled
            summary["plantsSynced"] += 1
            summary["daysWritten"] += written
            summary["daysUpdated"] += updated
    finally:
        if owns_client:
            client.close()

    tile = generation_window(today)
    summary["window"] = {"start": tile.start.isoformat(), "end": tile.end.isoformat(), "basis": tile.basis}
    return summary


def _fetch_with_retries(
    client: SolarSmartClient,
    site_id: UUID,
    window: Window,
    *,
    retries: int,
    sleep,
) -> list[dict[str, Any]]:
    """One site's reports, retrying only what another attempt can clear."""
    attempt = 0
    while True:
        try:
            return client.get_site_data(site_id, window.start, window.end)
        except SolarSmartError as exc:
            if not exc.retryable or attempt >= retries:
                raise
            attempt += 1
            sleep(RETRY_BACKOFF_SECONDS * attempt)


def _upsert_reports(
    db: Session,
    *,
    plant_id: UUID,
    site_id: UUID,
    window: Window,
    reports: list[dict[str, Any]],
) -> tuple[int, int]:
    """Write one plant's days, updating any day already stored. Returns (inserted, updated)."""
    existing = {
        row.report_date: row
        for row in db.scalars(
            select(PlantDailyGeneration).where(
                PlantDailyGeneration.plant_id == plant_id,
                PlantDailyGeneration.report_date >= window.start,
                PlantDailyGeneration.report_date <= window.end,
            )
        )
    }
    inserted = updated = 0
    seen: set[date] = set()
    for report in reports:
        parsed = _parse_report(report)
        if parsed is None:
            continue
        report_date, generation, cuf, dgr_id = parsed
        if not window.contains(report_date) or report_date in seen:
            continue  # ignore anything outside what was asked for, and any repeat in one answer
        seen.add(report_date)
        current = existing.get(report_date)
        if current is None:
            db.add(PlantDailyGeneration(
                plant_id=plant_id,
                report_date=report_date,
                generation_kwh=generation,
                cuf_gen=cuf,
                solarsmart_site_id=site_id,
                dgr_id=dgr_id,
                fetched_at=utc_now(),
            ))
            inserted += 1
        else:
            current.generation_kwh = generation
            current.cuf_gen = cuf
            current.solarsmart_site_id = site_id
            current.dgr_id = dgr_id
            current.fetched_at = utc_now()
            updated += 1
    return inserted, updated


def _parse_report(report: dict[str, Any]) -> tuple[date, Decimal | None, Decimal | None, str | None] | None:
    """Pull the four stored fields out of one DGR, or ``None`` if it is not usable.

    A documented field can be null, and a day the API has no total for is not an error: it is
    stored as a day with no generation value, which the tile reads as "no data" (an em-dash),
    not as a zero.
    """
    report_date = _parse_date(report.get("date"))
    if report_date is None:
        return None
    data = report.get("data") if isinstance(report.get("data"), dict) else {}
    summary = data.get("summary") if isinstance(data.get("summary"), dict) else {}
    total = summary.get("total_generation") if isinstance(summary.get("total_generation"), dict) else {}
    day = summary.get("day_summary") if isinstance(summary.get("day_summary"), dict) else {}
    dgr_id = report.get("dgr_id")
    return (
        report_date,
        _parse_decimal(total.get("generation")),
        _parse_decimal(day.get("cuf_gen")),
        str(dgr_id)[:64] if isinstance(dgr_id, (str, int)) else None,
    )


def _parse_date(value: Any) -> date | None:
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


def _parse_decimal(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None