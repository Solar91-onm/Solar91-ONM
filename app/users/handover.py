"""Hand one Assignee's standing responsibilities to another, in one reviewed step.

When an Assignee leaves, everything the portal routes to them has to be pointed at somebody
else: their site issue routing rules, their equipment categories, the plants they answer for on
Preventive Maintenance and on Health, the plants whose module cleaning they own, and whatever is
still open in their name. Done by hand that is five screens and dozens of edits, and the one
that gets missed is the one that silently stops notifying anyone.

This is that work as a single operation. It is deliberately two calls:

* ``POST /preview`` reads the current state and returns exactly what WOULD change, grouped by
  kind, together with everything it would refuse to touch and why. It writes nothing.
* ``POST /apply`` recomputes the same plan against the database as it is at that moment and
  carries it out in one transaction.

The plan is recomputed rather than carried over from the preview on purpose: a token would let a
stale screen authorise a move the operator never saw, and the preview is cheap to repeat.

What it will not do:

* **Invent authority.** Both people must be Assignees -- the only role a site issue can be
  routed to -- and the person taking over must be active.
* **Rewrite history.** Closed, resolved and completed records keep the name of whoever did the
  work. Only what is still open moves.
* **Collapse two people into one.** Where the incoming person already holds the thing being
  handed over -- already the primary on a rule the leaver backs up, say -- that one item is left
  exactly as it is and reported as skipped, with the reason. Nothing is silently dropped and
  nobody ends up as their own backup.
* **Touch the leaver's login.** Disabling or removing the account stays a separate, deliberate
  decision on their row.
"""
from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.models import (AppSetting, AuditLog, EquipmentResponsibility, Issue, OMTask, Plant,
                             PlantResponsibility, User, WashingConfig)
from app.core.security import require_csrf, require_permission
from app.equipment.issue_routing import ALL, SETTING_KEY, read_rules
from app.equipment.service import invalidate_responsibility_cache, label_for

router = APIRouter(prefix="/api/responsibility-handover", tags=["Responsibility handover"])

DB = Annotated[Session, Depends(get_db)]
# The same authority the rest of Login access needs. users.manage is the O&M Head's alone.
Manager = Annotated[User, Depends(require_permission("users.manage"))]

# The six things that can change hands, in the order the page lists them. The key is what the
# request names; the label is what the operator reads.
SCOPES: dict[str, str] = {
    "site_issues": "Site issue responsibility",
    "equipment": "Equipment responsibility",
    "pm": "Preventive Maintenance plants",
    "health": "Health plants",
    "washing": "Module cleaning plants",
    "open_work": "Open issues and tasks already assigned",
}

# An issue in one of these is finished, or waiting on the O&M Head rather than on its assignee,
# so it keeps the name of whoever did the work. Everything else is live and moves.
SETTLED_ISSUE_STATUSES = ("Closed", "Resolved", "Pending Closure")
# A task still to be done. Completed and Cancelled keep their original assignee.
OPEN_TASK_STATUSES = ("Scheduled", "In Progress")


class HandoverRequest(BaseModel):
    from_user_id: UUID
    to_user_id: UUID
    scopes: list[str] = Field(min_length=1, max_length=len(SCOPES))


class Move:
    """One thing that changes hands: what it is, and how to carry it out."""

    __slots__ = ("scope", "what", "detail", "apply")

    def __init__(self, scope: str, what: str, detail: str, apply):
        self.scope = scope
        self.what = what
        self.detail = detail
        self.apply = apply


class Skip:
    """One thing deliberately left alone, and the reason an operator can act on."""

    __slots__ = ("scope", "what", "reason")

    def __init__(self, scope: str, what: str, reason: str):
        self.scope = scope
        self.what = what
        self.reason = reason


def _person(db: Session, user_id: UUID, *, incoming: bool) -> User:
    row = db.get(User, user_id)
    if row is None:
        raise HTTPException(404, "User not found")
    if row.role != "Assignee":
        raise HTTPException(
            422,
            "Responsibilities are handed over between Assignees. "
            f"{row.display_name or 'That account'} is {row.role}.",
        )
    if incoming and not row.is_active:
        raise HTTPException(422, "The person taking over must have an active login")
    return row


def _plant_label(plants: dict[UUID, Plant], plant_id) -> str:
    plant = plants.get(plant_id)
    return f"{plant.site_code} · {plant.plant_name}" if plant else "Every plant"


# ── The plan, one kind at a time ────────────────────────────────────────────────────────────

