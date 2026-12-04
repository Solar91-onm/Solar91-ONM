"""Movable Assets: how many units of each named part every plant holds.

Reading follows plant scope (same helpers as Asset & Warranty). Direct edits need
``plants.manage``; Site Engineer edits are stored as approval requests before they
change the saved counts. A part is just a name; the page's columns are the distinct names stored here.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.models import AuditLog, MovableAsset, MovableAssetEdit, Plant, User
from app.core.security import get_current_user, require_csrf, require_permission
from app.plants.scope import plant_for_code, visible_plants

router = APIRouter(prefix="/api/movable-assets", tags=["Movable Assets"])

MAX_PARTS = 100
MAX_UNITS = 1_000_000


def _clean_part(value: str) -> str:
    part = re.sub(r"\s+", " ", str(value or "")).strip()
    if not part:
        raise HTTPException(422, "Part name is required")
    if len(part) > 160:
        raise HTTPException(422, "Part name must be 160 characters or fewer")
    return part


def _canonical(db: Session, part: str) -> str:
    """Reuse the spelling already stored, so 'Ladder' and 'ladder' stay one column."""
    wanted = part.lower()
    for (existing,) in db.execute(select(MovableAsset.part).distinct()):
        if existing.lower() == wanted:
            return existing
    return part


class UnitsIn(BaseModel):
    site_code: str = Field(min_length=1, max_length=40)
    part: str
    units: int = Field(ge=0, le=MAX_UNITS)


class PartIn(BaseModel):
    part: str


class UnitItem(BaseModel):
    part: str
    units: int = Field(ge=0, le=MAX_UNITS)


class PlantUnitsIn(BaseModel):
    site_code: str = Field(min_length=1, max_length=40)
    items: list[UnitItem] = Field(min_length=1, max_length=MAX_PARTS)


class EditReviewIn(BaseModel):
    decision: str = Field(pattern=r"^(approve|reject)$")
    reason: str | None = Field(default=None, max_length=4000)

    @model_validator(mode="after")
    def rejection_has_reason(self):
        if self.decision == "reject" and not (self.reason or "").strip():
            raise ValueError("A reason is required when rejecting an edit")
        return self


def _can_review(user: User) -> bool:
    return bool(user.is_active and user.role in {"O&M Head", "Assignee"})


def _validated_items(db: Session, items: list[UnitItem]) -> dict[str, int]:
    known = {part.lower(): part for (part,) in db.execute(select(MovableAsset.part).distinct())}
    wanted: dict[str, int] = {}
    for item in items:
        clean = _clean_part(item.part)
        part = known.get(clean.lower())
        if part is None:
            raise HTTPException(422, f'Unknown part "{clean}". Reload the page and try again.')
        if part in wanted:
            raise HTTPException(422, f'Part "{part}" was sent twice')
        wanted[part] = item.units
    return wanted


def _asset_rows(db: Session, plant_id, parts: list[str], *, lock: bool = False) -> dict[str, MovableAsset]:
    if not parts:
        return {}
    stmt = select(MovableAsset).where(
        MovableAsset.plant_id == plant_id, MovableAsset.part.in_(parts)
    )
    if lock:
        stmt = stmt.with_for_update()
    return {row.part: row for row in db.scalars(stmt)}


def _submit_engineer_edit(
    db: Session, user: User, plant: Plant, items: list[UnitItem],
) -> dict:
    locked_plant = db.scalar(select(Plant).where(Plant.id == plant.id).with_for_update())
    if locked_plant is None:
        raise HTTPException(404, "Plant not found")
    pending = db.scalar(select(MovableAssetEdit.id).where(
        MovableAssetEdit.plant_id == plant.id, MovableAssetEdit.status == "Pending"
    ).limit(1))
    if pending:
        raise HTTPException(409, "This plant already has a Movable Assets edit awaiting review")

    wanted = _validated_items(db, items)
    rows = _asset_rows(db, plant.id, list(wanted))
    changes = [
        {"part": part, "from": rows[part].units if part in rows else None, "to": units}
        for part, units in wanted.items()
        if (rows[part].units if part in rows else None) != units
    ]
    if not changes:
        raise HTTPException(422, "There are no quantity changes to submit")

    edit = MovableAssetEdit(
        plant_id=plant.id, submitted_by_id=user.id, submitted_name=user.display_name,
        changes=changes, status="Pending",
    )
    db.add(edit)
    db.flush()
    db.add(AuditLog(
        user_id=user.id, actor_name=user.display_name,
        action="Submitted movable asset edit for approval", module="Movable Assets",
        entity_type="movable_asset_edit", entity_id=str(edit.id),
        metadata_json={"site_code": plant.site_code, "changes": changes},
    ))
    from app.notifications.service import notify_users, users_with_role
    notify_users(
        db, users_with_role(db, {"O&M Head", "Assignee"}),
        event_type="movable_asset_edit_pending",
        title="Movable Assets edit awaiting approval",
        message=f"{plant.site_code} · {plant.plant_name} · {user.display_name} submitted quantity changes.",
        target_type="movable_asset", target_id=str(edit.id),
        dedupe_key=f"movable-asset-edit:{edit.id}:pending",
        payload={"page": "movable-assets", "site_code": plant.site_code, "plant_id": str(plant.id)},
    )
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "This plant already has a Movable Assets edit awaiting review") from exc
    return {
        "id": str(edit.id), "status": edit.status, "siteCode": plant.site_code,
        "changed": len(changes), "changes": changes,
    }


@router.get("")
def list_units(db: Annotated[Session, Depends(get_db)], user: Annotated[User, Depends(get_current_user)],
               site_code: str | None = None):
    """Every (plant, part, units) in the caller's scope, plus the part names for the columns."""
    plants = {p.id: p for p in ([plant_for_code(db, user, site_code)] if site_code else visible_plants(db, user))}
    if not plants:
        return {"parts": [], "records": [], "pendingChanges": []}
    rows = list(db.scalars(select(MovableAsset).where(MovableAsset.plant_id.in_(list(plants)))))
    # Columns come from the whole table, so a plant that holds nothing still shows the same columns.
    parts = sorted({r for (r,) in db.execute(select(MovableAsset.part).distinct())}, key=str.lower)
    edits_stmt = select(MovableAssetEdit).where(
        MovableAssetEdit.plant_id.in_(list(plants)),
        MovableAssetEdit.status == "Pending",
    ).order_by(MovableAssetEdit.created_at.desc())
    if not _can_review(user):
        edits_stmt = edits_stmt.where(MovableAssetEdit.submitted_by_id == user.id)
    pending_changes = [{
        "id": str(edit.id),
        "siteCode": plants[edit.plant_id].site_code,
        "plantName": plants[edit.plant_id].plant_name,
        "submittedBy": edit.submitted_name,
        "createdAt": edit.created_at.isoformat() if edit.created_at else None,
        "changes": edit.changes or [],
        "canReview": _can_review(user),
    } for edit in db.scalars(edits_stmt)]
    return {
        "parts": parts,
        "records": [{"siteCode": plants[r.plant_id].site_code, "part": r.part, "units": r.units} for r in rows],
        "pendingChanges": pending_changes,
    }


