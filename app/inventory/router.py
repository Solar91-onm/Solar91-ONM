"""Inventory Management API: catalogue, stock, material requests, approvals, transfers, ledger.

Every stock-changing route goes through ``app.inventory.service``; none of them touches a balance
directly. Permissions are checked twice over, by design:

* ``require_permission(...)`` decides whether the role may do this kind of thing at all.
* the scope helpers decide whether this user may do it *here* -- an unreachable location 404s
  rather than 403s, so the API never confirms the existence of a plant outside someone's scope.

A Site Engineer therefore cannot reach the Central Warehouse, another plant, or the approve
routes, no matter what they send: the frontend's filtering is a convenience, not the boundary.
"""
from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.fastjson import json_response
from app.core.models import (InventoryCatalogue, InventoryItem, InventoryLocation,
                             InventoryMovement, InventoryTransaction, MaterialRequest, Plant,
                             RequirementCatalogueItem, User)
from app.core.security import require_csrf, require_permission, user_scoped_plant_ids
from app.core.timeutil import utc_now
from app.inventory import service as svc
from app.requirements import quantities

router = APIRouter(prefix="/api/inventory", tags=["Inventory"])

DB = Annotated[Session, Depends(get_db)]
Viewer = Annotated[User, Depends(require_permission("inventory.view"))]
Submitter = Annotated[User, Depends(require_permission("inventory.submit"))]
Approver = Annotated[User, Depends(require_permission("inventory.approve"))]
Curator = Annotated[User, Depends(require_permission("inventory.catalogue.manage"))]

MAX_PAGE = 200


# ---------------------------------------------------------------------------
# Catalogue
# ---------------------------------------------------------------------------
class CatalogueIn(BaseModel):
    item_name: str = Field(min_length=1, max_length=255)
    category: str = Field(min_length=1, max_length=80)
    unit: str = Field(min_length=1, max_length=40)
    part_number: str | None = Field(default=None, max_length=120)
    brand: str | None = Field(default=None, max_length=160)
    specification: str | None = None
    model: str | None = Field(default=None, max_length=160)
    equipment_compatibility: str | None = Field(default=None, max_length=255)
    description: str | None = None

    @field_validator("item_name", "category", "unit", "part_number", "brand", "model",
                     "equipment_compatibility", mode="after")
    @classmethod
    def tidy(cls, value):
        if value is None:
            return None
        cleaned = " ".join(str(value).split())
        return cleaned or None


def _catalogue_dto(row: InventoryCatalogue) -> dict:
    return {
        "id": str(row.id), "item_code": row.item_code, "item_name": row.item_name,
        "part_number": row.part_number, "category": row.category, "brand": row.brand,
        "specification": row.specification, "model": row.model,
        "equipment_compatibility": row.equipment_compatibility, "unit": row.unit,
        "description": row.description, "is_active": row.is_active,
    }


@router.get("/catalogue")
def list_catalogue(db: DB, user: Viewer, q: str | None = None, category: str | None = None,
                   limit: int = Query(50, ge=1, le=MAX_PAGE), offset: int = Query(0, ge=0)):
    """The shared catalogue, searchable by name or part number (spec 6)."""
    filters = [InventoryCatalogue.is_active.is_(True)]
    if q:
        like = f"%{q.strip()}%"
        filters.append(or_(InventoryCatalogue.item_name.ilike(like),
                           InventoryCatalogue.part_number.ilike(like)))
    if category:
        filters.append(InventoryCatalogue.category == category)
    total = int(db.scalar(select(func.count(InventoryCatalogue.id)).where(*filters)) or 0)
    rows = db.scalars(select(InventoryCatalogue).where(*filters)
                      .order_by(InventoryCatalogue.item_name).offset(offset).limit(limit))
    return {"items": [_catalogue_dto(r) for r in rows], "total": total,
            "offset": offset, "limit": limit}


def _tidy(value) -> str:
    """A quantity as a person reads it in a picker: ``7`` rather than ``7.000``, ``0.5`` kept."""
    return format(svc.quantize(value).normalize(), "f")


