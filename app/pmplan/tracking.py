"""SQL-assigned monthly PM checklist execution. No scheduling write API.

Existing cycle plans and OMTask work orders stay separate and are read-only context
in this view. Only explicitly assigned, checklist-covered rows enter the sequence.
"""
from __future__ import annotations

import uuid
import re
from datetime import date, datetime, timezone
from calendar import monthrange
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, FiniteFloat
from sqlalchemy import Date, DateTime, ForeignKey, JSON, String, Text, UniqueConstraint, select, func, or_, case
from sqlalchemy.orm import Mapped, Session, aliased, mapped_column, load_only

from app.core.fastjson import json_response
from app.core.database import Base, get_db
from app.core.models import AuditLog, Plant, PlantResponsibility, PMCyclePlan, SitePhoto, User, TimestampMixin, uuid_pk
from app.core.security import get_current_user, require_csrf, user_pm_assigned_plant_ids, user_scoped_plant_ids
from app.core.timeutil import business_today
from app.portal.service import calendar as legacy_calendar

# Namespace for deterministic checklist-item UUIDs.
# uuid5(ITEM_ID_NS, "{activity_id}:{task_text}") is stable across template changes:
# the item keeps its id even if surrounding items are reordered or removed.
_ITEM_ID_NS = uuid.UUID("d4a3c2b1-e5f6-7890-abcd-ef1234567890")


def _checklist_item_id(activity_id: uuid.UUID, task: str) -> str:
    """A deterministic, stable UUID for one checklist item on one activity."""
    return str(uuid.uuid5(_ITEM_ID_NS, f"{activity_id}:{task}"))


def _ensure_checklist_ids(db: Session, row: "PMTrackingActivity") -> None:
    """Assign stable ids to every checklist item that lacks one, then persist.

    Called once per activity detail request; a no-op if ids are already present.
    For unsubmitted activities (checklist=[]) the template is locked in at this
    point so photos taken now bind to the same ids even if the template later changes.
    """
    checklist = row.checklist or []
    if checklist and all(isinstance(c, dict) and c.get("id") for c in checklist):
        return  # all items already have ids

    if checklist and all(isinstance(c, dict) and c.get("task") for c in checklist):
        # Submitted row: add ids to existing items preserving result/note.
        row.checklist = [
            {**c, "id": c.get("id") or _checklist_item_id(row.id, c["task"])}
            for c in checklist
        ]
    else:
        # Unsubmitted row: pre-populate from the current template.
        row.checklist = [
            {"id": _checklist_item_id(row.id, task), "task": task}
            for task in _checklist_template(row)
        ]
    db.add(row)
    db.commit()

router = APIRouter(prefix="/tracking", tags=["PM checklist tracking"])

# Source: PM check sheet Updated.xls (six equipment sheets), plus applicable
# unique Monthly-ticked items from Operation & Maintenance Schedule updated.xls.
# Descriptions are inspection scope, not live electrical work instructions.
# ACDB has no dedicated source sheet: two shared monthly panel checks are used.
from app.pmplan.checklist_templates import (
    CHECKLISTS, HISTORICAL_CHECKLISTS, SPLIT_EFFECTIVE_DATE, TEMPLATE_VERSION, guidance_for,
)
from app.pmplan.issue_bridge import create_corrective_issues, findings, raised_tickets
CATEGORIES = list(CHECKLISTS)
_SPLIT_EFFECTIVE_DATE = date.fromisoformat(SPLIT_EFFECTIVE_DATE)
ROLES = {"Site Engineer", "Assignee", "O&M Head", "Supervisor"}


def _checklist_template(row):
    if row.equipment in HISTORICAL_CHECKLISTS and row.scheduled_on < _SPLIT_EFFECTIVE_DATE:
        return HISTORICAL_CHECKLISTS[row.equipment]
    return CHECKLISTS.get(row.equipment, [])


def _supported_checklist_activity(row):
    return row.equipment in CHECKLISTS or (
        row.scheduled_on < _SPLIT_EFFECTIVE_DATE and row.equipment in HISTORICAL_CHECKLISTS
    )


class PMTrackingActivity(Base, TimestampMixin):
    __tablename__ = "pm_tracking_activities"
    id: Mapped[uuid.UUID] = uuid_pk()
    plant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("plants.id", ondelete="CASCADE"), nullable=False, index=True)
    equipment: Mapped[str] = mapped_column(String(100), nullable=False)
    equipment_id: Mapped[str] = mapped_column(String(120), nullable=False)
    scheduled_on: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(30), default="Scheduled", nullable=False)
    checklist: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    remarks: Mapped[str | None] = mapped_column(Text)
    inspected_on: Mapped[date | None] = mapped_column(Date)
    submitted_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    submitted_name: Mapped[str | None] = mapped_column(String(255))
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reviewed_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    reviewed_name: Mapped[str | None] = mapped_column(String(255))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    review_note: Mapped[str | None] = mapped_column(Text)
    permission: Mapped[str] = mapped_column(String(20), default="None", nullable=False)
    permission_reason: Mapped[str | None] = mapped_column(Text)
    requested_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    requested_name: Mapped[str | None] = mapped_column(String(255))
    requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    authorised_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    authorised_name: Mapped[str | None] = mapped_column(String(255))
    authorised_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    authorisation_note: Mapped[str | None] = mapped_column(Text)
    __table_args__ = (UniqueConstraint("plant_id", "equipment", "equipment_id", "scheduled_on"),)


class Measurement(BaseModel):
    # Unit encodes the physical quantity. A context can identify phase/string/pit.
    unit: Literal["V", "kV", "A", "mA", "°C", "Ω", "mΩ", "MΩ", "s", "count"]
    value: FiniteFloat
    context: str = Field(default="", max_length=80)


class CheckResult(BaseModel):
    item_id: str | None = Field(default=None, max_length=80)
    measurements: list[Measurement] = Field(default_factory=list, max_length=6)
    # "Abnormality" was retired: a fault is "Not OK". Older stored results are left as recorded.
    result: Literal["OK", "Not OK", "N/A"]
    note: str = Field(default="", max_length=2000)


class TrackingAction(BaseModel):
    action: Literal["submit", "approve", "approve_returned", "unapprove", "return", "request",
                    "grant", "deny"]
    reason: str = Field(default="", max_length=4000)
    inspected_on: date | None = None
    checks: list[CheckResult] = Field(default_factory=list, max_length=64)


class BulkGrantRequest(BaseModel):
    activity_ids: list[uuid.UUID] = Field(min_length=1, max_length=200)
    reason: str = Field(min_length=1, max_length=4000)


def _bounds(month: str) -> tuple[date, date]:
    try:
        if len(month) != 7 or month[4] != "-":
            raise ValueError
        first = date.fromisoformat(month + "-01")
        return first, first.replace(day=monthrange(first.year, first.month)[1])
    except ValueError as exc:
        raise HTTPException(422, "Use YYYY-MM for month") from exc