@router.put("", dependencies=[Depends(require_csrf)])
def set_units(body: UnitsIn, db: Annotated[Session, Depends(get_db)],
              user: Annotated[User, Depends(require_permission("plants.manage"))]):
    plant = plant_for_code(db, user, body.site_code)
    db.scalar(select(Plant).where(Plant.id == plant.id).with_for_update())
    if db.scalar(select(MovableAssetEdit.id).where(
        MovableAssetEdit.plant_id == plant.id, MovableAssetEdit.status == "Pending"
    ).limit(1)):
        raise HTTPException(409, "Review the pending Movable Assets edit before making direct changes")
    part = _canonical(db, _clean_part(body.part))
    row = db.scalar(select(MovableAsset).where(MovableAsset.plant_id == plant.id, MovableAsset.part == part))
    if row is None:
        row = MovableAsset(plant_id=plant.id, part=part, units=body.units, updated_by=user.id)
        db.add(row)
    else:
        row.units = body.units
        row.updated_by = user.id
    db.add(AuditLog(user_id=user.id, actor_name=user.display_name, action="Updated movable asset units",
                    module="Movable Assets",
                    metadata_json={"site_code": plant.site_code, "part": part, "units": body.units}))
    db.commit()
    return {"siteCode": plant.site_code, "part": part, "units": body.units}


