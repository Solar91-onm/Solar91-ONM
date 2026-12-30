"""Read-only portal endpoints that back the redesigned frontend.

The server enforces each route's role and plant scope. Overview is portfolio-wide
for portfolio roles; Site Engineers and Supervisors remain limited to assigned plants.
Writes stay on the existing module APIs (issues, scheduled, washing).
"""
from __future__ import annotations

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.fastjson import json_response
from app.core.httpcache import not_modified, read_validator, scope_fingerprint, validated
from app.core.models import Plant, User
from app.core.security import get_current_user, has_portfolio_scope, require_permission, user_scoped_plant_ids
from app.generation import service as generation_service
from app.plants.codes import normalize_site_code
from app.portal import daily_report, service

XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

router = APIRouter(prefix="/api/portal", tags=["Portal"])

DB = Annotated[Session, Depends(get_db)]
CurrentUser = Annotated[User, Depends(get_current_user)]
OverviewUser = Annotated[User, Depends(require_permission("plants.view"))]


def _plant_or_404(db: Session, user: User, site_code: str) -> Plant:
    """Resolve a site code inside the caller's scope. Out-of-scope reads as not found."""
    code = normalize_site_code(site_code)
    plant = db.query(Plant).filter(Plant.site_code == code).one_or_none() if code else None
    if plant is None:
        raise HTTPException(404, "Plant not found")
    allowed = user_scoped_plant_ids(db, user)
    if allowed is not None and plant.id not in allowed:
        raise HTTPException(404, "Plant not found")
    return plant


@router.get("/plants")
def list_plants(db: DB, user: CurrentUser):
    """Every plant the user may see, with its full stored record (one query for plants and people)."""
    return json_response({"plants": [
        service.plant_out(plant, engineers, washer, user, responsible)
        for plant, engineers, washer, responsible in service.visible_plants_with_people(db, user)
    ]})


@router.get("/overview")
def overview(request: Request, db: DB, user: OverviewUser, version_only: bool = Query(default=False)):
    """Portfolio rows, except plant-scoped roles receive only their assigned plants.

    Answered conditionally: the reader's scope and the change token are read first, and a browser
    that already holds this exact version gets a 304 instead of the rebuilt payload. Both reads are
    ones the full build makes anyway, so nothing is added to the path that does rebuild.
    """
    if version_only:
        return {"dataVersion": service.overview_version(db, user)}
    scope = service.overview_scope(db, user)
    validator = read_validator(request, scope=scope_fingerprint(user, set(scope[1])), version=scope[2])
    unchanged = not_modified(request, validator)
    if unchanged is not None:
        return unchanged
    return validated(json_response(service.portfolio(db, user, scope=scope)), validator)


@router.get("/overview/range")
def overview_range(
    request: Request,
    db: DB,
    user: OverviewUser,
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    period: str | None = Query(default=None),
    site_code: str | None = Query(default=None),
):
    """Date-bounded Overview metrics, with Site Engineers restricted to assigned plants.

    ``period`` is one of today / yesterday / week / month / last-month / all and is resolved against the
    business date here, so the Overview can open on this one request instead of reading the whole
    portfolio first just to learn what today is. Explicit dates behave exactly as before.
    """
    if period is not None:
        if period not in service.RANGE_PERIODS:
            raise HTTPException(422, "Unknown period. Use one of: " + ", ".join(service.RANGE_PERIODS))
        start_date, end_date = service.resolve_range_period(period)
    if start_date is None or end_date is None:
        raise HTTPException(422, "Provide start_date and end_date, or a period.")
    if start_date > end_date:
        raise HTTPException(422, "Start date must be on or before end date.")
    if end_date > service.business_today():
        raise HTTPException(422, "End date cannot be in the future.")
    if (end_date - start_date).days > 3660:
        raise HTTPException(422, "Overview date ranges cannot exceed 10 years.")
    plant_id = _plant_or_404(db, user, site_code).id if site_code else None
    # Read once and handed to the rebuild below, which needs the same plants and token: each read
    # repeated here is a full round trip on every Dashboard open.
    plants = service.overview_plants(db, user)
    plant_ids = [plant.id for plant in plants]
    version = service.overview_version(db, user, plant_ids)
    # Fingerprinted on the plants this payload actually covers, exactly as /overview above does.
    # It used to pass `user_scoped_plant_ids`, which is simply None for a portfolio role, so the
    # whole fingerprint was the constant "portfolio": adding or removing a plant could not reach
    # the validator through it, and the Dashboard's plant count, capacity chips and rows could
    # sit on a 304 showing the portfolio as it was. The version carries the scope size now, and
    # this carries the identities, so a swap of one plant for another is seen as well.
    validator = read_validator(request, scope=scope_fingerprint(user, set(plant_ids)),
                               version=version)
    unchanged = not_modified(request, validator)
    if unchanged is not None:
        return unchanged
    return validated(
        json_response(service.portfolio_for_range(db, user, start_date, end_date, plant_id=plant_id,
                                                  plants=plants, version=version)),
        validator)