@router.get("/catalogue/for-location")
def catalogue_for_location(db: DB, user: Viewer, location_id: uuid.UUID):
    """What can be picked for a stock operation at one location, and what is already there.

    The equipment catalogue (migration 074) is what the rest of the portal names an item by --
    category > equipment > sub part / specification -- so a stock operation is raised against the
    same rows the All Plants view counts, not against a second, half-empty list. Each row carries:

    * ``available``  what the location holds now, so taking stock out can be offered only where
      there is stock. A sub-part never moved here has no balance row and reads 0.
    * ``atPlant``    the number that plant is recorded as holding, for context while choosing.

    Scope is the location's: ``location_or_404`` means a Site Engineer can ask this only about
    their own plant's store, and the answer never mentions another plant.
    """
    location = svc.location_or_404(db, user, location_id)
    items = quantities.catalogue(db)

    # One query for every balance at this location, keyed by the inventory item it belongs to.
    balances = {
        row.catalogue_id: row for row in db.scalars(
            select(InventoryItem).where(InventoryItem.location_id == location.id))
    }
    recorded: dict[uuid.UUID, dict] = {}
    if location.plant_id is not None:
        recorded = quantities.for_plants(db, items, [location.plant_id])[location.plant_id]["items"]

    out = []
    for item in items:
        balance = balances.get(item.inventory_catalogue_id) if item.inventory_catalogue_id else None
        known = recorded.get(item.id)
        out.append({
            "id": str(item.id),
            "category": item.category,
            "equipment": item.equipment,
            "specification": item.specification,
            "makes": list(item.makes or []),
            "unit": item.unit,
            "available": _tidy(svc.usable_available(balance)),
            "atPlant": None if known is None else _tidy(known["quantity"]),
            "plantMake": None if known is None else known["make"],
        })
    return json_response({
        "locationId": str(location.id), "locationName": location.name,
        "locationKind": location.kind, "items": out,
    })


@router.get("/catalogue/categories")
def catalogue_categories(db: DB, user: Viewer):
    return [c for (c,) in db.execute(
        select(InventoryCatalogue.category).where(InventoryCatalogue.is_active.is_(True))
        .distinct().order_by(InventoryCatalogue.category)).all()]


@router.post("/catalogue", status_code=201, dependencies=[Depends(require_csrf)])
def create_catalogue_item(data: CatalogueIn, db: DB, user: Curator):
    """Add a catalogue item. Duplicates are refused on name + part number (spec 6)."""
    clash = db.scalar(select(InventoryCatalogue).where(
        func.lower(func.trim(InventoryCatalogue.item_name)) == data.item_name.strip().lower(),
        func.lower(func.trim(func.coalesce(InventoryCatalogue.part_number, ""))) ==
        (data.part_number or "").strip().lower()))
    if clash is not None:
        raise HTTPException(409, f"'{clash.item_name}' with this part number is already in the catalogue")
    row = InventoryCatalogue(
        item_code="ITM-" + uuid.uuid4().hex[:10].upper(),
        created_by_id=user.id, **data.model_dump())
    db.add(row)
    db.commit()
    db.refresh(row)
    return _catalogue_dto(row)


# ---------------------------------------------------------------------------
# Locations
# ---------------------------------------------------------------------------
@router.get("/locations")
def list_locations(db: DB, user: Viewer):
    """Every location this user may read. The warehouse is absent for a scoped role."""
    allowed = svc.visible_location_ids(db, user)
    stmt = select(InventoryLocation).where(InventoryLocation.is_active.is_(True))
    if allowed is not None:
        if not allowed:
            return []
        stmt = stmt.where(InventoryLocation.id.in_(allowed))
    rows = list(db.scalars(stmt.order_by(InventoryLocation.kind.desc(), InventoryLocation.name)))
    codes = dict(db.execute(select(Plant.id, Plant.site_code)).all())
    return [{"id": str(r.id), "kind": r.kind, "name": r.name,
             "plant_id": str(r.plant_id) if r.plant_id else None,
             "site_code": codes.get(r.plant_id)} for r in rows]


# ---------------------------------------------------------------------------
# Stock register
# ---------------------------------------------------------------------------
def _stock_rows(db: Session, location_ids, *, q=None, category=None, status=None):
    stmt = (select(InventoryItem, InventoryCatalogue, InventoryLocation)
            .join(InventoryCatalogue, InventoryCatalogue.id == InventoryItem.catalogue_id)
            .join(InventoryLocation, InventoryLocation.id == InventoryItem.location_id))
    if location_ids is not None:
        stmt = stmt.where(InventoryItem.location_id.in_(location_ids))
    if q:
        like = f"%{q.strip()}%"
        stmt = stmt.where(or_(InventoryCatalogue.item_name.ilike(like),
                              InventoryCatalogue.part_number.ilike(like)))
    if category:
        stmt = stmt.where(InventoryCatalogue.category == category)
    out = []
    for item, cat, loc in db.execute(stmt.order_by(InventoryCatalogue.item_name)).all():
        available = svc.usable_available(item)
        state = svc.stock_status(available, item.minimum_quantity)
        if status and state != status:
            continue
        out.append({
            "id": str(item.id), "catalogue_id": str(cat.id), "item_name": cat.item_name,
            "part_number": cat.part_number, "category": cat.category,
            "equipment_compatibility": cat.equipment_compatibility,
            "specification": cat.specification, "unit": cat.unit,
            "available_quantity": str(svc.quantize(item.quantity)),
            "usable_available": str(available),
            "reserved_quantity": str(svc.quantize(item.reserved_quantity)),
            "damaged_quantity": str(svc.quantize(item.damaged_quantity)),
            "minimum_quantity": None if item.minimum_quantity is None else str(svc.quantize(item.minimum_quantity)),
            "stock_status": state, "storage_location": item.location,
            "location_id": str(loc.id), "location_name": loc.name, "location_kind": loc.kind,
        })
    return out