@router.put("/plant", dependencies=[Depends(require_csrf)])
def set_plant_units(body: PlantUnitsIn, db: Annotated[Session, Depends(get_db)],
                    user: Annotated[User, Depends(get_current_user)]):
    """Save several parts for one plant in a single transaction (the Edit dialog).

    Only parts that already exist as columns are accepted, so a stale dialog cannot bring back a
    part someone else just removed.
    """
    plant = plant_for_code(db, user, body.site_code)
    if user.role == "Site Engineer":
        return _submit_engineer_edit(db, user, plant, body.items)
    if user.role != "O&M Head" or not user.is_active:
        raise HTTPException(403, "Only a Site Engineer may submit an edit or the O&M Head may save directly")
    db.scalar(select(Plant).where(Plant.id == plant.id).with_for_update())
    if db.scalar(select(MovableAssetEdit.id).where(
        MovableAssetEdit.plant_id == plant.id, MovableAssetEdit.status == "Pending"
    ).limit(1)):
        raise HTTPException(409, "Review the pending Movable Assets edit before making direct changes")
    wanted = _validated_items(db, body.items)
    rows = _asset_rows(db, plant.id, list(wanted), lock=True)
    changes = []
    for part, units in wanted.items():
        row = rows.get(part)
        if row is None:
            db.add(MovableAsset(plant_id=plant.id, part=part, units=units, updated_by=user.id))
            changes.append({"part": part, "from": None, "to": units})
        elif row.units != units:
            changes.append({"part": part, "from": row.units, "to": units})
            row.units = units
            row.updated_by = user.id
    if changes:
        db.add(AuditLog(user_id=user.id, actor_name=user.display_name, action="Updated movable asset units",
                        module="Movable Assets", metadata_json={"site_code": plant.site_code, "changes": changes}))
    db.commit()
    return {"siteCode": plant.site_code, "changed": len(changes),
            "records": [{"part": p, "units": u} for p, u in wanted.items()]}


@router.post("/plant-edits/{edit_id}/review", dependencies=[Depends(require_csrf)])
def review_plant_edit(
    edit_id: str,
    body: EditReviewIn,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_current_user)],
):
    if not _can_review(user):
        raise HTTPException(403, "Only an active Assignee or O&M Head may review Movable Assets edits")
    try:
        import uuid
        edit_uuid = uuid.UUID(edit_id)
    except ValueError as exc:
        raise HTTPException(404, "Movable Assets edit not found") from exc
    plant_id = db.scalar(select(MovableAssetEdit.plant_id).where(MovableAssetEdit.id == edit_uuid))
    if plant_id is None:
        raise HTTPException(404, "Movable Assets edit not found")
    plant = db.scalar(select(Plant).where(Plant.id == plant_id).with_for_update())
    edit = db.scalar(select(MovableAssetEdit).where(MovableAssetEdit.id == edit_uuid).with_for_update())
    if plant is None or edit is None:
        raise HTTPException(404, "Movable Assets edit not found")
    if edit.status != "Pending":
        raise HTTPException(409, "This Movable Assets edit has already been reviewed")

    now = datetime.now(timezone.utc)
    before = {"status": edit.status, "changes": edit.changes}
    if body.decision == "approve":
        known = {part for (part,) in db.execute(select(MovableAsset.part).distinct())}
        changes = edit.changes or []
        parts = [str(change.get("part", "")) for change in changes]
        if len(set(parts)) != len(parts) or any(part not in known for part in parts):
            raise HTTPException(409, "A requested part is no longer available. Reject this edit and submit a new one.")
        rows = _asset_rows(db, plant.id, parts, lock=True)
        for change in changes:
            part = change["part"]
            current = rows[part].units if part in rows else None
            if current != change.get("from"):
                raise HTTPException(409, f"{part} changed after this request was submitted. Reject it and submit a new edit.")
        for change in changes:
            part, units = change["part"], int(change["to"])
            row = rows.get(part)
            if row is None:
                db.add(MovableAsset(
                    plant_id=plant.id, part=part, units=units, updated_by=edit.submitted_by_id
                ))
            else:
                row.units = units
                row.updated_by = edit.submitted_by_id
        edit.status = "Approved"
    else:
        edit.status = "Rejected"
        edit.review_note = (body.reason or "").strip()
    edit.reviewed_by_id = user.id
    edit.reviewed_name = user.display_name
    edit.reviewed_at = now
    edit.updated_at = now
    db.add(AuditLog(
        user_id=user.id, actor_name=user.display_name,
        action="Approved movable asset edit" if body.decision == "approve" else "Rejected movable asset edit",
        module="Movable Assets",
        entity_type="movable_asset_edit", entity_id=str(edit.id),
        before_state=before, after_state={"status": edit.status, "changes": edit.changes},
        metadata_json={"site_code": plant.site_code, "reason": edit.review_note},
    ))
    submitter = db.get(User, edit.submitted_by_id) if edit.submitted_by_id else None
    if submitter and submitter.is_active:
        from app.notifications.service import notify_users
        notify_users(
            db, [submitter],
            event_type="movable_asset_edit_reviewed",
            title=f"Movable Assets edit {edit.status.lower()}",
            message=f"{plant.site_code} · {plant.plant_name} · {edit.status.lower()} by {user.display_name}."
                + (f" Reason: {edit.review_note}" if edit.review_note else ""),
            target_type="movable_asset", target_id=str(edit.id),
            dedupe_key=f"movable-asset-edit:{edit.id}:reviewed",
            payload={"page": "movable-assets", "site_code": plant.site_code, "plant_id": str(plant.id)},
        )
    db.commit()
    return {"id": str(edit.id), "status": edit.status, "reviewedBy": edit.reviewed_name}


