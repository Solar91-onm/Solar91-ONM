"""The Requirements page: equipment catalogue, plant quantities, and raising a requirement.

A requirement raised here is an ordinary ``MaterialRequest`` (migration 071), so it is reviewed,
fulfilled and cancelled through the existing ``/api/inventory/requests`` routes and their
maker-checker rule. This module adds only what that table does not hold: which catalogue row and
make were asked for.

Scope follows the inventory module: a plant outside the caller's scope is a 404, so the API never
confirms that it exists.

Who may change a plant's number of items (migrations 075, 077):

* Those who manage requirements -- O&M Head, Assignee, Administration -- save directly, always.
* A Site Engineer's **first** entry for an item at their own plant is saved directly too: there is
  nothing yet to overwrite, and a blank nobody may fill in stays blank.
* A Site Engineer changing a number somebody has already entered proposes it instead. It is written
  only when an O&M Head or Assignee approves it, they are notified that it is waiting, and nobody
  approves their own.

Every one of those, saved or proposed, is recorded in ``requirement_quantity_changes``, which is
what the history on Spare Parts > All Plants reads.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.fastjson import json_response
from app.core.models import (AuditLog, InventoryCatalogue, MaterialRequest, MaterialRequestDetail,
                             Plant, PlantRequirementQuantity, RequirementCatalogueItem,
                             RequirementQuantityChange, RequirementTicket, User)
from app.core.security import require_csrf, require_permission, user_scoped_plant_ids
from app.inventory import service as inventory
from app.notifications import service as notify
from app.requirements import quantities

router = APIRouter(prefix="/api/requirements", tags=["Requirements"])

DB = Annotated[Session, Depends(get_db)]
Viewer = Annotated[User, Depends(require_permission("requirements.view"))]
Submitter = Annotated[User, Depends(require_permission("inventory.submit"))]
Manager = Annotated[User, Depends(require_permission("requirements.manage"))]
Proposer = Annotated[User, Depends(require_permission("requirements.create"))]
# O&M Head and Assignee only: Administration manages requirements but does not approve changes.
Approver = Annotated[User, Depends(require_permission("requirements.approve"))]

StatusGroup = Literal["pending", "approved", "in_progress", "completed", "rejected"]
STATUS_GROUPS: dict[str, tuple[str, ...]] = {
    "pending": inventory.OPEN_REQUEST_STATUSES,
    "approved": ("Approved",),
    "in_progress": ("Awaiting Stock", "Partially Fulfilled", "Issued"),
    "completed": ("Completed",),
    "rejected": ("Rejected",),
}
_GROUP_OF = {status: group for group, statuses in STATUS_GROUPS.items() for status in statuses}
# Raised and not finished. The same statuses the sidebar badge counts
# (app/notifications/router.py), so the page and the badge always show one number.
UNFINISHED = ("Submitted", "Under Review", "Need More Information",
              "Approved", "Awaiting Stock", "Partially Fulfilled")
# A number change that went for approval, as against one saved at once ("Saved", migration 077).
PROPOSAL_STATUSES = ("Pending", "Approved", "Rejected", "Withdrawn")


def _number(value) -> int | float | None:
    if value is None:
        return None
    amount = Decimal(str(value))
    return int(amount) if amount == amount.to_integral_value() else float(amount)


def _like(term: str) -> str:
    escaped = term.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _in_scope(column, scope: set | None) -> list:
    return [] if scope is None else [column.in_(scope)]


def _plant_or_404(db: Session, user: User, plant_id: UUID) -> Plant:
    scope = user_scoped_plant_ids(db, user)
    plant = db.get(Plant, plant_id) if scope is None or plant_id in scope else None
    if plant is None:
        raise HTTPException(404, "Plant not found")
    return plant


def _item_of_request():
    """The catalogue row a request is for: recorded on the request, or found through the shared
    inventory item for a request raised before details were recorded."""
    return func.coalesce(MaterialRequestDetail.item_id, RequirementCatalogueItem.id)


def _requests_by_item(db: Session, filters: list) -> list:
    item = _item_of_request()
    return db.execute(
        select(MaterialRequest.plant_id, item.label("item_id"), MaterialRequest.status,
               func.count().label("count"))
        .outerjoin(MaterialRequestDetail, MaterialRequestDetail.request_id == MaterialRequest.id)
        .outerjoin(RequirementCatalogueItem,
                   RequirementCatalogueItem.inventory_catalogue_id == MaterialRequest.catalogue_id)
        .where(*filters).group_by(MaterialRequest.plant_id, item, MaterialRequest.status)).all()


def _open_tickets(db: Session, scope: set | None) -> dict[UUID | None, int]:
    return dict(db.execute(
        select(RequirementTicket.plant_id, func.count())
        # A ticket an O&M Head has removed (migration 078) counts nowhere.
        .where(RequirementTicket.status == "Open", RequirementTicket.deleted_at.is_(None),
               *_in_scope(RequirementTicket.plant_id, scope))
        .group_by(RequirementTicket.plant_id)).all())


def _pending_changes(db: Session, user: User, plant_ids: list) -> dict:
    """Per plant: {item id: the change waiting for approval}. Empty until migration 075 is run,
    so the rest of the page keeps working without it."""
    if not plant_ids:
        return {}
    try:
        rows = db.execute(
            select(RequirementQuantityChange, User.display_name)
            .outerjoin(User, User.id == RequirementQuantityChange.requested_by)
            .where(RequirementQuantityChange.status == "Pending",
                   RequirementQuantityChange.plant_id.in_(plant_ids))).all()
    except SQLAlchemyError:
        db.rollback()
        return {}
    out: dict = defaultdict(dict)
    for change, name in rows:
        out[change.plant_id][str(change.item_id)] = {
            "id": str(change.id), "quantity": _number(change.quantity), "make": change.make,
            "note": change.note, "requestedBy": name, "createdAt": change.created_at,
            "isMine": change.requested_by == user.id}
    return out


def _pending_change_count(db: Session, scope: set | None) -> int:
    try:
        return int(db.scalar(select(func.count(RequirementQuantityChange.id)).where(
            RequirementQuantityChange.status == "Pending",
            *_in_scope(RequirementQuantityChange.plant_id, scope))) or 0)
    except SQLAlchemyError:
        db.rollback()
        return 0


# ── Reading ─────────────────────────────────────────────────────────────────────────────────

@router.get("/catalogue")
def read_catalogue(db: DB, user: Viewer):
    """The whole hierarchy in workbook order. The same for every plant, and small, so the page
    reads it once and searches it locally."""
    return json_response({"items": [
        {"id": str(i.id), "category": i.category, "equipment": i.equipment,
         "specification": i.specification, "makes": i.makes or [], "unit": i.unit,
         "wholeOnly": quantities.whole_only(i.unit)}
        for i in quantities.catalogue(db)]})


@router.get("/overview")
def read_overview(db: DB, user: Viewer):
    """The figures around the table, for the plants this user may see."""
    scope = user_scoped_plant_ids(db, user)
    items = quantities.catalogue(db)
    plant_ids = list(db.scalars(select(Plant.id).where(*_in_scope(Plant.id, scope))))
    known = quantities.for_plants(db, items, plant_ids)
    recorded = {pid: len(entry["items"]) for pid, entry in known.items()}

    category_of = {i.id: i.category for i in items}
    recorded_by_category: dict[str, int] = defaultdict(int)
    for entry in known.values():
        for item_id in entry["items"]:
            recorded_by_category[category_of[item_id]] += 1

    groups = {group: 0 for group in STATUS_GROUPS}
    unfinished, open_by_category = 0, defaultdict(int)
    for row in _requests_by_item(db, _in_scope(MaterialRequest.plant_id, scope)):
        if row.status in _GROUP_OF:
            groups[_GROUP_OF[row.status]] += row.count
        if row.status in UNFINISHED:
            unfinished += row.count
            if row.item_id in category_of:
                open_by_category[category_of[row.item_id]] += row.count
    older = sum(_open_tickets(db, scope).values())
    changes = _pending_change_count(db, scope)
    return json_response({
        "plants": len(plant_ids),
        "equipment": len({(i.category, i.equipment) for i in items}),
        "subParts": len(items),
        # The sidebar badge counts the same three things (app/notifications/router.py).
        "pending": unfinished + older + changes,
        "olderTickets": older,
        "pendingChanges": changes,
        "requests": groups,
        "openByCategory": dict(open_by_category),
        "recordedByCategory": dict(recorded_by_category),
        "coverage": {
            "plantsWithQuantities": sum(1 for n in recorded.values() if n),
            "plantsWithout": sum(1 for n in recorded.values() if not n),
            "recorded": sum(recorded.values()),
            "possible": len(items) * len(plant_ids),
        },
    })


@router.get("/plants")
def read_plants(db: DB, user: Viewer, q: str | None = Query(None, max_length=80),
                plant_id: UUID | None = None, status_group: StatusGroup | None = None,
                coverage: Literal["recorded", "missing"] | None = None,
                detail: bool = False,
                offset: int = Query(0, ge=0), limit: int = Query(10, ge=1, le=50)):
    """One page of plants, each with its own counts.

    With ``detail`` each plant also carries its own quantities and open requests by catalogue
    item, the same fields as /plants/{id}/items, so the all-plants matrix fills one page of plants
    in one request. A page is at most 50 plants, so the answer stays small.
    """
    scope = user_scoped_plant_ids(db, user)
    filters = _in_scope(Plant.id, scope)
    if q and q.strip():
        filters.append(or_(Plant.site_code.ilike(_like(q), escape="\\"),
                           Plant.plant_name.ilike(_like(q), escape="\\")))
    if plant_id:
        filters.append(Plant.id == plant_id)
    if status_group:
        filters.append(Plant.id.in_(select(MaterialRequest.plant_id)
                                    .where(MaterialRequest.status.in_(STATUS_GROUPS[status_group]))))
    items = quantities.catalogue(db)
    columns = select(Plant.id, Plant.site_code, Plant.plant_name).where(*filters).order_by(Plant.site_code, Plant.id)
    if coverage:
        # Whether a plant has quantities depends on matching its BOM, which SQL cannot do. The
        # result per plant is cached, so this reads only the plants whose BOM has changed.
        every = db.execute(columns).all()
        known = quantities.for_plants(db, items, [p.id for p in every])
        every = [p for p in every if bool(known[p.id]["items"]) == (coverage == "recorded")]
        total, page = len(every), every[offset:offset + limit]
    else:
        total = int(db.scalar(select(func.count(Plant.id)).where(*filters)) or 0)
        page = db.execute(columns.offset(offset).limit(limit)).all()
        known = quantities.for_plants(db, items, [p.id for p in page])
    ids = [p.id for p in page]
    pending, matching = defaultdict(int), defaultdict(set)
    by_item: dict = defaultdict(lambda: defaultdict(lambda: defaultdict(int)))
    if ids:
        for row in _requests_by_item(db, [MaterialRequest.plant_id.in_(ids)]):
            if row.status in UNFINISHED:
                pending[row.plant_id] += row.count
            if detail and row.item_id and row.status in _GROUP_OF:
                by_item[row.plant_id][str(row.item_id)][_GROUP_OF[row.status]] += row.count
            if status_group and _GROUP_OF.get(row.status) == status_group and row.item_id:
                matching[row.plant_id].add(str(row.item_id))
        for pid, count in _open_tickets(db, set(ids)).items():
            pending[pid] += count
    changes = _pending_changes(db, user, ids) if detail else {}
    rows = []
    for p in page:
        row = {"id": str(p.id), "siteCode": p.site_code, "name": p.plant_name,
               "recorded": len(known[p.id]["items"]), "pending": pending[p.id],
               "statusItems": sorted(matching[p.id]) if status_group else None}
        if detail:
            row["items"] = _items_payload(known[p.id]["items"])
            row["requests"] = {item: dict(counts) for item, counts in by_item[p.id].items()}
            row["unusedBomLines"] = known[p.id]["unusedBomLines"]
            row["changes"] = changes.get(p.id, {})
        rows.append(row)
    return json_response({"total": total, "offset": offset, "limit": limit, "plants": rows})


def _items_payload(items: dict) -> dict:
    return {str(i): {"quantity": _number(v["quantity"]), "make": v["make"],
                     "source": v["source"], "version": v["version"]} for i, v in items.items()}


@router.get("/plants/{plant_id}/items")
def read_plant_items(plant_id: UUID, db: DB, user: Viewer):
    """What is known about one plant: quantities, makes and open requests, by catalogue item.

    An item that is absent has no recorded quantity. It is never reported as zero.
    """
    return json_response(_plant_items(db, user, _plant_or_404(db, user, plant_id)))


def _plant_items(db: Session, user: User, plant: Plant) -> dict:
    """One plant's numbers as the page reads them. Separate from the route so a save can answer
    with the same payload, rather than the page having to ask for it again."""
    known = quantities.for_plants(db, quantities.catalogue(db), [plant.id])[plant.id]
    requests: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for row in _requests_by_item(db, [MaterialRequest.plant_id == plant.id]):
        if row.item_id and row.status in _GROUP_OF:
            requests[str(row.item_id)][_GROUP_OF[row.status]] += row.count
    return {
        "plantId": str(plant.id), "siteCode": plant.site_code, "name": plant.plant_name,
        "items": _items_payload(known["items"]),
        "requests": {item: dict(counts) for item, counts in requests.items()},
        "unusedBomLines": known["unusedBomLines"],
        "changes": _pending_changes(db, user, [plant.id]).get(plant.id, {}),
    }


# ── Quantities ──────────────────────────────────────────────────────────────────────────────

class QuantityIn(BaseModel):
    # None removes the entered figure, so the plant's BOM is used again.
    quantity: Decimal | None = Field(default=None, ge=0, le=Decimal("99999999"), decimal_places=3)
    make: str | None = Field(default=None, max_length=160)
    version: int = Field(default=0, ge=0)


def _active_item(db: Session, item_id: UUID) -> RequirementCatalogueItem:
    item = db.get(RequirementCatalogueItem, item_id)
    if item is None or not item.is_active:
        raise HTTPException(404, "Catalogue item not found")
    return item


def _check_whole(item: RequirementCatalogueItem, quantity: Decimal | None) -> None:
    if quantity is not None and quantities.whole_only(item.unit) and quantity % 1:
        raise HTTPException(422, "Enter a whole number of items")


def _write_quantity(db: Session, actor: User, plant: Plant, item: RequirementCatalogueItem,
                    row: PlantRequirementQuantity | None, quantity: Decimal | None, make: str | None,
                    action: str, extra: dict | None = None) -> None:
    """Write (or with ``quantity`` None remove) a plant's own figure for one item, with its audit
    entry. The caller commits."""
    before = {"quantity": _number(row.quantity), "make": row.make} if row else None
    if quantity is None:
        if row is not None:
            db.delete(row)
    elif row is None:
        db.add(PlantRequirementQuantity(plant_id=plant.id, item_id=item.id, quantity=quantity,
                                        make=make, updated_by=actor.id))
    else:
        row.quantity, row.make, row.updated_by = quantity, make, actor.id
        row.row_version += 1
    db.add(AuditLog(user_id=actor.id, actor_name=actor.display_name, module="Requirements",
                    action=action, entity_type="plant_requirement_quantity",
                    entity_id=str(item.id), before_state=before,
                    after_state=None if quantity is None
                    else {"quantity": _number(quantity), "make": make},
                    metadata_json={"site_code": plant.site_code, "equipment": item.equipment,
                                   "specification": item.specification, **(extra or {})}))


def _manual_row(db: Session, plant_id: UUID, item_id: UUID) -> PlantRequirementQuantity | None:
    return db.scalar(select(PlantRequirementQuantity).where(
        PlantRequirementQuantity.plant_id == plant_id,
        PlantRequirementQuantity.item_id == item_id).with_for_update())


def _shown_now(db: Session, plant_id: UUID, item_id: UUID) -> dict | None:
    """The figure the page shows for one plant item right now, whatever it comes from."""
    return quantities.for_plants(db, quantities.catalogue(db), [plant_id])[plant_id]["items"].get(item_id)


def _record_saved(db: Session, actor: User, plant: Plant, item: RequirementCatalogueItem,
                  quantity: Decimal | None, make: str | None, before: dict | None) -> None:
    """Keep a save in the history beside the changes that waited for approval (migration 077).

    ``Saved`` means applied at once by someone who did not need approval for it: a manager, or a
    Site Engineer filling in an item that had no entered number yet.

    Called *after* the number itself is committed, and it commits separately: a history row that
    cannot be written must never undo the number somebody entered on site. Without migrations 075
    and 077 there is nowhere to write it, and the save still stands.
    """
    db.add(RequirementQuantityChange(
        plant_id=plant.id, item_id=item.id, quantity=quantity, make=make, note=None,
        status="Saved", requested_by=actor.id,
        previous_quantity=before["quantity"] if before else None,
        previous_make=before["make"] if before else None,
        previous_source=before["source"] if before else None))
    try:
        db.commit()
    except SQLAlchemyError:
        db.rollback()


def _notify_approvers(db: Session, actor: User, plant: Plant, item: RequirementCatalogueItem,
                      change: RequirementQuantityChange, before: dict | None) -> None:
    """Tell the people who can decide it that a number is waiting on them.

    Every O&M Head, plus the Assignees responsible for that plant -- the same audience that
    approves it. The person who asked is never told about their own request. This only informs:
    the route itself still checks scope and permission when they act on it.
    """
    was = "not recorded" if not before else _figure(before["quantity"], before["make"], item.unit)
    now = _figure(change.quantity, change.make, item.unit)
    audience = [person for person in
                list(notify.users_with_role(db, {"O&M Head"})) +
                notify.plant_responsible_users(db, plant_id=plant.id)
                if person.id != actor.id]
    notify.notify_users(
        db, audience,
        event_type="requirement_quantity_change_proposed",
        title="Number of items changed - approval needed",
        message=(f"{plant.site_code} - {item.equipment} {item.specification}: {was} to {now}, "
                 f"by {actor.display_name}."),
        target_type="requirement_quantity_change", target_id=str(change.id),
        dedupe_key=f"requirement_quantity_change:{change.id}",
        # Opens Spare Parts, where the change is decided. No site_code: this is not a plant page.
        payload={"page": "spare-parts"})


def _notify_decision(db: Session, actor: User, plant: Plant, item: RequirementCatalogueItem,
                     change: RequirementQuantityChange, approved: bool, note: str | None) -> None:
    """Tell whoever asked for the change what was decided, so the loop closes where it started."""
    if change.requested_by is None or change.requested_by == actor.id:
        return
    asker = db.get(User, change.requested_by)
    if asker is None or not asker.is_active:
        return
    figure = _figure(change.quantity, change.make, item.unit)
    notify.notify_users(
        db, [asker],
        event_type="requirement_quantity_change_approved" if approved
        else "requirement_quantity_change_rejected",
        title="Number of items " + ("approved" if approved else "not approved"),
        message=(f"{plant.site_code} - {item.equipment} {item.specification}: {figure} "
                 + ("is now the recorded number" if approved else "was not approved")
                 + f", by {actor.display_name}." + (f" {note}" if note else "")),
        target_type="requirement_quantity_change", target_id=str(change.id),
        dedupe_key=f"requirement_quantity_decision:{change.id}",
        payload={"page": "spare-parts"})


def _figure(quantity, make: str | None, unit: str | None) -> str:
    """A number and its make as a sentence reads it: ``1,150 Nos (Renew)``, or ``cleared``."""
    if quantity is None:
        return "cleared"
    text = f"{_number(quantity):,}" + (f" {unit}" if unit else "")
    return f"{text} ({make})" if make else text


@router.put("/plants/{plant_id}/items/{item_id}", dependencies=[Depends(require_csrf)])
def set_quantity(plant_id: UUID, item_id: UUID, data: QuantityIn, db: DB, user: Manager):
    """Record how many of one item a plant has, where its BOM does not say or says it unclearly."""
    plant = _plant_or_404(db, user, plant_id)
    item = _active_item(db, item_id)
    _check_whole(item, data.quantity)
    before = _shown_now(db, plant.id, item.id)
    row = _manual_row(db, plant.id, item.id)
    if (row.row_version if row else 0) != data.version:
        raise HTTPException(409, "Someone else changed this quantity. Reload the plant and try again.")
    make = " ".join((data.make or "").split()) or None
    _write_quantity(db, user, plant, item, row, data.quantity, make, "Set plant item quantity")
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Someone else changed this quantity. Reload the plant and try again.")
    _record_saved(db, user, plant, item, data.quantity, make, before)
    return json_response(_plant_items(db, user, plant))


# ── Changes that wait for approval ──────────────────────────────────────────────────────────

class ChangeIn(BaseModel):
    quantity: Decimal = Field(ge=0, le=Decimal("99999999"), decimal_places=3)
    make: str | None = Field(default=None, max_length=160)
    note: str | None = Field(default=None, max_length=1000)


class ReviewIn(BaseModel):
    decision: Literal["approve", "reject"]
    note: str | None = Field(default=None, max_length=1000)


def _change_out(change: RequirementQuantityChange, plant: Plant, item: RequirementCatalogueItem,
                names: dict, current: dict | None, user: User) -> dict:
    return {
        "id": str(change.id), "status": change.status,
        "plantId": str(plant.id), "siteCode": plant.site_code, "plantName": plant.plant_name,
        "itemId": str(item.id), "category": item.category, "equipment": item.equipment,
        "specification": item.specification, "unit": item.unit,
        "quantity": _number(change.quantity), "make": change.make, "note": change.note,
        "previous": {"quantity": _number(change.previous_quantity), "make": change.previous_make,
                     "source": change.previous_source},
        # What the plant shows now, which may have moved on since the change was proposed.
        "current": ({"quantity": _number(current["quantity"]), "make": current["make"],
                     "source": current["source"]} if current else None),
        "requestedBy": names.get(change.requested_by), "createdAt": change.created_at,
        "reviewedBy": names.get(change.reviewed_by), "reviewedAt": change.reviewed_at,
        "reviewNote": change.review_note,
        "isMine": change.requested_by == user.id,
    }


def _changes_out(db: Session, user: User, changes: list[RequirementQuantityChange]) -> list[dict]:
    if not changes:
        return []
    plants = {p.id: p for p in db.scalars(select(Plant).where(Plant.id.in_({c.plant_id for c in changes})))}
    items = {i.id: i for i in db.scalars(select(RequirementCatalogueItem).where(
        RequirementCatalogueItem.id.in_({c.item_id for c in changes})))}
    people = {c.requested_by for c in changes} | {c.reviewed_by for c in changes}
    people.discard(None)
    names = dict(db.execute(select(User.id, User.display_name).where(User.id.in_(people))).all()) if people else {}
    known = quantities.for_plants(db, quantities.catalogue(db), list(plants))
    return [_change_out(c, plants[c.plant_id], items[c.item_id], names,
                        known[c.plant_id]["items"].get(c.item_id), user)
            for c in changes if c.plant_id in plants and c.item_id in items]


@router.post("/plants/{plant_id}/items/{item_id}/changes", status_code=201,
             dependencies=[Depends(require_csrf)])
def propose_change(plant_id: UUID, item_id: UUID, data: ChangeIn, db: DB, user: Proposer):
    """Enter a plant's number of items (and make), or ask for the entered one to be changed.

    The first entry for an item is saved at once: there is nothing yet to overwrite, and a blank
    only an approver may fill in stays blank. Changing a number that is already entered needs an
    O&M Head or Assignee, who are told it is waiting (migration 077).
    """
    plant = _plant_or_404(db, user, plant_id)
    item = _active_item(db, item_id)
    _check_whole(item, data.quantity)
    make = " ".join((data.make or "").split()) or None
    note = (data.note or "").strip() or None
    current = _shown_now(db, plant.id, item.id)
    if current and Decimal(str(current["quantity"])) == data.quantity and (current["make"] or None) == make:
        raise HTTPException(422, "That is already the number recorded for this item.")

    # Nothing entered for this item yet -- not even by a manager -- so this entry is the first one
    # and stands on its own. ``_manual_row`` is the authority, not the figure read from the BOM.
    if _manual_row(db, plant.id, item.id) is None:
        _write_quantity(db, user, plant, item, None, data.quantity, make, "Set plant item quantity",
                        {"first_entry": True})
        try:
            db.commit()
        except IntegrityError:
            # Two first entries at once: the other one landed, so this is a change after all.
            db.rollback()
            raise HTTPException(409, "Someone else entered this number first. Reload and try again.")
        _record_saved(db, user, plant, item, data.quantity, make, current)
        return json_response({"saved": True, **_plant_items(db, user, plant)}, status_code=201)

    change = RequirementQuantityChange(
        plant_id=plant.id, item_id=item.id, quantity=data.quantity, make=make, note=note,
        status="Pending", requested_by=user.id,
        previous_quantity=current["quantity"] if current else None,
        previous_make=current["make"] if current else None,
        previous_source=current["source"] if current else None)
    db.add(change)
    db.add(AuditLog(user_id=user.id, actor_name=user.display_name, module="Requirements",
                    action="Proposed plant item quantity", entity_type="requirement_quantity_change",
                    entity_id=str(item.id),
                    before_state={"quantity": _number(current["quantity"]), "make": current["make"]} if current else None,
                    after_state={"quantity": _number(data.quantity), "make": make},
                    metadata_json={"site_code": plant.site_code, "equipment": item.equipment,
                                   "specification": item.specification, "note": note}))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "A change to this item is already waiting for approval.")
    except SQLAlchemyError:
        db.rollback()
        raise HTTPException(503, "Changes waiting for approval are not available yet: run migration 075.")
    db.refresh(change)
    # Told after it is safely stored, and never in a way that can lose the change: a notification
    # that cannot be written must not undo an entry somebody made on site.
    try:
        _notify_approvers(db, user, plant, item, change, current)
        db.commit()
    except SQLAlchemyError:
        db.rollback()
    return json_response({"change": _changes_out(db, user, [change])[0]}, status_code=201)


@router.get("/changes")
def read_changes(db: DB, user: Viewer,
                 status: Literal["Pending", "Approved", "Rejected", "Withdrawn", "all"] = "Pending",
                 plant_id: UUID | None = None,
                 offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=50)):
    """Proposed changes, newest first: by default the ones waiting for approval.

    Only the ones that went for approval. Entries saved at once are in the same table with status
    ``Saved`` (migration 077) and belong to the history, not to this list.
    """
    filters = _in_scope(RequirementQuantityChange.plant_id, user_scoped_plant_ids(db, user))
    if status != "all":
        filters.append(RequirementQuantityChange.status == status)
    else:
        filters.append(RequirementQuantityChange.status.in_(PROPOSAL_STATUSES))
    if plant_id:
        filters.append(RequirementQuantityChange.plant_id == plant_id)
    try:
        total = int(db.scalar(select(func.count(RequirementQuantityChange.id)).where(*filters)) or 0)
        rows = list(db.scalars(select(RequirementQuantityChange).where(*filters)
                               .order_by(RequirementQuantityChange.created_at.desc(),
                                         RequirementQuantityChange.id)
                               .offset(offset).limit(limit)))
    except SQLAlchemyError:
        db.rollback()
        raise HTTPException(503, "Changes waiting for approval are not available yet: run migration 075.")
    return json_response({"total": total, "offset": offset, "limit": limit,
                          "changes": _changes_out(db, user, rows)})


def _change_or_404(db: Session, user: User, change_id: UUID) -> RequirementQuantityChange:
    change = db.get(RequirementQuantityChange, change_id)
    scope = user_scoped_plant_ids(db, user)
    if change is None or (scope is not None and change.plant_id not in scope):
        raise HTTPException(404, "Change not found")
    return change


def _close_change(db: Session, change: RequirementQuantityChange, status: str, user: User,
                  note: str | None) -> None:
    """Move a waiting change on. Only one person can do it: a second answer finds it closed."""
    done = db.execute(update(RequirementQuantityChange)
                      .where(RequirementQuantityChange.id == change.id,
                             RequirementQuantityChange.status == "Pending")
                      .values(status=status, reviewed_by=user.id, review_note=note,
                              reviewed_at=datetime.now(timezone.utc), updated_at=func.now())
                      .execution_options(synchronize_session=False))
    if done.rowcount != 1:
        db.rollback()
        raise HTTPException(409, "This change has already been dealt with. Reload to see its status.")


@router.patch("/changes/{change_id}/review", dependencies=[Depends(require_csrf)])
def review_change(change_id: UUID, data: ReviewIn, db: DB, user: Approver):
    """Approve (the figure is written) or reject a proposed change."""
    change = _change_or_404(db, user, change_id)
    if change.status != "Pending":
        raise HTTPException(409, "This change has already been dealt with. Reload to see its status.")
    if change.requested_by == user.id:
        raise HTTPException(403, "A change cannot be approved or rejected by the person who proposed it.")
    note = (data.note or "").strip() or None
    if data.decision == "reject" and not note:
        raise HTTPException(422, "Give a reason for rejecting the change.")
    plant = _plant_or_404(db, user, change.plant_id)
    item = _active_item(db, change.item_id)
    _close_change(db, change, "Approved" if data.decision == "approve" else "Rejected", user, note)
    if data.decision == "approve":
        _write_quantity(db, user, plant, item, _manual_row(db, plant.id, item.id), change.quantity,
                        change.make, "Approved plant item quantity change",
                        {"change_id": str(change.id), "proposed_by": str(change.requested_by)})
    else:
        db.add(AuditLog(user_id=user.id, actor_name=user.display_name, module="Requirements",
                        action="Rejected plant item quantity change",
                        entity_type="requirement_quantity_change", entity_id=str(change.id),
                        before_state=None, after_state={"status": "Rejected", "note": note},
                        metadata_json={"site_code": plant.site_code, "equipment": item.equipment,
                                       "specification": item.specification}))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Someone else changed this quantity. Reload and try again.")
    db.refresh(change)
    # As with proposing: the decision is already stored, so telling the asker may not undo it.
    try:
        _notify_decision(db, user, plant, item, change, data.decision == "approve", note)
        db.commit()
    except SQLAlchemyError:
        db.rollback()
    return json_response({"change": _changes_out(db, user, [change])[0]})


@router.patch("/changes/{change_id}/withdraw", dependencies=[Depends(require_csrf)])
def withdraw_change(change_id: UUID, db: DB, user: Proposer):
    """The person who proposed a change takes it back before it is reviewed."""
    change = _change_or_404(db, user, change_id)
    if change.requested_by != user.id:
        raise HTTPException(403, "Only the person who proposed a change can withdraw it.")
    _close_change(db, change, "Withdrawn", user, None)
    db.commit()
    db.refresh(change)
    return json_response({"change": _changes_out(db, user, [change])[0]})


# ── The history of every entry and every decision ───────────────────────────────────────────

def _history_out(db: Session, rows: list[RequirementQuantityChange]) -> list[dict]:
    """The history rows as the page shows them. Deliberately not ``_changes_out``: that reads each
    plant's figures again to say what the number is *now*, which a history does not ask."""
    if not rows:
        return []
    plants = {p.id: p for p in db.scalars(select(Plant).where(Plant.id.in_({r.plant_id for r in rows})))}
    items = {i.id: i for i in db.scalars(select(RequirementCatalogueItem).where(
        RequirementCatalogueItem.id.in_({r.item_id for r in rows})))}
    people = ({r.requested_by for r in rows} | {r.reviewed_by for r in rows}) - {None}
    names = dict(db.execute(select(User.id, User.display_name).where(User.id.in_(people))).all()) if people else {}
    out = []
    for row in rows:
        plant, item = plants.get(row.plant_id), items.get(row.item_id)
        if plant is None or item is None:
            continue
        out.append({
            "id": str(row.id), "status": row.status,
            "plantId": str(plant.id), "siteCode": plant.site_code, "plantName": plant.plant_name,
            "itemId": str(item.id), "category": item.category, "equipment": item.equipment,
            "specification": item.specification, "unit": item.unit,
            "quantity": _number(row.quantity), "make": row.make, "note": row.note,
            "previous": {"quantity": _number(row.previous_quantity), "make": row.previous_make,
                         "source": row.previous_source},
            "enteredBy": names.get(row.requested_by), "enteredAt": row.created_at,
            "decidedBy": names.get(row.reviewed_by), "decidedAt": row.reviewed_at,
            "decisionNote": row.review_note,
        })
    return out