@router.get("/stock")
def stock_register(db: DB, user: Viewer, location_id: uuid.UUID | None = None,
                   q: str | None = None, category: str | None = None,
                   status: Literal["In Stock", "Low Stock", "Out of Stock"] | None = None):
    """The Spare Parts register for one location, or every location in scope (spec 5).

    Warehouse and plant rows are always reported with their own location, never summed into a
    single figure: "do not combine plant and warehouse quantities without clearly identifying
    their locations".
    """
    allowed = svc.visible_location_ids(db, user)
    if location_id is not None:
        location = svc.location_or_404(db, user, location_id)
        ids = [location.id]
    elif allowed is None:
        ids = None
    elif not allowed:
        return {"items": [], "summary": {"total_items": 0, "total_available": "0",
                                         "low_stock": 0, "out_of_stock": 0}, "scope": []}
    else:
        ids = list(allowed)
    rows = _stock_rows(db, ids, q=q, category=category, status=status)
    total_available = sum(Decimal(r["available_quantity"]) for r in rows) if rows else Decimal("0")
    return {
        "items": rows,
        "summary": {
            "total_items": len(rows),
            "total_available": str(svc.quantize(total_available)),
            "low_stock": sum(1 for r in rows if r["stock_status"] == "Low Stock"),
            "out_of_stock": sum(1 for r in rows if r["stock_status"] == "Out of Stock"),
        },
    }


class MinimumIn(BaseModel):
    minimum_quantity: Decimal = Field(ge=0, le=Decimal("99999999"), decimal_places=3)


@router.patch("/stock/{item_id}/minimum", dependencies=[Depends(require_csrf)])
def set_minimum(item_id: uuid.UUID, data: MinimumIn, db: DB, user: Approver):
    """Per-item, per-location minimum level -- what drives low-stock alerts (spec 11)."""
    row = db.get(InventoryItem, item_id)
    if row is None or row.location_id is None:
        raise HTTPException(404, "Stock row not found")
    svc.location_or_404(db, user, row.location_id)
    row.minimum_quantity = data.minimum_quantity
    db.commit()
    return {"id": str(row.id), "minimum_quantity": str(svc.quantize(row.minimum_quantity)),
            "stock_status": svc.stock_status(svc.usable_available(row), row.minimum_quantity)}


# ---------------------------------------------------------------------------
# Material requests
# ---------------------------------------------------------------------------
class RequestIn(BaseModel):
    plant_id: uuid.UUID
    catalogue_id: uuid.UUID
    quantity: Decimal = Field(gt=0, le=Decimal("99999999"), decimal_places=3)
    remarks: str = Field(min_length=1, max_length=4000)
    specification: str | None = None
    priority: Literal["Normal", "Urgent", "Critical"] = "Normal"
    issue_id: uuid.UUID | None = None
    om_task_id: uuid.UUID | None = None


class RequestReview(BaseModel):
    action: Literal["approve", "reject", "need_info"]
    note: str | None = Field(default=None, max_length=4000)


def _request_dto(row: MaterialRequest, cat: InventoryCatalogue, plant: Plant) -> dict:
    return {
        "id": str(row.id), "request_no": row.request_no,
        "plant_id": str(row.plant_id), "site_code": plant.site_code if plant else None,
        "plant_name": plant.plant_name if plant else None,
        "catalogue_id": str(row.catalogue_id),
        "item_name": cat.item_name if cat else None,
        "part_number": cat.part_number if cat else None,
        "specification": row.specification or (cat.specification if cat else None),
        "quantity": str(svc.quantize(row.quantity)), "unit": row.unit,
        "fulfilled_quantity": str(svc.quantize(row.fulfilled_quantity)),
        "remarks": row.remarks, "priority": row.priority, "status": row.status,
        "requested_by": row.requested_name, "created_at": row.created_at,
        "approver": row.approver_name, "reviewed_at": row.reviewed_at,
        "review_note": row.review_note,
        "issue_id": str(row.issue_id) if row.issue_id else None,
    }


