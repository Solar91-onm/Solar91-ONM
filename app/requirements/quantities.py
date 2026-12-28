"""How many of each catalogue item a plant actually has.

The equipment workbook carries no quantities, so each figure comes from a record the plant already
holds. In order:

1. **manual** -- a figure a manager entered for that plant and item.
2. **bom**    -- the plant's own Bill of Materials line for that item.
3. **pm**     -- the unit count in the plant's PM settings, for the few equipment types that are
                counted there and have a single specification (inverters, ACCB, IDT, Aux., VCB).

BOM lines are free text, so a line is used only when it can mean one catalogue item and nothing
else. When it is unclear, the item has no quantity and the page says "Not recorded": a blank gets
filled in, a wrong number gets ordered against.
"""
from __future__ import annotations

import re
import threading
from collections import Counter, defaultdict
from decimal import Decimal
from functools import lru_cache
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.models import (BomItem, PlantRequirementQuantity, PMUnitConfig,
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
# "Solar" is left off as often as it is written ("PV module 545 Wp"), and no two items differ by it.
_FILLER = {"x", "of", "the", "and", "with", "for", "a", "solar"}
# A figure with one of these after it is a rating. Two different ratings mean two different items.
_RATINGS = {"wp", "kw", "kva", "kv", "hp", "sqmm", "mm"}


def unit_key(unit: str | None) -> str | None:
    text = re.sub(r"[^a-z]", "", str(unit or "").lower())
    return _UNIT_OF.get(text, text) or None


def whole_only(unit: str | None) -> bool:
    """True for things counted one by one, so half of one is a typing mistake."""
    return unit_key(unit) in (None, "nos", "set", "packet", "can")


@lru_cache(maxsize=16384)
def _words(text: str) -> tuple[str, ...]:
    text = text.lower().replace("×", "x")
    text = re.sub(r"sq\.?\s*mm", "sqmm", text)
    words = []
    for word in re.findall(r"\d+(?:\.\d+)?|[a-z]+", text):
        if word in _FILLER:
            continue
        if word.isalpha() and len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
            word = word[:-1]
        words.append(word)
    return tuple(words)


def _ratings(words: tuple[str, ...]) -> dict[str, set[str]]:
    found: dict[str, set[str]] = defaultdict(set)
    for number, unit in zip(words, words[1:]):
        if unit in _RATINGS and number[0].isdigit():
            found[unit].add(number)
    return found


def _without_ratings(words: tuple[str, ...]) -> tuple[str, ...]:
    """The words left once every "<figure> <rating unit>" pair is taken out."""
    kept, skip = [], False
    for index, word in enumerate(words):
        if skip:
            skip = False
            continue
        following = words[index + 1] if index + 1 < len(words) else ""
        if word[0].isdigit() and following in _RATINGS:
            skip = True
            continue
        kept.append(word)
    return tuple(kept)


class Matcher:
    """Finds the one catalogue item a BOM line describes, or nothing."""

    def __init__(self, items: list[RequirementCatalogueItem]):
        self._units = {i.id: unit_key(i.unit) for i in items}
        self._full = {i.id: Counter(_words(f"{i.equipment} {i.specification}")) for i in items}
        self._specs = {i.id: _words(i.specification) for i in items}
        by_equipment: dict[str, list] = defaultdict(list)
        for item in items:
            by_equipment[item.equipment].append(item.id)
        self._single = {frozenset(_words(name)): ids[0]
                        for name, ids in by_equipment.items() if len(ids) == 1}
        self._cache: dict[tuple, tuple[UUID, bool] | None] = {}

    def find(self, name: str, specs: str | None, unit: str | None) -> tuple[UUID, bool] | None:
        """(item id, exact). ``exact`` is False when only the equipment name matched."""
        key = (name, specs, unit)
        if key not in self._cache:
            if len(self._cache) > 20000:
                self._cache.clear()
            self._cache[key] = self._find(*key)
        return self._cache[key]

    def _find(self, name, specs, unit):
        line = Counter(_words(f"{name} {specs or ''}"))
        # Every word of the equipment and of its specification is on the line.
        hits = [i for i, words in self._full.items() if words <= line]
        # "4 sqmm" is also inside "4 sqmm (ABT Meter)": keep the most specific.
        hits = [i for i in hits
                if not any(i != j and self._full[i] <= self._full[j] and self._full[i] != self._full[j]
                           for j in hits)]
        if len(hits) == 1:
            return (hits[0], True) if self._unit_agrees(hits[0], unit) else None
        if hits:
            return None
        # The line only names the equipment, and that equipment has one specification. A rating
        # written into the name ("DC Cable 4 sqmm") is not part of the equipment's name, but it
        # still has to agree with the specification's own rating.
        item = self._single.get(frozenset(_without_ratings(_words(name))))
        if item is None or not self._unit_agrees(item, unit):
            return None
        ours, theirs = _ratings(self._specs[item]), _ratings(_words(f"{name} {specs or ''}"))
        if any(rating in ours and not (ours[rating] & values) for rating, values in theirs.items()):
            return None
        return item, False

    def _unit_agrees(self, item_id, unit) -> bool:
        """5,368 kWp of modules is not 5,368 modules."""
        ours, theirs = self._units[item_id], unit_key(unit)
        return ours is None or ours == (theirs or "nos")


# plant id -> (what its BOM looked like, the result). The BOM is long and rarely edited, so it is
# read again only when a line was added, removed or changed. Holds counts, never anything private.
_LOCK = threading.Lock()
_BOM_CACHE: dict[UUID, tuple[tuple, dict, int]] = {}
_MATCHER: tuple[tuple, Matcher] | None = None


def clear_cache() -> None:
    global _MATCHER
    with _LOCK:
        _BOM_CACHE.clear()
        _MATCHER = None


def catalogue(db: Session) -> list[RequirementCatalogueItem]:
    return list(db.scalars(select(RequirementCatalogueItem)
                           .where(RequirementCatalogueItem.is_active.is_(True))
                           .order_by(RequirementCatalogueItem.sort_order)))


def _matcher(items: list[RequirementCatalogueItem]) -> tuple[tuple, Matcher]:
    global _MATCHER
    stamp = tuple((i.id, i.equipment, i.specification, i.unit) for i in items)
    with _LOCK:
        if _MATCHER is None or _MATCHER[0] != stamp:
            _MATCHER = (stamp, Matcher(items))
            _BOM_CACHE.clear()
        return _MATCHER


def _from_bom(db: Session, items, plant_ids: list[UUID]) -> dict[UUID, tuple[dict, int]]:
    """Per plant: {item id: (quantity, make)} and how many BOM lines could not be used."""
    _, matcher = _matcher(items)
    stamps = {row[0]: tuple(row[1:]) for row in db.execute(
        select(BomItem.plant_id, func.count(), func.max(BomItem.updated_at),
               func.sum(BomItem.row_version), func.sum(BomItem.quantity))
        .where(BomItem.plant_id.in_(plant_ids)).group_by(BomItem.plant_id))}
    out: dict[UUID, tuple[dict, int]] = {}
    stale = []
    with _LOCK:
        for pid in plant_ids:
            cached = _BOM_CACHE.get(pid)
            if pid not in stamps:
                out[pid] = ({}, 0)
            elif cached and cached[0] == stamps[pid]:
                out[pid] = (cached[1], cached[2])
            else:
                stale.append(pid)
    if not stale:
        return out
    lines = defaultdict(list)
    for row in db.execute(select(BomItem.plant_id, BomItem.item_name, BomItem.specs, BomItem.unit,
                                 BomItem.quantity, BomItem.maker)
                          .where(BomItem.plant_id.in_(stale))):
        lines[row.plant_id].append(row)
    for pid in stale:
        matched, unused = defaultdict(list), 0
        for row in lines[pid]:
            hit = matcher.find(row.item_name, row.specs, row.unit)
            if hit is None or row.quantity is None:
                unused += 1
            else:
                matched[hit[0]].append((hit[1], row))
        found = {}
        for item_id, hits in matched.items():
            exact = [row for is_exact, row in hits if is_exact]
            # Several lines naming only the equipment may be different variants, so they are not
            # added together.
            rows = exact or ([hits[0][1]] if len(hits) == 1 else [])
            unused += len(hits) - len(rows)
            if rows:
                makes = list(dict.fromkeys(r.maker.strip() for r in rows if r.maker and r.maker.strip()))
                found[item_id] = (sum((Decimal(str(r.quantity)) for r in rows), Decimal(0)),
                                  " / ".join(makes) or None)
        out[pid] = (found, unused)
        with _LOCK:
            _BOM_CACHE[pid] = (stamps[pid], found, unused)
    return out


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
    """Per plant: ``items`` {item id: {quantity, make, source, version}} and ``unusedBomLines``."""
    if not plant_ids or not items:
        return {pid: {"items": {}, "unusedBomLines": 0} for pid in plant_ids}
    active = {i.id for i in items}
    bom, pm = _from_bom(db, items, plant_ids), _from_pm(db, items, plant_ids)
    out = {}
    for pid in plant_ids:
        found, unused = bom[pid]
        rows = {i: {"quantity": q, "make": m, "source": "pm", "version": 0}
                for i, (q, m) in pm.get(pid, {}).items()}
        rows.update({i: {"quantity": q, "make": m, "source": "bom", "version": 0}
                     for i, (q, m) in found.items()})
        out[pid] = {"items": rows, "unusedBomLines": unused}
    for row in db.scalars(select(PlantRequirementQuantity)
                          .where(PlantRequirementQuantity.plant_id.in_(plant_ids))):
        if row.item_id in active:
            before = out[row.plant_id]["items"].get(row.item_id)
            out[row.plant_id]["items"][row.item_id] = {
                "quantity": row.quantity, "make": row.make or (before or {}).get("make"),
                "source": "manual", "version": row.row_version}
    return out
