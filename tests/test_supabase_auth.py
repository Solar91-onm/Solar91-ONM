"""Supabase Auth (Google sign-in) verification, identity extraction and account linking.

Replaces tests/test_clerk_auth.py. The tokens here are shaped like the ones the live project
issues: ES256 (ECC P-256), aud="authenticated", the e-mail in the token, and the sign-in provider
in `app_metadata`. They are signed with a throwaway key and the JWKS client is replaced, so no
test reaches the network.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric.ec import SECP256R1, generate_private_key
from fastapi import HTTPException
from pydantic import ValidationError

from app.auth.service import (
    upsert_supabase_user,
    upsert_user_for_claims,
    verify_session_token,
)
from app.core.config import Settings
from app.core.models import User

ISSUER = "https://rzonysizyladirptllns.supabase.co/auth/v1"
SUBJECT = "6f1c9d44-0f3a-4a5e-9c2b-2f1a7b5c8e90"
ANON_KEY = "sb_publishable_unit_test_only"

SUPABASE_SETTINGS = Settings(
    _env_file=None,
    app_env="test",
    supabase_url="https://rzonysizyladirptllns.supabase.co",
    supabase_anon_key=ANON_KEY,
    supabase_jwt_issuer=ISSUER,
)
ADMIN_SETTINGS = Settings(
    _env_file=None,
    app_env="test",
    supabase_url="https://rzonysizyladirptllns.supabase.co",
    supabase_anon_key=ANON_KEY,
    supabase_jwt_issuer=ISSUER,
    bootstrap_admin_emails="head@example.com",
)
UNCONFIGURED_SETTINGS = Settings(_env_file=None, app_env="test")

# The project signs with ECC P-256, so the tests do too.
PRIVATE_KEY = generate_private_key(SECP256R1())


def google_claims(**overrides: object) -> dict[str, object]:
    """A Supabase access token payload for a Google sign-in.

    Mirrors GoTrue's AccessTokenClaims: there is deliberately NO top-level `email_verified`,
    because Supabase access tokens do not carry one.
    """
    now = datetime.now(timezone.utc)
    claims: dict[str, object] = {
        "iss": ISSUER,
        "sub": SUBJECT,
        "aud": "authenticated",
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(hours=1)).timestamp()),
        "email": "staff@example.com",
        "phone": "",
        "role": "authenticated",
        "aal": "aal1",
        "amr": [{"method": "oauth", "timestamp": int(now.timestamp())}],
        "session_id": "4c1f0a7e-2b6d-4f8a-9e3c-1d5b7a9f2c4e",
        "is_anonymous": False,
        "app_metadata": {"provider": "google", "providers": ["google"]},
        "user_metadata": {
            "email": "staff@example.com",
            "email_verified": True,
            "full_name": "Solar Operator",
            "name": "Solar Operator",
            "picture": "https://lh3.googleusercontent.com/example",
            "provider_id": "109876543210987654321",
            "sub": "109876543210987654321",
        },
    }
    claims.update(overrides)
    return claims


def issue_token(claims: dict[str, object] | None = None, *, key=None, algorithm: str = "ES256") -> str:
    return jwt.encode(claims or google_claims(), key or PRIVATE_KEY, algorithm=algorithm)


@pytest.fixture
def jwks(monkeypatch):
    """Serve the public half of PRIVATE_KEY in place of the project's JWKS."""

    class SigningKey:
        algorithm_name = "ES256"
        key = PRIVATE_KEY.public_key()

    class Jwks:
        requested: list[str] = []

        @staticmethod
        def get_signing_key_from_jwt(_token):
            return SigningKey()

    def fake_client(url):
        Jwks.requested.append(url)
        return Jwks()

    monkeypatch.setattr("app.auth.service._jwks_client", fake_client)
    return Jwks


# --------------------------------------------------------------------------------------------
# Stage 1: configuration
# --------------------------------------------------------------------------------------------

def test_supabase_auth_is_configured_from_url_anon_key_and_issuer():
    assert SUPABASE_SETTINGS.supabase_auth_configured
    assert SUPABASE_SETTINGS.auth_configured
    assert not UNCONFIGURED_SETTINGS.supabase_auth_configured