@router.get("/requests")
def list_requests(db: DB, user: Viewer, status: str | None = None,
                  plant_id: uuid.UUID | None = None, priority: str | None = None,
                  q: str | None = None, limit: int = Query(50, ge=1, le=MAX_PAGE),
                  offset: int = Query(0, ge=0)):
    scope = user_scoped_plant_ids(db, user)
    filters = []
    if scope is not None:
        if not scope:
            return {"items": [], "total": 0, "offset": offset, "limit": limit, "summary": {}}
        filters.append(MaterialRequest.plant_id.in_(scope))
    if status:
        filters.append(MaterialRequest.status == status)
    if plant_id:
        filters.append(MaterialRequest.plant_id == plant_id)
    if priority:
        filters.append(MaterialRequest.priority == priority)
    if q:
        like = f"%{q.strip()}%"
        filters.append(or_(MaterialRequest.request_no.ilike(like),
                           InventoryCatalogue.item_name.ilike(like)))
    base = (select(MaterialRequest, InventoryCatalogue, Plant)
            .join(InventoryCatalogue, InventoryCatalogue.id == MaterialRequest.catalogue_id)
            .join(Plant, Plant.id == MaterialRequest.plant_id).where(*filters))
    total = int(db.scalar(select(func.count()).select_from(base.subquery())) or 0)
    rows = db.execute(base.order_by(MaterialRequest.created_at.desc())
                      .offset(offset).limit(limit)).all()
    counts = dict(db.execute(
        select(MaterialRequest.status, func.count()).where(*filters)
        .select_from(MaterialRequest)
        .join(InventoryCatalogue, InventoryCatalogue.id == MaterialRequest.catalogue_id)
        .join(Plant, Plant.id == MaterialRequest.plant_id)
        .group_by(MaterialRequest.status)).all())
    return {
        "items": [_request_dto(r, c, p) for r, c, p in rows],
        "total": total, "offset": offset, "limit": limit,
        "summary": {
            "total": total,
            "pending_approval": sum(counts.get(s, 0) for s in svc.OPEN_REQUEST_STATUSES),
            "approved": counts.get("Approved", 0) + counts.get("Awaiting Stock", 0),
            "partially_fulfilled": counts.get("Partially Fulfilled", 0),
            "completed": counts.get("Completed", 0),
        },
    }


@router.post("/requests", status_code=201, dependencies=[Depends(require_csrf)])
def raise_request(data: RequestIn, db: DB, user: Submitter):
    """Raise a material request. Never moves stock -- only a confirmed transaction does."""
    scope = user_scoped_plant_ids(db, user)
    if scope is not None and data.plant_id not in scope:
        raise HTTPException(404, "Plant not found")
    plant = db.get(Plant, data.plant_id)
    if plant is None:
        raise HTTPException(404, "Plant not found")
    catalogue = db.get(InventoryCatalogue, data.catalogue_id)
    if catalogue is None or not catalogue.is_active:
        raise HTTPException(404, "Catalogue item not found")
    row = MaterialRequest(
        request_no=svc.next_request_no(db), plant_id=plant.id, catalogue_id=catalogue.id,
        specification=data.specification or catalogue.specification,
        quantity=data.quantity, unit=catalogue.unit, remarks=data.remarks,
        priority=data.priority, status="Submitted", issue_id=data.issue_id,
        om_task_id=data.om_task_id, requested_by_id=user.id, requested_name=user.display_name)
    db.add(row)
    db.commit()
    db.refresh(row)
    return _request_dto(row, catalogue, plant)


@router.patch("/requests/{request_id}/review", dependencies=[Depends(require_csrf)])
def review_request(request_id: uuid.UUID, data: RequestReview, db: DB, user: Approver):
    """Approve, reject or query a request. One authorised approval is enough (spec 3E)."""
    row = db.get(MaterialRequest, request_id)
    if row is None:
        raise HTTPException(404, "Request not found")
    scope = user_scoped_plant_ids(db, user)
    if scope is not None and row.plant_id not in scope:
        raise HTTPException(404, "Request not found")
    if row.status not in svc.OPEN_REQUEST_STATUSES:
        raise HTTPException(409, f"This request is already {row.status.lower()}")
    # Maker-checker: the requester never approves their own request.
    if row.requested_by_id is not None and row.requested_by_id == user.id:
        raise HTTPException(403, "You cannot review a request you raised yourself")
    if data.action in ("reject", "need_info") and not (data.note or "").strip():
        raise HTTPException(422, "A reason is required to reject or query a request")

    if data.action == "need_info":
        row.status = "Need More Information"
    elif data.action == "reject":
        row.status = "Rejected"
    else:
        # Approved, but not yet fulfilled: whether stock exists decides which of the two
        # post-approval states it lands in. Neither one moves any stock.
        location = svc.location_for_plant(db, row.plant_id)
        catalogue = db.get(InventoryCatalogue, row.catalogue_id)
        on_hand = svc.usable_available(svc.balance_row(db, location, catalogue))
        row.status = "Approved" if on_hand >= svc.quantize(row.quantity) else "Awaiting Stock"
    row.approver_id = user.id
    row.approver_name = user.display_name
    row.reviewed_at = utc_now()
    row.review_note = data.note
    db.commit()
    db.refresh(row)
    return _request_dto(row, db.get(InventoryCatalogue, row.catalogue_id), db.get(Plant, row.plant_id))


