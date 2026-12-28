"""Fast JSON responses for large plain-data payloads (sign-in state, the PM work-order list).

FastAPI passes a returned dict/list through ``jsonable_encoder``, which walks every nested value in Python before
``json.dumps`` runs; for ~15,000 PM work orders that walk took longer than building the rows (1.5 s vs 0.13 s for
the dump itself, measured locally). These payloads are already plain JSON apart from the odd date/UUID/Decimal, so
``json.dumps`` with a ``default`` hook produces the same JSON. Anything it cannot encode (e.g. non-string dict keys)
falls back to the standard FastAPI path, so the output never changes.
"""
from __future__ import annotations

import json
import uuid
from datetime import date, datetime, time
from decimal import Decimal
from enum import Enum
from typing import Any

from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse, Response

try:  # a C dump of the same JSON; the portal still works without the wheel
    import orjson
except ImportError:  # pragma: no cover - exercised only where the wheel is absent
    orjson = None


def _default(value: Any) -> Any:
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, Decimal):  # same rule as FastAPI's decimal_encoder
        return int(value) if value.as_tuple().exponent >= 0 else float(value)
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, (set, frozenset)):
        return list(value)
    raise TypeError(f"not JSON serializable: {type(value).__name__}")


def _dump(content: Any) -> bytes:
    """The same JSON these payloads already produced, written by orjson where it is installed.

    orjson handles datetime, date, time, UUID and Enum itself, in C, and in exactly the formats
    ``_default`` produced; ``Decimal`` and ``set`` it does not, so they still come back through
    ``_default`` and keep FastAPI's decimal rule. Compact separators and unescaped UTF-8 are orjson's
    only behaviour, which is what ``separators`` and ``ensure_ascii=False`` asked for.

    `tests/test_json_response_shape.py` pins the bytes for every type the portal emits, so this is a
    substitution and not a change of output.
    """
    if orjson is not None:
        return orjson.dumps(content, default=_default)
    return json.dumps(content, default=_default, ensure_ascii=False, allow_nan=False,
                      separators=(",", ":")).encode("utf-8")


def json_response(content: Any, *, status_code: int = 200, headers: dict[str, str] | None = None) -> Response:
    try:
        body = _dump(content)
    except (TypeError, ValueError):
        return JSONResponse(jsonable_encoder(content), status_code=status_code, headers=headers)
    return Response(content=body, status_code=status_code, media_type="application/json", headers=headers)
