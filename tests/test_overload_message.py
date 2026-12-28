"""A 503 from the admission guard must read as "busy", not as an outage.

Two different 503s reach the browser. Render returns one while the service wakes up, which takes
about a minute, and the portal's own admission guard returns one with ``X-Solar91-Overload`` when
every request slot is taken and asks for a retry in about three seconds. Telling someone to
"retry in a minute" when the server meant three seconds reads as an outage.

The write case is the one that matters for trust: the guard turns a request away *before* the
handler runs, so a rejected save changed nothing. The message has to say that, or the person
re-enters a day record that was never at risk -- or worse, assumes it saved.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
AUTH_GATE_PATH = ROOT / "frontend/static/js/auth-gate.js"
AUTH_GATE = AUTH_GATE_PATH.read_text(encoding="utf-8")


def _message(status: int, data, overloaded: bool, is_read: bool) -> str:
    """Run the real s91ApiErrorMessage out of auth-gate.js under node."""
    source = AUTH_GATE
    start = source.index("const S91_OVERLOADED_READ_MESSAGE")
    end = source.index("/* Identical GET requests already in flight")
    block = source[start:end]
    script = (
        block
        + "\nprocess.stdout.write(s91ApiErrorMessage(%d,%s,%s,%s));"
        % (status, json.dumps(data), "true" if overloaded else "false", "true" if is_read else "false")
    )
    run = subprocess.run(["node", "-e", script], cwd=ROOT, capture_output=True, text=True, timeout=30)
    assert run.returncode == 0, run.stderr or run.stdout
    return run.stdout


GUARD_BODY = {"detail": "The server is busy. Please try again shortly."}


def test_a_rejected_save_says_plainly_that_nothing_was_saved():
    """The guard rejects before the handler, so this is a promise the backend actually keeps."""
    message = _message(503, GUARD_BODY, overloaded=True, is_read=False)
    assert "not saved" in message
    assert "Nothing was changed" in message
    assert "minute" not in message


def test_a_rejected_read_says_nothing_was_lost_without_promising_a_retry():
    message = _message(503, GUARD_BODY, overloaded=True, is_read=True)
    assert "busy" in message
    assert "Nothing was lost" in message
    # The client retries a read at most once before throwing. By the time this message is built it
    # has already spent that retry, so it must not claim another one is coming.
    assert "retrying" not in message.lower()


def test_the_overload_message_beats_the_guards_own_generic_detail():
    """Without this ordering the branch is dead code: data.detail is always set on a guard 503."""
    busy = _message(503, GUARD_BODY, overloaded=True, is_read=True)
    assert busy != GUARD_BODY["detail"]


def test_a_cold_start_503_still_tells_the_person_to_wait_a_minute():
    """No overload header means Render, not the guard. Three seconds would be wrong advice."""
    message = _message(503, {}, overloaded=False, is_read=True)
    assert "minute" in message
    assert "busy" not in message


@pytest.mark.parametrize("status", [400, 403, 404, 409, 422, 429, 500, 502, 504])
def test_no_other_status_is_turned_into_a_busy_message(status):
    """The flag is only ever set on a 503; nothing else may borrow the wording."""
    message = _message(status, {}, overloaded=True, is_read=False)
    assert "Nothing was changed" not in message


def test_a_real_validation_error_is_still_shown_in_full():
    """Only the guard's 503 is overridden -- a 422 keeps its field-level detail."""
    message = _message(
        422,
        {"detail": [{"loc": ["body", "module_count"], "msg": "Value error, must be positive"}]},
        overloaded=False,
        is_read=False,
    )
    assert "Module count: must be positive" in message


# ── The flag has to survive the trip out of the transport ──────────────────────────────────────

def test_the_overload_flag_is_carried_on_the_returned_result():
    """It is read off the header inside transport() and used by a caller that cannot see headers.

    transport() returns a fresh object literal rather than the raw response, so the flag has to be
    copied onto it explicitly or the branch above never fires in the real app.
    """
    assert "s91Overloaded:!!res.s91Overloaded" in AUTH_GATE
    assert "res.headers.get('X-Solar91-Overload')==='1'" in AUTH_GATE


def test_the_throw_site_passes_both_the_flag_and_the_direction():
    assert "s91ApiErrorMessage(result.status,data,result.s91Overloaded,isRead)" in AUTH_GATE
    assert "err.overloaded=!!result.s91Overloaded" in AUTH_GATE


def test_the_server_marks_its_own_overload_responses():
    """The header is the only thing distinguishing a guard 503 from a platform 503."""
    guard = (ROOT / "app/core/traffic.py").read_text(encoding="utf-8")
    assert "'X-Solar91-Overload': '1'" in guard
    assert "'Retry-After': '3'" in guard
