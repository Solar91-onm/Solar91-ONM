"""Inventory rules: scope, stock arithmetic, and the maker-checker approval gate.

Three invariants this module exists to keep, and which the router must not reimplement:

* **A pending transaction never changes a balance.** Stock moves in exactly one place --
  ``apply_transaction`` -- and only for a transaction an authorised approver has just approved
  inside the same database transaction.
* **Nobody approves their own work.** Enforced here against the stored ``submitted_by_id``, not
  against anything the client sends, and backed by a CHECK constraint in migration 071 so even a
  direct write cannot produce such a row.
* **Balances never go negative and never double-post.** Deductions use a conditional UPDATE that
  matches only while the stock is still there (the same technique the issue-consumption path in
  ``app/issues/service.py`` already uses), and the ledger carries a unique index per transaction
  leg so a replayed approval cannot write a second movement.

Scope mirrors ``user_scoped_plant_ids``: ``None`` means the whole portfolio. The Central Warehouse
belongs to no plant, so it is reachable only by a role whose scope is the whole portfolio -- which
is exactly the "Site Engineer cannot access Central Warehouse stock" rule, expressed once.
"""
from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Iterable

from fastapi import HTTPException
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.core.models import (InventoryCatalogue, InventoryItem, InventoryLocation,
                             InventoryMovement, MaterialRequest, Plant,
                             RequirementCatalogueItem, User)
from app.core.security import user_scoped_plant_ids
from app.core.timeutil import utc_now

# Operations a Site Engineer may initiate for a plant they are assigned to (spec 7A). Every one
# of them still needs an approver before any balance moves.
OPERATIONS = ("Stock Receipt", "Material Consumption", "Stock Out",
              "Material Return", "Stock Adjustment", "Stock Transfer")
# Operations that take stock out of the source location.
DEDUCTING = {"Material Consumption", "Stock Out"}
PENDING_STATUSES = ("Pending Approval", "Need More Information")
OPEN_REQUEST_STATUSES = ("Submitted", "Under Review", "Need More Information")


def _fail(message: str, code: int = 409) -> None:
    raise HTTPException(code, message)


def quantize(value) -> Decimal:
    """A stock quantity as NUMERIC(14,3), the column's own precision."""
    return Decimal(str(value or 0)).quantize(Decimal("0.001"))


# ---------------------------------------------------------------------------
# Scope
# ---------------------------------------------------------------------------
def visible_location_ids(db: Session, user: User) -> set[uuid.UUID] | None:
    """Locations this user may read. ``None`` means every location.

    A portfolio role (O&M Head, Assignee, Administration) sees all plant stores and the Central
    Warehouse. Everyone else sees the stores of their assigned plants and never the warehouse.
    """
    scope = user_scoped_plant_ids(db, user)
    if scope is None:
        return None
    if not scope:
        return set()
    return set(db.scalars(
        select(InventoryLocation.id).where(
            InventoryLocation.kind == "Plant", InventoryLocation.plant_id.in_(scope))
    ))


def location_or_404(db: Session, user: User, location_id: uuid.UUID,
                    *, lock: bool = False) -> InventoryLocation:
    """A location the user may read, or 404 -- never a 403 that confirms it exists."""
    stmt = select(InventoryLocation).where(InventoryLocation.id == location_id)
    if lock:
        stmt = stmt.with_for_update()
    location = db.scalar(stmt)
    if location is None or not location.is_active:
        _fail("Inventory location not found", 404)
    allowed = visible_location_ids(db, user)
    if allowed is not None and location.id not in allowed:
        _fail("Inventory location not found", 404)
    return location


def warehouse(db: Session) -> InventoryLocation | None:
    return db.scalar(select(InventoryLocation).where(InventoryLocation.kind == "Warehouse"))


def location_for_plant(db: Session, plant_id: uuid.UUID) -> InventoryLocation:
    """A plant's own store, created on first use so a new plant needs no manual setup."""
    found = db.scalar(select(InventoryLocation).where(
        InventoryLocation.kind == "Plant", InventoryLocation.plant_id == plant_id))
    if found is not None:
        return found
    plant = db.get(Plant, plant_id)
    if plant is None:
        _fail("Plant not found", 404)
    created = InventoryLocation(kind="Plant", plant_id=plant.id, name=plant.plant_name)
    db.add(created)
    db.flush()
    return created