def _role_scope(db: Session, user: User):
    if user.role not in ROLES:
        raise HTTPException(403, "PM tracking is not available to your role")
    return user_scoped_plant_ids(db, user)


def _blocker(row: PMTrackingActivity, first_open: PMTrackingActivity | None, today: date):
    # Earlier work can block an activity only before its own scheduled date arrives.
    # Same-date activities proceed together, and a one-time grant bypasses its own row.
    if (row.scheduled_on > today and row.status in {"Scheduled", "Returned"} and first_open is not None
            and first_open.scheduled_on < row.scheduled_on and row.permission != "Granted"):
        return first_open
    return None


def _first_open_by_plant(rows: list[PMTrackingActivity]) -> dict[uuid.UUID, PMTrackingActivity]:
    grouped = {}
    for row in rows:
        grouped.setdefault(row.plant_id, []).append(row)
    first_open = {}
    for plant_id, plant_rows in grouped.items():
        approved_grants = [
            row.scheduled_on for row in plant_rows
            if row.status == "Approved" and row.permission == "Granted"
        ]
        checkpoint = max(approved_grants, default=None)
        candidates = [
            row for row in plant_rows
            if row.status != "Approved"
            and not (checkpoint and row.status == "Returned" and row.scheduled_on < checkpoint)
        ]
        if candidates:
            first_open[plant_id] = min(
                candidates,
                key=lambda row: (row.scheduled_on, row.equipment, row.equipment_id, str(row.id)),
            )
    return first_open


def _iso(value):
    return value.isoformat() if value else None


def _snapshot(row):
    return {"status": row.status, "checklist": row.checklist, "remarks": row.remarks,
            "inspected_on": _iso(row.inspected_on), "submitted_by": str(row.submitted_by or ""),
            "submitted_name": row.submitted_name, "submitted_at": _iso(row.submitted_at),
            "reviewed_by": str(row.reviewed_by or ""), "reviewed_name": row.reviewed_name,
            "reviewed_at": _iso(row.reviewed_at), "review_note": row.review_note,
            "permission": row.permission, "permission_reason": row.permission_reason,
            "requested_by": str(row.requested_by or ""), "requested_name": row.requested_name,
            "requested_at": _iso(row.requested_at), "authorised_by": str(row.authorised_by or ""),
            "authorised_name": row.authorised_name, "authorised_at": _iso(row.authorised_at),
            "authorisation_note": row.authorisation_note}


def _checks_for(row):
    # Once submitted, the recorded descriptions are the activity's immutable
    # checklist version, including on return/resubmission. New rows use the
    # current template. Do not relabel saved results after a template upgrade.
    if row.checklist and all(isinstance(c, dict) and isinstance(c.get("task"), str)
                             and c["task"] for c in row.checklist):
        return [c["task"] for c in row.checklist]
    return _checklist_template(row)


RAISABLE_STATUSES = {"Pending approval", "Approved"}


def _may_raise_issues(user, pm_owner_id) -> bool:
    """The plant's PM Assignee, or any O&M Head, decides which PM findings become site issues."""
    return user.role == "O&M Head" or (user.role == "Assignee" and pm_owner_id is not None and pm_owner_id == user.id)


def _may_review_pm_checklist(user, pm_owner_id) -> bool:
    """The O&M Head or the PM Assignee responsible for this plant may approve/reject it."""
    return user.role == "O&M Head" or (
        user.role == "Assignee" and pm_owner_id is not None and pm_owner_id == user.id
    )


def _out(row, blocker, user, today, summary=False, raised=None, pm_owner_id=None,
         photo_count=0, photo_slots=None, photo_waiver=None):
    status = row.status
    if blocker:
        label = "Locked"
    elif status == "Scheduled":
        label = "Overdue" if row.scheduled_on < today else "Due today" if row.scheduled_on == today else "Scheduled"
    else:
        label = status
    base = {"id": str(row.id), "plant_id": str(row.plant_id), "equipment": row.equipment,
            "equipment_id": row.equipment_id, "date": _iso(row.scheduled_on), "status": status,
            "permission": row.permission, "label": label, "late": row.scheduled_on < today and status != "Approved",
            "blocker": {"id": str(blocker.id), "equipment_id": blocker.equipment_id,
                        "date": _iso(blocker.scheduled_on)} if blocker else None}
    if summary:
        return base
    base["photo_count"] = photo_count
    base["photo_slots"] = photo_slots or []
    base["can_capture_rectification"] = status in {"Pending approval", "Approved"} and user.role in {"Site Engineer", "Assignee", "O&M Head"}
    # The O&M Head waiver covering this activity's PM date, if any. The recording form reads it
    # to stop disabling "Add after photo" on a date the server will in fact accept; without it
    # the waiver would be granted on the server and still unusable on the screen.
    base["photo_waiver"] = photo_waiver
    checks = _checks_for(row)
    # Deterministic checklist item IDs: stable across template edits, same as the DB backfill.
    # Derived here without a write so the GET endpoint stays read-only.
    item_ids = [_checklist_item_id(row.id, task) for task in checks]
    open_findings = findings(row)
    raised = raised or {}
    return {**base, **_snapshot(row), "checks": checks, "checklistItemIds": item_ids,
            "raised_issues": {c["id"]: raised[c["id"]] for c in open_findings if c["id"] in raised},
            "can_raise_issues": status in RAISABLE_STATUSES and _may_raise_issues(user, pm_owner_id)
                                and any(c["id"] not in raised for c in open_findings),
            "can_submit": user.role in {"Site Engineer", "Assignee", "O&M Head"} and not blocker and status in {"Scheduled", "Returned"}
                          and row.scheduled_on <= today and _supported_checklist_activity(row),
            "can_request": user.role == "Site Engineer" and bool(blocker) and row.permission in {"None", "Denied"},
            "can_grant": user.role in {"O&M Head", "Assignee"} and bool(blocker) and (
                row.permission == "Requested"
                or user.role == "O&M Head" and row.permission in {"None", "Denied"}
            ),
            "can_deny": user.role in {"O&M Head", "Assignee"} and bool(blocker)
                        and row.permission == "Requested",
            "can_review": _may_review_pm_checklist(user, pm_owner_id) and status == "Pending approval",
            "can_approve_returned": _may_review_pm_checklist(user, pm_owner_id) and status == "Returned",
            # Taking back an approval given by mistake. The Assignee is included because an
            # Assignee's own recording is approved the moment it is submitted, so they are the
            # one most likely to need it undone.
            "can_unapprove": user.role in {"Assignee", "O&M Head"} and status == "Approved"}


