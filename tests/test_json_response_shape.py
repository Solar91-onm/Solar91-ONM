"""The exact bytes `json_response` produces, pinned.

`app/core/fastjson.py` is the serializer behind the portal's heaviest reads. Swapping what does the
dump is a performance change that must not be a behaviour change, so this file pins the output
byte-for-byte for every type the portal actually puts in a payload, and pins the serialized shape of
a real plant, a real issue and a real PM task read through the API.

`Decimal` is the one that bites: plant capacities and coordinates are `Numeric` columns, so they
arrive as `Decimal`, and whether `Decimal("12.500")` is written as `12.5`, `"12.500"` or `12`
changes what the Dashboard displays.
"""
from __future__ import annotations

from datetime import date, datetime, time, timezone
from decimal import Decimal
from enum import Enum
import json
import uuid

import pytest

from app.core.fastjson import json_response
from app.core.models import Issue, OMTask, Plant
from tests.conftest import login_user


class Severity(str, Enum):
    high = "High"


FIXED_UUID = uuid.UUID("0f7b4a1e-2c3d-4e5f-8a9b-0c1d2e3f4a5b")

# Every value type the portal puts in a JSON payload, and the exact bytes it must become.
CASES: list[tuple[str, object, bytes]] = [
    ("integral decimal", Decimal("12"), b"12"),
    ("integral decimal with trailing zeros", Decimal("1200"), b"1200"),
    ("fractional decimal", Decimal("12.500"), b"12.5"),
    ("capacity decimal", Decimal("1234.567"), b"1234.567"),
    ("negative decimal", Decimal("-0.125"), b"-0.125"),
    ("exponent decimal", Decimal("1E+2"), b"100"),
    ("naive datetime", datetime(2026, 12, 22, 9, 30, 15), b'"2026-12-22T09:30:15"'),
    ("aware datetime", datetime(2026, 12, 22, 9, 30, 15, tzinfo=timezone.utc), b'"2026-12-22T09:30:15+00:00"'),
    ("datetime with microseconds", datetime(2026, 12, 22, 9, 30, 15, 123456), b'"2026-12-22T09:30:15.123456"'),
    ("date", date(2026, 12, 22), b'"2026-12-22"'),
    ("time", time(6, 5, 4), b'"06:05:04"'),
    ("uuid", FIXED_UUID, b'"0f7b4a1e-2c3d-4e5f-8a9b-0c1d2e3f4a5b"'),
    ("enum", Severity.high, b'"High"'),
    ("none", None, b"null"),
    ("bool", True, b"true"),
    ("int", 7, b"7"),
    ("float", 1.5, b"1.5"),
    ("empty string", "", b'""'),
    ("non-ascii", "Pandya \u2014 Ahmedabad", "\"Pandya \u2014 Ahmedabad\"".encode("utf-8")),
    ("quote and backslash", 'a"b\\c', b'"a\\"b\\\\c"'),
    ("newline", "a\nb", b'"a\\nb"'),
    ("empty list", [], b"[]"),
    ("empty dict", {}, b"{}"),
]


@pytest.mark.parametrize("label,value,expected", CASES, ids=[case[0] for case in CASES])
def test_each_value_type_serializes_to_exactly_these_bytes(label, value, expected):
    assert json_response({"v": value}).body == b'{"v":' + expected + b"}"


def test_a_set_becomes_a_json_array():
    """A set has no order, so only its contents can be pinned."""
    body = json.loads(json_response({"v": {"b", "a"}}).body)
    assert sorted(body["v"]) == ["a", "b"]


def test_separators_stay_compact_and_keys_keep_their_order():
    payload = {"zebra": 1, "alpha": {"inner": [1, {"two": 2}]}}
    assert json_response(payload).body == b'{"zebra":1,"alpha":{"inner":[1,{"two":2}]}}'


def test_the_response_is_json_with_no_charset_surprise():
    response = json_response({"v": 1})
    assert response.media_type == "application/json"
    assert response.status_code == 200