# ---------------------------------------------------------------------------
# Balances
# ---------------------------------------------------------------------------
def balance_row(db: Session, location: InventoryLocation, catalogue: InventoryCatalogue,
                *, create: bool = False, lock: bool = False) -> InventoryItem | None:
    """The one stock row for this item at this location.

    ``lock`` takes a row lock so two concurrent approvals of the same item cannot interleave
    their read-modify-write. Rows are created lazily: a location holds a row for an item only
    once something has actually moved there, so the register is not 44 x catalogue empty rows.
    """
    stmt = select(InventoryItem).where(
        InventoryItem.location_id == location.id, InventoryItem.catalogue_id == catalogue.id)
    if lock:
        stmt = stmt.with_for_update()
    row = db.scalar(stmt)
    if row is not None or not create:
        return row
    row = InventoryItem(
        # legacy_id is NOT NULL and unique on this table (it predates the catalogue and is how
        # imported rows are matched). New rows get a generated one; nothing reads it.
        legacy_id="INV-" + uuid.uuid4().hex[:16].upper(),
        location_id=location.id,
        plant_id=location.plant_id,
        catalogue_id=catalogue.id,
        item_name=catalogue.item_name,
        sku=catalogue.part_number,
        unit=catalogue.unit,
        quantity=Decimal("0"),
        reserved_quantity=Decimal("0"),
        damaged_quantity=Decimal("0"),
        payload={},
    )
    db.add(row)
    db.flush()
    return row


def stock_status(available, minimum) -> str:
    """IN STOCK / LOW STOCK / OUT OF STOCK, from one place so every surface agrees."""
    available = quantize(available)
    if available <= 0:
        return "Out of Stock"
    if minimum is not None and available <= quantize(minimum):
        return "Low Stock"
    return "In Stock"


def usable_available(row: InventoryItem | None) -> Decimal:
    """What can actually be promised: on hand, less what is already committed elsewhere.

    Damaged stock is tracked separately and is never part of this figure.
    """
    if row is None:
        return Decimal("0")
    return quantize(row.quantity) - quantize(row.reserved_quantity)


def inventory_item_for_requirement(db: Session, item: RequirementCatalogueItem) -> InventoryCatalogue:
    """The shared inventory item an equipment catalogue row stands for.

    The two catalogues are deliberately separate: ``requirement_catalogue`` is the equipment
    workbook (category > equipment > sub part), ``inventory_catalogue`` is what stock is counted
    against. A row here is created the first time a sub-part is actually used -- requested, or
    moved by a stock operation -- so the Spare Parts register is not pre-filled with items no
    plant has ever touched. Both paths come through this one function, so a requirement and a
    stock operation for the same sub-part always land on the same item.
    """
    if item.inventory_catalogue_id:
        found = db.get(InventoryCatalogue, item.inventory_catalogue_id)
        if found is not None and found.is_active:
            return found
    name = f"{item.equipment} - {item.specification}"[:255]
    found = db.scalar(select(InventoryCatalogue).where(InventoryCatalogue.item_code == item.item_code))
    if found is None:
        found = db.scalar(select(InventoryCatalogue).where(
            func.lower(func.trim(InventoryCatalogue.item_name)) == name.lower(),
            func.coalesce(InventoryCatalogue.part_number, "") == ""))
    if found is None:
        found = InventoryCatalogue(
            item_code=item.item_code, item_name=name, category=item.category,
            brand=(" / ".join(item.makes or [])[:160] or None), specification=item.specification,
            equipment_compatibility=item.equipment, unit=item.unit or "Nos")
        db.add(found)
        db.flush()
    item.inventory_catalogue_id = found.id
    return found


# ---------------------------------------------------------------------------
# Maker-checker
# ---------------------------------------------------------------------------
def assert_can_approve(user: User, transaction) -> None:
    """The approval gate. Both halves are checked here, server-side, every time.

    The permission half ("is this role an approver at all") is checked by the route's
    ``require_permission("inventory.approve")``. This is the separation half: an approver may
    not approve a transaction they themselves submitted, whatever the client sends.
    """
    if transaction.status not in PENDING_STATUSES:
        _fail(f"This transaction is already {transaction.status.lower()}")
    if transaction.submitted_by_id is not None and transaction.submitted_by_id == user.id:
        _fail("You cannot approve a transaction you submitted yourself", 403)