def _rows(db, plant_ids, first, last, summary=False):
    if not plant_ids:
        return []
    order = (PMTrackingActivity.scheduled_on, PMTrackingActivity.equipment,
             PMTrackingActivity.equipment_id, PMTrackingActivity.id)
    where = (PMTrackingActivity.plant_id.in_(plant_ids),
             PMTrackingActivity.scheduled_on >= first, PMTrackingActivity.scheduled_on <= last)
    if summary:
        # Read the columns as plain rows rather than as ORM activities. The summary reads
        # nothing else off a row -- _out(summary=True), _blocker and _first_open_by_plant touch only
        # these, by the same attribute names a Row answers to -- and a 72-plant month is ~13,000 rows,
        # each of which otherwise gets an instance, an identity-map entry and a loader callable per
        # unloaded column. That object construction measured as the largest single cost of the
        # portfolio PM month. Values, ordering and JSON are unchanged.
        # submitted_at/reviewed_at ride along on this same query so the portfolio's "Recently
        # updated" sort has a timestamp per row with no second round trip; see tracking_month's
        # last_pm computation below, which folds them into one stamp per plant.
        return db.execute(select(
            PMTrackingActivity.id, PMTrackingActivity.plant_id, PMTrackingActivity.equipment,
            PMTrackingActivity.equipment_id, PMTrackingActivity.scheduled_on,
            PMTrackingActivity.status, PMTrackingActivity.permission,
            PMTrackingActivity.submitted_at, PMTrackingActivity.reviewed_at,
        ).where(*where).order_by(*order)).all()
    return list(db.scalars(select(PMTrackingActivity).where(*where).order_by(*order)))


# ── Who is told about a checklist step ──────────────────────────────────────
#
# Notifications are created AFTER the action's own transaction has committed, and a failure
# here is logged and swallowed: a workflow step that the database accepted must never be undone
# or hidden because a notification could not be written. Each one carries a dedupe key derived
# from the row's own saved timestamps, so a retried request cannot produce a second copy.

_ACTION_TITLE = {
    "submit": "PM checklist submitted",
    "approve": "PM checklist approved",
    "unapprove": "PM approval withdrawn",
    "return": "PM checklist returned for correction",
    "request": "PM sequence permission requested",
    "grant": "PM sequence permission granted",
    "deny": "PM sequence permission denied",
}
_ACTION_EVENT = {
    "submit": "pm_submitted", "approve": "pm_approved", "unapprove": "pm_unapproved",
    "return": "pm_returned",
    "request": "pm_permission_requested", "grant": "pm_permission_granted",
    "deny": "pm_permission_denied",
}


def _notify_action(db: Session, row: PMTrackingActivity, plant: Plant, action: str, actor: User) -> None:
    import logging

    from app.notifications.service import notify_pm_event, pm_plant_recipients

    try:
        month = row.scheduled_on.strftime("%Y-%m")
        where = f"{plant.plant_name} · {row.equipment_id} · {_iso(row.scheduled_on)}"
        # The dedupe key uses the timestamp THIS action wrote, so a repeat of the same step on
        # the same row (a second permission request after a denial, a resubmission after a
        # return) is a new notification, while a retry of one request is not.
        # unapprove clears reviewed_at, so it keys off the row's own change stamp instead.
        stamps = {"submit": row.submitted_at, "approve": row.reviewed_at, "return": row.reviewed_at,
                  "unapprove": row.updated_at,
                  "request": row.requested_at, "grant": row.authorised_at, "deny": row.authorised_at}
        stamp = (stamps.get(action) or datetime.now(timezone.utc)).isoformat()
        title = _ACTION_TITLE[action]
        if action == "submit":
            # The approver and the plant PM owner (equipment fallback if no owner).
            users = pm_plant_recipients(db, plant_id=row.plant_id, equipment=row.equipment)
            users = [u for u in users if u.id != actor.id]
            message = f"{where} — submitted by {actor.display_name} for approval."
            faults = len(findings(row))
            if faults:
                # The plant's PM Assignee decides which findings become site issues.
                title = f"PM checklist submitted · {faults} Not OK to review"
                message += (f" {faults} Not OK finding{'' if faults == 1 else 's'} to review: open the record "
                            "to raise site issues.")
        elif action in {"approve", "unapprove", "return"}:
            engineer = db.get(User, row.submitted_by) if row.submitted_by else None
            users = [engineer] if engineer and engineer.id != actor.id else []
            users.extend(u for u in pm_plant_recipients(db, plant_id=row.plant_id, equipment=row.equipment)
                         if u.role == "Assignee" and u.id != actor.id)
            note = (row.review_note or "").strip()
            verb = {"approve": "approved", "unapprove": "approval withdrawn",
                    "return": "returned"}[action]
            message = f"{where} — {verb} by {actor.display_name}."
            if action == "unapprove":
                message += " It is waiting for approval again; the record and its photos are unchanged."
            if action in {"return", "unapprove"} and note:
                message += f" Reason: {note[:300]}"
            if action == "approve":
                faults = len(findings(row))
                if faults:
                    title = f"PM checklist approved · {faults} Not OK to follow up"
                    message += (f" {faults} Not OK finding{'' if faults == 1 else 's'} need follow-up; "
                                "open the record to raise site issues.")
        elif action == "request":
            users = [u for u in pm_plant_recipients(db, plant_id=row.plant_id, equipment=row.equipment)
                     if u.id != actor.id and u.role in {"O&M Head", "Assignee"}]
            message = (f"{where} — {actor.display_name} asks to proceed out of sequence. "
                       f"Reason: {(row.permission_reason or '').strip()[:300]}")
        else:
            engineer = db.get(User, row.requested_by) if row.requested_by else None
            users = [engineer] if engineer and engineer.id != actor.id else []
            users.extend(u for u in pm_plant_recipients(db, plant_id=row.plant_id, equipment=row.equipment)
                         if u.role == "Assignee" and u.id != actor.id)
            message = (f"{where} — permission {'granted' if action == 'grant' else 'denied'} by "
                       f"{actor.display_name}. {(row.authorisation_note or '').strip()[:300]}")
        if not users:
            return
        notify_pm_event(
            db, users=[u for u in users if u is not None], event_type=_ACTION_EVENT[action],
            title=title, message=message, activity_id=str(row.id), plant=plant,
            month=month, equipment=row.equipment,
            dedupe_key=f"pm-{action}:{row.id}:{stamp}",
        )
        db.commit()
    except Exception:
        db.rollback()
        logging.getLogger("solar91.pm").exception(
            "PM notification failed; the checklist action itself was saved")


