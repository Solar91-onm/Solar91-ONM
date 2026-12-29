"""The notification centre's API: the bell's list, its unread count and its Action Required list.

Three rules this file keeps:

* **Recipients only.** Assignees see their own rows only. Other roles retain
  the existing portal-wide broadcast rows (``user_id IS NULL``). Nothing is served because a client asked for it.
* **Action Required is read from the records, not from notifications.** Marking a notification
  read never resolves the underlying task, so the list is recomputed from the live PM activities
  and tickets the user is actually allowed to see, under the same plant scope their pages use.
* **Cheap.** ``/summary`` is one count plus a handful of scoped, bounded counts, so the shared
  poller can call it often; the list itself is paginated with a keyset cursor.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.models import (EquipmentResponsibility, Issue, Notification, Plant,
                             PlantResponsibility, RequirementTicket, User, WashingConfig,
                             WashingDailyReport)
from app.core.security import get_current_user, require_csrf, user_scoped_plant_ids
from app.core.timeutil import business_today
from app.notifications.service import notification_dto

router = APIRouter(prefix="/api/notifications", tags=["Notifications"])

DB = Annotated[Session, Depends(get_db)]
CurrentUser = Annotated[User, Depends(get_current_user)]
MAX_PAGE = 50
# Extra rows read past a page so notifications written in the same second can be skipped
# exactly, whatever precision the database stores them with.
SAME_SECOND_WINDOW = 60


def _mine(user: User):
    """Personal inbox for Assignees; legacy broadcasts remain for other roles."""
    if user.role == "Assignee":
        return Notification.user_id == user.id
    return or_(Notification.user_id == user.id, Notification.user_id.is_(None))


def _unread_count(db: Session, user: User) -> int:
    return int(db.scalar(
        select(func.count()).select_from(Notification)
        .where(_mine(user), Notification.read_at.is_(None))
    ) or 0)


@router.get("")
def list_notifications(
    db: DB,
    user: CurrentUser,
    unread: bool = False,
    limit: int = Query(default=20, ge=1, le=MAX_PAGE),
    before: datetime | None = None,
    before_id: UUID | None = None,
):
    """One page of the user's notifications, newest first.

    The cursor is the last row already shown — its ``created_at`` AND its id. Several
    notifications written by one transaction share a timestamp to the microsecond, so a
    timestamp alone would hand back a page that had already been seen; the id breaks the tie.
    Keyset, not OFFSET, so a long history stays cheap.
    """
    stmt = select(Notification).where(_mine(user))
    if unread:
        stmt = stmt.where(Notification.read_at.is_(None))
    # The cursor row itself is the anchor, read back from the database: the timestamp that went
    # out as JSON can come back with a different precision, and comparing those two in SQL is
    # not reliable across PostgreSQL and SQLite. So SQL does the coarse cut (everything at or
    # older than the anchor's second) and the exact "strictly after the anchor" test is done
    # here, on the stored values.
    anchor = None
    if before_id is not None:
        anchor = db.scalar(select(Notification).where(Notification.id == before_id, _mine(user)))
    if anchor is not None:
        stmt = stmt.where(Notification.created_at <= anchor.created_at)
    elif before is not None:
        stmt = stmt.where(Notification.created_at <= before)
    window = limit + 1 + (SAME_SECOND_WINDOW if anchor is not None else 0)
    rows = list(db.scalars(
        stmt.order_by(Notification.created_at.desc(), Notification.id.desc()).limit(window)))
    if anchor is not None:
        after = [row for row in rows
                 if row.created_at < anchor.created_at
                 or (row.created_at == anchor.created_at and row.id < anchor.id)]
        if rows and not after:
            # Every row in this window still precedes the anchor (a very large batch written in
            # the same second). Advance the cursor so the next request makes progress.
            last = rows[-1]
            return {"notifications": [], "unread_count": _unread_count(db, user), "has_more": True,
                    "next_before": last.created_at, "next_before_id": str(last.id),
                    "as_of": datetime.now(timezone.utc)}
        rows = after
    elif before is not None:
        rows = [row for row in rows if row.created_at < before]
    page, more = rows[:limit], len(rows) > limit
    return {
        "notifications": [notification_dto(row) for row in page],
        "unread_count": _unread_count(db, user),
        "has_more": more,
        "next_before": page[-1].created_at if page and more else None,
        "next_before_id": str(page[-1].id) if page and more else None,
        "as_of": datetime.now(timezone.utc),
    }


@router.get("/summary")
def summary(db: DB, user: CurrentUser, preview: bool = False):
    """One poll for the badge, scoped actions and an optional bounded alert preview.

    Fetch the preview even if the unread count is unchanged (another device might
    have read an older item). Never load the full history during polling.
    """
    count = _unread_count(db, user)
    result = {"unread_count": count, "actions": _actions_required(db, user),
              "as_of": datetime.now(timezone.utc), "personal_alerts": user.role == "Assignee"}
    if preview:
        rows = list(db.scalars(select(Notification).where(_mine(user), Notification.read_at.is_(None))
                   .order_by(Notification.created_at.desc(), Notification.id.desc()).limit(5))) if count else []
        result["recent_unread"] = [notification_dto(row) for row in rows]
    return result


@router.post("/{notification_id}/read", dependencies=[Depends(require_csrf)])
def mark_read(notification_id: UUID, db: DB, user: CurrentUser):
    row = db.get(Notification, notification_id)
    if not row or (row.user_id != user.id and (row.user_id is not None or user.role == "Assignee")):
        raise HTTPException(404, "Notification not found")
    if row.user_id is None:
        # A broadcast is shared: mark a per-user copy read rather than hiding it from everyone.
        copy = db.scalar(select(Notification).where(
            Notification.user_id == user.id,
            Notification.dedupe_key == f"broadcast-read:{row.id}",
        ))
        if copy is None:
            db.add(Notification(
                user_id=user.id, event_type=row.event_type, title=row.title, message=row.message,
                target_type=row.target_type, target_id=row.target_id,
                dedupe_key=f"broadcast-read:{row.id}", payload=row.payload or {},
                read_at=datetime.now(timezone.utc),
            ))
            db.commit()
        return {"ok": True, "unread_count": _unread_count(db, user)}
    if row.read_at is None:
        row.read_at = datetime.now(timezone.utc)
        db.commit()
    return {"ok": True, "unread_count": _unread_count(db, user)}


@router.post("/read-all", dependencies=[Depends(require_csrf)])
def mark_all(db: DB, user: CurrentUser):
    now = datetime.now(timezone.utc)
    changed = 0
    for row in db.scalars(select(Notification).where(
            Notification.user_id == user.id, Notification.read_at.is_(None))):
        row.read_at = now
        changed += 1
    broadcasts = [] if user.role == "Assignee" else db.scalars(select(Notification).where(
            Notification.user_id.is_(None), Notification.read_at.is_(None)).limit(200))
    for row in broadcasts:
        if not db.scalar(select(Notification.id).where(
                Notification.user_id == user.id, Notification.dedupe_key == f"broadcast-read:{row.id}")):
            db.add(Notification(
                user_id=user.id, event_type=row.event_type, title=row.title, message=row.message,
                target_type=row.target_type, target_id=row.target_id,
                dedupe_key=f"broadcast-read:{row.id}", payload=row.payload or {}, read_at=now,
            ))
            changed += 1
    if changed:
        db.commit()
    return {"ok": True, "marked": changed, "unread_count": _unread_count(db, user)}


# ── Action Required ─────────────────────────────────────────────────────────


def _action(kind: str, label: str, count: int, tone: str, page: str,
            site_code: str | None = None, month: str | None = None) -> dict:
    return {"kind": kind, "label": label, "count": count, "tone": tone,
            "page": page, "site_code": site_code, "month": month}


def _actions_required(db: Session, user: User) -> list[dict]:
    """Unresolved items waiting for THIS user, counted from the records themselves.

    Scoped exactly like the pages they link to: a plant the user cannot open can never be
    counted here. Each count is one indexed aggregate; nothing is fetched row by row.
    """
    from app.pmplan.tracking import PMTrackingActivity

    scope = user_scoped_plant_ids(db, user)
    if scope is not None and not scope:
        return []
    today = business_today()
    out: list[dict] = []

    def scoped_pm(stmt):
        # Every conditional count uses the same plant/ownership scope.
        # Apply it once rather than re-evaluating it in separate queries.
        if scope is not None:
            stmt = stmt.where(PMTrackingActivity.plant_id.in_(scope))
        if user.role == "Assignee":
            # Match PM delivery: explicit plant PM ownership wins. Equipment
            # responsibility is a fallback only when no active PM owner exists.
            from app.equipment.service import PM_EQUIPMENT_KEYS
            owned = select(PlantResponsibility.plant_id).where(
                PlantResponsibility.area == "pm", PlantResponsibility.assigned_user_id == user.id)
            configured = select(PlantResponsibility.plant_id).join(
                User, User.id == PlantResponsibility.assigned_user_id).where(
                PlantResponsibility.area == "pm", User.role == "Assignee", User.is_active.is_(True))
            keys = select(EquipmentResponsibility.equipment_key).where(
                EquipmentResponsibility.user_id == user.id, EquipmentResponsibility.active.is_(True))
            equipment_match = or_(*(and_(PMTrackingActivity.equipment == equipment,
                                       keys.where(EquipmentResponsibility.equipment_key.in_(names)).exists())
                                     for equipment, names in PM_EQUIPMENT_KEYS.items()))
            stmt = stmt.where(or_(PMTrackingActivity.plant_id.in_(owned), and_(
                PMTrackingActivity.plant_id.not_in(configured), equipment_match)))
        return stmt

    pm_actions = []
    if user.role == "O&M Head":
        pm_actions.append((PMTrackingActivity.status == "Pending approval",
                           "pm_pending_approval", "PM checklists awaiting your approval", "amber"))
    if user.role in {"O&M Head", "Assignee"}:
        pm_actions.append((and_(PMTrackingActivity.permission == "Requested",
                                PMTrackingActivity.status != "Approved"),
                           "pm_permission_requested", "PM sequence permission requests", "purple"))
    if user.role == "Site Engineer":
        pm_actions.extend([
            (PMTrackingActivity.status == "Returned", "pm_returned",
             "PM checklists returned for correction", "red"),
            (and_(PMTrackingActivity.status == "Pending approval",
                  PMTrackingActivity.submitted_by == user.id), "pm_awaiting_review",
             "Your PM checklists awaiting approval", "blue"),
        ])
    pm_actions.append((and_(PMTrackingActivity.scheduled_on < today,
                            PMTrackingActivity.status.in_(("Scheduled", "Returned"))),
                       "pm_overdue", "Overdue PM activities", "red"))
    # Filter to the union of relevant conditions so old completed rows are not
    # included in the aggregate; a row may legitimately match multiple actions.
    conditions = [item[0] for item in pm_actions]
    pm_stmt = select(*(func.count().filter(condition) for condition in conditions)).select_from(
        PMTrackingActivity).where(or_(*conditions))
    for count, (_, kind, label, tone) in zip(db.execute(scoped_pm(pm_stmt)).one(), pm_actions):
        if count:
            out.append(_action(kind, label, int(count), tone, "pm"))

    issue_stmt = select(func.count(), func.count().filter(Issue.severity == "Critical"),
                        func.count().filter(Issue.assigned_to.is_(None))).select_from(Issue).where(
        Issue.deleted_at.is_(None),
        func.lower(Issue.status).notin_(("closed", "resolved", "cancelled")),
    )
    if scope is not None:
        issue_stmt = issue_stmt.where(Issue.plant_id.in_(scope))
    if user.role == "Assignee":
        issue_stmt = issue_stmt.where(Issue.assigned_to == user.id)
    active_count, critical, unassigned = db.execute(issue_stmt).one()
    if user.role == "Assignee" and active_count:
        out.append(_action("issue_assigned", "Your open site issues", int(active_count), "blue", "health"))
    critical = int(critical or 0)
    if critical:
        out.append(_action("issue_critical", "Open critical tickets", critical, "red", "health"))

    if user.role in {"O&M Head", "Administration"}:
        if unassigned:
            out.append(_action("issue_unassigned", "Tickets without a responsible person",
                               unassigned, "amber", "health"))
    return out


# ── Sidebar notification dots ─────────────────────────────────────────────────


@router.get("/sidebar")
def sidebar_counts(db: DB, user: CurrentUser):
    """The sidebar's small status dots: one call, a handful of grouped counts.

    Every count here is scoped exactly like the page its dot links to, using the same
    ``user_scoped_plant_ids`` the pages themselves call — a plant a role cannot open is never
    counted. Each metric is one ``GROUP BY plant_id`` aggregate (never one query per plant, never
    a full-row fetch just to count), and the same grouped result doubles as the per-plant map
    under ``plants`` and the portfolio total under ``overview`` (its distinct-plant count, or its
    row count for Requirements, which counts tickets rather than plants).

    Two of the design's badges are deliberately not here: Site Engineer and Security Guard
    "awaiting verification" counts. Neither has a verification/approval status field anywhere in
    the schema today -- Security Guard records are not even a login-backed entity -- so there is
    nothing true to count without inventing a field, which is a product decision, not this
    endpoint's to make.
    """
    from app.issues.repository import OPEN_ISSUE_STATUSES
    from app.pmplan.tracking import PMTrackingActivity

    scope = user_scoped_plant_ids(db, user)
    empty_scope = scope is not None and not scope
    site_code_by_id: dict = {}
    if not empty_scope:
        plant_stmt = select(Plant.id, Plant.site_code)
        if scope is not None:
            plant_stmt = plant_stmt.where(Plant.id.in_(scope))
        site_code_by_id = dict(db.execute(plant_stmt).all())

    def grouped(stmt, plant_column):
        if empty_scope:
            return {}
        if scope is not None:
            stmt = stmt.where(plant_column.in_(scope))
        return {plant_id: int(count) for plant_id, count in db.execute(
            stmt.group_by(plant_column)).all() if count}

    # Module Cleaning: plants whose work for TODAY an Assignee or O&M Head has not approved yet.
    # Not "entries submitted today" — the badge answers "how many plants am I still holding up?",
    # so it counts plants, once each, and only while the decision is still outstanding.
    #
    # "Pending" is the one stored value for undecided: a draft is not a report row at all until
    # submitted, and "Confirmed"/"Rejected" are decided, so matching this exact value excludes
    # both by construction. Restricted to today's report_date (the business date, Asia/Kolkata —
    # a UTC server would otherwise roll the day over 5.5 hours late and file early-morning work
    # under yesterday). An older unreviewed entry is a backlog item for the washing board, not a
    # dot about today.
    #
    # Extra cleaning (`is_extra`) is re-cleaning, not ordinary cycle progress, and is excluded from
    # every other figure built off these reports (`_cycle_ledger`'s own rule) — a plant whose only
    # pending item is an extra-cleaning entry must not show a Module Cleaning dot here either; it
    # has its own review surface on the board.
    washing_stmt = select(WashingDailyReport.plant_id, func.count()).where(
        WashingDailyReport.review_status == "Pending", WashingDailyReport.is_extra.is_(False),
        WashingDailyReport.report_date == business_today())
    if user.role == "Assignee":
        owned_washing = select(WashingConfig.plant_id).where(WashingConfig.assigned_user_id == user.id)
        washing_stmt = washing_stmt.where(WashingDailyReport.plant_id.in_(owned_washing))
    washing_by_plant = grouped(washing_stmt, WashingDailyReport.plant_id)

    # Preventive Maintenance: plants with an activity submitted and awaiting O&M approval.
    # "Pending approval" is the one stored value for that state — "Scheduled" (not yet due or
    # submitted) and "Overdue" (a derived label, never stored) are both excluded by construction.
    pm_stmt = select(PMTrackingActivity.plant_id, func.count()).where(
        PMTrackingActivity.status == "Pending approval")
    if user.role == "Assignee":
        # The Assignee's own PM ownership only (PlantResponsibility). The fuller equipment-level
        # fallback _actions_required() uses for "is this checklist actually theirs to clear" is
        # not replicated here — a sidebar dot errs toward showing a plant, not hiding one.
        owned_pm = select(PlantResponsibility.plant_id).where(
            PlantResponsibility.area == "pm", PlantResponsibility.assigned_user_id == user.id)
        pm_stmt = pm_stmt.where(PMTrackingActivity.plant_id.in_(owned_pm))
    pm_by_plant = grouped(pm_stmt, PMTrackingActivity.plant_id)

    # Site Issues: every ticket still open, excluding the Inverter/String verticals, which are
    # totalled in their own red dot and must never be double-counted here.
    issue_stmt = select(Issue.plant_id, func.count()).where(
        Issue.deleted_at.is_(None), Issue.status.in_(OPEN_ISSUE_STATUSES),
        or_(Issue.vertical.is_(None), func.lower(Issue.vertical).notin_(("inverter", "string"))))
    if user.role == "Assignee":
        issue_stmt = issue_stmt.where(Issue.assigned_to == user.id)
    issues_by_plant = grouped(issue_stmt, Issue.plant_id)

    # Inverter breakdowns: same definition as the Health tile's equipment-summary endpoint —
    # only tickets raised with the equipment NOT running count; a fault on a running inverter
    # does not. Strings have no "running with a fault" state, so every open String ticket counts.
    inverter_stmt = select(Issue.plant_id, func.count()).where(
        Issue.deleted_at.is_(None), Issue.status.in_(OPEN_ISSUE_STATUSES),
        func.lower(Issue.vertical) == "inverter", Issue.equipment_running.is_(False))
    if user.role == "Assignee":
        inverter_stmt = inverter_stmt.where(Issue.assigned_to == user.id)
    inverter_by_plant = grouped(inverter_stmt, Issue.plant_id)

    string_stmt = select(Issue.plant_id, func.count()).where(
        Issue.deleted_at.is_(None), Issue.status.in_(OPEN_ISSUE_STATUSES),
        func.lower(Issue.vertical) == "string")
    if user.role == "Assignee":
        string_stmt = string_stmt.where(Issue.assigned_to == user.id)
    string_by_plant = grouped(string_stmt, Issue.plant_id)

    # Requirements: open tickets, counted individually (not by distinct plant, per the design --
    # unlike Module Cleaning and PM, which count plants awaiting a decision).
    requirements_open = 0
    if not empty_scope:
        legacy_req_stmt = select(func.count()).select_from(RequirementTicket).where(
            # A ticket an O&M Head has removed (migration 078) is in no badge either.
            RequirementTicket.status == "Open", RequirementTicket.deleted_at.is_(None))
        if scope is not None:
            legacy_req_stmt = legacy_req_stmt.where(RequirementTicket.plant_id.in_(scope))
        requirements_open = int(db.scalar(legacy_req_stmt) or 0)
        try:
            from app.core.models import MaterialRequest
            req_stmt = select(func.count()).select_from(MaterialRequest).where(
                MaterialRequest.status.in_((
                    "Submitted", "Under Review", "Need More Information",
                    "Approved", "Awaiting Stock", "Partially Fulfilled",
                )))
            if scope is not None:
                req_stmt = req_stmt.where(MaterialRequest.plant_id.in_(scope))
            requirements_open += int(db.scalar(req_stmt) or 0)
        except SQLAlchemyError:
            db.rollback()
        # Site Engineer changes to a plant's number of items, waiting for an O&M Head or Assignee
        # (migration 075). The Requirements page counts them in the same figure.
        try:
            from app.core.models import RequirementQuantityChange
            change_stmt = select(func.count()).select_from(RequirementQuantityChange).where(
                RequirementQuantityChange.status == "Pending")
            if scope is not None:
                change_stmt = change_stmt.where(RequirementQuantityChange.plant_id.in_(scope))
            requirements_open += int(db.scalar(change_stmt) or 0)
        except SQLAlchemyError:
            db.rollback()

    # Spare Parts: items at or below their minimum level, within the inventory this user may
    # read. A Site Engineer's own plant only; a portfolio role also sees the Central Warehouse.
    # Counted as items, not plants -- an engineer needs to know how many parts to reorder, not
    # how many sites are affected, which for them is always one.
    spare_low = spare_out = 0
    # Optional figure: if the inventory tables cannot be read (e.g. migration 071 not yet run),
    # log it and still return every other dot.
    try:
        if not empty_scope:
            from app.core.models import InventoryItem
            from app.inventory.service import stock_status, usable_available, visible_location_ids
            allowed_locations = visible_location_ids(db, user)
            stock_stmt = select(InventoryItem).where(
                InventoryItem.location_id.isnot(None), InventoryItem.minimum_quantity.isnot(None))
            if allowed_locations is not None:
                if allowed_locations:
                    stock_stmt = stock_stmt.where(InventoryItem.location_id.in_(allowed_locations))
                else:
                    stock_stmt = None
            if stock_stmt is not None:
                for row in db.scalars(stock_stmt):
                    state = stock_status(usable_available(row), row.minimum_quantity)
                    if state == "Low Stock":
                        spare_low += 1
                    elif state == "Out of Stock":
                        spare_out += 1
    except SQLAlchemyError:
        db.rollback()
        spare_low = spare_out = 0
        logging.getLogger(__name__).exception("Sidebar spare-part counts unavailable")

    attention_ids = (set(washing_by_plant) | set(pm_by_plant) | set(issues_by_plant)
                     | set(inverter_by_plant) | set(string_by_plant))
    by_site_code = {
        site_code_by_id[plant_id]: {
            "washing": washing_by_plant.get(plant_id, 0),
            "pm": pm_by_plant.get(plant_id, 0),
            "issues": issues_by_plant.get(plant_id, 0),
            "inverter": inverter_by_plant.get(plant_id, 0),
            "string": string_by_plant.get(plant_id, 0),
        }
        for plant_id in attention_ids if plant_id in site_code_by_id
    }

    return {
        "as_of": datetime.now(timezone.utc),
        "overview": {
            "washing_pending_plants": len(washing_by_plant),
            "pm_pending_plants": len(pm_by_plant),
            "open_site_issues": sum(issues_by_plant.values()),
            "inverter_breakdowns": sum(inverter_by_plant.values()),
            "string_breakdowns": sum(string_by_plant.values()),
            "requirements_open": requirements_open,
            "spare_parts_low": spare_low,
            "spare_parts_out": spare_out,
        },
        "plants": {
            "attention_count": len(by_site_code),
            "by_site_code": by_site_code,
        },
    }


@router.get("/plants")
def notification_plants(db: DB, user: CurrentUser):
    """Site codes the user may open, so the panel can link a notification to its plant."""
    scope = user_scoped_plant_ids(db, user)
    stmt = select(Plant.site_code, Plant.plant_name).order_by(Plant.site_code)
    if scope is not None:
        if not scope:
            return {"plants": []}
        stmt = stmt.where(Plant.id.in_(scope))
    return {"plants": [{"site_code": code, "plant_name": name} for code, name in db.execute(stmt).all()]}
