"""HTTP client for the SolarSmart Developer API (daily generation reports).

Three routes are enabled for the Solar91 ONM key:

* ``GET /api/custom/sites``                           — active sites for the key owner
* ``GET /api/custom/sites/:site_id/units``            — inverter and meter units for a site
* ``GET /api/custom/sites/:site_id/data?from=&to=``   — daily generation reports (DGRs)

A successful call returns HTTP 200 with ``{"success": true, "data": {...}}``. Each result array
can be empty and a selected field can be ``null`` when the value is unavailable, so every reader
here treats a missing value as "no data", never as zero.

**The key is a server-only secret.** It is read from ``SOLARSMART_API_KEY`` and sent as a bearer
token from this module only. It is never placed in a response body, a template, or a file served
to the browser.

**Nothing here may be called from a request handler.** The API identifies sites individually, so
a portfolio read would be one HTTP round trip per plant. ``app/generation/sync.py`` calls this
from the daily background job; the portal reads the local ``plant_daily_generation`` table.

Errors are mapped to distinct exception types because they need different operator responses: a
revoked key stops the whole sync, while a missing site only skips one plant and points at a stale
mapping. ``X-Request-Id`` is logged on every failure — the API reference asks for it when
reporting a problem.
"""
from __future__ import annotations

import logging
import uuid
from datetime import date
from typing import Any

import httpx

from app.core.config import get_settings

logger = logging.getLogger("solar91.generation")

SITES_PATH = "/api/custom/sites"


class SolarSmartError(RuntimeError):
    """A SolarSmart request did not return usable data.

    ``retryable`` marks a failure that another attempt may clear (a timeout, a 500).
    ``fatal`` marks one that makes every further call in the run pointless (a bad key),
    so the sync stops instead of hammering the API 43 times with the same answer.
    """

    retryable = False
    fatal = False

    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        code: str | None = None,
        request_id: str | None = None,
        site_id: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.request_id = request_id
        self.site_id = site_id

    def __str__(self) -> str:  # operators quote the request id when reporting a problem
        base = super().__str__()
        return f"{base} (X-Request-Id: {self.request_id})" if self.request_id else base


class SolarSmartNotConfigured(SolarSmartError):
    """SOLARSMART_API_KEY / SOLARSMART_BASE_URL are missing or not usable."""

    fatal = True


class SolarSmartTransportError(SolarSmartError):
    """The request never produced an HTTP response (timeout, DNS, connection reset)."""

    retryable = True


class SolarSmartValidationError(SolarSmartError):
    """400 VALIDATION_ERROR — the site id or the date inputs are invalid."""


class SolarSmartAuthError(SolarSmartError):
    """401 UNAUTHORIZED — the key is missing, invalid or revoked."""

    fatal = True


class SolarSmartForbiddenError(SolarSmartError):
    """403 FORBIDDEN — the key has no permission for this operation."""

    fatal = True


class SolarSmartNotFoundError(SolarSmartError):
    """404 NOT_FOUND — the site is missing, inactive, or outside the key owner's access."""


class SolarSmartServerError(SolarSmartError):
    """500 INTERNAL_ERROR — an unexpected error at SolarSmart."""

    retryable = True


class SolarSmartResponseError(SolarSmartError):
    """HTTP 200 whose body was not the documented ``success``/``data`` envelope."""

    retryable = True


_MESSAGES: dict[int, tuple[type[SolarSmartError], str]] = {
    400: (SolarSmartValidationError,
          "SolarSmart rejected the request: the site id or the date range is invalid."),
    401: (SolarSmartAuthError,
          "The SolarSmart API key is missing, invalid or revoked. Check SOLARSMART_API_KEY."),
    403: (SolarSmartForbiddenError,
          "The SolarSmart API key has no permission for this request. Ask the key owner to "
          "enable the route."),
    404: (SolarSmartNotFoundError,
          "SolarSmart has no active site for this id under this key. The plant-to-site mapping "
          "may be stale, or the site was deactivated."),
    500: (SolarSmartServerError,
          "SolarSmart reported an internal error. Quote the X-Request-Id when reporting it."),
}


def _valid_site_id(site_id: Any) -> str:
    """A site id becomes part of the URL path, so only accept a real UUID."""
    try:
        return str(uuid.UUID(str(site_id)))
    except (AttributeError, TypeError, ValueError) as exc:
        raise SolarSmartValidationError(f"{site_id!r} is not a SolarSmart site UUID.") from exc