@pytest.mark.parametrize(
    "missing",
    [
        {"supabase_url": None},
        {"supabase_anon_key": ""},
        {"supabase_jwt_issuer": ""},
    ],
)
def test_every_part_is_required_for_supabase_auth_to_count_as_configured(missing):
    base = dict(
        _env_file=None,
        app_env="test",
        supabase_url="https://rzonysizyladirptllns.supabase.co",
        supabase_anon_key=ANON_KEY,
        supabase_jwt_issuer=ISSUER,
    )
    assert not Settings(**{**base, **missing}).supabase_auth_configured


@pytest.mark.parametrize(
    "issuer",
    [
        "http://attacker.example/auth/v1",          # not HTTPS
        "https://rzonysizyladirptllns.supabase.co",  # no /auth/v1 path
        "https://rzonysizyladirptllns.supabase.co/rest/v1",
        "https://user:pass@rzonysizyladirptllns.supabase.co/auth/v1",
        "https://rzonysizyladirptllns.supabase.co/auth/v1?issuer=bad",
        "https://rzonysizyladirptllns.supabase.co/auth/v1#fragment",
    ],
)
def test_supabase_jwt_issuer_rejects_anything_but_an_auth_issuer(issuer):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, supabase_jwt_issuer=issuer)


def test_supabase_jwt_issuer_normalises_a_trailing_slash():
    assert Settings(_env_file=None, supabase_jwt_issuer=ISSUER + "/").supabase_jwt_issuer == ISSUER


# --------------------------------------------------------------------------------------------
# Stage 2: token verification
# --------------------------------------------------------------------------------------------

def test_a_valid_supabase_token_is_accepted_and_needs_no_sid(jwks):
    claims = verify_session_token(issue_token(), SUPABASE_SETTINGS)
    assert claims["sub"] == SUBJECT
    assert claims["email"] == "staff@example.com"
    assert claims["aud"] == "authenticated"
    # `sid` is a Clerk claim. Supabase never sends it, and requiring it would reject every token.
    assert "sid" not in claims
    assert jwks.requested == [f"{ISSUER}/.well-known/jwks.json"]


def test_the_jwks_url_is_built_from_the_configured_issuer(jwks):
    verify_session_token(issue_token(), SUPABASE_SETTINGS)
    assert jwks.requested[-1] == "https://rzonysizyladirptllns.supabase.co/auth/v1/.well-known/jwks.json"


def test_a_token_signed_by_another_key_is_rejected(jwks):
    forged = issue_token(key=generate_private_key(SECP256R1()))
    with pytest.raises(HTTPException) as exc:
        verify_session_token(forged, SUPABASE_SETTINGS)
    assert exc.value.status_code == 401


def test_a_token_from_the_wrong_issuer_is_rejected(jwks):
    token = issue_token(google_claims(iss="https://attacker.supabase.co/auth/v1"))
    with pytest.raises(HTTPException) as exc:
        verify_session_token(token, SUPABASE_SETTINGS)
    assert exc.value.status_code == 401


def test_an_expired_token_is_rejected(jwks):
    past = datetime.now(timezone.utc) - timedelta(hours=2)
    token = issue_token(google_claims(
        iat=int(past.timestamp()),
        exp=int((past + timedelta(hours=1)).timestamp()),
    ))
    with pytest.raises(HTTPException) as exc:
        verify_session_token(token, SUPABASE_SETTINGS)
    assert exc.value.status_code == 401


def test_a_token_for_another_audience_is_rejected(jwks):
    with pytest.raises(HTTPException) as exc:
        verify_session_token(issue_token(google_claims(aud="anon")), SUPABASE_SETTINGS)
    assert exc.value.status_code == 401


def test_a_token_with_no_audience_is_rejected(jwks):
    claims = google_claims()
    claims.pop("aud")
    with pytest.raises(HTTPException) as exc:
        verify_session_token(issue_token(claims), SUPABASE_SETTINGS)
    assert exc.value.status_code == 401


def test_a_token_missing_a_required_claim_is_rejected(jwks):
    for claim in ("exp", "iat", "iss"):
        claims = google_claims()
        claims.pop(claim)
        with pytest.raises(HTTPException) as exc:
            verify_session_token(issue_token(claims), SUPABASE_SETTINGS)
        assert exc.value.status_code == 401, claim


def test_a_shared_secret_algorithm_is_never_accepted(jwks):
    """HS256 would let the public JWKS value be replayed as a signing secret."""
    token = jwt.encode(google_claims(), "a-shared-secret", algorithm="HS256")
    with pytest.raises(HTTPException) as exc:
        verify_session_token(token, SUPABASE_SETTINGS)
    assert exc.value.status_code == 401