def _plan_site_issues(db, frm, to, plants, moves, skips) -> None:
    """Routing rules live in one JSON document, so the whole document is rewritten at the end."""
    rules = read_rules(db)
    frm_id, to_id = str(frm.id), str(to.id)
    changed: dict[str, dict] = {}
    for identity in sorted(rules):
        rule = rules[identity]
        raw_plant, _, key = identity.partition(":")
        try:
            plant_id = None if raw_plant == ALL else UUID(raw_plant)
        except ValueError:
            continue
        where = (_plant_label(plants, plant_id) + " · "
                 + ("All equipment" if key == ALL else label_for(key)))
        for field, position, other in (("primary_user_id", "primary", "backup_user_id"),
                                       ("backup_user_id", "backup", "primary_user_id")):
            if rule.get(field) != frm_id:
                continue
            if rule.get(other) == to_id:
                skips.append(Skip("site_issues", where,
                                  f"{to.display_name} is already the {'backup' if position == 'primary' else 'primary'} "
                                  "on this rule, and one person cannot be both"))
                continue
            changed.setdefault(identity, dict(rule))[field] = to_id
            moves.append(Move("site_issues", where, f"{position} owner", None))
    if not changed:
        return

    def write():
        live = read_rules(db)
        for identity, value in changed.items():
            if identity in live:
                live[identity] = {**live[identity], **{k: v for k, v in value.items()
                                                       if k in ("primary_user_id", "backup_user_id")}}
        setting = db.get(AppSetting, SETTING_KEY)
        if setting is None:
            db.add(AppSetting(setting_key=SETTING_KEY, setting_value=live, updated_by=to.id))
        else:
            setting.setting_value = live
            setting.updated_by = to.id

    # One writer for the whole document, hung off the first move of this kind.
    for move in moves:
        if move.scope == "site_issues" and move.apply is None:
            move.apply = write
            break
    for move in moves:
        if move.scope == "site_issues" and move.apply is None:
            move.apply = lambda: None


def _plan_equipment(db, frm, to, moves, skips) -> None:
    held = list(db.scalars(select(EquipmentResponsibility).where(
        EquipmentResponsibility.user_id == frm.id, EquipmentResponsibility.active.is_(True))
        .order_by(EquipmentResponsibility.equipment_key)))
    theirs = {(row.equipment_key, row.position): row for row in db.scalars(select(EquipmentResponsibility)
        .where(EquipmentResponsibility.user_id == to.id, EquipmentResponsibility.active.is_(True)))}
    for row in held:
        label = label_for(row.equipment_key)
        if (row.equipment_key, row.position) in theirs:
            skips.append(Skip("equipment", label,
                              f"{to.display_name} is already the {row.position} for this equipment"))
            continue
        other = "backup" if row.position == "primary" else "primary"
        if (row.equipment_key, other) in theirs:
            skips.append(Skip("equipment", label,
                              f"{to.display_name} is already the {other} for this equipment, "
                              "and one person cannot be both"))
            continue
        moves.append(Move("equipment", label, row.position,
                          (lambda r=row: setattr(r, "user_id", to.id))))


def _plan_responsibility(db, frm, to, area, scope, plants, moves) -> None:
    rows = list(db.scalars(select(PlantResponsibility).where(
        PlantResponsibility.area == area, PlantResponsibility.assigned_user_id == frm.id)))
    # One Assignee per plant per area, so the leaver holding it means the new person does not.
    for row in sorted(rows, key=lambda r: _plant_label(plants, r.plant_id)):
        moves.append(Move(scope, _plant_label(plants, row.plant_id), "responsible Assignee",
                          (lambda r=row: setattr(r, "assigned_user_id", to.id))))


def _plan_washing(db, frm, to, plants, moves) -> None:
    rows = list(db.scalars(select(WashingConfig).where(WashingConfig.assigned_user_id == frm.id)))
    for row in sorted(rows, key=lambda r: _plant_label(plants, r.plant_id)):
        moves.append(Move("washing", _plant_label(plants, row.plant_id), "module cleaning owner",
                          (lambda r=row: setattr(r, "assigned_user_id", to.id))))


def _plan_open_work(db, frm, to, moves) -> None:
    issues = list(db.scalars(select(Issue).where(
        Issue.assigned_to == frm.id, Issue.deleted_at.is_(None),
        Issue.status.not_in(SETTLED_ISSUE_STATUSES)).order_by(Issue.ticket_no)))
    for row in issues:
        def move_issue(r=row):
            r.assigned_to = to.id
            # assignee_text mirrors the account's name wherever a ticket shows an owner.
            r.assignee_text = to.display_name
        moves.append(Move("open_work", row.ticket_no, row.status, move_issue))
    tasks = list(db.scalars(select(OMTask).where(
        OMTask.assignee_user_id == frm.id,
        OMTask.status.in_(OPEN_TASK_STATUSES)).order_by(OMTask.due_on, OMTask.work_order_no)))
    for row in tasks:
        def move_task(r=row):
            r.assignee_user_id = to.id
            r.assignee_text = to.display_name
        moves.append(Move("open_work", row.work_order_no + " · " + (row.task_name or "Scheduled task"),
                          row.status, move_task))