def _ledger(db: Session, transaction, location_id, catalogue_id, movement_type,
            signed_quantity, previous, new, user: User, *, plant_id=None) -> None:
    """One immutable ledger row. Never updated, never deleted -- corrections are reversals."""
    db.add(InventoryMovement(
        legacy_id="MV-" + uuid.uuid4().hex[:16].upper(),
        catalogue_id=catalogue_id,
        location_id=location_id,
        plant_id=plant_id,
        movement_type=movement_type,
        quantity=quantize(signed_quantity),
        previous_balance=quantize(previous),
        new_balance=quantize(new),
        transaction_id=transaction.id,
        request_id=transaction.request_id,
        approved_by_id=user.id,
        approved_name=user.display_name,
        approved_at=utc_now(),
        movement_at=utc_now(),
        actor=transaction.submitted_name,
        reason=transaction.reason,
        notes=transaction.remarks,
        payload={},
    ))


def _deduct(db: Session, row: InventoryItem, amount: Decimal) -> Decimal:
    """Take stock out, or refuse. Conditional UPDATE, so a concurrent deduction cannot oversell.

    Returns the balance before the move. Mirrors the technique already used by the
    issue-consumption path, rather than inventing a second way to do the same thing.
    """
    before = quantize(row.quantity)
    available = quantize(row.quantity) - quantize(row.reserved_quantity)
    if amount > available:
        _fail(f"Insufficient stock: {available} available")
    result = db.execute(
        update(InventoryItem)
        .where(InventoryItem.id == row.id, InventoryItem.quantity >= amount)
        .values(quantity=InventoryItem.quantity - amount)
        .execution_options(synchronize_session=False)
    )
    if result.rowcount != 1:
        current = db.scalar(select(InventoryItem.quantity).where(InventoryItem.id == row.id))
        _fail(f"Insufficient stock: {quantize(current)} available")
    db.expire(row, ["quantity"])
    return before


def _add(db: Session, row: InventoryItem, amount: Decimal, *, field: str = "quantity") -> Decimal:
    before = quantize(getattr(row, field))
    column = getattr(InventoryItem, field)
    db.execute(
        update(InventoryItem).where(InventoryItem.id == row.id)
        .values(**{field: column + amount}).execution_options(synchronize_session=False)
    )
    db.expire(row, [field])
    return before


def apply_transaction(db: Session, transaction, user: User) -> dict:
    """Move the stock an approved transaction describes, and write its ledger rows.

    The only place in the application that changes an official balance from the inventory
    module. Callers must already have passed ``assert_can_approve``.
    """
    catalogue = db.get(InventoryCatalogue, transaction.catalogue_id)
    source = db.get(InventoryLocation, transaction.location_id)
    amount = quantize(transaction.quantity)
    operation = transaction.operation

    if operation == "Stock Transfer":
        # Reserve at the source now; the stock only leaves on confirmed dispatch and only
        # arrives on confirmed receipt, so it is never in two places and never in none.
        row = balance_row(db, source, catalogue, create=True, lock=True)
        if usable_available(row) < amount:
            _fail(f"Insufficient unreserved stock: {usable_available(row)} available")
        _add(db, row, amount, field="reserved_quantity")
        return {"reserved": str(amount)}

    row = balance_row(db, source, catalogue, create=True, lock=True)

    if operation in DEDUCTING:
        before = _deduct(db, row, amount)
        _ledger(db, transaction, source.id, catalogue.id, operation, -amount,
                before, before - amount, user, plant_id=source.plant_id)
        return {"previous_balance": str(before), "new_balance": str(before - amount)}

    if operation == "Stock Receipt":
        before = _add(db, row, amount)
        _ledger(db, transaction, source.id, catalogue.id, operation, amount,
                before, before + amount, user, plant_id=source.plant_id)
        return {"previous_balance": str(before), "new_balance": str(before + amount)}

    if operation == "Material Return":
        # Damaged or unusable material is recorded, but never joins usable stock (spec 7D).
        if transaction.condition in ("Damaged", "Unusable"):
            before = _add(db, row, amount, field="damaged_quantity")
            _ledger(db, transaction, source.id, catalogue.id,
                    f"Material Return ({transaction.condition})", amount,
                    before, before + amount, user, plant_id=source.plant_id)
            return {"damaged_previous": str(before), "damaged_new": str(before + amount)}
        before = _add(db, row, amount)
        _ledger(db, transaction, source.id, catalogue.id, "Material Return (Usable)", amount,
                before, before + amount, user, plant_id=source.plant_id)
        return {"previous_balance": str(before), "new_balance": str(before + amount)}

    if operation == "Stock Adjustment":
        # Reconcile the official figure to the approved physical count. The ledger records the
        # discrepancy as a signed movement, so the correction is auditable rather than silent.
        counted = quantize(transaction.counted_quantity)
        before = quantize(row.quantity)
        if counted < quantize(row.reserved_quantity):
            _fail(f"Counted {counted} is below the {quantize(row.reserved_quantity)} already reserved")
        db.execute(
            update(InventoryItem).where(InventoryItem.id == row.id)
            .values(quantity=counted).execution_options(synchronize_session=False)
        )
        db.expire(row, ["quantity"])
        _ledger(db, transaction, source.id, catalogue.id, "Stock Adjustment", counted - before,
                before, counted, user, plant_id=source.plant_id)
        return {"previous_balance": str(before), "new_balance": str(counted)}

    _fail(f"Unsupported operation: {operation}", 422)