@router.get("/overview/trend")
def overview_trend(
    request: Request,
    db: DB,
    user: OverviewUser,
    start_date: date = Query(...),
    end_date: date = Query(...),
    site_code: list[str] | None = Query(default=None),
):
    """Date-bucketed operational trend, restricted to the Overview plant scope."""
    if start_date > end_date:
        raise HTTPException(422, "Start date must be on or before end date.")
    if end_date > service.business_today():
        raise HTTPException(422, "End date cannot be in the future.")
    if (end_date - start_date).days > 3660:
        raise HTTPException(422, "Overview trend ranges cannot exceed 10 years.")

    plants = service.overview_plants(db, user)
    if site_code is not None:
        requested = {normalize_site_code(code) for code in site_code}
        selected = [plant for plant in plants if plant.site_code in requested]
        if not requested or len(selected) != len(requested):
            raise HTTPException(404, "Plant not found")
        plant_ids = [plant.id for plant in selected]
    else:
        plant_ids = [plant.id for plant in plants]
    validator = read_validator(request, scope=scope_fingerprint(user, set(plant_ids)),
                               version=service.overview_version(db, user, plant_ids))
    unchanged = not_modified(request, validator)
    if unchanged is not None:
        return unchanged
    return validated(json_response(service.portfolio_trend(db, plant_ids, start_date, end_date)), validator)


@router.get("/daily-report")
def daily_report_export(
    db: DB,
    user: OverviewUser,
    site_code: list[str] | None = Query(default=None),
):
    """The dashboard's "Report" button: one workbook with Washing, PM and Site Issues sheets.

    Restricted to the three portfolio-wide roles, the same ones the Overview's own fleet-wide
    views (and ``has_portfolio_scope``) already single out — a Site Engineer or Supervisor holds
    ``plants.view`` too, but has no business pulling a portfolio-wide report.

    ``site_code`` mirrors ``overview_trend``: omit it for every plant in the caller's scope, or
    repeat it to match the dashboard's current filters. A code outside that scope 404s rather
    than silently widening what the report reads.
    """
    if not has_portfolio_scope(user):
        raise HTTPException(403, "Only an O&M Head, Assignee or Administration user may download this report.")
    try:
        content = daily_report.build_daily_report_bytes(db, user, site_codes=site_code)
    except ValueError:
        raise HTTPException(404, "Plant not found")
    filename = f"Solar91_Daily_Portfolio_Report_{service.business_today().isoformat()}.xlsx"
    return Response(
        content=content,
        media_type=XLSX_MEDIA_TYPE,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "private, no-store",
        },
    )


