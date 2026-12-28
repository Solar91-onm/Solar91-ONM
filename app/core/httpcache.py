"""Conditional GET for role-scoped API reads.

A Dashboard open costs more in building the answer than in sending it, and most of those opens
return exactly what the browser already has. These helpers let a read answer `304 Not Modified`
from a cheap change token instead of building the payload again.

Three rules hold this together, and the tests in `tests/test_api_conditional_reads.py` exist to
keep them true:

1. **Nothing here authenticates or authorizes anybody.** Every helper takes an already-resolved
   `User` and an already-resolved plant scope, so it can only run after the route's own
   dependencies and scope checks have passed. A 304 is therefore never reachable for a request
   that would not have been allowed a 200.
2. **The validator carries the reader's scope.** The tag is a digest of the user id, the role, the
   resolved plant ids, the exact request target, and a data version. Two readers of the same URL
   with different scopes never share a tag, so one reader's validator can never match another
   reader's resource.
3. **The response stays private.** `Cache-Control: private, no-cache` means a shared cache must not
   store it and the browser must revalidate on every use, so a changed record is never shown stale.

`If-None-Match: *` is deliberately not honoured: it would match on existence alone, and no browser
sends it for a GET. Such a request is answered with a normal 200.
"""
from __future__ import annotations

import hashlib
from typing import Iterable
from uuid import UUID

from starlette.requests import Request
from starlette.responses import Response

# Revalidate every time; never store in a shared cache. Not `max-age`: O&M data changes under the
# reader, and a stale confirmation or issue count is worse than a round trip.
CONDITIONAL_CACHE_CONTROL = "private, no-cache"


def scope_fingerprint(user, plant_ids: Iterable[UUID] | None) -> str:
    """Digest of everything about this reader that can change what the answer contains.

    `plant_ids` is the scope the route itself resolved: ``None`` means whole portfolio, matching
    `user_scoped_plant_ids`. The user id is included as well as the role, so a tag is useless to
    anyone but the reader it was issued to.
    """
    ids = "portfolio" if plant_ids is None else ",".join(sorted(str(one) for one in plant_ids))
    raw = f"{getattr(user, 'id', '')}|{getattr(user, 'role', '')}|{ids}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def read_validator(request: Request, *, scope: str, version: str) -> str:
    """Strong ETag for this reader, this request target, and this version of the data.

    The request target is part of the digest, so a validator issued for one date range or one plant
    filter can never satisfy a request for another even if a client sends it back on the wrong URL.
    """
    target = request.url.path + "?" + "&".join(sorted(f"{k}={v}" for k, v in request.query_params.multi_items()))
    digest = hashlib.sha256(f"{scope}|{target}|{version}".encode("utf-8")).hexdigest()[:32]
    return f'"{digest}"'


def _offered(header: str | None) -> set[str]:
    """Tags from an If-None-Match header. `*` is dropped; a weak tag matches its strong form."""
    if not header:
        return set()
    tags = set()
    for raw in header.split(","):
        candidate = raw.strip()
        if not candidate or candidate == "*":
            continue
        if candidate.startswith(("W/", "w/")):
            candidate = candidate[2:]
        tags.add(candidate.strip())
    return tags


def not_modified(request: Request, validator: str, *, headers: dict[str, str] | None = None) -> Response | None:
    """A 304 when the client already holds this exact version, otherwise None.

    Call this only once the route has resolved the user and the plant scope the validator is built
    from. A 304 carries no body and repeats the validator, as RFC 9110 requires.
    """
    if validator not in _offered(request.headers.get("if-none-match")):
        return None
    merged = {"ETag": validator, "Cache-Control": CONDITIONAL_CACHE_CONTROL, "Vary": "Accept-Encoding"}
    merged.update(headers or {})
    return Response(status_code=304, headers=merged)


def validated(response: Response, validator: str) -> Response:
    """Attach the validator and the private revalidate policy to a freshly built 200."""
    response.headers["ETag"] = validator
    response.headers["Cache-Control"] = CONDITIONAL_CACHE_CONTROL
    existing = response.headers.get("Vary")
    if not existing:
        response.headers["Vary"] = "Accept-Encoding"
    elif "accept-encoding" not in existing.lower():
        response.headers["Vary"] = existing + ", Accept-Encoding"
    return response