def test_an_unsigned_token_is_rejected(jwks):
    token = jwt.encode(google_claims(), key=None, algorithm="none")
    with pytest.raises(HTTPException) as exc:
        verify_session_token(token, SUPABASE_SETTINGS)
    assert exc.value.status_code == 401


def test_rubbish_is_rejected_without_reaching_the_jwks(monkeypatch):
    class Jwks:
        @staticmethod
        def get_signing_key_from_jwt(_token):
            raise jwt.PyJWKClientError("unknown key")

    monkeypatch.setattr("app.auth.service._jwks_client", lambda url: Jwks())
    with pytest.raises(HTTPException) as exc:
        verify_session_token("not.a.token", SUPABASE_SETTINGS)
    assert exc.value.status_code == 401


def test_an_anonymous_supabase_sign_in_is_refused(jwks):
    token = issue_token(google_claims(is_anonymous=True))
    with pytest.raises(HTTPException) as exc:
        verify_session_token(token, SUPABASE_SETTINGS)
    assert exc.value.status_code == 403


def test_sign_in_reports_503_when_supabase_auth_is_not_configured():
    with pytest.raises(HTTPException) as exc:
        verify_session_token(issue_token(), UNCONFIGURED_SETTINGS)
    assert exc.value.status_code == 503


# --------------------------------------------------------------------------------------------
# Stage 3: identity extraction
# --------------------------------------------------------------------------------------------

def test_the_email_and_name_come_from_the_token_with_no_http_round_trip(db):
    """Supabase puts both in the JWT, so there is no provider API call to make."""
    invited = User(
        auth_provider="supabase", external_subject="invite:staff@example.com",
        email="staff@example.com", display_name="Invited Operator",
        role="Site Engineer", is_active=True,
    )
    db.add(invited)
    db.commit()
    user = upsert_supabase_user(db, google_claims(), SUPABASE_SETTINGS)
    assert user.email == "staff@example.com"
    assert user.display_name == "Solar Operator"


def test_full_name_is_preferred_then_name_then_nothing(db):
    claims = google_claims(user_metadata={"name": "Only Name", "email_verified": True})
    db.add(User(auth_provider="supabase", external_subject="invite:staff@example.com",
                email="staff@example.com", display_name="Invited", role="Assignee", is_active=True))
    db.commit()
    assert upsert_supabase_user(db, claims, SUPABASE_SETTINGS).display_name == "Only Name"


def test_a_token_without_an_email_is_refused_with_401(db):
    claims = google_claims()
    claims.pop("email")
    with pytest.raises(HTTPException) as exc:
        upsert_supabase_user(db, claims, SUPABASE_SETTINGS)
    assert exc.value.status_code == 401
    assert db.query(User).count() == 0


def test_a_blank_email_is_refused_with_401(db):
    with pytest.raises(HTTPException) as exc:
        upsert_supabase_user(db, google_claims(email="   "), SUPABASE_SETTINGS)
    assert exc.value.status_code == 401


def test_a_google_sign_in_counts_as_a_verified_address(db):
    db.add(User(auth_provider="supabase", external_subject="invite:staff@example.com",
                email="staff@example.com", display_name="Invited", role="Assignee", is_active=True))
    db.commit()
    claims = google_claims(app_metadata={"provider": "google", "providers": ["google"]})
    assert upsert_supabase_user(db, claims, SUPABASE_SETTINGS).role == "Assignee"


def test_user_metadata_alone_can_never_verify_an_address(db):
    """`user_metadata` is end-user writable (auth.updateUser({data})), so a password-provider
    account claiming email_verified in it must still be refused."""
    db.add(User(auth_provider="supabase", external_subject="invite:staff@example.com",
                email="staff@example.com", display_name="Invited", role="O&M Head", is_active=True))
    db.commit()
    claims = google_claims(
        app_metadata={"provider": "email", "providers": ["email"]},
        user_metadata={"email_verified": True, "full_name": "Self Asserted"},
    )
    with pytest.raises(HTTPException) as exc:
        upsert_supabase_user(db, claims, SUPABASE_SETTINGS)
    assert exc.value.status_code == 403
    # The invite is still unclaimed.
    assert db.query(User).one().external_subject == "invite:staff@example.com"