def confirm_dispatch(db: Session, transaction, user: User, amount: Decimal) -> dict:
    """Source stock leaves. Partial dispatches are allowed; the rest stays reserved."""
    catalogue = db.get(InventoryCatalogue, transaction.catalogue_id)
    source = db.get(InventoryLocation, transaction.location_id)
    outstanding = quantize(transaction.quantity) - quantize(transaction.dispatched_quantity)
    if amount <= 0 or amount > outstanding:
        _fail(f"Dispatch quantity must be between 0 and {outstanding}", 422)
    row = balance_row(db, source, catalogue, create=True, lock=True)
    if amount > quantize(row.reserved_quantity):
        _fail(f"Dispatch quantity exceeds reserved stock: {quantize(row.reserved_quantity)} reserved", 409)
    if amount > quantize(row.quantity):
        _fail(f"Insufficient stock: {quantize(row.quantity)} available", 409)
    before = _deduct(db, row, amount)
    # Release the matching reservation: the stock has physically gone, so it is no longer
    # "held here for a transfer", it is simply no longer here.
    db.execute(
        update(InventoryItem).where(InventoryItem.id == row.id)
        .values(reserved_quantity=InventoryItem.reserved_quantity - amount)
        .execution_options(synchronize_session=False))
    db.expire(row, ["reserved_quantity"])
    _ledger(db, transaction, source.id, catalogue.id, "Transfer Dispatch", -amount,
            before, before - amount, user, plant_id=source.plant_id)
    return {"previous_balance": str(before), "new_balance": str(before - amount)}


def confirm_receipt(db: Session, transaction, user: User, amount: Decimal) -> dict:
    """Destination stock arrives. Never more than has actually been dispatched."""
    catalogue = db.get(InventoryCatalogue, transaction.catalogue_id)
    destination = db.get(InventoryLocation, transaction.destination_location_id)
    outstanding = quantize(transaction.dispatched_quantity) - quantize(transaction.received_quantity)
    if amount <= 0 or amount > outstanding:
        _fail(f"Receipt quantity must be between 0 and {outstanding}", 422)
    row = balance_row(db, destination, catalogue, create=True, lock=True)
    before = _add(db, row, amount)
    _ledger(db, transaction, destination.id, catalogue.id, "Transfer Receipt", amount,
            before, before + amount, user, plant_id=destination.plant_id)
    return {"previous_balance": str(before), "new_balance": str(before + amount)}


# ---------------------------------------------------------------------------
# Numbering
# ---------------------------------------------------------------------------
def next_request_no(db: Session) -> str:
    """REQ-YYYY-NNNN, sequential within the business year."""
    year = utc_now().year
    prefix = f"REQ-{year}-"
    # From the highest number, not a count: deleting a plant deletes its requests, and a count would
    # then hand out a number that is still in use, every time. Longest first, so 10000 follows 9999.
    last = db.scalar(select(MaterialRequest.request_no)
                     .where(MaterialRequest.request_no.like(prefix + "%"))
                     .order_by(func.length(MaterialRequest.request_no).desc(),
                               MaterialRequest.request_no.desc()).limit(1))
    used = int(last[len(prefix):]) if last and last[len(prefix):].isdigit() else 0
    # A UNIQUE constraint backs this up: if two requests race to the same number, the second
    # fails its insert rather than quietly sharing an id.
    return f"{prefix}{used + 1:04d}"


def next_txn_no() -> str:
    return "TXN-" + uuid.uuid4().hex[:12].upper()
