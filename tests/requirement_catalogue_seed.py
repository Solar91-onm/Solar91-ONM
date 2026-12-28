"""Load the catalogue migration 074 writes into the test database.

Tests build their schema from the models, which carry no rows, so the catalogue is read straight
out of the migration file. Testing against those exact rows is the point: a typo in the migration
shows up as a failing test, not as a missing item on site.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from app.core.models import RequirementCatalogueItem

MIGRATION = Path(__file__).resolve().parents[1] / "database" / "migrations" / "074_requirement_catalogue.sql"
_VALUE = r"(NULL|'(?:[^']|'')*'|\d+)"
_ROW = re.compile(r"^\s*\(" + r",\s*".join([_VALUE] * 9) + r"\),?\s*$", re.M)


def _value(text: str):
    if text == "NULL":
        return None
    if text.startswith("'"):
        return text[1:-1].replace("''", "'")
    return int(text)


def catalogue_rows() -> list[dict]:
    sql = MIGRATION.read_text(encoding="utf-8")
    block = sql[sql.index("FROM (VALUES"):sql.index(") AS v(")]
    keys = ("item_code", "category", "category_order", "equipment", "equipment_order",
            "specification", "makes", "unit", "sort_order")
    rows = [dict(zip(keys, map(_value, match.groups()))) for match in _ROW.finditer(block)]
    for row in rows:
        row["makes"] = json.loads(row["makes"])
    return rows


def seed_requirement_catalogue(db) -> list[RequirementCatalogueItem]:
    items = [RequirementCatalogueItem(**row) for row in catalogue_rows()]
    db.add_all(items)
    db.commit()
    return items
