from __future__ import annotations

from datetime import date

import itertools
import struct
import zlib
import time
from collections.abc import Callable
from typing import Any
from uuid import uuid4

import gevent
from gevent.lock import Semaphore
from locust import HttpUser, between, task

try:
    from .safety import (
        LoadTestConfig,
        LoadTestSafetyError,
        load_config,
        validate_active_target,
        validate_loadtest_session,
    )
except ImportError:
    from safety import (
        LoadTestConfig,
        LoadTestSafetyError,
        load_config,
        validate_active_target,
        validate_loadtest_session,
    )


def _png_1x1() -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 6, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(b"\x00\x00\x00\x00\x00"))
        + chunk(b"IEND", b"")
    )


_user_ordinals = itertools.count()


class _RequestLimiter:
    def __init__(self, max_rps: float) -> None:
        self._interval = 1.0 / max_rps
        self._next_allowed = 0.0
        self._lock = Semaphore()
        self._in_flight = Semaphore(max(1, min(10, int(max_rps * 2))))

    def wait(self) -> None:
        with self._lock:
            now = time.monotonic()
            delay = max(0.0, self._next_allowed - now)
            if delay:
                gevent.sleep(delay)
            self._next_allowed = time.monotonic() + self._interval

    def request(self, original: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        with self._in_flight:
            self.wait()
            kwargs.setdefault("timeout", 15)
            return original(*args, **kwargs)


class PortalUser(HttpUser):
    wait_time = between(3, 8)
    _shared_limiter: _RequestLimiter | None = None

    @staticmethod
    def _json_value(response: Any) -> Any:
        try:
            return response.json()
        except (AttributeError, ValueError):
            return None

    def on_start(self) -> None:
        self.config: LoadTestConfig = load_config()
        validate_active_target(self.client.base_url, self.config)
        if PortalUser._shared_limiter is None:
            PortalUser._shared_limiter = _RequestLimiter(self.config.max_rps)
        self._limiter = PortalUser._shared_limiter
        self._install_request_guard()
        self.client.headers.update(
            {
                "Authorization": f"Bearer {self.config.bearer_token}",
                "Accept": "application/json",
            }
        )
        self._validate_session_rbac()
        self.synthetic_issue_id: str | None = None
        self.synthetic_ticket_no: str | None = None
        self.workflow_complete = False
        self.workflow_user = next(_user_ordinals) % 10 == 0
        if self.workflow_user:
            self.workflow_complete = True
            self._workflow_once()

    def _validate_session_rbac(self) -> None:
        with self.client.get(
            "/api/auth/session",
            name="/api/auth/session [RBAC validation]",
            catch_response=True,
            timeout=15,
        ) as response:
            if response.status_code != 200:
                raise LoadTestSafetyError(
                    f"Load-test authentication failed with HTTP {response.status_code}."
                )
            try:
                validate_loadtest_session(self._json_value(response))
            except LoadTestSafetyError as exc:
                response.failure(str(exc))
                raise

    def _install_request_guard(self) -> None:
        for method_name in ("get", "post", "patch"):
            original = getattr(self.client, method_name)

            def guarded(*args: Any, _original: Any = original, **kwargs: Any) -> Any:
                response = self._limiter.request(_original, *args, **kwargs)
                if response.status_code == 429 or response.status_code in {502, 503, 504, 529}:
                    if hasattr(self.environment, "stop"):
                        self.environment.stop()
                    response.failure(
                        f"Staging target overloaded or unavailable (HTTP {response.status_code}); load stopped"
                    )
                return response

            setattr(self.client, method_name, guarded)

    def _dashboard(self) -> None:
        """What the current portal requests at sign-in: session, plant list, Overview, then the period figures and
        trend for this month (assets/js/app.js, data-adapter.js, overview.js). The old /api/bootstrap is no longer
        requested by any screen, so it is not measured here."""
        today = date.today()
        month_start = today.replace(day=1).isoformat()
        for path, name in (
            ("/api/auth/session", "/api/auth/session"),
            ("/api/portal/plants", "/api/portal/plants"),
            ("/api/portal/overview", "/api/portal/overview"),
            (f"/api/portal/overview/range?start_date={month_start}&end_date={today.isoformat()}", "/api/portal/overview/range [month]"),
            (f"/api/portal/overview/trend?start_date={month_start}&end_date={today.isoformat()}", "/api/portal/overview/trend [month]"),
        ):
            with self.client.get(path, name=name, catch_response=True) as response:
                if response.status_code != 200:
                    response.failure(f"{name} returned HTTP {response.status_code}")
                    return

    def _issues(self, status: str | None = None) -> list[dict] | None:
        params = {
            "plant_id": self.config.plant_id,
            "limit": 20,
            "offset": 0,
            "q": self.config.issue_prefix,
        }
        if status:
            params["status"] = status
        with self.client.get(
            "/api/issues",
            params=params,
            name="/api/issues [synthetic list/filter]",
            catch_response=True,
        ) as response:
            if response.status_code != 200:
                response.failure(f"Synthetic issue list returned HTTP {response.status_code}")
                return None
            else:
                rows = self._json_value(response)
                if not isinstance(rows, list) or any(
                    not isinstance(row, dict)
                    or not str(row.get("ticket_no", "")).startswith(self.config.issue_prefix)
                    for row in rows
                ):
                    response.failure("Issue query returned a record outside this synthetic run")
                    return None
                return rows

    def _plant_search(self) -> None:
        with self.client.get(
            "/api/plants",
            params={"q": self.config.plant_site_code, "limit": 10, "offset": 0},
            name="/api/plants [synthetic site search]",
            catch_response=True,
        ) as response:
            if response.status_code != 200:
                response.failure(f"Plant search returned HTTP {response.status_code}")
            else:
                rows = self._json_value(response)
                if not isinstance(rows, list) or not any(
                    isinstance(row, dict) and row.get("site_code") == self.config.plant_site_code
                    for row in rows
                ):
                    response.failure("Plant search did not find the designated synthetic site")

    def _issue_detail(self) -> None:
        if not self.synthetic_issue_id:
            rows = self._issues()
            if not rows:
                return
            row_id = rows[0].get("id") if isinstance(rows[0], dict) else None
            if not row_id:
                return
            self.synthetic_issue_id = str(row_id)
        issue_path = f"/api/issues/{self.synthetic_issue_id}"
        for path, label in (
            (f"{issue_path}/activity", "activity"),
            (f"{issue_path}/steps", "steps"),
        ):
            with self.client.get(
                path,
                name=f"/api/issues/{{issue_id}}/{label}",
                catch_response=True,
            ) as response:
                if response.status_code != 200:
                    response.failure(f"Synthetic issue {label} returned HTTP {response.status_code}")

    def _integrity_failure(self, name: str, message: str) -> None:
        with self.client.get(
            "/health",
            name=f"INTEGRITY FAILURE: {name}",
            catch_response=True,
        ) as response:
            response.failure(message)

    def _verify_synthetic_issue(self, expected_status: str, maker: str, impact: str) -> bool:
        with self.client.get(
            "/api/issues",
            params={
                "plant_id": self.config.plant_id,
                "q": self.synthetic_ticket_no,
                "limit": 5,
                "offset": 0,
            },
            name="/api/issues [workflow integrity check]",
            catch_response=True,
        ) as response:
            if response.status_code != 200:
                response.failure(f"Issue integrity query returned HTTP {response.status_code}")
                return False
            rows = self._json_value(response)
            if not isinstance(rows, list):
                response.failure("Issue integrity query returned an invalid response")
                return False
            exact = [
                row
                for row in rows
                if isinstance(row, dict) and row.get("ticket_no") == self.synthetic_ticket_no
            ]
            if len(exact) != 1:
                response.failure(
                    f"Expected one record for synthetic ticket, found {len(exact)}"
                )
                return False
            row = exact[0]
            if (
                row.get("status") != expected_status
                or row.get("supplier_maker") != maker
                or row.get("impact") != impact
                or row.get("assigned_to") != self.config.assignee_id
            ):
                response.failure("Issue state differs from expected workflow state")
                return False
            return True

    def _patch_field(self, issue_path: str, payload: dict[str, str]) -> None:
        with self.client.patch(
            issue_path,
            json=payload,
            name="/api/issues/{issue_id} [concurrent update]",
            catch_response=True,
        ) as response:
            if response.status_code != 200:
                response.failure(f"Concurrent issue update returned HTTP {response.status_code}")

    def _workflow_once(self) -> None:
        self._dashboard()
        self._issues()
        self._plant_search()

        ticket_no = self.config.issue_prefix + uuid4().hex[:16]
        payload = {
            "ticket_no": ticket_no,
            "plant_id": self.config.plant_id,
            "vertical": "Inverter",
            "description": f"SYNTHETIC LOAD TEST {self.config.run_id} - {ticket_no}",
            "severity": "Low",
            "supplier_maker": "Load test pending",
            "impact": "Synthetic load-test record",
        }
        with self.client.post(
            "/api/issues",
            json=payload,
            name="/api/issues [create synthetic]",
            catch_response=True,
        ) as response:
            if response.status_code != 201:
                response.failure(f"Synthetic issue creation returned HTTP {response.status_code}")
                return
            issue = self._json_value(response)
            if not isinstance(issue, dict) or not issue.get("id"):
                response.failure("Synthetic issue creation response did not include an issue ID")
                return
            self.synthetic_issue_id = str(issue["id"])
            self.synthetic_ticket_no = ticket_no

        with self.client.post(
            "/api/issues",
            json=payload,
            name="/api/issues [duplicate rejection]",
            catch_response=True,
        ) as response:
            if response.status_code != 409:
                response.failure(
                    f"Duplicate synthetic submission should return 409, got {response.status_code}"
                )
                return
            response.success()

        issue_path = f"/api/issues/{self.synthetic_issue_id}"
        with self.client.post(
            f"{issue_path}/assign",
            json={"assigned_to": self.config.assignee_id, "note": f"Load test {self.config.run_id}"},
            name="/api/issues/{issue_id}/assign",
            catch_response=True,
        ) as response:
            if response.status_code != 200:
                response.failure(f"Synthetic issue assignment returned HTTP {response.status_code}")
                return

        maker = f"LT-MAKER-{self.config.run_id}"
        impact = f"LT-IMPACT-{self.config.run_id}"
        first = gevent.spawn(
            self._patch_field,
            issue_path,
            {"supplier_maker": maker, "change_reason": "Synthetic concurrent load-test edit"},
        )
        second = gevent.spawn(
            self._patch_field,
            issue_path,
            {"impact": impact, "change_reason": "Synthetic concurrent load-test edit"},
        )
        gevent.joinall((first, second), timeout=30)
        if any(greenlet.dead is False for greenlet in (first, second)):
            self._integrity_failure("concurrent-update-timeout", "Concurrent issue updates exceeded 30 seconds")
            return
        if any(greenlet.exception for greenlet in (first, second)):
            self._integrity_failure("concurrent-update-exception", "A concurrent issue update raised an exception")
            return
        if not self._verify_synthetic_issue("Assigned", maker, impact):
            return

        self._issue_detail()
        if self.config.upload_evidence:
            self._upload_and_check_private_evidence()

        with self.client.post(
            f"{issue_path}/close",
            json={"direct": True, "note": f"Synthetic load-test close {self.config.run_id}"},
            name="/api/issues/{issue_id}/close [synthetic]",
            catch_response=True,
        ) as response:
            if response.status_code != 200:
                response.failure(f"Synthetic issue close returned HTTP {response.status_code}")
                return
            closed = self._json_value(response)
            if closed is None:
                response.failure("Synthetic issue close returned invalid JSON")
                return
            if not isinstance(closed, dict) or closed.get("status") != "Closed":
                response.failure("Synthetic issue close did not return Closed status")
                return

        with self.client.post(
            f"{issue_path}/close",
            json={"direct": True, "note": f"Synthetic duplicate close {self.config.run_id}"},
            name="/api/issues/{issue_id}/close [duplicate rejection]",
            catch_response=True,
        ) as response:
            if response.status_code != 409:
                response.failure(
                    f"Repeated close should return 409, got {response.status_code}"
                )
                return
            response.success()

        self._verify_synthetic_issue("Closed", maker, impact)

    def _upload_and_check_private_evidence(self) -> None:
        issue_path = f"/api/issues/{self.synthetic_issue_id}"
        with self.client.post(
            f"{issue_path}/evidence",
            files={"files": (f"synthetic-{self.config.run_id}.png", _png_1x1(), "image/png")},
            name="/api/issues/{issue_id}/evidence [synthetic upload]",
            catch_response=True,
        ) as response:
            if response.status_code != 200:
                response.failure(f"Synthetic evidence upload returned HTTP {response.status_code}")
                return
            evidence = self._json_value(response)
            if (
                not isinstance(evidence, list)
                or not evidence
                or not isinstance(evidence[0], dict)
                or not evidence[0].get("id")
            ):
                response.failure("Evidence upload response did not include an evidence ID")
                return
            evidence_id = evidence[0]["id"]

        evidence_path = f"{issue_path}/evidence/{evidence_id}"
        with self.client.get(
            evidence_path,
            name="/api/issues/{issue_id}/evidence/{evidence_id} [private read]",
            catch_response=True,
        ) as response:
            if response.status_code != 200:
                response.failure(f"Authenticated evidence read returned HTTP {response.status_code}")

        with self.client.get(
            evidence_path,
            headers={"Authorization": ""},
            name="/api/issues/{issue_id}/evidence/{evidence_id} [anonymous denial]",
            catch_response=True,
        ) as response:
            if response.status_code != 401:
                response.failure(f"Anonymous evidence access should return 401, got {response.status_code}")
            else:
                response.success()
    def _timed_read(self, path: str, name: str) -> None:
        """One GET, with a saturation 503 recorded as saturation rather than as a defect.

        The admission guard answering 503 with X-Solar91-Overload is the portal behaving as
        designed under more load than it has slots for. Counting that as a failure alongside a
        500 hides the thing the ramp exists to find: the point at which shedding starts.
        """
        with self.client.get(path, name=name, catch_response=True) as response:
            if response.status_code == 503 and response.headers.get("X-Solar91-Overload") == "1":
                response.failure("saturated: admission guard shed this read (X-Solar91-Overload)")
            elif response.status_code != 200:
                response.failure(f"{name} returned HTTP {response.status_code}")

    @task(6)
    def dashboard(self) -> None:
        self._dashboard()

    @task(5)
    def issue_list(self) -> None:
        self._issues()

    @task(3)
    def issue_filter(self) -> None:
        self._issues(status="Assigned")

    @task(3)
    def plant_search(self) -> None:
        self._plant_search()

    @task(2)
    def issue_detail(self) -> None:
        self._issue_detail()

    @task(3)
    def washing_overview(self) -> None:
        # The plant tab's Module Cleaning page: one plant, figures only (operations-calendar.js).
        with self.client.get(
            f"/api/scheduled/washing/overview?month={date.today():%Y-%m}&plant_id={self.config.plant_id}&include_reports=false",
            name="/api/scheduled/washing/overview [plant tab]", catch_response=True,
        ) as response:
            if response.status_code != 200:
                response.failure(f"Washing overview returned HTTP {response.status_code}")

    @task(3)
    def washing_board(self) -> None:
        """The portfolio Module Cleaning board, not one plant's page.

        Measured separately from the plant tab because they are not the same cost: warm from the
        module cache the board is ~11 ms and cold it is ~250 ms on the 10x fixture, and every
        washing write drops that cache. A mix without it under-reports what a working day costs.
        """
        self._timed_read(
            f"/api/scheduled/washing/overview?month={date.today():%Y-%m}&include_reports=false&summary=true",
            "/api/scheduled/washing/overview [portfolio board]",
        )

    @task(2)
    def overview_range(self) -> None:
        self._timed_read("/api/portal/overview/range?period=month", "/api/portal/overview/range [month]")

    @task(2)
    def calendars(self) -> None:
        month = f"{date.today():%Y-%m}"
        for kind in ("pm", "washing"):
            with self.client.get(f"/api/portal/calendar?kind={kind}&month={month}", name=f"/api/portal/calendar [{kind}]",
                                 catch_response=True) as response:
                if response.status_code != 200:
                    response.failure(f"Calendar {kind} returned HTTP {response.status_code}")
