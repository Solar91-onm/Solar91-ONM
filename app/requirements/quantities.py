"""How many of each catalogue item a plant actually has.

The equipment workbook carries no quantities, so each figure comes from a record the plant already
holds. In order:

1. **manual** -- a figure a manager entered, or a Site Engineer entered and an approver allowed,
                 for that plant and item. This is how a plant's numbers are recorded.
2. **pm**     -- the unit count in the plant's PM settings, for the few equipment types that are
                 counted there and have a single specification (inverters, ACCB, IDT, Aux., VCB).

A plant's Bill of Materials is **not** a source. BOM lines are free text written for procurement,
so reading them as counts of catalogue items gave numbers nobody on site had checked. The site
engineer enters the number instead, and an item with no entry says "Not recorded" rather than
carrying a figure guessed from a BOQ line. The BOM page itself is unchanged.
"""
from __future__ import annotations

import re
from collections import defaultdict
from decimal import Decimal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.models import (PlantRequirementQuantity, PMUnitConfig,
                             RequirementCatalogueItem)
from app.equipment.service import canonical_key

# Equipment the PM settings count directly. Only single-specification equipment belongs here: a
# count of "inverters" cannot say which of several specifications it means.
PM_EQUIPMENT = {
    "String Inverter": "inverter",
    "ACCB Box": "accb",
    "Inverter Duty Transformer": "idt_transformer",
    "Auxiliary Transformer": "aux_transformer",
    "VCB Panel": "vcb",
}

_UNITS = {
    "nos": {"no", "nos", "ea", "each", "pc", "pcs", "piece", "pieces", "number", "numbers", "unit", "units"},
    "mtr": {"m", "mtr", "mtrs", "meter", "meters", "metre", "metres", "rmt"},
    "kg": {"kg", "kgs"},
    "set": {"set", "sets"},
    "packet": {"packet", "packets", "pkt", "pkts"},
    "can": {"can", "cans"},
    "kwp": {"kwp"},
}
_UNIT_OF = {alias: unit for unit, aliases in _UNITS.items() for alias in aliases}


def unit_key(unit: str | None) -> str | None:
    text = re.sub(r"[^a-z]", "", str(unit or "").lower())
    return _UNIT_OF.get(text, text) or None


def whole_only(unit: str | None) -> bool:
    """True for things counted one by one, so half of one is a typing mistake."""
    return unit_key(unit) in (None, "nos", "set", "packet", "can")


def catalogue(db: Session) -> list[RequirementCatalogueItem]:
    return list(db.scalars(select(RequirementCatalogueItem)
                           .where(RequirementCatalogueItem.is_active.is_(True))
                           .order_by(RequirementCatalogueItem.sort_order)))


def _from_pm(db: Session, items, plant_ids: list[UUID]) -> dict[UUID, dict]:
    by_key = {PM_EQUIPMENT[i.equipment]: i.id for i in items if i.equipment in PM_EQUIPMENT}
    seen: dict[tuple, list] = defaultdict(list)
    for row in db.execute(select(PMUnitConfig.plant_id, PMUnitConfig.equipment_type,
                                 PMUnitConfig.total_units, PMUnitConfig.maker)
                          .where(PMUnitConfig.plant_id.in_(plant_ids))):
        key = canonical_key(row.equipment_type)
        if key in by_key and row.total_units:
            seen[(row.plant_id, by_key[key])].append(row)
    out: dict[UUID, dict] = defaultdict(dict)
    for (pid, item_id), rows in seen.items():
        if len(rows) == 1:
            out[pid][item_id] = (Decimal(rows[0].total_units), rows[0].maker or None)
    return out


def for_plants(db: Session, items: list[RequirementCatalogueItem],
               plant_ids: list[UUID]) -> dict[UUID, dict]:
    """Per plant: ``items`` {item id: {quantity, make, source, version}}."""
    if not plant_ids or not items:
        return {pid: {"items": {}} for pid in plant_ids}
    active = {i.id for i in items}
    pm = _from_pm(db, items, plant_ids)
    out = {pid: {"items": {i: {"quantity": q, "make": m, "source": "pm", "version": 0}
                           for i, (q, m) in pm.get(pid, {}).items()}}
           for pid in plant_ids}
    for row in db.scalars(select(PlantRequirementQuantity)
                          .where(PlantRequirementQuantity.plant_id.in_(plant_ids))):
        if row.item_id in active:
            before = out[row.plant_id]["items"].get(row.item_id)
            out[row.plant_id]["items"][row.item_id] = {
                "quantity": row.quantity, "make": row.make or (before or {}).get("make"),
                "source": "manual", "version": row.row_version}
    return out