def check_pm_tracking_reminders(db: Session, today: date | None = None, *, max_plants: int = 200) -> dict:
    """Daily reminders for work that is already late or already waiting, for the hourly job.

    Two grouped queries, one notification per plant per day and one for the approver's queue, all
    keyed by the day so running the job again cannot repeat them. Only activities that are
    genuinely actionable are counted: a future activity that is merely sequence-locked is not a
    reminder, which is why nothing here looks at the blocker chain.
    """
    from app.notifications.service import notify_pm_event, notify_users, pm_plant_recipients, users_with_role

    day = today or business_today()
    out = {"overdue_plants_notified": 0, "pending_approval_notified": 0}
    overdue = db.execute(
        select(PMTrackingActivity.plant_id, func.count(), func.min(PMTrackingActivity.scheduled_on))
        .where(PMTrackingActivity.scheduled_on < day,
               PMTrackingActivity.status.in_(("Scheduled", "Returned")))
        .group_by(PMTrackingActivity.plant_id)
        .order_by(func.count().desc())
        .limit(max_plants)
    ).all()
    for plant_id, count, oldest in overdue:
        plant = db.get(Plant, plant_id)
        if plant is None or (plant.status or "").casefold() == "inactive":
            continue
        users = pm_plant_recipients(db, plant_id=plant_id)
        if not users:
            continue
        notify_pm_event(
            db, users=users, event_type="pm_overdue",
            title=f"{count} overdue PM activit{'y' if count == 1 else 'ies'} — {plant.plant_name}",
            message=f"Oldest scheduled {_iso(oldest)}. Approved completion only; submitted work still needs review.",
            activity_id="", plant=plant, month=day.strftime("%Y-%m"),
            dedupe_key=f"pm-overdue:{plant_id}:{day.isoformat()}",
        )
        out["overdue_plants_notified"] += 1
    pending = int(db.scalar(
        select(func.count()).select_from(PMTrackingActivity)
        .where(PMTrackingActivity.status == "Pending approval")) or 0)
    if pending:
        heads = users_with_role(db, {"O&M Head"})
        if heads:
            notify_users(
                db, heads, event_type="pm_submitted",
                title=f"{pending} PM checklist{'' if pending == 1 else 's'} awaiting your approval",
                message="Open Preventive Maintenance to review the submitted checklists.",
                target_type="pm_day", target_id=day.isoformat(),
                dedupe_key=f"pm-pending-digest:{day.isoformat()}",
                payload={"page": "pm", "month": day.strftime("%Y-%m")},
            )
            out["pending_approval_notified"] = len(heads)
    db.commit()
    return out