@router.get("/quantity-history")
def read_quantity_history(db: DB, user: Manager,
                          plant_id: UUID | None = None,
                          decided_by: UUID | None = None,
                          status: Literal["Saved", "Pending", "Approved",
                                          "Rejected", "Withdrawn"] | None = None,
                          offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=50)):
    """Every entry made to a plant's number of items and what became of it, newest first.

    For the three roles that manage requirements -- O&M Head, Administration and Assignee -- so
    that whoever approves these changes can also see what was approved. A Site Engineer has
    ``requirements.view`` only and does not reach this route; their own waiting changes are in
    ``/changes``.

    ``decided_by`` filters on the approver who decided it, so rows still waiting -- which nobody
    has decided -- are not among the results of such a filter.
    """
    filters = _in_scope(RequirementQuantityChange.plant_id, user_scoped_plant_ids(db, user))
    if plant_id:
        _plant_or_404(db, user, plant_id)
        filters.append(RequirementQuantityChange.plant_id == plant_id)
    if decided_by:
        filters.append(RequirementQuantityChange.reviewed_by == decided_by)
    if status:
        filters.append(RequirementQuantityChange.status == status)
    try:
        total = int(db.scalar(select(func.count(RequirementQuantityChange.id)).where(*filters)) or 0)
        rows = list(db.scalars(select(RequirementQuantityChange).where(*filters)
                               .order_by(RequirementQuantityChange.created_at.desc(),
                                         RequirementQuantityChange.id)
                               .offset(offset).limit(limit)))
        # Who has decided anything, for the filter itself: bounded by the number of approvers,
        # not by the number of entries.
        scope = _in_scope(RequirementQuantityChange.plant_id, user_scoped_plant_ids(db, user))
        approvers = db.execute(
            select(User.id, User.display_name)
            .join(RequirementQuantityChange, RequirementQuantityChange.reviewed_by == User.id)
            .where(*scope).group_by(User.id, User.display_name).order_by(User.display_name)).all()
    except SQLAlchemyError:
        db.rollback()
        raise HTTPException(503, "The history is not available yet: run migrations 075 and 077.")
    return json_response({
        "total": total, "offset": offset, "limit": limit,
        "entries": _history_out(db, rows),
        "approvers": [{"id": str(pid), "name": name} for pid, name in approvers],
    })