def _plan(db: Session, frm: User, to: User, scopes: set[str]) -> tuple[list[Move], list[Skip]]:
    moves: list[Move] = []
    skips: list[Skip] = []
    plants = {row.id: row for row in db.scalars(select(Plant))}
    if "site_issues" in scopes:
        _plan_site_issues(db, frm, to, plants, moves, skips)
    if "equipment" in scopes:
        _plan_equipment(db, frm, to, moves, skips)
    if "pm" in scopes:
        _plan_responsibility(db, frm, to, "pm", "pm", plants, moves)
    if "health" in scopes:
        _plan_responsibility(db, frm, to, "health", "health", plants, moves)
    if "washing" in scopes:
        _plan_washing(db, frm, to, plants, moves)
    if "open_work" in scopes:
        _plan_open_work(db, frm, to, moves)
    return moves, skips


def _report(frm: User, to: User, scopes: set[str], moves, skips, applied: bool) -> dict:
    groups = []
    for scope, label in SCOPES.items():
        if scope not in scopes:
            continue
        mine = [m for m in moves if m.scope == scope]
        theirs = [s for s in skips if s.scope == scope]
        groups.append({
            "scope": scope, "label": label, "moves": len(mine), "skipped": len(theirs),
            # Enough to recognise what is being handed over without returning the portfolio.
            "items": [{"what": m.what, "detail": m.detail} for m in mine[:40]],
            "more": max(0, len(mine) - 40),
            "skips": [{"what": s.what, "reason": s.reason} for s in theirs[:40]],
        })
    return {
        "from": {"id": str(frm.id), "name": frm.display_name, "email": frm.email,
                 "active": frm.is_active},
        "to": {"id": str(to.id), "name": to.display_name, "email": to.email},
        "groups": groups,
        "total_moves": len(moves),
        "total_skipped": len(skips),
        "applied": applied,
    }


def _checked(db: Session, payload: HandoverRequest) -> tuple[User, User, set[str]]:
    unknown = [s for s in payload.scopes if s not in SCOPES]
    if unknown:
        raise HTTPException(422, f"Unknown responsibility: {', '.join(unknown)}")
    if payload.from_user_id == payload.to_user_id:
        raise HTTPException(422, "Choose two different people")
    frm = _person(db, payload.from_user_id, incoming=False)
    to = _person(db, payload.to_user_id, incoming=True)
    return frm, to, set(payload.scopes)


@router.post("/preview")
def preview_handover(payload: HandoverRequest, db: DB, user: Manager):
    """What this handover would change, and what it would leave alone. Writes nothing."""
    frm, to, scopes = _checked(db, payload)
    moves, skips = _plan(db, frm, to, scopes)
    return _report(frm, to, scopes, moves, skips, applied=False)


@router.post("/apply", dependencies=[Depends(require_csrf)])
def apply_handover(payload: HandoverRequest, db: DB, user: Manager):
    """Carry out the handover: one transaction, one audit entry, one notification."""
    from app.issues.service import _lock_issue_ticket_numbers
    from app.notifications import service as notify

    frm, to, scopes = _checked(db, payload)
    # Routing decides who an incoming ticket goes to, so the plan is made and applied under the
    # same lock ticket creation takes. Without it a ticket raised mid-handover could be routed
    # by rules that are half moved.
    _lock_issue_ticket_numbers(db)
    moves, skips = _plan(db, frm, to, scopes)
    if not moves:
        return _report(frm, to, scopes, moves, skips, applied=True)

    for move in moves:
        if move.apply is not None:
            move.apply()

    summary = {scope: len([m for m in moves if m.scope == scope]) for scope in SCOPES
               if any(m.scope == scope for m in moves)}
    db.add(AuditLog(
        user_id=user.id, actor_name=user.display_name, action="Handed over responsibilities",
        module="Login access", entity_type="user", entity_id=str(frm.id),
        before_state={"holder": frm.display_name, "holder_id": str(frm.id)},
        after_state={"holder": to.display_name, "holder_id": str(to.id), "moved": summary},
        metadata_json={"from_email": frm.email, "to_email": to.email,
                       "scopes": sorted(scopes), "moved": len(moves), "skipped": len(skips),
                       "skips": [{"what": s.what, "reason": s.reason} for s in skips[:40]]},
    ))
    try:
        db.flush()
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            409,
            "Another change took one of these responsibilities first. Nothing was handed over; "
            "preview it again.",
        ) from exc
    invalidate_responsibility_cache()

    # The person taking this on has to know. It must never undo the handover, so it commits
    # separately and a failure to write it is swallowed.
    try:
        notify.create_notification(
            db, user_id=to.id, event_type="responsibility_handover",
            title="You have taken over responsibilities",
            message=(f"{frm.display_name or 'An Assignee'}'s "
                     + ", ".join(SCOPES[s].lower() for s in SCOPES if s in summary)
                     + f" moved to you — {len(moves)} item{'' if len(moves) == 1 else 's'}."),
            target_type="user", target_id=str(to.id),
        )
        db.commit()
    except Exception:  # noqa: BLE001 - a missing notification must not undo a completed handover
        db.rollback()
    return _report(frm, to, scopes, moves, skips, applied=True)