@router.post("/requests/{request_id}/fulfil", dependencies=[Depends(require_csrf)])
def fulfil_request(request_id: uuid.UUID, data: RequestFulfilmentIn,
                   db: DB, user: Approver):
    """Record confirmed partial or complete issue fulfilment without changing stock.

    The actual stock change belongs to an approved issue/stock-out transaction linked to
    this request. This endpoint updates only the request's fulfilment progress.
    """
    row = db.get(MaterialRequest, request_id)
    if row is None:
        raise HTTPException(404, "Request not found")
    scope = user_scoped_plant_ids(db, user)
    if scope is not None and row.plant_id not in scope:
        raise HTTPException(404, "Request not found")
    if row.requested_by_id is not None and row.requested_by_id == user.id:
        raise HTTPException(403, "You cannot fulfil a request you raised yourself")

    remaining = svc.quantize(row.quantity) - svc.quantize(row.fulfilled_quantity)
    amount = svc.quantize(data.quantity)
    if amount > remaining:
        raise HTTPException(422, f"Fulfilled quantity cannot exceed the remaining {remaining}")
    row.fulfilled_quantity = svc.quantize(row.fulfilled_quantity) + amount
    row.status = "Completed" if row.fulfilled_quantity >= row.quantity else "Partially Fulfilled"
    row.approver_id = user.id
    row.approver_name = user.display_name
    row.reviewed_at = utc_now()
    if data.note:
        row.review_note = data.note
    db.commit()
    db.refresh(row)
    return _request_dto(row, db.get(InventoryCatalogue, row.catalogue_id), db.get(Plant, row.plant_id))


@router.patch("/requests/{request_id}/cancel", dependencies=[Depends(require_csrf)])
def cancel_request(request_id: uuid.UUID, data: RequestCancelIn,
                   db: DB, user: Submitter):
    row = db.get(MaterialRequest, request_id)
    if row is None:
        raise HTTPException(404, "Request not found")
    scope = user_scoped_plant_ids(db, user)
    if scope is not None and row.plant_id not in scope:
        raise HTTPException(404, "Request not found")
    if row.status in ("Completed", "Issued", "Cancelled", "Rejected"):
        raise HTTPException(409, f"This request is already {row.status.lower()}")
    if row.requested_by_id is not None and row.requested_by_id != user.id:
        if user.role not in ("O&M Head", "Assignee", "Administration"):
            raise HTTPException(403, "You cannot cancel another user's request")
    row.status = "Cancelled"
    if data.note:
        row.review_note = data.note
    db.commit()
    db.refresh(row)
    return _request_dto(row, db.get(InventoryCatalogue, row.catalogue_id), db.get(Plant, row.plant_id))