# ── Raising and listing requirements ────────────────────────────────────────────────────────

class RequirementLine(BaseModel):
    item_id: UUID
    quantity: Decimal = Field(gt=0, le=Decimal("99999999"), decimal_places=3)
    make: str | None = Field(default=None, max_length=160)


class RequirementIn(BaseModel):
    """One item, or several sub parts of the same equipment raised together."""
    submission_id: UUID
    plant_id: UUID
    items: list[RequirementLine] = Field(min_length=1, max_length=60)
    remark: str | None = Field(default=None, max_length=4000)

    @field_validator("items")
    @classmethod
    def once_each(cls, value):
        if len({line.item_id for line in value}) != len(value):
            raise ValueError("The same item is listed twice")
        return value


def _request_out(row: MaterialRequest, plant: Plant, stock: InventoryCatalogue | None,
                 item: RequirementCatalogueItem | None, make: str | None, user: User) -> dict:
    return {
        "id": str(row.id), "requestNo": row.request_no,
        "plantId": str(row.plant_id), "siteCode": plant.site_code, "plantName": plant.plant_name,
        "itemId": str(item.id) if item else None,
        "category": item.category if item else (stock.category if stock else None),
        "equipment": item.equipment if item else (stock.item_name if stock else None),
        "specification": item.specification if item else row.specification,
        "make": make, "quantity": _number(row.quantity), "unit": row.unit,
        "fulfilledQuantity": _number(row.fulfilled_quantity),
        "remark": row.remarks, "priority": row.priority,
        "status": row.status, "statusGroup": _GROUP_OF.get(row.status),
        "requestedBy": row.requested_name, "createdAt": row.created_at,
        "reviewedBy": row.approver_name, "reviewedAt": row.reviewed_at, "reviewNote": row.review_note,
        # Nobody reviews their own request. The review route enforces it; this only keeps the page
        # from offering a button that would be refused.
        "isMine": row.requested_by_id == user.id,
    }