class SolarSmartClient:
    """Synchronous client for the three enabled routes.

    Synchronous on purpose: the only caller is the daily job, which already runs the database
    work in a worker thread (``asyncio.to_thread``), so an async client would add a second
    concurrency model for no gain.

    Use it as a context manager so the connection is closed; ``client`` is injectable so tests
    can pass an ``httpx.Client`` backed by a transport double instead of reaching the network.
    """

    def __init__(
        self,
        *,
        base_url: str | None = None,
        api_key: str | None = None,
        timeout: float | None = None,
        client: httpx.Client | None = None,
    ) -> None:
        settings = get_settings()
        self._base_url = (base_url if base_url is not None else settings.solarsmart_base_url or "").strip().rstrip("/")
        self._api_key = (api_key if api_key is not None else settings.solarsmart_api_key or "").strip()
        if not self._base_url or not self._api_key:
            raise SolarSmartNotConfigured(
                "SolarSmart is not configured: set SOLARSMART_BASE_URL and SOLARSMART_API_KEY."
            )
        self._owns_client = client is None
        self._client = client or httpx.Client(
            timeout=timeout if timeout is not None else settings.solarsmart_timeout_seconds,
            follow_redirects=False,  # a redirect would resend the bearer token to another host
        )

    def __enter__(self) -> SolarSmartClient:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    # ─── Routes ──────────────────────────────────────────────────────────

    def get_sites(self) -> list[dict[str, Any]]:
        """Active sites assigned to the key owner: ``id``, ``name``, ``capacity``, ``coordinates``…"""
        data = self._get(SITES_PATH)
        return [row for row in (data.get("sites") or []) if isinstance(row, dict)]

    def get_site_units(self, site_id: Any) -> list[dict[str, Any]]:
        """Inverter and meter units registered for one site."""
        valid = _valid_site_id(site_id)
        data = self._get(f"{SITES_PATH}/{valid}/units", site_id=valid)
        return [row for row in (data.get("units") or []) if isinstance(row, dict)]

    def get_site_data(self, site_id: Any, start: date, end: date) -> list[dict[str, Any]]:
        """Daily generation reports for a site, newest first.

        ``start`` and ``end`` are plain calendar dates in Asia/Kolkata and the range includes
        both ends — the API works in IST, so the caller must already have resolved "yesterday"
        in IST (``app.core.timeutil``), not in UTC.
        """
        valid = _valid_site_id(site_id)
        if not isinstance(start, date) or not isinstance(end, date):
            raise SolarSmartValidationError("A SolarSmart date range needs two calendar dates.")
        if start > end:
            raise SolarSmartValidationError(
                f"SolarSmart date range {start}..{end} ends before it starts."
            )
        data = self._get(
            f"{SITES_PATH}/{valid}/data",
            params={"from": start.isoformat(), "to": end.isoformat()},
            site_id=valid,
        )
        return [row for row in (data.get("dgr") or []) if isinstance(row, dict)]

    # ─── Transport ───────────────────────────────────────────────────────

    def _get(
        self,
        path: str,
        *,
        params: dict[str, str] | None = None,
        site_id: str | None = None,
    ) -> dict[str, Any]:
        url = f"{self._base_url}{path}"
        try:
            response = self._client.get(
                url,
                params=params,
                headers={
                    "Authorization": f"Bearer {self._api_key}",
                    "Accept": "application/json",
                },
            )
        except httpx.HTTPError as exc:
            # The exception text carries the URL but never the headers, so the key cannot leak here.
            logger.warning("SolarSmart GET %s did not complete: %s", path, exc.__class__.__name__)
            raise SolarSmartTransportError(
                f"The SolarSmart request to {path} did not complete ({exc.__class__.__name__}).",
                site_id=site_id,
            ) from exc

        request_id = response.headers.get("X-Request-Id")
        if response.status_code != 200:
            code, message = _error_envelope(response)
            exc_type, default = _MESSAGES.get(
                response.status_code,
                (SolarSmartError, f"SolarSmart returned HTTP {response.status_code}."),
            )
            logger.warning(
                "SolarSmart GET %s failed: status=%s code=%s site=%s request_id=%s detail=%s",
                path, response.status_code, code or "-", site_id or "-", request_id or "-",
                message or "-",
            )
            raise exc_type(default, status=response.status_code, code=code,
                           request_id=request_id, site_id=site_id)

        try:
            body = response.json()
        except ValueError as exc:
            logger.warning("SolarSmart GET %s returned non-JSON; request_id=%s", path, request_id or "-")
            raise SolarSmartResponseError(
                f"SolarSmart returned a non-JSON body for {path}.",
                status=200, request_id=request_id, site_id=site_id,
            ) from exc

        if not isinstance(body, dict) or body.get("success") is not True or not isinstance(body.get("data"), dict):
            logger.warning(
                "SolarSmart GET %s returned an unexpected envelope; request_id=%s", path, request_id or "-"
            )
            raise SolarSmartResponseError(
                f"SolarSmart returned an unexpected body for {path}.",
                status=200, request_id=request_id, site_id=site_id,
            )
        return body["data"]


def _error_envelope(response: httpx.Response) -> tuple[str | None, str | None]:
    """Pull ``code``/``message`` out of a documented error body, tolerating anything else."""
    try:
        body = response.json()
    except ValueError:
        return None, None
    if not isinstance(body, dict):
        return None, None
    code = body.get("code")
    message = body.get("message")
    return (
        code if isinstance(code, str) else None,
        message if isinstance(message, str) else None,
    )
