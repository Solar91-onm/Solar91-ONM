from __future__ import annotations

import logging
from functools import lru_cache
from typing import Any

import jwt
from fastapi import HTTPException, status
from jwt import PyJWKClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth.emails import canonical_email, is_gmail_family
from app.core.config import Settings, get_settings
from app.core.models import User

log = logging.getLogger("solar91.auth")

# This project signs its Supabase access tokens with an asymmetric ECC P-256 key (ES256).
# Other asymmetric families stay allowed so a key rotation in the Supabase dashboard does not
# need a deploy. HMAC ("HS*") is deliberately absent: accepting it would let a token present a
# public JWKS value as a shared secret.
ALLOWED_ALGORITHMS = frozenset({"ES256", "ES384", "ES512", "RS256", "RS384", "RS512", "EdDSA"})

# Supabase puts aud="authenticated" on every signed-in user's access token.
EXPECTED_AUDIENCE = "authenticated"

# Providers whose sign-in is itself proof that the address belongs to the person: Google only
# federates addresses it has verified. This is read from the token's `app_metadata`, which
# Supabase controls server-side ("Users can't change it themselves"), NOT from `user_metadata`,
# which any signed-in user can rewrite with auth.updateUser({data}) and which Supabase's own
# documentation says must never be used in authorization logic.
#
# Add a provider here only when that provider verifies e-mail ownership before federating it.
VERIFYING_PROVIDERS = frozenset({"google"})


@lru_cache(maxsize=8)
def _jwks_client(jwks_url: str) -> PyJWKClient:
    return PyJWKClient(jwks_url, cache_keys=True, timeout=5)


def verify_session_token(token: str, settings: Settings | None = None) -> dict[str, Any]:
    settings = settings or get_settings()
    issuer = settings.supabase_jwt_issuer
    if not settings.supabase_auth_configured:
        raise HTTPException(status_code=503, detail="Supabase authentication is not configured")

    try:
        header = jwt.get_unverified_header(token)
        algorithm = header.get("alg")
        if algorithm not in ALLOWED_ALGORITHMS:
            raise jwt.InvalidAlgorithmError("Unsupported Supabase signing algorithm")
        signing_key = _jwks_client(f"{issuer}/.well-known/jwks.json").get_signing_key_from_jwt(token)
        if signing_key.algorithm_name and signing_key.algorithm_name != algorithm:
            raise jwt.InvalidAlgorithmError("JWT algorithm does not match the Supabase signing key")
        claims = jwt.decode(
            token,
            signing_key.key,
            algorithms=[algorithm],
            issuer=issuer,
            # Passing `audience` makes PyJWT require AND check the claim, so a token minted for
            # another audience (for example an anon key) cannot be replayed here.
            audience=EXPECTED_AUDIENCE,
            options={"require": ["exp", "sub", "iat", "iss"]},
            leeway=5,
        )
    except jwt.PyJWTError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or expired sign-in session") from exc

    if not claims.get("sub"):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Sign-in session is missing its identity")
    # Supabase anonymous sign-ins carry no owned e-mail, so they can never be a Solar91 identity.
    if claims.get("is_anonymous") is True:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Anonymous sign-in cannot be used for Solar91")
    return claims


def _token_providers(claims: dict[str, Any]) -> set[str]:
    """The sign-in providers Supabase recorded for this user, from server-controlled claims."""
    app_metadata = claims.get("app_metadata")
    app_metadata = app_metadata if isinstance(app_metadata, dict) else {}
    listed = app_metadata.get("providers")
    listed = listed if isinstance(listed, (list, tuple, set)) else ()
    providers = {
        entry.strip().lower()
        for entry in listed
        if isinstance(entry, str) and entry.strip()
    }
    primary = app_metadata.get("provider")
    if isinstance(primary, str) and primary.strip():
        providers.add(primary.strip().lower())
    return providers


def _email_is_verified(claims: dict[str, Any], email: str) -> bool:
    """Whether Supabase vouches for this address, using claims the user cannot write.

    A Supabase access token has no top-level `email_verified` claim (see the claim set in
    GoTrue's AccessTokenClaims). The only `email_verified` available sits inside
    `user_metadata`, which the signed-in user can overwrite themselves, so it is never the
    basis of this decision. `app_metadata.provider` / `.providers` is server-controlled, and a
    Google sign-in is itself proof that Google verified the address.
    """
    providers = _token_providers(claims)
    if providers & VERIFYING_PROVIDERS:
        return True
    if providers:
        # A password or OTP provider: nothing we can trust says this address was verified.
        log.warning(
            "Rejected sign-in for %s: provider(s) %s do not verify e-mail ownership.",
            email, ", ".join(sorted(providers)),
        )
        return False
    # No provider information at all. This should not happen with Supabase Auth; rather than
    # lock every account out on an unexpected token shape, fall back to the (weaker)
    # user_metadata flag and record that it happened.
    user_metadata = claims.get("user_metadata")
    fallback = isinstance(user_metadata, dict) and user_metadata.get("email_verified") is True
    log.warning(
        "Sign-in token for %s carried no app_metadata provider; fell back to user_metadata.email_verified=%s.",
        email, fallback,
    )
    return fallback