def test_an_unverifying_provider_cannot_claim_an_account(db):
    db.add(User(auth_provider="supabase", external_subject="invite:staff@example.com",
                email="staff@example.com", display_name="Invited", role="Assignee", is_active=True))
    db.commit()
    claims = google_claims(app_metadata={"provider": "phone", "providers": ["phone"]})
    with pytest.raises(HTTPException) as exc:
        upsert_supabase_user(db, claims, SUPABASE_SETTINGS)
    assert exc.value.status_code == 403


def test_google_is_accepted_when_it_is_one_of_several_linked_providers(db):
    db.add(User(auth_provider="supabase", external_subject="invite:staff@example.com",
                email="staff@example.com", display_name="Invited", role="Assignee", is_active=True))
    db.commit()
    claims = google_claims(app_metadata={"provider": "email", "providers": ["email", "google"]})
    assert upsert_supabase_user(db, claims, SUPABASE_SETTINGS).external_subject == SUBJECT


# --------------------------------------------------------------------------------------------
# Stage 4: linking existing accounts (the cut-over)
# --------------------------------------------------------------------------------------------

def test_a_pending_invite_is_promoted_and_keeps_its_role_and_plants(db):
    invited = User(
        auth_provider="supabase", external_subject="invite:staff@example.com",
        email="staff@example.com", display_name="Invited Operator",
        role="Site Engineer", is_active=True,
    )
    db.add(invited)
    db.commit()

    user = upsert_supabase_user(db, google_claims(), SUPABASE_SETTINGS)
    assert user.id == invited.id
    assert user.auth_provider == "supabase"
    assert user.external_subject == SUBJECT
    assert user.role == "Site Engineer"
    assert user.display_name == "Solar Operator"


def test_a_clerk_era_account_links_by_email_without_a_409(db):
    """Acceptance check 6. Every live row still holds a Clerk subject at cut-over; the first
    Google sign-in must adopt it, not refuse it."""
    legacy = User(
        auth_provider="clerk", external_subject="user_2abcCLERKsubject",
        email="staff@example.com", display_name="Clerk Era Operator",
        role="Assignee", is_active=True,
    )
    db.add(legacy)
    db.commit()
    legacy_id = legacy.id

    user = upsert_supabase_user(db, google_claims(), SUPABASE_SETTINGS)
    assert user.id == legacy_id, "the existing row must be reused, not replaced"
    assert user.auth_provider == "supabase"
    assert user.external_subject == SUBJECT
    assert user.role == "Assignee", "role must survive the cut-over"
    assert db.query(User).count() == 1


def test_a_clerk_era_account_rearmed_by_migration_065_links_too(db):
    """What the rows look like after database/migrations/065 has been applied."""
    rearmed = User(
        auth_provider="clerk", external_subject="invite:staff@example.com",
        email="staff@example.com", display_name="Re-armed Operator",
        role="O&M Head", is_active=True,
    )
    db.add(rearmed)
    db.commit()

    user = upsert_supabase_user(db, google_claims(), SUPABASE_SETTINGS)
    assert user.id == rearmed.id
    assert user.auth_provider == "supabase"
    assert user.external_subject == SUBJECT
    assert user.role == "O&M Head"


def test_a_returning_user_is_found_by_subject_on_every_later_sign_in(db):
    db.add(User(auth_provider="supabase", external_subject=SUBJECT,
                email="staff@example.com", display_name="Returning", role="Assignee", is_active=True))
    db.commit()
    user = upsert_supabase_user(db, google_claims(), SUPABASE_SETTINGS)
    assert user.external_subject == SUBJECT
    assert user.role == "Assignee"


def test_a_head_set_display_name_is_not_overwritten_by_google(db):
    invited = User(
        auth_provider="supabase", external_subject="invite:staff@example.com",
        email="staff@example.com", display_name="Name From Head",
        role="Assignee", is_active=True, metadata_json={"name_set_by_head": True},
    )
    db.add(invited)
    db.commit()
    assert upsert_supabase_user(db, google_claims(), SUPABASE_SETTINGS).display_name == "Name From Head"


def test_one_gmail_mailbox_matches_despite_dots_and_tags(db):
    invited = User(
        auth_provider="clerk", external_subject="invite:ramkumar@gmail.com",
        email="ramkumar@gmail.com", display_name="Ram", role="Assignee", is_active=True,
    )
    db.add(invited)
    db.commit()
    claims = google_claims(email="ram.kumar+site@gmail.com")
    user = upsert_supabase_user(db, claims, SUPABASE_SETTINGS)
    assert user.id == invited.id
    assert user.email == "ram.kumar+site@gmail.com"