def _read_requests(db: Session, user: User, filters: list, offset: int = 0, limit: int = 60) -> list[dict]:
    rows = db.execute(
        select(MaterialRequest, Plant, InventoryCatalogue, MaterialRequestDetail.make, _item_of_request())
        .join(Plant, Plant.id == MaterialRequest.plant_id)
        .outerjoin(InventoryCatalogue, InventoryCatalogue.id == MaterialRequest.catalogue_id)
        .outerjoin(MaterialRequestDetail, MaterialRequestDetail.request_id == MaterialRequest.id)
        .outerjoin(RequirementCatalogueItem,
                   RequirementCatalogueItem.inventory_catalogue_id == MaterialRequest.catalogue_id)
        .where(*filters).order_by(MaterialRequest.created_at.desc(), MaterialRequest.request_no.desc())
        .offset(offset).limit(limit)).all()
    wanted = {row[4] for row in rows if row[4]}
    items = {i.id: i for i in db.scalars(select(RequirementCatalogueItem)
                                         .where(RequirementCatalogueItem.id.in_(wanted)))} if wanted else {}
    return [_request_out(request, plant, stock, items.get(item_id), make, user)
            for request, plant, stock, make, item_id in rows]


@router.get("/requests")
def read_requests(db: DB, user: Viewer, status_group: StatusGroup | None = None,
                  open_only: bool = False, plant_id: UUID | None = None,
                  item_id: UUID | None = None, q: str | None = Query(None, max_length=80),
                  offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100)):
    """Requests and their history, newest first."""
    filters = _in_scope(MaterialRequest.plant_id, user_scoped_plant_ids(db, user))
    if status_group:
        filters.append(MaterialRequest.status.in_(STATUS_GROUPS[status_group]))
    if open_only:
        filters.append(MaterialRequest.status.in_(UNFINISHED))
    if plant_id:
        filters.append(MaterialRequest.plant_id == plant_id)
    if item_id:
        filters.append(MaterialRequest.id.in_(
            select(MaterialRequestDetail.request_id).where(MaterialRequestDetail.item_id == item_id)))
    if q and q.strip():
        like = _like(q)
        filters.append(or_(MaterialRequest.request_no.ilike(like, escape="\\"),
                           MaterialRequest.catalogue_id.in_(select(InventoryCatalogue.id).where(
                               InventoryCatalogue.item_name.ilike(like, escape="\\")))))
    total = int(db.scalar(select(func.count(MaterialRequest.id)).where(*filters)) or 0)
    return json_response({"total": total, "offset": offset, "limit": limit,
                          "requests": _read_requests(db, user, filters, offset, limit)})