@router.get("")
def tracking_month(db: Annotated[Session, Depends(get_db)], user: Annotated[User, Depends(get_current_user)],
                   month: str = Query(...), site_code: str | None = None, summary: bool = False,
                   scheduled_date: date | None = Query(None, alias="date"), compliance: str | None = None,
                   compact: bool = False, assigned_plants: bool = False):
    first, last = _bounds(month)
    if scheduled_date and not first <= scheduled_date <= last:
        raise HTTPException(422, "Date must be within the selected month")
    compliance_options = {"on_schedule", "behind", "not_started", "not_planned"}
    if compliance and compliance not in compliance_options:
        raise HTTPException(422, "Invalid compliance filter")
    scope = _role_scope(db, user)
    if assigned_plants:
        if user.role != "Assignee":
            raise HTTPException(403, "Assigned-plant PM view is only available to Assignees")
        assigned_scope = user_pm_assigned_plant_ids(db, user)
        scope = assigned_scope if scope is None else scope & assigned_scope
    q = select(Plant).options(load_only(Plant.id, Plant.site_code, Plant.plant_name, Plant.district, Plant.supervisor)).where(or_(Plant.status.is_(None), func.lower(Plant.status) != "inactive")).order_by(Plant.plant_name, Plant.site_code)
    if scope is not None:
        q = q.where(Plant.id.in_(scope))
    if site_code:
        q = q.where(Plant.site_code == site_code)
    plant_rows = db.execute(q.outerjoin(PlantResponsibility,
        (PlantResponsibility.plant_id == Plant.id) & (PlantResponsibility.area == "pm"))
        .outerjoin(User, (User.id == PlantResponsibility.assigned_user_id) & User.is_active.is_(True)
                   & (User.role == "Assignee"))
        .add_columns(User.display_name, User.id)).all()
    plants = [plant for plant, _, _ in plant_rows]
    pm_owners = {plant.id: owner or "" for plant, owner, _ in plant_rows}
    pm_owner_ids = {plant.id: owner_id for plant, _, owner_id in plant_rows}
    if site_code and not plants:
        raise HTTPException(404, "Plant not available in your scope")
    ids = [p.id for p in plants]
    plans = list(db.scalars(select(PMCyclePlan).where(PMCyclePlan.plant_id.in_(ids)))) if ids else []
    # Only SQL-managed recurring plans carry this marker. Untagged plans retain
    # their existing behavior, and real work orders are never filtered here.
    managed = {}
    for plan in plans:
        marker = re.search(r"\[PM_TRACKING_START=(\d{4}-\d{2}-\d{2})\]", plan.notes or "")
        if marker:
            try:
                managed[plan.plant_id] = date.fromisoformat(marker.group(1))
            except ValueError:
                pass
    configured = {p.plant_id for p in plans if p.phases and
                  (p.plant_id not in managed or first >= managed[p.plant_id])}
    today = business_today()
    first_open = {}
    metrics = {}
    assigned_categories = set()
    if scheduled_date and ids:
        # Month-level compliance stays independent of the date filter. Return grouped
        # counts instead of hydrating every month's activity over the database link.
        a = PMTrackingActivity
        month_filter = (a.plant_id.in_(ids), a.scheduled_on.between(first, last))
        for pid, equipment, total, late, started in db.execute(select(
                a.plant_id, a.equipment, func.count(),
                func.sum(case(( (a.scheduled_on < today) & (a.status != "Approved"), 1), else_=0)),
                func.sum(case((a.status.in_(("Approved", "Pending approval", "Returned")), 1), else_=0))
            ).where(*month_filter).group_by(a.plant_id, a.equipment)):
            assigned_categories.add((pid, equipment))
            old = metrics.get(pid, (0, 0, 0))
            metrics[pid] = (old[0]+total, old[1]+late, old[2]+started)
        grant_activity = aliased(a)
        grant_month_filter = (
            grant_activity.plant_id.in_(ids),
            grant_activity.scheduled_on.between(first, last),
            grant_activity.scheduled_on <= scheduled_date,
            grant_activity.status == "Approved",
            grant_activity.permission == "Granted",
        )
        grant_checkpoint = select(
            grant_activity.plant_id,
            func.max(grant_activity.scheduled_on).label("checkpoint_on"),
        ).where(*grant_month_filter).group_by(grant_activity.plant_id).subquery()
        ranked = select(a.id, func.row_number().over(partition_by=a.plant_id,
            order_by=(a.scheduled_on, a.equipment, a.equipment_id, a.id)).label("rn")
            ).outerjoin(grant_checkpoint, grant_checkpoint.c.plant_id == a.plant_id).where(
                *month_filter, a.status != "Approved", a.scheduled_on < scheduled_date,
                or_(grant_checkpoint.c.checkpoint_on.is_(None),
                    a.status != "Returned", a.scheduled_on >= grant_checkpoint.c.checkpoint_on)
            ).subquery()
        for row in db.scalars(select(a).join(ranked, ranked.c.id == a.id).where(ranked.c.rn == 1)
                .options(load_only(a.id, a.plant_id, a.scheduled_on, a.equipment_id))):
            first_open[row.plant_id] = row
        rows = _rows(db, ids, scheduled_date, scheduled_date, summary=summary)
    else:
        rows = _rows(db, ids, first, last, summary=summary)
        first_open = _first_open_by_plant(rows)
        for row in rows:
            assigned_categories.add((row.plant_id, row.equipment))
            total, late, started = metrics.get(row.plant_id, (0, 0, 0))
            metrics[row.plant_id] = (total + 1, late + int(row.scheduled_on < today and row.status != "Approved"),
                started + int(row.status in {"Approved", "Pending approval", "Returned"}))
    configured.update(metrics)
    # An authorized page can nudge the background scheduler, never block on it.
    # Only managed plants with no assignments in this month need the hint.
    assigned_plants = set(metrics)
    if any(first >= starts and plant_id not in assigned_plants
           for plant_id, starts in managed.items()):
        from app.pmplan.recurrence import request_schedule_check
        request_schedule_check(first)
    compliance_by_plant = {}
    for plant in plants:
        total, late, started = metrics.get(plant.id, (0, 0, 0))
        if not total:
            compliance_by_plant[plant.id] = "not_started" if plant.id in configured else "not_planned"
        elif late:
            compliance_by_plant[plant.id] = "behind"
        elif not started:
            compliance_by_plant[plant.id] = "not_started"
        else:
            compliance_by_plant[plant.id] = "on_schedule"
    selected_plant_ids = {plant.id for plant in plants}
    if compliance:
        selected_plant_ids.intersection_update(
            plant_id for plant_id, value in compliance_by_plant.items() if value == compliance
        )
    portfolio_plants = [plant for plant in plants if plant.id in selected_plant_ids]
    rows = [row for row in rows if row.plant_id in selected_plant_ids]
    # One "last PM movement" stamp per plant, for the portfolio's "Recently updated" sort: the
    # later of that plant's own most recent submission or review within the rows already read
    # above (scoped to whatever date range this request covers -- the month, or a single day
    # when `date` is given). No extra query: submitted_at/reviewed_at came back on the same
    # rows read for the table itself.
    last_pm: dict[uuid.UUID, datetime] = {}
    for row in rows:
        for stamp in (row.submitted_at, row.reviewed_at):
            if stamp is not None and (row.plant_id not in last_pm or stamp > last_pm[row.plant_id]):
                last_pm[row.plant_id] = stamp
    photo_metadata = {}
    if not summary and rows:
        activity_ids = [str(row.id) for row in rows]
        for offset in range(0, len(activity_ids), 500):
            batch = activity_ids[offset:offset + 500]
            for link_id, item_id, phase, slot, photo_id, captured_at in db.execute(select(
                    SitePhoto.link_id, SitePhoto.checklist_item_id, SitePhoto.phase,
                    SitePhoto.slot, SitePhoto.id, SitePhoto.created_at
                ).where(SitePhoto.link_type == "pm", SitePhoto.link_id.in_(batch))
                    .order_by(SitePhoto.created_at, SitePhoto.id)):
                entry = photo_metadata.setdefault(link_id, {"count": 0, "slots": []})
                entry["count"] += 1
                if item_id is not None and slot is not None:
                    # The capture time travels with the slot: a Before photo taken before the work
                    # and an After photo taken once it was done have to be told apart on the screen
                    # that records them, not only in the gallery.
                    if captured_at is not None and captured_at.tzinfo is None:
                        captured_at = captured_at.replace(tzinfo=timezone.utc)
                    entry["slots"].append({
                        "item_id": item_id, "phase": phase, "slot": slot,
                        "photo_id": str(photo_id),
                        "at": captured_at.isoformat() if captured_at is not None else None,
                    })
    legacy = legacy_calendar(db, user, "pm", month, [p.id for p in portfolio_plants], limit=20001, scheduled_date=scheduled_date)
    legacy_truncated = len(legacy) > 20000
    managed_codes = {p.site_code: (p.id, managed[p.id]) for p in plants if p.id in managed}
    portal_managed = {p.plant_id for p in plans if "[PM_PORTAL_EDITOR]" in (p.notes or "")}
    def visible_marker(entry):
        # Keep actual work orders and all untagged cycle plans.
        scoped = managed_codes.get(entry.get("plantSiteCode"))
        if entry.get("source") != "cycle_plan" or not scoped:
            return True
        plant_id, starts = scoped
        if first < starts:
            return False
        # Explicit SQL assignments replace the old calculated phase markers.
        tracking_categories = entry.get("trackingCategories") or [entry.get("planPhase")]
        tracked = [category for category in tracking_categories if category]
        if plant_id in portal_managed or (
            tracked and all((plant_id, category) in assigned_categories for category in tracked)
        ):
            return False
        # Retain the nominal dates for remaining plan-only categories, not
        # artificial chained dates generated from the old uniform intervals.
        return entry.get("cyclePlanState") != "chained"
    legacy = [entry for entry in legacy if visible_marker(entry)]
    if scheduled_date:
        # Select plants only after both SQL-filtered work orders and visible plan markers
        # are available; legacy-only work must not vanish from the daily portfolio.
        selected_codes = {plant.site_code for plant in portfolio_plants}
        legacy = [entry for entry in legacy
                  if entry.get("date") == scheduled_date.isoformat() and entry.get("plantSiteCode") in selected_codes]
        daily_ids = {row.plant_id for row in rows}
        daily_codes = {entry.get("plantSiteCode") for entry in legacy}
        portfolio_plants = [plant for plant in portfolio_plants if plant.id in daily_ids or plant.site_code in daily_codes]
    raised = raised_tickets(db, rows) if not summary else {}
    # One read for the whole list: the windows are a single app_settings row, and asking per
    # activity would turn a 100-row month into 100 queries.
    from app.pmplan.photo_waiver import load_windows, window_for

    waiver_windows = [] if summary else load_windows(db)
    activities = [_out(r, _blocker(r, first_open.get(r.plant_id), today), user, today, summary=summary,
                       raised=raised.get(str(r.id)), pm_owner_id=pm_owner_ids.get(r.plant_id),
                       photo_count=photo_metadata.get(str(r.id), {}).get("count", 0),
                       photo_slots=photo_metadata.get(str(r.id), {}).get("slots", []),
                       photo_waiver=window_for(waiver_windows, r.scheduled_on)) for r in rows]
    templates = {}
    # Opt-in only for a single plant. Older clients retain the full row format.
    # Unstarted rows of the same equipment share one list of task descriptions.
    if compact and site_code and not summary:
        for activity, row in zip(activities, rows):
            if not row.checklist:
                templates.setdefault(row.equipment, activity.pop("checks"))
    displayed_categories = list(CATEGORIES)
    covered_categories = list(CHECKLISTS)
    if first < _SPLIT_EFFECTIVE_DATE:
        displayed_categories.extend(HISTORICAL_CHECKLISTS)
        covered_categories.extend(HISTORICAL_CHECKLISTS)
    return json_response({"month": month, "as_of": datetime.now(timezone.utc).isoformat(), "today": _iso(today), "role": user.role, "categories": displayed_categories,
            "covered": covered_categories, "plants": [{"id": str(p.id), "site_code": p.site_code,
                "name": p.plant_name, "district": p.district or "", "supervisor": p.supervisor or "",
                "configured": p.id in configured, "compliance": compliance_by_plant[p.id], "pm_assignee": pm_owners[p.id],
                "last_pm_at": _iso(last_pm.get(p.id))} for p in portfolio_plants],
            "activities": activities, **({"templates": templates} if templates else {}),
            "legacy": legacy[:20000], "legacy_truncated": legacy_truncated})