def test_two_accounts_on_one_email_are_refused_rather_than_guessed(db):
    db.add(User(auth_provider="clerk", external_subject="user_one",
                email="staff@example.com", display_name="One", role="Assignee", is_active=True))
    db.add(User(auth_provider="supabase", external_subject="invite:staff@example.com",
                email="staff@example.com", display_name="Two", role="Assignee", is_active=True))
    db.commit()
    with pytest.raises(HTTPException) as exc:
        upsert_supabase_user(db, google_claims(), SUPABASE_SETTINGS)
    assert exc.value.status_code == 409


# --------------------------------------------------------------------------------------------
# The allowlist and the kill switch (must not drift)
# --------------------------------------------------------------------------------------------

def test_an_unregistered_google_account_is_refused_and_creates_nothing(db):
    """Acceptance check 4."""
    with pytest.raises(HTTPException) as exc:
        upsert_supabase_user(db, google_claims(email="stranger@example.com"), SUPABASE_SETTINGS)
    assert exc.value.status_code == 403
    assert "not registered for Solar91" in exc.value.detail
    assert db.query(User).count() == 0


def test_the_bootstrap_admin_is_provisioned_from_the_verified_email(db):
    user = upsert_supabase_user(db, google_claims(email="head@example.com"), ADMIN_SETTINGS)
    assert user.auth_provider == "supabase"
    assert user.role == "O&M Head"
    assert user.email == "head@example.com"


def test_a_disabled_account_is_refused_when_found_by_subject(db):
    """Acceptance check 5, returning-user path."""
    db.add(User(auth_provider="supabase", external_subject=SUBJECT,
                email="staff@example.com", display_name="Disabled", role="Assignee", is_active=False))
    db.commit()
    with pytest.raises(HTTPException) as exc:
        upsert_supabase_user(db, google_claims(), SUPABASE_SETTINGS)
    assert exc.value.status_code == 403
    assert "disabled" in exc.value.detail


def test_a_disabled_account_is_refused_when_linked_by_email(db):
    """Acceptance check 5, first-Google-sign-in path: revocation must survive the cut-over."""
    db.add(User(auth_provider="clerk", external_subject="user_2abcCLERKsubject",
                email="staff@example.com", display_name="Removed", role="Assignee", is_active=False))
    db.commit()
    with pytest.raises(HTTPException) as exc:
        upsert_supabase_user(db, google_claims(), SUPABASE_SETTINGS)
    assert exc.value.status_code == 403
    assert "disabled" in exc.value.detail
    # The row keeps its old identity: a disabled account is never linked.
    assert db.query(User).one().external_subject == "user_2abcCLERKsubject"


def test_a_disabled_pending_invite_cannot_be_claimed(db):
    db.add(User(auth_provider="supabase", external_subject="invite:staff@example.com",
                email="staff@example.com", display_name="Removed", role="Assignee", is_active=False))
    db.commit()
    with pytest.raises(HTTPException) as exc:
        upsert_supabase_user(db, google_claims(), SUPABASE_SETTINGS)
    assert exc.value.status_code == 403


def test_the_single_dependency_behind_every_endpoint_enforces_the_kill_switch(db, monkeypatch):
    """get_current_user is what all authenticated endpoints depend on, so a disabled account is
    refused on every one of them, not only at sign-in."""
    from app.core.security import get_current_user

    db.add(User(auth_provider="supabase", external_subject=SUBJECT,
                email="staff@example.com", display_name="Disabled", role="Assignee", is_active=False))
    db.commit()
    monkeypatch.setattr("app.core.security.verify_session_token", lambda token: google_claims())

    class Request:
        method = "GET"
        headers = {"Authorization": "Bearer any-verified-token"}

    with pytest.raises(HTTPException) as exc:
        get_current_user(Request(), db)
    assert exc.value.status_code == 403


def test_get_current_user_guards_the_whole_authenticated_api():
    """If this count collapses, endpoints have stopped going through the one checked dependency."""
    from app.core.security import get_current_user
    from app.main import app

    guarded = 0
    for route in app.routes:
        dependant = getattr(route, "dependant", None)
        if dependant is None:
            continue
        pending = [dependant]
        seen = set()
        while pending:
            current = pending.pop()
            if id(current) in seen:
                continue
            seen.add(id(current))
            if current.call is get_current_user:
                guarded += 1
                break
            pending.extend(current.dependencies)
    assert guarded > 100, f"only {guarded} routes go through get_current_user"