# ---------------------------------------------------------------------------
# Stock transactions and approvals
# ---------------------------------------------------------------------------
class TransactionIn(BaseModel):
    operation: Literal["Stock Receipt", "Material Consumption", "Stock Out",
                       "Material Return", "Stock Adjustment", "Stock Transfer"]
    location_id: uuid.UUID
    # Name the item either way: directly as a stock item, or as the equipment catalogue sub-part
    # the portal picks everywhere else. Exactly one, so there is never a disagreement to resolve.
    catalogue_id: uuid.UUID | None = None
    requirement_item_id: uuid.UUID | None = None
    make: str | None = Field(default=None, max_length=160)
    quantity: Decimal = Field(gt=0, le=Decimal("99999999"), decimal_places=3)
    reason: str = Field(min_length=1, max_length=4000)
    destination_location_id: uuid.UUID | None = None
    counted_quantity: Decimal | None = Field(default=None, ge=0, decimal_places=3)
    condition: Literal["Usable", "Damaged", "Unusable"] | None = None
    source: str | None = Field(default=None, max_length=255)
    recipient: str | None = Field(default=None, max_length=255)
    remarks: str | None = Field(default=None, max_length=4000)
    request_id: uuid.UUID | None = None
    issue_id: uuid.UUID | None = None

    @field_validator("make", mode="after")
    @classmethod
    def _tidy_make(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return " ".join(str(value).split()) or None

    @model_validator(mode="after")
    def _one_item(self):
        if (self.catalogue_id is None) == (self.requirement_item_id is None):
            raise ValueError("Name the item once: either catalogue_id or requirement_item_id")
        return self


class TransactionReview(BaseModel):
    action: Literal["approve", "reject", "need_info"]
    note: str | None = Field(default=None, max_length=4000)


class PartialIn(BaseModel):
    quantity: Decimal = Field(gt=0, le=Decimal("99999999"), decimal_places=3)


class RequestFulfilmentIn(BaseModel):
    quantity: Decimal = Field(gt=0, le=Decimal("99999999"), decimal_places=3)
    note: str | None = Field(default=None, max_length=4000)


class RequestCancelIn(BaseModel):
    note: str | None = Field(default=None, max_length=4000)


def _txn_dto(row: InventoryTransaction, db: Session) -> dict:
    cat = db.get(InventoryCatalogue, row.catalogue_id)
    src = db.get(InventoryLocation, row.location_id)
    dst = db.get(InventoryLocation, row.destination_location_id) if row.destination_location_id else None
    return {
        "id": str(row.id), "txn_no": row.txn_no, "operation": row.operation,
        "catalogue_id": str(row.catalogue_id), "item_name": cat.item_name if cat else None,
        "part_number": cat.part_number if cat else None, "unit": cat.unit if cat else None,
        "location_id": str(row.location_id), "location_name": src.name if src else None,
        "location_kind": src.kind if src else None,
        "destination_location_id": str(dst.id) if dst else None,
        "destination_name": dst.name if dst else None,
        "quantity": str(svc.quantize(row.quantity)),
        "counted_quantity": None if row.counted_quantity is None else str(svc.quantize(row.counted_quantity)),
        "condition": row.condition, "make": row.make,
        "source": row.source, "recipient": row.recipient,
        "reason": row.reason, "remarks": row.remarks, "status": row.status,
        "dispatched_quantity": str(svc.quantize(row.dispatched_quantity)),
        "received_quantity": str(svc.quantize(row.received_quantity)),
        "submitted_by": row.submitted_name, "created_at": row.created_at,
        "reviewed_by": row.reviewed_name, "reviewed_at": row.reviewed_at,
        "review_note": row.review_note, "request_id": str(row.request_id) if row.request_id else None,
    }


@router.get("/transactions")
def list_transactions(db: DB, user: Viewer, status: str | None = None,
                      operation: str | None = None, location_id: uuid.UUID | None = None,
                      pending_only: bool = False, limit: int = Query(50, ge=1, le=MAX_PAGE),
                      offset: int = Query(0, ge=0)):
    """The approvals dashboard (spec 7C), and the transaction register behind it."""
    allowed = svc.visible_location_ids(db, user)
    filters = []
    if allowed is not None:
        if not allowed:
            return {"items": [], "total": 0, "offset": offset, "limit": limit, "pending": {}}
        filters.append(InventoryTransaction.location_id.in_(allowed))
    if status:
        filters.append(InventoryTransaction.status == status)
    if pending_only:
        filters.append(InventoryTransaction.status.in_(svc.PENDING_STATUSES))
    if operation:
        filters.append(InventoryTransaction.operation == operation)
    if location_id:
        svc.location_or_404(db, user, location_id)
        filters.append(InventoryTransaction.location_id == location_id)
    total = int(db.scalar(select(func.count(InventoryTransaction.id)).where(*filters)) or 0)
    rows = db.scalars(select(InventoryTransaction).where(*filters)
                      .order_by(InventoryTransaction.created_at.desc())
                      .offset(offset).limit(limit))
    pending_filters = [InventoryTransaction.status.in_(svc.PENDING_STATUSES)]
    if allowed is not None:
        pending_filters.append(InventoryTransaction.location_id.in_(allowed))
    pending = dict(db.execute(
        select(InventoryTransaction.operation, func.count()).where(*pending_filters)
        .group_by(InventoryTransaction.operation)).all())
    return {"items": [_txn_dto(r, db) for r in rows], "total": total,
            "offset": offset, "limit": limit,
            "pending": {op: int(pending.get(op, 0)) for op in svc.OPERATIONS}}


@router.get("/transactions/{txn_id}")
def read_transaction(txn_id: uuid.UUID, db: DB, user: Viewer):
    """One transaction, with the figures an approver needs before deciding (spec 7C)."""
    row = db.get(InventoryTransaction, txn_id)
    if row is None:
        raise HTTPException(404, "Transaction not found")
    svc.location_or_404(db, user, row.location_id)
    location = db.get(InventoryLocation, row.location_id)
    catalogue = db.get(InventoryCatalogue, row.catalogue_id)
    current = svc.balance_row(db, location, catalogue)
    on_hand = svc.quantize(current.quantity) if current else Decimal("0")
    amount = svc.quantize(row.quantity)
    if row.operation == "Stock Adjustment":
        expected = svc.quantize(row.counted_quantity)
    elif row.operation in svc.DEDUCTING:
        expected = on_hand - amount
    elif row.operation == "Stock Transfer":
        expected = on_hand
    elif row.operation == "Material Return" and row.condition in ("Damaged", "Unusable"):
        expected = on_hand
    else:
        expected = on_hand + amount
    history = db.scalars(select(InventoryMovement)
                         .where(InventoryMovement.location_id == row.location_id,
                                InventoryMovement.catalogue_id == row.catalogue_id)
                         .order_by(InventoryMovement.created_at.desc()).limit(10))
    return {
        **_txn_dto(row, db),
        "current_balance": str(on_hand),
        "expected_balance": str(expected),
        "reserved_quantity": str(svc.quantize(current.reserved_quantity)) if current else "0",
        "recent_movements": [{
            "movement_type": m.movement_type, "quantity": str(svc.quantize(m.quantity)),
            "previous_balance": None if m.previous_balance is None else str(svc.quantize(m.previous_balance)),
            "new_balance": None if m.new_balance is None else str(svc.quantize(m.new_balance)),
            "actor": m.actor, "approved_by": m.approved_name, "created_at": m.created_at,
        } for m in history],
    }


@router.post("/transactions", status_code=201, dependencies=[Depends(require_csrf)])
def submit_transaction(data: TransactionIn, db: DB, user: Submitter):
    """Initiate a stock operation. It is pending until approved; no balance moves here."""
    location = svc.location_or_404(db, user, data.location_id)
    if data.requirement_item_id is not None:
        # Picked as a sub-part of the equipment catalogue. Its stock item is created and linked
        # on first use, so the same sub-part is one item whether it was requested or moved.
        item = db.get(RequirementCatalogueItem, data.requirement_item_id)
        if item is None or not item.is_active:
            raise HTTPException(404, "Catalogue item not found")
        catalogue = svc.inventory_item_for_requirement(db, item)
    else:
        catalogue = db.get(InventoryCatalogue, data.catalogue_id)
        if catalogue is None or not catalogue.is_active:
            raise HTTPException(404, "Catalogue item not found")

    destination = None
    if data.operation == "Stock Transfer":
        if data.destination_location_id is None:
            raise HTTPException(422, "A transfer needs a destination location")
        if data.destination_location_id == data.location_id:
            raise HTTPException(422, "A transfer needs two different locations")
        # The destination need only exist and be active: stock may be sent to a plant the
        # sender cannot otherwise administer. The source is the one they must be scoped to.
        destination = db.get(InventoryLocation, data.destination_location_id)
        if destination is None or not destination.is_active:
            raise HTTPException(404, "Destination location not found")
        # A restricted submitter may transfer only to and from their assigned plant stores.
        scope = user_scoped_plant_ids(db, user)
        if scope is not None:
            if destination.kind != "Plant" or destination.plant_id not in scope:
                raise HTTPException(404, "Destination location not found")
    elif data.destination_location_id is not None:
        raise HTTPException(422, "Only a transfer may name a destination location")

    if data.operation == "Stock Adjustment" and data.counted_quantity is None:
        raise HTTPException(422, "A stock adjustment needs the physically counted quantity")
    if data.operation != "Stock Adjustment" and data.counted_quantity is not None:
        raise HTTPException(422, "Only a stock adjustment carries a counted quantity")
    if data.operation == "Material Return" and data.condition is None:
        raise HTTPException(422, "A material return must record the condition of the material")

    row = InventoryTransaction(
        txn_no=svc.next_txn_no(), operation=data.operation, catalogue_id=catalogue.id,
        location_id=location.id,
        destination_location_id=destination.id if destination else None,
        quantity=data.quantity, counted_quantity=data.counted_quantity,
        condition=data.condition, make=data.make,
        source=data.source, recipient=data.recipient,
        reason=data.reason, remarks=data.remarks, status="Pending Approval",
        request_id=data.request_id, issue_id=data.issue_id,
        submitted_by_id=user.id, submitted_name=user.display_name)
    db.add(row)
    db.commit()
    db.refresh(row)
    return _txn_dto(row, db)


@router.patch("/transactions/{txn_id}/review", dependencies=[Depends(require_csrf)])
def review_transaction(txn_id: uuid.UUID, data: TransactionReview, db: DB, user: Approver):
    """Approve, reject or query a stock operation.

    Approval is the only path by which a balance changes, and it happens in the same database
    transaction as the status change -- so a transaction can never be marked approved without
    its stock movement, nor its stock moved without being marked approved.
    """
    row = db.get(InventoryTransaction, txn_id)
    if row is None:
        raise HTTPException(404, "Transaction not found")
    svc.location_or_404(db, user, row.location_id)
    svc.assert_can_approve(user, row)
    if data.action in ("reject", "need_info") and not (data.note or "").strip():
        raise HTTPException(422, "A reason is required to reject or query a transaction")

    result = {}
    if data.action == "need_info":
        row.status = "Need More Information"
    elif data.action == "reject":
        row.status = "Rejected"
    else:
        result = svc.apply_transaction(db, row, user)
        row.status = "Approved" if row.operation == "Stock Transfer" else "Completed"
        if row.status == "Completed":
            row.completed_at = utc_now()
    row.reviewed_by_id = user.id
    row.reviewed_name = user.display_name
    row.reviewed_at = utc_now()
    row.review_note = data.note
    db.commit()
    db.refresh(row)
    return {**_txn_dto(row, db), "effect": result}


@router.post("/transactions/{txn_id}/dispatch", dependencies=[Depends(require_csrf)])
def dispatch_transfer(txn_id: uuid.UUID, data: PartialIn, db: DB, user: Approver):
    """Confirm (possibly partial) dispatch: source stock leaves now, not before."""
    row = db.get(InventoryTransaction, txn_id)
    if row is None or row.operation != "Stock Transfer":
        raise HTTPException(404, "Transfer not found")
    svc.location_or_404(db, user, row.location_id)
    if row.status not in ("Approved", "Dispatched"):
        raise HTTPException(409, f"This transfer is {row.status.lower()}; approve it first")
    effect = svc.confirm_dispatch(db, row, user, svc.quantize(data.quantity))
    row.dispatched_quantity = svc.quantize(row.dispatched_quantity) + svc.quantize(data.quantity)
    row.dispatched_at = utc_now()
    row.status = "Dispatched"
    db.commit()
    db.refresh(row)
    return {**_txn_dto(row, db), "effect": effect}


@router.post("/transactions/{txn_id}/receive", dependencies=[Depends(require_csrf)])
def receive_transfer(txn_id: uuid.UUID, data: PartialIn, db: DB, user: Approver):
    """Confirm (possibly partial) receipt: destination stock arrives now, not before."""
    row = db.get(InventoryTransaction, txn_id)
    if row is None or row.operation != "Stock Transfer":
        raise HTTPException(404, "Transfer not found")
    if row.destination_location_id is None:
        raise HTTPException(409, "This transfer has no destination")
    svc.location_or_404(db, user, row.destination_location_id)
    if row.status != "Dispatched":
        raise HTTPException(409, f"This transfer is {row.status.lower()}; dispatch it first")
    effect = svc.confirm_receipt(db, row, user, svc.quantize(data.quantity))
    row.received_quantity = svc.quantize(row.received_quantity) + svc.quantize(data.quantity)
    row.received_at = utc_now()
    if svc.quantize(row.received_quantity) >= svc.quantize(row.quantity):
        row.status = "Completed"
        row.completed_at = utc_now()
    db.commit()
    db.refresh(row)
    return {**_txn_dto(row, db), "effect": effect}


# ---------------------------------------------------------------------------
# Audit ledger
# ---------------------------------------------------------------------------
@router.get("/movements")
def list_movements(db: DB, user: Viewer, location_id: uuid.UUID | None = None,
                   catalogue_id: uuid.UUID | None = None,
                   limit: int = Query(50, ge=1, le=MAX_PAGE), offset: int = Query(0, ge=0)):
    """Stock movement history (spec 10). Append-only: there is no delete or update route."""
    allowed = svc.visible_location_ids(db, user)
    filters = [InventoryMovement.location_id.isnot(None)]
    if allowed is not None:
        if not allowed:
            return {"items": [], "total": 0, "offset": offset, "limit": limit}
        filters.append(InventoryMovement.location_id.in_(allowed))
    if location_id:
        svc.location_or_404(db, user, location_id)
        filters.append(InventoryMovement.location_id == location_id)
    if catalogue_id:
        filters.append(InventoryMovement.catalogue_id == catalogue_id)
    total = int(db.scalar(select(func.count(InventoryMovement.id)).where(*filters)) or 0)
    rows = db.scalars(select(InventoryMovement).where(*filters)
                      .order_by(InventoryMovement.created_at.desc()).offset(offset).limit(limit))
    names = dict(db.execute(select(InventoryLocation.id, InventoryLocation.name)).all())
    items = dict(db.execute(select(InventoryCatalogue.id, InventoryCatalogue.item_name)).all())
    return {"items": [{
        "id": str(m.id), "movement_type": m.movement_type,
        "item_name": items.get(m.catalogue_id), "location_name": names.get(m.location_id),
        "destination_name": names.get(m.destination_location_id),
        "quantity": str(svc.quantize(m.quantity)),
        "previous_balance": None if m.previous_balance is None else str(svc.quantize(m.previous_balance)),
        "new_balance": None if m.new_balance is None else str(svc.quantize(m.new_balance)),
        "actor": m.actor, "approved_by": m.approved_name, "approved_at": m.approved_at,
        "reason": m.reason, "notes": m.notes, "created_at": m.created_at,
        "transaction_id": str(m.transaction_id) if m.transaction_id else None,
    } for m in rows], "total": total, "offset": offset, "limit": limit}