@router.get("/guidance/{equipment}")
def checklist_guidance(equipment: str, user: Annotated[User, Depends(get_current_user)]):
    if user.role not in ROLES:
        raise HTTPException(403, "PM checklist guidance is not available to your role")
    if equipment not in CHECKLISTS and equipment not in HISTORICAL_CHECKLISTS:
        raise HTTPException(404, "Checklist equipment not found")
    return {"version": TEMPLATE_VERSION, "equipment": equipment, "items": guidance_for(equipment)}


class PhotoWaiverRequest(BaseModel):
    """One range of PM dates whose checkpoint photo requirement is waived."""

    start: date
    end: date
    reason: str = Field(min_length=1, max_length=500)


@router.get("/photo-waivers")
def read_photo_waivers(db: Annotated[Session, Depends(get_db)],
                              user: Annotated[User, Depends(get_current_user)]):
    """The waived PM date ranges. Everyone who records PM reads it; only the O&M Head writes."""
    from app.pmplan.photo_waiver import list_waivers

    return list_waivers(db, user)


@router.post("/photo-waivers", dependencies=[Depends(require_csrf)])
def add_photo_waiver(payload: PhotoWaiverRequest,
                            db: Annotated[Session, Depends(get_db)],
                            user: Annotated[User, Depends(get_current_user)]):
    from app.pmplan.photo_waiver import add_waiver

    return add_waiver(db, user, payload.start, payload.end, payload.reason)


@router.delete("/photo-waivers", dependencies=[Depends(require_csrf)])
def delete_photo_waiver(db: Annotated[Session, Depends(get_db)],
                               user: Annotated[User, Depends(get_current_user)],
                               start: date = Query(...), end: date = Query(...)):
    from app.pmplan.photo_waiver import remove_waiver

    return remove_waiver(db, user, start, end)


@router.get("/bulk-grant-options")
def bulk_grant_options(db: Annotated[Session, Depends(get_db)],
                      user: Annotated[User, Depends(get_current_user)],
                      month: str = Query(...)):
    if user.role != "O&M Head":
        raise HTTPException(403, "Only an O&M Head can view activities eligible for batch authorization")
    scope = _role_scope(db, user)
    first, last = _bounds(month)
    plant_query = select(Plant.id, Plant.site_code, Plant.plant_name).where(
        or_(Plant.status.is_(None), func.lower(Plant.status) != "inactive")
    ).order_by(Plant.plant_name, Plant.site_code)
    if scope is not None:
        plant_query = plant_query.where(Plant.id.in_(scope))
    plants = db.execute(plant_query).all()
    plant_names = {plant_id: {"id": str(plant_id), "site_code": site_code, "name": name}
                   for plant_id, site_code, name in plants}
    plant_ids = list(plant_names)
    rows = _rows(db, plant_ids, first, last, summary=True)
    first_open = _first_open_by_plant(rows)
    activities = []
    today = business_today()
    for row in rows:
        blocker = _blocker(row, first_open.get(row.plant_id), today)
        if (_supported_checklist_activity(row) and row.status in {"Scheduled", "Returned"}
                and row.permission in {"None", "Denied", "Requested"} and blocker):
            activities.append({
                "id": str(row.id), "plant_id": str(row.plant_id), "equipment": row.equipment,
                "equipment_id": row.equipment_id, "date": _iso(row.scheduled_on),
                "status": row.status, "permission": row.permission,
                "blocker": {"id": str(blocker.id), "equipment_id": blocker.equipment_id,
                            "date": _iso(blocker.scheduled_on)},
            })
    return {"month": month, "plants": list(plant_names.values()), "activities": activities}


@router.post("/bulk-grant", dependencies=[Depends(require_csrf)])
def bulk_grant(payload: BulkGrantRequest, db: Annotated[Session, Depends(get_db)],
               user: Annotated[User, Depends(get_current_user)]):
    if user.role != "O&M Head":
        raise HTTPException(403, "Only an O&M Head can authorize multiple PM activities")
    scope = _role_scope(db, user)
    if len(set(payload.activity_ids)) != len(payload.activity_ids):
        raise HTTPException(422, "Each PM activity can be selected only once")
    reason = payload.reason.strip()
    if not reason:
        raise HTTPException(422, "A reason is required")

    targets = db.execute(select(PMTrackingActivity.id, PMTrackingActivity.plant_id)
        .where(PMTrackingActivity.id.in_(payload.activity_ids))).all()
    if len(targets) != len(payload.activity_ids):
        raise HTTPException(404, "One or more PM activities are no longer available")
    plant_ids = sorted({plant_id for _, plant_id in targets}, key=str)
    if scope is not None and not set(plant_ids).issubset(scope):
        raise HTTPException(404, "One or more PM activities are not available in your scope")

    plants = list(db.scalars(select(Plant).where(Plant.id.in_(plant_ids))
        .order_by(Plant.id).with_for_update()))
    plants_by_id = {plant.id: plant for plant in plants}
    if len(plants_by_id) != len(plant_ids) or any(
        (plant.status or "").casefold() == "inactive" for plant in plants
    ):
        raise HTTPException(404, "One or more plants are no longer available")

    rows = list(db.scalars(select(PMTrackingActivity).where(
        PMTrackingActivity.id.in_(payload.activity_ids)
    ).order_by(PMTrackingActivity.plant_id, PMTrackingActivity.scheduled_on,
        PMTrackingActivity.equipment, PMTrackingActivity.equipment_id, PMTrackingActivity.id)
        .with_for_update().execution_options(populate_existing=True)))
    if len(rows) != len(payload.activity_ids):
        raise HTTPException(404, "One or more PM activities are no longer available")
    months = {row.scheduled_on.strftime("%Y-%m") for row in rows}
    if len(months) != 1:
        raise HTTPException(422, "Select PM activities from one month at a time")

    first, last = _bounds(next(iter(months)))
    sequence_rows = _rows(db, plant_ids, first, last)
    first_open = _first_open_by_plant(sequence_rows)
    today = business_today()
    for row in rows:
        blocker = _blocker(row, first_open.get(row.plant_id), today)
        caps = _out(row, blocker, user, today)
        if not _supported_checklist_activity(row) or not caps["can_grant"]:
            raise HTTPException(409, f"{row.equipment_id} is no longer a blocked activity eligible for authorization. Refresh and retry.")

    now = datetime.now(timezone.utc)
    for row in rows:
        before = _snapshot(row)
        row.permission = "Granted"
        row.authorised_by, row.authorised_name = user.id, user.display_name
        row.authorised_at, row.authorisation_note, row.updated_at = now, reason, now
        db.add(AuditLog(user_id=user.id, actor_name=user.display_name, action="PM tracking: grant",
            module="Preventive Maintenance", entity_type="pm_tracking_activity", entity_id=str(row.id),
            before_state=before, after_state=_snapshot(row), metadata_json={
                "plant_id": str(row.plant_id), "equipment_id": row.equipment_id,
                "scheduled_on": _iso(row.scheduled_on), "bulk_grant": True,
            }))
    db.commit()
    for row in rows:
        _notify_action(db, row, plants_by_id[row.plant_id], "grant", user)
    return {"count": len(rows), "granted": [
        {"id": str(row.id), "plant_id": str(row.plant_id), "equipment": row.equipment,
         "equipment_id": row.equipment_id, "date": _iso(row.scheduled_on)}
        for row in rows
    ]}


