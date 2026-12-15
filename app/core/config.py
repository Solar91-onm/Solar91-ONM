from __future__ import annotations

from functools import lru_cache
from typing import Literal
from urllib.parse import urlsplit

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
    )

    app_name: str = "Solar91 O&M Command Center"
    app_env: Literal["development", "test", "production"] = "development"
    debug: bool = False
    database_url: str = "postgresql+psycopg://postgres:postgres@localhost:5432/postgres"

    # Supabase provides PostgreSQL, Storage and identity (Supabase Auth with Google).
    supabase_url: str | None = None
    # Server-only Supabase Storage credential. This is NOT used for login/authentication.
    supabase_service_role_key: str | None = None
    supabase_storage_bucket: str = "scheduled-om-evidence"

    # Supabase Auth (Google sign-in). The anon/publishable key is public by design and is sent
    # to the browser; the service-role key above never is.
    supabase_anon_key: str = ""
    # Exact issuer origin from the Supabase access token, e.g.
    # https://<project-ref>.supabase.co/auth/v1 . The JWKS is read from "<issuer>/.well-known/jwks.json".
    supabase_jwt_issuer: str = ""

    bootstrap_admin_emails: str = ""
    # False (default): only people already added to the users table (or listed in BOOTSTRAP_ADMIN_EMAILS) may sign in.
    # True: any verified Supabase user is auto-created as a role-less "Viewer".
    allow_unregistered_signin: bool = False

    # Invite e-mails (Resend, https://resend.com). Leave empty to disable sending.
    resend_api_key: str = ""
    mail_from: str = ""  # e.g. "Solar91 <invites@yourdomain.com>" (domain must be verified in Resend)
    app_public_url: str = ""  # link used in e-mails, e.g. https://solar91-om.onrender.com
    invite_direct_per_hour: int = 45
    invite_profile_per_hour: int = 5
    invite_bulk_per_hour: int = 500
    invite_bulk_max_per_import: int = 500
    invite_recipient_per_hour: int = 3
    invite_resend_cooldown_seconds: int = 600
    invite_import_idempotency_hours: int = 24

    # Photo Intelligence WebP pipeline (app/photos/imaging.py): stored display copy and gallery thumbnail.
    photo_max_side: int = 2048
    photo_webp_quality: int = 80
    photo_thumb_side: int = 640
    photo_thumb_quality: int = 70
    photo_webp_method: int = 4  # 0 fastest … 6 smallest; 4 balances CPU on the small Render instance
    # Storage budget for one stored photo. The browser already aims under 300 KB; this is the backstop that
    # keeps an oversized upload (Safari's JPEG fallback, an older app version, a direct API call) from
    # taking a permanent share of the bucket. 0 disables the ladder.
    photo_max_bytes: int = 400_000
    photo_min_quality: int = 45  # the budget never pushes a stored photo below this
    photo_retention_days: int = 30
    # The Supabase Storage bucket's size, and the two thresholds inside it that the Photo storage panel's
    # meter and the upload-time warning are measured against. Supabase's Pro plan includes 100 GB of file
    # storage (the Free plan's was 1 GB); update all three together if the plan or the bucket's own size
    # limit changes, so the panel, the warning text and this budget agree with what the account actually has.
    storage_capacity_bytes: int = 100_000_000_000
    storage_warn_bytes: int = 80_000_000_000
    storage_block_bytes: int = 95_000_000_000

    allowed_origins: str = "http://localhost:8000,http://127.0.0.1:8000"
    trust_proxy_headers: bool = False
    max_upload_mb: int = 4

    # Monthly PM generation is independent of the legacy daily reminder job.
    pm_recurring_job: bool = True

    # Per-worker safety limits; tune after measuring deployment capacity.
    traffic_guard_enabled: bool = True
    api_max_active: int = 20
    # A request that finds every slot busy waits its turn instead of failing at once: opening the
    # Dashboard sends eight reads, so a few people signing in together used to fill the slots and
    # lose part of their page. Reads and writes queue separately; 0 in either turns waiting off.
    api_max_queue: int = 200
    api_queue_seconds: float = 10.0
    # Request-rate ceilings are flood protection, set well above what one worker can serve, so that
    # normal use is paced by the queue above and never by these.
    api_ip_per_minute: int = 1200
    api_ip_burst: int = 300
    api_global_per_minute: int = 6000
    api_global_burst: int = 600
    api_user_reads_per_minute: int = 180
    api_user_writes_per_minute: int = 60

    @field_validator("api_max_active", "api_ip_per_minute", "api_ip_burst", "api_global_per_minute",
                     "api_global_burst", "api_user_reads_per_minute", "api_user_writes_per_minute")
    @classmethod
    def _positive_traffic_limits(cls, value):
        if value < 1:
            raise ValueError("Traffic limits must be positive")
        return value

    @field_validator("api_max_queue", "api_queue_seconds")
    @classmethod
    def _non_negative_queue_limits(cls, value):
        if value < 0:
            raise ValueError("Traffic queue limits cannot be negative")
        return value

    # Persistent hosted service: keep the application-side DB pool deliberately small.
    db_pool_size: int = 5
    db_max_overflow: int = 0  # keep one process within the five-connection budget
    # Replace pooled connections after 30 minutes. Each new connection costs several network round trips (TCP, TLS,
    # login), so recycling every few minutes made page loads pay for reconnects. Dead connections are still caught by
    # the health check below, whatever this value is.
    db_pool_recycle_seconds: int = 1800
    db_pool_timeout_seconds: int = 8  # how long a request waits for a free connection before failing
    # True = test each pooled connection before use (one extra round trip per request; safest). Set DB_POOL_PRE_PING=false
    # only after measuring that the round trip matters AND the pooler does not drop idle connections.
    db_pool_pre_ping: bool = True
    # With pre-ping on, skip the test for a connection used within this many seconds (it cannot have gone stale yet);
    # this removes one database round trip from most requests of a page load. 0 = test before every use, as before.
    db_ping_idle_seconds: float = 10
    slow_request_ms: int = 1000  # requests slower than this are logged with their database query count/time
    state_sync_enabled: bool = True
    # 0 = send every issue to the browser. Set e.g. 365 to leave out tickets closed more than a year ago
    # (they stay in the database and in /api/issues). Recommended once total issues pass ~20,000.
    bootstrap_closed_issue_days: int = 0
    # Finished (Completed / Cancelled) PM work orders older than this many days are not sent at sign-in or by
    # GET /api/scheduled/tasks; open work always is. They stay in the database and /api/scheduled/tasks?history=all.
    # 0 = send every record (the behaviour before October 2026). See app/scheduled/history.py.
    bootstrap_pm_history_days: int = 180
    # Retained for backwards-compatible config parsing. Full bootstrap includes washing because legacy views,
    # dashboards, reports, and the PM Excel export consume it; lite refreshes omit it explicitly.
    bootstrap_include_washing: bool = True

    scada_base_url: str | None = None
    scada_telemetry_path: str = "/telemetry"
    scada_api_token: str | None = None
    scada_timeout_seconds: float = 10.0

    # SolarSmart Developer API (daily generation reports). Server-only: the key is a bearer
    # token sent from app/generation/client.py and never reaches a response, a template or any
    # client-side file. The API is per-site, so nothing here is called from a request handler —
    # app/generation/sync.py fills plant_daily_generation once a day and the portal reads that.
    # See docs/GENERATION_TILE.md.
    solarsmart_base_url: str = "https://dashboard.solar91.com"
    solarsmart_api_key: str = ""
    solarsmart_timeout_seconds: float = 20.0
    # Routine sync window. A DGR can be corrected after the fact (the API returns `override`
    # and `logs` per report), so each run re-reads a short trailing window and upserts.
    generation_sync_days: int = 7
    # A plant with no stored day in the window is filled from this one instead. 30 days ending
    # yesterday always covers the current month-to-date too: that window is never longer than
    # 30 days (on the 31st it is the 1st..30th), so a cold start costs one request per plant.
    generation_backfill_days: int = 30
    # Runaway guard: how many mapped plants a single sync run may contact (43 plants today).
    generation_sync_max_plants: int = 60
    # Per-site retries for a timeout or a 500. A 401/403 stops the whole run instead.
    generation_sync_retries: int = 2

    @field_validator("database_url", mode="before")
    @classmethod
    def _normalize_database_url(cls, value):
        """Accept the URL exactly as Supabase shows it (postgresql:// or postgres://) and use the psycopg 3 driver.

        Without this, a plain postgresql:// URL makes SQLAlchemy import psycopg2, which is not installed,
        and the whole deployment exits at start-up. Surrounding spaces/quotes pasted into Render are removed too.
        """
        if not isinstance(value, str):
            return value
        value = value.strip().strip("\"'").strip()
        for old, new in (("postgresql://", "postgresql+psycopg://"), ("postgres://", "postgresql+psycopg://")):
            if value.startswith(old):
                return new + value[len(old):]
        return value

    @field_validator("supabase_url", mode="before")
    @classmethod
    def _validate_supabase_url(cls, value):
        """Accept only a Supabase project origin, never a REST/Auth endpoint or secret-bearing URL."""
        if value is None:
            return None
        if not isinstance(value, str):
            return value
        value = value.strip().strip("\"'").strip()
        if not value:
            return value

        try:
            parsed = urlsplit(value)
            hostname = parsed.hostname
            parsed.port
        except ValueError as exc:
            raise ValueError("SUPABASE_URL must be a valid project base URL.") from exc

        local_http = hostname in {"localhost", "127.0.0.1", "::1"}
        if (
            parsed.scheme not in ({"https", "http"} if local_http else {"https"})
            or not hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path not in ("", "/")
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError(
                "SUPABASE_URL must be an HTTPS project base URL without credentials, a path, query, or fragment."
            )

        return value.rstrip("/")

    @property
    def origins(self) -> list[str]:
        return [x.strip().rstrip("/") for x in self.allowed_origins.split(",") if x.strip()]

    @property
    def admin_emails(self) -> set[str]:
        return {x.strip().lower() for x in self.bootstrap_admin_emails.split(",") if x.strip()}

    @field_validator("supabase_jwt_issuer", mode="before")
    @classmethod
    def _validate_supabase_jwt_issuer(cls, value):
        """Accept only a Supabase Auth issuer: an HTTPS origin whose path is exactly /auth/v1.

        This issuer carries a path, because that is what Supabase puts in the
        token's `iss` claim and what the JWKS URL is built from. Anything else (a bare origin, a
        REST endpoint, a credential-bearing URL) is rejected rather than silently used, since a
        wrong issuer means every token fails to verify.
        """
        if value is None:
            return ""
        if not isinstance(value, str):
            return value
        value = value.strip().strip("\"'").strip().rstrip("/")
        if not value:
            return value
        try:
            parsed = urlsplit(value)
            hostname = parsed.hostname
            parsed.port
        except ValueError as exc:
            raise ValueError("SUPABASE_JWT_ISSUER must be a valid HTTPS Supabase Auth issuer URL.") from exc
        local_http = hostname in {"localhost", "127.0.0.1", "::1"}
        if (
            parsed.scheme not in ({"https", "http"} if local_http else {"https"})
            or not hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path != "/auth/v1"
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError(
                "SUPABASE_JWT_ISSUER must be an HTTPS Supabase Auth issuer ending in /auth/v1, "
                "without credentials, query, or fragment."
            )
        return value

    @field_validator(
        "invite_direct_per_hour", "invite_profile_per_hour", "invite_bulk_per_hour",
        "invite_bulk_max_per_import", "invite_recipient_per_hour",
        "invite_import_idempotency_hours",
    )
    @classmethod
    def _validate_positive_invite_limits(cls, value):
        if value < 1:
            raise ValueError("Invite rate limits and idempotency retention must be at least 1")
        return value

    @field_validator("invite_resend_cooldown_seconds")
    @classmethod
    def _validate_invite_resend_cooldown(cls, value):
        if value < 0:
            raise ValueError("Invite resend cooldown cannot be negative")
        return value

    @property
    def supabase_auth_configured(self) -> bool:
        """Whether Supabase Auth can actually verify a sign-in.

        All three parts must be present: the project URL and anon key the browser needs to start
        the Google flow, and the issuer the server verifies tokens against. The issuer must still
        look like a Supabase Auth issuer here, not only when it was parsed, so a value injected
        past the validator cannot turn verification into a no-op.
        """
        issuer = (self.supabase_jwt_issuer or "").strip()
        if not issuer.endswith("/auth/v1"):
            return False
        parsed = urlsplit(issuer)
        secure = parsed.scheme == "https" or (
            parsed.scheme == "http" and parsed.hostname in {"localhost", "127.0.0.1", "::1"}
        )
        return bool(self.supabase_url and self.supabase_anon_key.strip() and parsed.hostname and secure)

    @property
    def auth_configured(self) -> bool:
        return self.supabase_auth_configured

    @field_validator(
        "generation_sync_days", "generation_backfill_days", "generation_sync_max_plants",
    )
    @classmethod
    def _validate_positive_generation_limits(cls, value):
        if value < 1:
            raise ValueError("Generation sync windows and caps must be at least 1")
        return value

    @field_validator("generation_sync_retries")
    @classmethod
    def _validate_generation_retries(cls, value):
        if value < 0:
            raise ValueError("Generation sync retries cannot be negative")
        return value

    @property
    def storage_configured(self) -> bool:
        return bool(self.supabase_url and self.supabase_service_role_key and self.supabase_storage_bucket)

    @property
    def generation_configured(self) -> bool:
        """Whether the SolarSmart generation API can actually be called.

        Both parts must be present: the base URL and the key secret. The URL must also be
        HTTPS (or plain localhost, for a test double) so a misconfigured base URL can never
        send the bearer token over an unencrypted connection. Everything that touches the
        API checks this first and skips cleanly when it is false, so a deployment without a
        key degrades to the tile's em-dash instead of failing.
        """
        key = (self.solarsmart_api_key or "").strip()
        parsed = urlsplit((self.solarsmart_base_url or "").strip())
        secure = parsed.scheme == "https" or (
            parsed.scheme == "http" and parsed.hostname in {"localhost", "127.0.0.1", "::1"}
        )
        return bool(key and parsed.hostname and secure)


@lru_cache
def get_settings() -> Settings:
    return Settings()