def test_a_value_it_cannot_encode_still_produces_valid_json():
    """The documented contract: anything unencodable falls back, output never breaks."""
    class Opaque:
        def __init__(self):
            self.a = 1

    body = json_response({"v": Opaque()}).body
    assert json.loads(body) == {"v": {"a": 1}}


def test_a_non_finite_float_becomes_null_rather_than_invalid_json():
    """This is the one place the output deliberately changed, and it changed from broken to valid.

    `json.dumps(..., allow_nan=False)` raised on NaN, which sent the payload down the fallback path,
    where `JSONResponse` dumps with `allow_nan=True` and writes a bare `NaN`. That is not JSON:
    `JSON.parse` rejects it, so one non-finite number took out the whole response. `null` is what the
    portal already shows as "Not available".
    """
    body = json_response({"nan": float("nan"), "inf": float("inf"), "ninf": float("-inf")}).body
    assert body == b'{"nan":null,"inf":null,"ninf":null}'
    assert json.loads(body) == {"nan": None, "inf": None, "ninf": None}


def test_non_string_keys_still_produce_valid_json():
    body = json_response({1: "a", "2": "b"}).body
    assert json.loads(body) == {"1": "a", "2": "b"}


# --------------------------------------------------------------- real records through the API

def _types(value, path="", out=None):
    """Every leaf path in a payload and the JSON type found there."""
    out = {} if out is None else out
    if isinstance(value, dict):
        for key, inner in value.items():
            _types(inner, f"{path}.{key}", out)
    elif isinstance(value, list):
        if value:
            _types(value[0], path + "[]", out)
        else:
            out[path] = "empty-list"
    else:
        out[path] = type(value).__name__
    return out


def test_one_plant_one_issue_and_one_pm_task_keep_their_serialized_types(client, db):
    plant = Plant(site_code="JSN001", plant_name="Shape Plant",
                  latitude=Decimal("23.0225000"), longitude=Decimal("72.5714000"),
                  dc_capacity_kw=Decimal("1234.567"), ac_capacity_kw=Decimal("1000.000"))
    db.add(plant)
    db.commit()
    db.add(Issue(ticket_no="ISS-JSN", plant_id=plant.id, description="Shape fault",
                 severity="Medium", status="Open", vertical="Inverter"))
    db.add(OMTask(work_order_no="WO-JSN", plant_id=plant.id, task_name="Shape task",
                  task_type="Inverter", status="Scheduled", due_on=date(2026, 12, 31)))
    db.commit()
    login_user(client, db, role="O&M Head", name="Head", email="head-shape@example.com")

    plants = client.get("/api/portal/plants")
    assert plants.status_code == 200, plants.text[:300]
    record = next(row for row in plants.json()["plants"] if row.get("site_code") == "JSN001")
    shape = _types(record)
    # Capacities and coordinates must stay JSON numbers, not strings and not truncated integers.
    numeric = {key: kind for key, kind in shape.items()
               if key.split(".")[-1] in {"latitude", "longitude", "dc_capacity_kw", "ac_capacity_kw",
                                         "capacity_kw", "capacity_mw"}}
    assert numeric, f"no capacity/coordinate field found in {sorted(shape)}"
    assert set(numeric.values()) <= {"float", "int", "NoneType"}, numeric

    issues = client.get("/api/issues?limit=50")
    assert issues.status_code == 200, issues.text[:300]
    body = issues.json()
    rows = body if isinstance(body, list) else body.get("issues") or body.get("rows") or []
    mine = next(row for row in rows if row.get("ticket_no") == "ISS-JSN" or row.get("ticketNo") == "ISS-JSN")
    assert isinstance(mine.get("description"), str)

    tasks = client.get("/api/scheduled/tasks")
    assert tasks.status_code == 200, tasks.text[:300]
    body = tasks.json()
    rows = body if isinstance(body, list) else body.get("tasks") or body.get("rows") or []
    # The scheduled API names a work order "id" and its due date "due" (app/scheduled/router.py:120).
    task = next(row for row in rows if row.get("id") == "WO-JSN")
    assert task["due"] == "2026-12-31", task
    assert isinstance(task["name"], str)
    assert task["plant_id"] is not None and isinstance(task["plant_id"], str)