@router.post("/parts", status_code=201, dependencies=[Depends(require_csrf)])
def add_part(body: PartIn, db: Annotated[Session, Depends(get_db)],
             user: Annotated[User, Depends(require_permission("plants.manage"))]):
    """Add a part column: every plant in scope gets a 0-unit row, which they then fill in."""
    part = _canonical(db, _clean_part(body.part))
    existing = {r for (r,) in db.execute(select(MovableAsset.part).distinct())}
    if part not in existing and len(existing) >= MAX_PARTS:
        raise HTTPException(422, f"At most {MAX_PARTS} different parts are supported")
    created = 0
    for plant in visible_plants(db, user):
        has = db.scalar(select(MovableAsset.id).where(MovableAsset.plant_id == plant.id, MovableAsset.part == part))
        if has is None:
            db.add(MovableAsset(plant_id=plant.id, part=part, units=0, updated_by=user.id))
            created += 1
    db.add(AuditLog(user_id=user.id, actor_name=user.display_name, action="Added movable asset part",
                    module="Movable Assets", metadata_json={"part": part, "plants": created}))
    db.commit()
    return {"part": part, "plantsAdded": created}


@router.delete("/parts", dependencies=[Depends(require_csrf)])
def delete_part(part: str, db: Annotated[Session, Depends(get_db)],
                user: Annotated[User, Depends(require_permission("plants.manage"))]):
    """Remove a part column for the plants in the caller's scope."""
    part = _canonical(db, _clean_part(part))
    ids = sorted((p.id for p in visible_plants(db, user)), key=str)
    if ids:
        list(db.scalars(select(Plant.id).where(Plant.id.in_(ids)).order_by(Plant.id).with_for_update()))
    pending = list(db.scalars(select(MovableAssetEdit).where(
        MovableAssetEdit.plant_id.in_(ids), MovableAssetEdit.status == "Pending"
    ))) if ids else []
    if any(part == change.get("part") for edit in pending for change in (edit.changes or [])):
        raise HTTPException(409, "Review pending Movable Assets edits before removing this part")
    rows = list(db.scalars(select(MovableAsset).where(MovableAsset.plant_id.in_(ids), MovableAsset.part == part))) if ids else []
    for row in rows:
        db.delete(row)
    db.add(AuditLog(user_id=user.id, actor_name=user.display_name, action="Removed movable asset part",
                    module="Movable Assets", metadata_json={"part": part, "rows": len(rows)}))
    db.commit()
    return {"part": part, "removed": len(rows)}