def _inventory_item(db: Session, item: RequirementCatalogueItem) -> InventoryCatalogue:
    """The shared inventory item this catalogue row stands for, created on its first use.

    Stock operations raised from Spare Parts resolve the same way, so one sub-part is one item
    however it was reached: see ``inventory.inventory_item_for_requirement``.
    """
    return inventory.inventory_item_for_requirement(db, item)


@router.post("/requests", status_code=201, dependencies=[Depends(require_csrf)])
def raise_requirements(data: RequirementIn, db: DB, user: Submitter):
    """Raise one request per item, all or none. It then waits for approval like any other request."""
    plant = _plant_or_404(db, user, data.plant_id)
    items = {i.id: i for i in db.scalars(select(RequirementCatalogueItem).where(
        RequirementCatalogueItem.id.in_([line.item_id for line in data.items]),
        RequirementCatalogueItem.is_active.is_(True)))}
    if len(items) != len(data.items):
        raise HTTPException(404, "Catalogue item not found")
    if len({(i.category, i.equipment) for i in items.values()}) > 1:
        raise HTTPException(422, "Items raised together must belong to the same equipment")
    known = quantities.for_plants(db, quantities.catalogue(db), [plant.id])[plant.id]["items"]
    makes: dict[UUID, str | None] = {}
    for line in data.items:
        item = items[line.item_id]
        if quantities.whole_only(item.unit) and line.quantity % 1:
            raise HTTPException(422, f"{item.specification}: enter a whole number of items")
        installed = known.get(item.id, {}).get("make")
        allowed = {m.casefold(): m for m in [*(item.makes or []), *([installed] if installed else [])]}
        chosen = " ".join((line.make or "").split())
        if chosen and chosen.casefold() not in allowed:
            raise HTTPException(422, f"{item.specification}: '{chosen}' is not a make offered for this item")
        if allowed and not chosen:
            raise HTTPException(422, f"{item.specification}: select a make")
        makes[item.id] = allowed.get(chosen.casefold()) if chosen else None

    def already_raised() -> list[dict]:
        return _read_requests(db, user, [
            MaterialRequest.requested_by_id == user.id,
            MaterialRequest.id.in_(select(MaterialRequestDetail.request_id).where(
                MaterialRequestDetail.submission_id == data.submission_id))])

    # Two people raising at the same moment can pick the same request number, or both be first to
    # request an item. The database refuses the second; trying again takes the next number.
    for attempt in range(4):
        done = already_raised()
        if done:
            return json_response({"requests": done, "duplicate": True}, status_code=200)
        try:
            for line in data.items:
                item = db.get(RequirementCatalogueItem, line.item_id)
                stock = _inventory_item(db, item)
                row = MaterialRequest(
                    request_no=inventory.next_request_no(db), plant_id=plant.id, catalogue_id=stock.id,
                    specification=item.specification, quantity=line.quantity, unit=stock.unit,
                    remarks=(data.remark or "").strip(), status="Submitted",
                    requested_by_id=user.id, requested_name=user.display_name)
                db.add(row)
                db.flush()
                db.add(MaterialRequestDetail(request_id=row.id, item_id=item.id,
                                             make=makes[item.id], submission_id=data.submission_id))
            db.commit()
            break
        except IntegrityError:
            db.rollback()
            if attempt == 3:
                raise HTTPException(409, "The requirement could not be saved just now. Please try again.")
    return json_response({"requests": already_raised(), "duplicate": False}, status_code=201)