@router.post("/{activity_id}/action", dependencies=[Depends(require_csrf)])
def tracking_action(activity_id: uuid.UUID, payload: TrackingAction,
                    db: Annotated[Session, Depends(get_db)], user: Annotated[User, Depends(get_current_user)]):
    if user.role == "Supervisor":
        raise HTTPException(403, "Supervisor access is read-only")
    scope = _role_scope(db, user)
    # Serialize all actions for a plant in PostgreSQL, not only actions on the same row.
    # A simultaneous approval and submission must see a consistent sequence.
    target_plant = db.scalar(select(PMTrackingActivity.plant_id).where(PMTrackingActivity.id == activity_id))
    if target_plant is None or (scope is not None and target_plant not in scope):
        raise HTTPException(404, "PM activity not available in your scope")
    plant = db.scalar(select(Plant).where(Plant.id == target_plant).with_for_update())
    if plant is None or (plant.status or "").casefold() == "inactive":
        raise HTTPException(404, "Plant not available")
    row = db.scalar(select(PMTrackingActivity).where(PMTrackingActivity.id == activity_id,
        PMTrackingActivity.plant_id == target_plant).with_for_update().execution_options(populate_existing=True))
    if row is None or not _supported_checklist_activity(row):
        raise HTTPException(404, "Checklist activity not available")
    first, last = _bounds(row.scheduled_on.strftime("%Y-%m"))
    first_open = _first_open_by_plant(_rows(db, [target_plant], first, last)).get(target_plant)
    today = business_today()
    pm_owner_id = db.scalar(
        select(PlantResponsibility.assigned_user_id).where(
            PlantResponsibility.plant_id == target_plant,
            PlantResponsibility.area == "pm",
        )
    )
    caps = _out(row, _blocker(row, first_open, today), user, today, pm_owner_id=pm_owner_id)
    before = _snapshot(row)
    action, reason = payload.action, payload.reason.strip()
    now = datetime.now(timezone.utc)
    required = {"submit": "can_submit", "approve": "can_review", "approve_returned": "can_approve_returned",
                "unapprove": "can_unapprove", "return": "can_review",
                "request": "can_request", "grant": "can_grant", "deny": "can_deny"}
    if not caps[required[action]]:
        raise HTTPException(409, "Action not permitted for your role or current activity state. Refresh the page.")
    if action in {"approve_returned", "unapprove", "return", "request", "grant", "deny"} and not reason:
        raise HTTPException(422, "A reason is required")
    corrective_issues = []
    if action == "submit":
        expected = _checks_for(row)
        if len(payload.checks) != len(expected):
            raise HTTPException(422, "Complete every Monthly checklist item")
        if not payload.inspected_on or not row.scheduled_on <= payload.inspected_on <= today:
            raise HTTPException(422, "Inspection date must be on or after the scheduled date and not in the future")
        if any(c.result != "OK" and not c.note.strip() for c in payload.checks):
            raise HTTPException(422, "An observation or justification is required for every Not OK / N/A result")
        if all(c.result == "N/A" for c in payload.checks):
            raise HTTPException(422, "At least one applicable check is required; contact the O&M Head for an entirely inapplicable activity")
        # Optional item IDs protect new clients against reordered/stale templates.
        # Older clients still receive the existing length validation above.
        if any(c.item_id is not None for c in payload.checks):
            if [c.item_id for c in payload.checks] != [_checklist_item_id(row.id, task) for task in expected]:
                raise HTTPException(409, "Checklist changed; reopen the activity before submitting")
        # Preserve the historical item identity and any stored metadata on return.
        previous = {c["task"]: c for c in (row.checklist or []) if isinstance(c, dict) and c.get("task")}
        # How many photos a checkpoint carries is defined once, beside the upload rule that
        # enforces it. Imported here rather than at module scope because app.photos.router
        # imports this module the same way, to avoid an import cycle. Hard-coding it here is
        # what made submission impossible when the rule moved from three slots to two: the
        # uploader refused slot 3 while this gate still demanded it.
        from app.photos.router import PM_CHECKPOINT_SLOTS

        evidence = set(db.execute(select(SitePhoto.checklist_item_id, SitePhoto.phase, SitePhoto.slot).where(
            SitePhoto.link_type == "pm", SitePhoto.link_id == str(row.id), SitePhoto.plant_id == row.plant_id,
            SitePhoto.category == "pm", SitePhoto.checklist_item_id.is_not(None),
            SitePhoto.phase.in_(("before", "after")), SitePhoto.slot.in_((1, 2, 3))
        )).all())
        missing_before, missing_after = [], []
        for i, (task, check) in enumerate(zip(expected, payload.checks), 1):
            item_id = _checklist_item_id(row.id, task)
            if check.result == "N/A":
                continue
            if not any(saved_item == item_id and saved_phase == "before"
                       for saved_item, saved_phase, _saved_slot in evidence):
                missing_before.append(str(i))
            if check.result == "OK" and not any(saved_item == item_id and saved_phase == "after"
                                                for saved_item, saved_phase, _saved_slot in evidence):
                missing_after.append(str(i))
        # Missing checkpoint photos stop the submission unless the O&M Head has waived this
        # activity's PM date. Inside a window both halves are waived, so the record can go
        # through with no photographs at all; the audit entry below is what keeps that
        # visible afterwards.
        from app.pmplan.photo_waiver import audit_waived_submission, waived_on

        waiver = (waived_on(db, row.scheduled_on)
                  if (missing_before or missing_after) else None)
        if missing_before and waiver is None:
            before_label = "Before photo" if PM_CHECKPOINT_SLOTS == 1 else f"{PM_CHECKPOINT_SLOTS} Before photos"
            raise HTTPException(422, f"Capture the {before_label} for checkpoint(s): " + ", ".join(missing_before))
        if missing_after and waiver is None:
            after_label = "After photo" if PM_CHECKPOINT_SLOTS == 1 else f"{PM_CHECKPOINT_SLOTS} After photos"
            raise HTTPException(422, f"Capture the {after_label} for OK checkpoint(s): " + ", ".join(missing_after))
        if waiver is not None:
            audit_waived_submission(db, user, row, waiver, missing_before, missing_after)
        row.checklist = [
            {**previous.get(task, {}), "id": _checklist_item_id(row.id, task), "task": task,
             "result": c.result, "note": c.note.strip(),
             **({"rectification_evidence_required": True} if c.result == "Not OK" else {}),
             **({"measurements": [m.model_dump() for m in c.measurements]}
                if "measurements" in c.model_fields_set else {})}
            for task, c in zip(expected, payload.checks)
        ]
        row.inspected_on, row.remarks = payload.inspected_on, reason
        row.submitted_by, row.submitted_name, row.submitted_at = user.id, user.display_name, now
        row.reviewed_by = row.reviewed_name = row.reviewed_at = row.review_note = None
        if user.role in {"Assignee", "O&M Head"}:
            row.status = "Approved"
            row.reviewed_by, row.reviewed_name, row.reviewed_at = user.id, user.display_name, now
        else:
            row.status = "Pending approval"
        # Not OK items no longer become site issues here: the plant's PM Assignee is notified
        # and raises the ones they confirm from the record (POST /{id}/raise-issues).
    elif action in {"approve", "approve_returned", "return"}:
        row.status = "Approved" if action in {"approve", "approve_returned"} else "Returned"
        row.reviewed_by, row.reviewed_name, row.reviewed_at, row.review_note = user.id, user.display_name, now, reason
    elif action == "unapprove":
        # An approval given by mistake is withdrawn, not undone. The submitted checklist, its
        # readings and every photograph stay exactly as recorded and the activity goes back into
        # the approval queue; returning it to the engineer instead would ask them to record work
        # they already did. Who withdrew it and why is in the audit entry below, and the reason
        # stays on the row so the next reviewer reads it before deciding again.
        row.status = "Pending approval"
        row.reviewed_by = row.reviewed_name = row.reviewed_at = None
        row.review_note = reason
    elif action == "request":
        row.permission, row.permission_reason = "Requested", reason
        row.requested_by, row.requested_name, row.requested_at = user.id, user.display_name, now
        row.authorised_by = row.authorised_name = row.authorised_at = row.authorisation_note = None
    else:
        row.permission = "Granted" if action == "grant" else "Denied"
        row.authorised_by, row.authorised_name, row.authorised_at, row.authorisation_note = user.id, user.display_name, now, reason
    # Precise change token for fast Overview refresh (SQLite CURRENT_TIMESTAMP is second-granular).
    row.updated_at = now
    db.add(AuditLog(user_id=user.id, actor_name=user.display_name, action="PM tracking: " + action,
        module="Preventive Maintenance", entity_type="pm_tracking_activity", entity_id=str(row.id),
        before_state=before, after_state=_snapshot(row), metadata_json={"plant_id": str(row.plant_id),
            "equipment_id": row.equipment_id, "scheduled_on": _iso(row.scheduled_on),
            "corrective_issues": corrective_issues}))
    db.commit()
    notification_action = "approve" if (
        action == "approve_returned" or (action == "submit" and row.status == "Approved")
    ) else action
    _notify_action(db, row, plant, notification_action, user)
    return {"id": str(row.id), "status": row.status, "permission": row.permission, "corrective_issues": corrective_issues}