def test_unregistered_sign_in_stays_switched_off_by_default():
    assert Settings(_env_file=None).allow_unregistered_signin is False
    assert SUPABASE_SETTINGS.allow_unregistered_signin is False


def test_upsert_user_for_claims_is_the_supabase_path(db):
    db.add(User(auth_provider="supabase", external_subject="invite:staff@example.com",
                email="staff@example.com", display_name="Invited", role="Assignee", is_active=True))
    db.commit()
    user = upsert_user_for_claims(db, google_claims(), SUPABASE_SETTINGS, access_token="unused")
    assert user.auth_provider == "supabase"
    assert user.external_subject == SUBJECT


# --------------------------------------------------------------------------------------------
# The cut-over migration pair (database/migrations/064 + 065)
#
# These cannot be executed here: the statements are PostgreSQL and the test database is SQLite.
# What is pinned instead are the properties the cut-over relies on.
# --------------------------------------------------------------------------------------------

import re
from pathlib import Path

MIGRATIONS = Path(__file__).resolve().parents[1] / "database" / "migrations"
PREVIEW = MIGRATIONS / "064_supabase_auth_relink_preview.sql"
APPLY = MIGRATIONS / "065_supabase_auth_relink_apply.sql"


def _statements(path: Path) -> list[str]:
    """SQL statements with comments and dollar-quoted blocks removed."""
    text = path.read_text(encoding="utf-8")
    text = re.sub(r"\$([a-z_]*)\$.*?\$\1\$", " DOLLAR_BLOCK ", text, flags=re.S)
    text = re.sub(r"--[^\n]*", "", text)
    return [s.strip() for s in text.split(";") if s.strip()]


def test_the_preview_migration_only_reads():
    """It is run against production before anything else, so it must not be able to write."""
    assert PREVIEW.exists()
    for statement in _statements(PREVIEW):
        assert statement.lower().startswith(("select", "with")), statement[:80]
    body = PREVIEW.read_text(encoding="utf-8").lower()
    for writer in ("update ", "insert ", "delete ", "drop ", "alter ", "truncate", "create "):
        assert writer not in body, writer


def test_the_apply_migration_is_one_atomic_statement():
    """A single DO block, so the blocker checks and the update cannot be applied separately.

    No explicit BEGIN/COMMIT: scripts/migrate.py already wraps migrations in one transaction,
    and committing inside that would end it early.
    """
    assert APPLY.exists()
    statements = _statements(APPLY)
    assert len(statements) == 1, statements
    assert re.fullmatch(r"do\s+DOLLAR_BLOCK", statements[0].strip()), statements[0]
    body = APPLY.read_text(encoding="utf-8").lower()
    assert "\nbegin;" not in body and "\ncommit;" not in body


def test_the_apply_migration_changes_only_external_subject():
    """No role, permission, is_active or O&M record may move during the cut-over."""
    body = APPLY.read_text(encoding="utf-8")
    updates = re.findall(r"update\s+(\w+)\s+set\s+(.*?)\s+where", body, re.S | re.I)
    assert len(updates) == 1, updates
    table, assignments = updates[0]
    assert table == "users"
    assigned = {a.split("=")[0].strip() for a in assignments.split(",")}
    assert assigned == {"external_subject", "updated_at"}, assigned
    for forbidden in ("insert into", "delete from", "drop ", "alter table", "truncate"):
        assert forbidden not in body.lower(), forbidden


def test_the_apply_migration_refuses_every_blocker_the_preview_lists():
    """A blocker the preview reports but the apply does not re-check is a trap."""
    body = APPLY.read_text(encoding="utf-8")
    for section in ("section C)", "section C2)", "section D)", "section E)", "section E2)"):
        assert section in body, f"{section} is not re-checked before writing"
    assert body.count("raise exception") == 5


def test_the_apply_migration_writes_the_shape_the_linking_code_looks_for():
    """'invite:' is the prefix matching_invites in upsert_supabase_user() tests for."""
    assert "'invite:' || lower(email)" in APPLY.read_text(encoding="utf-8")
    from app.users.invites import INVITE_PREFIX
    assert INVITE_PREFIX == "invite:"
