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

A line is read in two passes. The strict pass needs every word of the catalogue row on the line.
Real BOQs rarely write it that way ("3C 300 sq.mm AL, ARM XLPE Cable" for "AC HT Cable / 3C x 300
sqmm AL Armoured XLPE"), so a second pass names the equipment by its usual BOQ wording (``ALIASES``)
or, for cables, by their construction, and then picks the specification whose figures are all on
the line. Bracketed words in a specification ("4 sqmm (CT PT end)") say which one it is, so they
must be on the line too. Ratings must agree, a line offering alternatives ("540/545/550 Wp") is
never read as one of them, and a tie between two rows gives no answer.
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
# How BOQs spell what the catalogue spells otherwise, typing slips included. Applied to both sides.
_SPELLING = {
    "fancing": "fencing", "bounadry": "boundary", "auxilary": "auxiliary", "arrestor": "arrester",
    "chanel": "channel", "calmp": "clamp", "gaurding": "guarding", "coted": "coated",
    "syntax": "sintex", "columkn": "column", "purling": "purlin", "compresion": "compression",
    "flexiable": "flexible", "arm": "armoured", "armored": "armoured", "inv": "inverter",
    "feet": "ft", "foot": "ft", "meter": "m", "metre": "m", "mtr": "m", "mtrs": "m", "meters": "m",
    "single": "1", "three": "3", "copper": "cu", "aluminium": "al", "aluminum": "al",
}
# Words that exclude each other: a copper cable is not an aluminium one.
_EXCLUSIVE = (frozenset({"cu", "al"}), frozenset({"indoor", "outdoor"}))
# Count words that say nothing about which item a line is.
_COUNT_WORDS = {"set", "pc", "pcs", "no", "nos", "packet"}
# Equipment that BOQs name differently from the catalogue. Each entry is a set of words that, all in
# a line's item name, name that equipment ("*" first: anywhere on the line, as MMS hardware is named
# only by its bolt size and its "washer" in the description). The catalogue's own name works too.
ALIASES: dict[str, list[str]] = {
    "DC Cable": ["xlpo cable"],
    "AC HT Cable": ["ht cable"],
    "AC LT Cable": ["lt cable"],
    "Module Mounting Structure": ["structure mount"],
    "Switchyard Fencing": ["fencing", "switchyard"],
    "Conduit Fitting": ["joint", "coupler", "reducer"],
    "Fire Bucket": ["bucket"],
    "Equipment Stand": ["stand"],
    "Street Light Pole & Arm": ["street light pole"],
    "Water Pump Motor": ["motor"],
    "Elbow (L Bend)": ["elbow", "l bend"],
    "Tee": ["t bend"],
    "4-Way Joint": ["4 way"],
    "Union / FAPT / MAPT": ["union", "fapt", "mapt", "fabt", "mabt"],
    "Line Clamp": ["clamp dog"],
    "Cross Arm & Top": ["cross arm", "top hamper", "cpc"],
    "VCB Panel": ["vcb"],
    "Metering Cubicle": ["metering"],
    "MMS Member": ["rafter", "purlin", "bracing", "column"],
    "MMS Hardware": ["*washer"],
    "Cable Lug - Cu Ring": ["lug cu ring"],
    "Cable Lug - Cu Pin": ["lug cu pin"],
    "Cable Lug - AL Ring": ["lug al ring"],
    "Cable Lug - AL Pin": ["lug al pin"],
    "Cable Lug - Bimetallic Ring": ["lug bimetallic ring"],
    "Cable Gland": ["gland"],
}


def unit_key(unit: str | None) -> str | None:
    text = re.sub(r"[^a-z]", "", str(unit or "").lower())
    return _UNIT_OF.get(text, text) or None


def whole_only(unit: str | None) -> bool:
    """True for things counted one by one, so half of one is a typing mistake."""
    return unit_key(unit) in (None, "nos", "set", "packet", "can")


def _normal(text: str) -> str:
    text = text.lower().replace("×", "x")
    text = re.sub(r"sq\.?\s*mm", "sqmm", text)
    # Cores: "1 Core", "3C", "3.5C x", "12CX1.5" are all "<n>c".
    text = re.sub(r"(\d+(?:\.\d+)?)\s*(?:core|c)(?![a-z])", r" \1c ", text)
    text = re.sub(r"(\d+(?:\.\d+)?)\s*c(?=x\d)", r" \1c ", text)
    text = re.sub(r"bi\s*-?\s*metall?ic", "bimetallic", text)
    text = re.sub(r"lighting\s+arrest", "lightning arrest", text)
    text = re.sub(r"\bm\s*-\s*m\b|\bm\s+to\s+m\b", "module to module", text)
    return text


def _is_number(word: str) -> bool:
    return bool(re.fullmatch(r"\d+(?:\.\d+)?", word))


@lru_cache(maxsize=16384)
def _words(text: str) -> tuple[str, ...]:
    words = []
    for word in re.findall(r"\d+(?:\.\d+)?c(?![a-z])|\d+(?:\.\d+)?|[a-z]+", _normal(text)):
        word = _SPELLING.get(word, word)
        if word in _FILLER:
            continue
        if word.isalpha() and len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
            word = _SPELLING.get(word[:-1], word[:-1])
        words.append(word)
    return tuple(words)


@lru_cache(maxsize=16384)
def _slash_groups(text: str) -> tuple[frozenset, ...]:
    """Figures written as alternatives: "540/545/550", "250/5"."""
    return tuple(frozenset(_words(group.replace("/", " ")))
                 for group in re.findall(r"\d+(?:\.\d+)?(?:\s*/\s*\d+(?:\.\d+)?)+", text.lower()))


def _ratings(words: tuple[str, ...]) -> dict[str, set[str]]:
    """{unit: figures}. "11/0.415 kV" rates both figures in kV."""
    found: dict[str, set[str]] = defaultdict(set)
    for index, unit in enumerate(words):
        if unit not in _RATINGS:
            continue
        back = index - 1
        while back >= 0 and index - back <= 3 and _is_number(words[back]):
            found[unit].add(words[back])
            back -= 1
    return found


def _line_ratings(name: str, text: str) -> dict[str, set[str]]:
    """A line's ratings. One written in the item name wins over the long description beside it,
    which often mentions other sizes ("L-Joint 32mm ... to connect 32 mm HDPE to 25 mm")."""
    found = _ratings(_words(name))
    for unit, values in _ratings(_words(text)).items():
        found.setdefault(unit, values)
    return found


def _ratings_agree(ours: dict, theirs: dict) -> bool:
    return not any(unit in ours and not (ours[unit] & values) for unit, values in theirs.items())


def _without_ratings(words: tuple[str, ...]) -> tuple[str, ...]:
    """The words left once every "<figure> <rating unit>" pair is taken out."""
    kept, skip = [], False
    for index, word in enumerate(words):
        if skip:
            skip = False
            continue
        following = words[index + 1] if index + 1 < len(words) else ""
        if _is_number(word) and following in _RATINGS:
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
        # The second pass.
        self._siblings = {i.id: len(by_equipment[i.equipment]) for i in items}
        self._equipment = {i.id: i.equipment for i in items}
        self._all_words = {i.id: frozenset(_words(f"{i.equipment} {i.specification}")) for i in items}
        self._spec_words = {i.id: frozenset(w for w in _words(i.specification) if w not in _COUNT_WORDS)
                            for i in items}
        self._figures, self._marks = {}, {}
        for item in items:
            outside = re.sub(r"\([^)]*\)", " ", item.specification)
            inside = " ".join(re.findall(r"\(([^)]*)\)", item.specification))
            self._figures[item.id] = frozenset(w for w in _words(outside) if _is_number(w))
            self._marks[item.id] = frozenset(w for w in _words(inside)
                                             if not _is_number(w) and w not in _COUNT_WORDS)
        self._by_equipment = dict(by_equipment)
        self._own_name = {name: frozenset(_words(name)) for name in by_equipment}
        self._aliases = {name: tuple((frozenset(_words(a.lstrip("*"))), a.startswith("*")) for a in aliases)
                         for name, aliases in ALIASES.items()}
        # Per item: the words of its specification that set it apart from its siblings.
        self._telling = {}
        for name, ids in by_equipment.items():
            words = {i: frozenset(w for w in self._spec_words[i] if not _is_number(w)) for i in ids}
            shared = frozenset.intersection(*words.values()) if len(ids) > 1 else frozenset()
            for i in ids:
                self._telling[i] = words[i] - shared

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
        if len(hits) > 1:
            return None
        text = f"{name} {specs or ''}"
        strict = hits[0] if hits else None
        if strict is not None and (not self._unit_agrees(strict, unit) or self._alternatives(strict, text)
                                   or not _ratings_agree(_ratings(self._specs[strict]),
                                                         _line_ratings(name, text))):
            return None
        loose = self._loose(name, specs, unit)
        if strict is not None:
            # Two rows can share every word ("Insulator Pin" / "Pin Insulator"): the second pass
            # may find the one more of whose words are on the line. Level, there is no answer.
            if loose is None or loose[0] == strict:
                return strict, True
            score = len(self._all_words[strict] & frozenset(line))
            if loose[2] == score:
                return None
            return (loose[0], loose[1]) if loose[2] > score else (strict, True)
        if loose is not None:
            return loose[0], loose[1]
        # The line only names the equipment, and that equipment has one specification. A rating
        # written into the name ("DC Cable 4 sqmm") is not part of the equipment's name, but it
        # still has to agree with the specification's own rating.
        item = self._single.get(frozenset(_without_ratings(_words(name))))
        if item is None or not self._unit_agrees(item, unit):
            return None
        ours, theirs = _ratings(self._specs[item]), _ratings(_words(f"{name} {specs or ''}"))
        if not _ratings_agree(ours, theirs):
            return None
        return item, False

    def _alternatives(self, item_id, text) -> bool:
        """True when the line offers this item's figure among others: "540/545/550 Wp"."""
        ours = self._figures.get(item_id) or frozenset(w for w in self._specs[item_id] if _is_number(w))
        spec = self._spec_words.get(item_id) or frozenset(self._specs[item_id])
        return any(group & ours and group - spec for group in _slash_groups(text))

    def _loose(self, name, specs, unit):
        """The second pass: equipment by its BOQ wording, then the one specification that fits."""
        text = f"{name} {specs or ''}"
        line = frozenset(_words(text))
        title = frozenset(_words(name))
        figures = frozenset(w for w in line if _is_number(w))
        ratings = _line_ratings(name, text)
        exclusive = [(group, group & (title if group & title else line)) for group in _EXCLUSIVE]
        found = []   # (score, item id, exact)
        for equipment, ids in self._by_equipment.items():
            single = len(ids) == 1
            named = (self._own_name[equipment] <= (title if single else line)
                     or any(words <= (line if anywhere else title)
                            for words, anywhere in self._aliases.get(equipment, ())))
            cable = equipment.endswith("Cable") and "cable" in title
            if not named and not cable:
                continue
            for item_id in ids:
                if not self._unit_agrees(item_id, unit):
                    continue
                if not _ratings_agree(_ratings(self._specs[item_id]), ratings):
                    continue
                spec = self._spec_words[item_id]
                if any(spec & group and seen and not spec & seen for group, seen in exclusive):
                    continue
                if self._alternatives(item_id, text) or not self._marks[item_id] <= line:
                    continue
                if not self._figures[item_id] <= figures:
                    continue
                if named and single:
                    exact = spec <= line
                elif named:
                    # At least half of the words that set it apart from its siblings, and of all
                    # its words, are on the line.
                    telling = self._telling[item_id]
                    words = frozenset(w for w in spec if not _is_number(w))
                    if (telling and 2 * len(telling & line) < len(telling)) or \
                            (words and 2 * len(words & line) < len(words)):
                        continue
                    exact = True
                else:
                    # A cable named only by its construction: all of it must be on the line.
                    if not spec <= line:
                        continue
                    exact = True
                found.append((len(self._all_words[item_id] & line), item_id, exact))
        if not found:
            return None
        found.sort(key=lambda hit: hit[0], reverse=True)
        if len(found) > 1 and found[0][0] == found[1][0]:
            return None
        return found[0][1], found[0][2], found[0][0]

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