def _verified_identity(claims: dict[str, Any], settings: Settings) -> tuple[str, str]:
    """The verified e-mail address and display name carried by a Supabase access token.

    Supabase puts both in the token, so unlike the Clerk flow this needs no HTTP round trip.
    """
    email_claim = claims.get("email")
    email = email_claim.strip() if isinstance(email_claim, str) else ""
    if not email:
        raise HTTPException(status_code=401, detail="This sign-in is missing a verified email identity")

    if not _email_is_verified(claims, email):
        raise HTTPException(status_code=403, detail="Verify your email address before accessing this account")

    user_metadata = claims.get("user_metadata")
    user_metadata = user_metadata if isinstance(user_metadata, dict) else {}
    name = ""
    for key in ("full_name", "name"):
        candidate = user_metadata.get(key)
        if isinstance(candidate, str) and candidate.strip():
            name = candidate.strip()
            break
    return email, name


def upsert_supabase_user(
    db: Session,
    claims: dict[str, Any],
    settings: Settings | None = None,
) -> User:
    settings = settings or get_settings()
    subject = str(claims.get("sub") or "")
    if not subject:
        raise HTTPException(status_code=401, detail="Sign-in session did not include a user identifier")

    user = db.scalar(select(User).where(User.auth_provider == "supabase", User.external_subject == subject))
    email: str | None = None
    name = ""
    if user is None:
        email, name = _verified_identity(claims, settings)

        # Rows part-way through the Clerk -> Supabase cut-over still carry auth_provider 'clerk',
        # so both providers must match here.
        candidates = list(
            db.scalars(
                select(User).where(
                    User.auth_provider.in_(("clerk", "supabase")),
                    func.lower(User.email) == email.lower(),
                )
            )
        )
        if not candidates and is_gmail_family(email):
            wanted = canonical_email(email)
            candidates = [
                candidate
                for candidate in db.scalars(
                    select(User).where(
                        User.auth_provider.in_(("clerk", "supabase")),
                        User.email.ilike("%@gmail.com") | User.email.ilike("%@googlemail.com"),
                    )
                )
                if canonical_email(candidate.email or "") == wanted
            ]

        if len(candidates) > 1:
            raise HTTPException(status_code=409, detail="More than one Solar91 account matches this email. Ask your O&M Head to resolve it.")

        matching_invites = [candidate for candidate in candidates if candidate.external_subject.startswith("invite:")]
        # A person who signed in during the Clerk era whose row still holds their Clerk subject.
        # Linking them by their Google-verified address is the same trust the invite path uses,
        # and it keeps sign-in working whether or not migration 065 has been applied yet.
        legacy_accounts = [
            candidate for candidate in candidates
            if candidate.auth_provider == "clerk" and not candidate.external_subject.startswith("invite:")
        ]
        if matching_invites:
            user = matching_invites[0]
        elif legacy_accounts:
            user = legacy_accounts[0]
        elif candidates:
            raise HTTPException(status_code=409, detail="This email is linked to a different account. Ask your O&M Head to resolve it.")

        if user is not None:
            if not user.is_active:
                raise HTTPException(status_code=403, detail="This Solar91 account is disabled")
            user.auth_provider = "supabase"
            user.external_subject = subject
            user.email = email
            if name and not (user.metadata_json or {}).get("name_set_by_head"):
                user.display_name = name
            if user.role == "Viewer" and email.casefold() in settings.admin_emails:
                user.role = "O&M Head"
            db.commit()
            db.refresh(user)
            return user

        if email.casefold() not in settings.admin_emails and not settings.allow_unregistered_signin:
            raise HTTPException(
                status_code=403,
                detail="This email is not registered for Solar91. Ask your O&M Head to add you.",
            )

        user = User(
            auth_provider="supabase",
            external_subject=subject,
            email=email,
            display_name=name or email,
            role="O&M Head" if email.casefold() in settings.admin_emails else "Viewer",
            is_active=True,
        )
        db.add(user)
        db.commit()
        db.refresh(user)
        return user

    if not user.is_active:
        raise HTTPException(status_code=403, detail="This Solar91 account is disabled")
    if user.role == "Viewer" and user.email and user.email.casefold() in settings.admin_emails:
        user.role = "O&M Head"
        db.commit()
        db.refresh(user)
    return user


def upsert_user_for_claims(
    db: Session,
    claims: dict[str, Any],
    settings: Settings | None = None,
    *,
    access_token: str | None = None,
) -> User:
    return upsert_supabase_user(db, claims, settings)