class RaiseIssues(BaseModel):
    item_ids: list[str] = Field(min_length=1, max_length=64)


@router.post("/{activity_id}/raise-issues", dependencies=[Depends(require_csrf)])
def raise_corrective_issues(activity_id: uuid.UUID, payload: RaiseIssues,
                            db: Annotated[Session, Depends(get_db)], user: Annotated[User, Depends(get_current_user)]):
    """Raise one site issue per chosen Not OK item of a submitted checklist, in one transaction.

    Only the plant's PM Assignee or an O&M Head. An item already raised returns its existing
    ticket instead of a duplicate, so a double click or a second reviewer is harmless.
    """
    scope = _role_scope(db, user)
    if user.role not in {"O&M Head", "Assignee"}:
        raise HTTPException(403, "Only the plant's PM Assignee or an O&M Head can raise site issues from a checklist")
    target_plant = db.scalar(select(PMTrackingActivity.plant_id).where(PMTrackingActivity.id == activity_id))
    if target_plant is None or (scope is not None and target_plant not in scope):
        raise HTTPException(404, "PM activity not available in your scope")
    owner_id = db.scalar(select(PlantResponsibility.assigned_user_id).where(
        PlantResponsibility.plant_id == target_plant, PlantResponsibility.area == "pm"))
    if not _may_raise_issues(user, owner_id):
        raise HTTPException(403, "Only the plant's PM Assignee or an O&M Head can raise site issues from this checklist")
    # Same lock order as ticket creation: ticket numbers, then the plant, then the activity.
    from app.issues.service import _lock_issue_ticket_numbers
    _lock_issue_ticket_numbers(db)
    plant = db.scalar(select(Plant).where(Plant.id == target_plant).with_for_update())
    if plant is None or (plant.status or "").casefold() == "inactive":
        raise HTTPException(404, "Plant not available")
    row = db.scalar(select(PMTrackingActivity).where(PMTrackingActivity.id == activity_id,
        PMTrackingActivity.plant_id == target_plant).with_for_update().execution_options(populate_existing=True))
    if row is None or row.status not in RAISABLE_STATUSES:
        raise HTTPException(409, "Site issues can be raised only from a submitted or approved checklist. Refresh the page.")
    wanted = list(dict.fromkeys(payload.item_ids))
    available = {c["id"] for c in findings(row)}
    if any(item not in available for item in wanted):
        raise HTTPException(422, "Only Not OK items of this checklist can be raised as site issues. Refresh the page.")
    now = datetime.now(timezone.utc)
    created = create_corrective_issues(db, row, plant, user, now, item_ids=set(wanted))
    db.add(AuditLog(user_id=user.id, actor_name=user.display_name, action="PM tracking: raise site issues",
        module="Preventive Maintenance", entity_type="pm_tracking_activity", entity_id=str(row.id),
        before_state=None, after_state=None, metadata_json={"plant_id": str(row.plant_id),
            "equipment_id": row.equipment_id, "item_ids": wanted, "corrective_issues": created}))
    db.commit()
    return {"id": str(row.id), "corrective_issues": created}