@router.get("/generation")
def generation(
    db: DB,
    user: OverviewUser,
    plant: str | None = Query(default=None, max_length=80),
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
):
    """Average daily and yesterday's generation for the caller's plant scope.

    Reads only the local ``plant_daily_generation`` table, which the daily job in
    ``app/generation/sync.py`` fills — this never calls SolarSmart, because that API is
    per-site and a portfolio read would be one round trip per plant on every page load.

    ``plant`` is the Overview's ``filters.plant``: a site code, or absent/``__all`` for
    everything in scope. A plant outside the caller's scope reads as not found, like every
    other plant route here.

    ``start_date`` and ``end_date`` optionally select a completed reporting period. Both must
    be supplied together, and the same ten-year bound as the Overview range applies.
    """
    if (start_date is None) != (end_date is None):
        raise HTTPException(422, "Provide both start_date and end_date.")
    if start_date is not None and end_date is not None:
        if start_date > end_date:
            raise HTTPException(422, "Start date must be on or before end date.")
        if end_date > service.business_today():
            raise HTTPException(422, "End date cannot be in the future.")
        if (end_date - start_date).days > 3660:
            raise HTTPException(422, "Generation date ranges cannot exceed 10 years.")
    selected = None
    if plant and plant != "__all":
        selected = _plant_or_404(db, user, plant)
    return generation_service.generation_summary(
        db,
        user,
        plant=selected,
        start_date=start_date,
        end_date=end_date,
    )


@router.get("/plants/{site_code}")
def plant_details(site_code: str, db: DB, user: CurrentUser):
    """One plant: stored record, operational profile and recent activity."""
    plant = _plant_or_404(db, user, site_code)
    today = service.business_today()
    issues = service._issue_counts(db, [plant.id]).get(plant.id)
    pm = service._pm_counts(db, [plant.id], today).get(plant.id)
    washing_rows = service._washing_rows(db, user, [plant.id])
    washing = (washing_rows or {}).get(str(plant.id))
    last_at = service._last_activity(db, [plant.id]).get(plant.id)
    engineers = service.site_engineers_by_plant(db, [plant.id]).get(plant.id, [])
    washer = service.washing_assignees_by_plant(db, [plant.id]).get(plant.id, "")
    responsible = service.responsibilities_by_plant(db, [plant.id]).get(plant.id)
    return {
        "plant": service.plant_out(plant, engineers, washer, user, responsible),
        "profile": service.build_profile(plant, issues, pm, washing, last_at),
        "activity": service.activity(db, user, [plant.id], limit=10),
        "issueTotal": (issues or {}).get("total", 0),
        "pmCancelled": (pm or {}).get("cancelled", 0),
        "warnings": ["washing_unavailable"] if washing_rows is None else [],
    }


@router.get("/plants/{site_code}/operational")
def plant_operational(site_code: str, db: DB, user: CurrentUser):
    plant = _plant_or_404(db, user, site_code)
    today = service.business_today()
    return service.build_profile(
        plant,
        service._issue_counts(db, [plant.id]).get(plant.id),
        service._pm_counts(db, [plant.id], today).get(plant.id),
        (service._washing_rows(db, user, [plant.id]) or {}).get(str(plant.id)),
        service._last_activity(db, [plant.id]).get(plant.id),
    )


@router.get("/activity")
def portfolio_activity(db: DB, user: CurrentUser, limit: int = Query(25, ge=1, le=100),
                       site_code: str | None = None):
    if site_code:
        ids = [_plant_or_404(db, user, site_code).id]
    else:
        ids = [p.id for p in service.visible_plants(db, user)]
    return {"activity": service.activity(db, user, ids, limit=limit)}


@router.get("/calendar")
def calendar(db: DB, user: CurrentUser,
             kind: str = Query(..., pattern="^(pm|washing)$"),
             month: str = Query(..., pattern=r"^\d{4}-\d{2}$"),
             site_code: str | None = None,
             include_months: bool = Query(False)):
    if site_code:
        ids = [_plant_or_404(db, user, site_code).id]
    else:
        ids = [p.id for p in service.visible_plants(db, user)]
    try:
        page = service.calendar_page(db, user, kind, month, ids, include_months=include_months)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    # "truncated": the month has more entries than were sent; the UI says so instead of showing a partial month as whole.
    return json_response({"kind": kind, "month": month, **page})