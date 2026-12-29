from __future__ import annotations

import asyncio
import logging
import os
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
import sys

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.httpsredirect import HTTPSRedirectMiddleware
from sqlalchemy import inspect as sa_inspect, text
from fastapi.encoders import jsonable_encoder
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from app.core.staticfiles import PrecompressedStaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy.exc import SQLAlchemyError, TimeoutError as DBPoolTimeout

from app.audit.router import router as audit_router
from app.calendar.router import router as calendar_router
from app.categories.router import router as categories_router
from app.field.router import router as field_router
from app.auth.router import router as auth_router
from typing import Annotated

from app.core.assets import asset_hash_for_url, build_info, version_static_urls
from app.core.compression import TextGZipMiddleware
from app.core.config import get_settings
from app.core.models import User
from app.core.security import get_current_user, is_head
from app.core.traffic import TrafficGuard, current_guard
from app.imports.router import router as imports_router
from app.issues.router import router as issues_router
from app.notifications.router import router as notifications_router
from app.equipment.router import router as equipment_router
from app.users.handover import router as responsibility_handover_router
from app.operations.router import router as operations_router
from app.plants.router import router as plants_router
from app.photos.router import router as photos_router
from app.pmplan.router import router as pmplan_router
from app.portal.router import router as portal_router
from app.inventory.router import router as inventory_router
from app.requirements.router import router as requirements_router
from app.requirements.catalogue_router import router as requirements_catalogue_router
from app.relocation.router import router as relocation_router
from app.scada.router import router as scada_router
from app.scheduled.router import router as scheduled_router
from app.scheduled.washing_cycles import invalidate_overview_cache
from app.issues.router import invalidate_pulse_cache
from app.services.router import router as services_router
from app.users.invites import router as users_invites_router
from app.users.router import router as users_router
from app.movable_assets.router import router as movable_assets_router
from app.bom.router import router as bom_router

settings=get_settings()
BASE=Path(__file__).resolve().parents[1]
logging.basicConfig(level=logging.INFO,format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger=logging.getLogger("solar91")
SETUP_RETRY_INITIAL_SECONDS = 5
SETUP_RETRY_MAX_SECONDS = 60
SETUP_SCRIPT_TIMEOUT_SECONDS = 60

@asynccontextmanager
async def lifespan(app: FastAPI):
    info = build_info(app.version, settings.app_env)
    _size_request_threadpool()
    logger.info("Solar91 starting version=%s commit=%s frontend_bundle=%s", info["app_version"], info["commit_short"] or "unknown", info["frontend_bundle"])
    if settings.app_env != "test":
        # One line in the service log with the network round trip to the database: every SQL statement, new connection
        # and health check costs at least this much, so slow-request lines can be read against it.
        app.state.latency_probe = asyncio.create_task(_log_database_latency())
    if settings.app_env == "production":
        app.state.bootstrap_task = asyncio.create_task(_run_deploy_setup())
        app.state.bootstrap_ready = False
    else:
        app.state.bootstrap_ready = True

    # Independent of the old reminder job: default on for PostgreSQL deployments.
    # The recurring SQL function and transaction lock make multiple replicas safe.
    if settings.app_env != "test" and settings.pm_recurring_job:
        from app.pmplan.recurrence import run_recurring_pm_loop
        app.state.pm_recurring_job = asyncio.create_task(
            run_recurring_pm_loop(lambda: app.state.bootstrap_ready)
        )
    else:
        app.state.pm_recurring_job = None

    if settings.app_env != "test" and os.getenv("PM_DAILY_JOB", "0") == "1":
        app.state.pm_job = asyncio.create_task(_start_pm_daily_job_loop())
    else:
        app.state.pm_job = None
    if settings.app_env != "test" and (settings.app_env == "production" or os.getenv("PHOTO_RETENTION_DAILY_JOB", "0") == "1"):
        app.state.photo_retention_job = asyncio.create_task(_start_photo_retention_daily_job())
    else:
        app.state.photo_retention_job = None
    # Generation is read from SolarSmart once a day, never during a request. The job no-ops
    # without a key, so it is safe to start wherever the integration is configured.
    if settings.app_env != "test" and settings.generation_configured:
        app.state.generation_job = asyncio.create_task(_start_generation_daily_job())
    else:
        app.state.generation_job = None
        if settings.app_env != "test":
            logger.info("Daily generation sync disabled: SolarSmart API is not configured.")
    # once per cycle-rule version: saved washing months are recounted so cycles, reports and compliance follow it
    app.state.washing_recount = asyncio.create_task(_washing_recount_once()) if settings.app_env != "test" else None

    try:
        yield
    finally:
        tasks = [
            task
            for task in (
                getattr(app.state, "latency_probe", None),
                getattr(app.state, "bootstrap_task", None),
                getattr(app.state, "pm_job", None),
                getattr(app.state, "pm_recurring_job", None),
                getattr(app.state, "photo_retention_job", None),
                getattr(app.state, "generation_job", None),
                getattr(app.state, "washing_recount", None),
            )
            if task is not None and not task.done()
        ]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        from app.storage.service import close_storage_http_client
        close_storage_http_client()
        if settings.app_env != "test":
            from app.core.database import engine
            engine.dispose()

app=FastAPI(
    title="Solar91 O&M Command Center API",
    version="1.6.0",
    description="FastAPI backend for the Solar91 O&M Command Center. Persistent business data is stored in Supabase PostgreSQL; authentication is provided by Supabase Auth (Google sign-in).",
    lifespan=lifespan,
)
if settings.app_env == "production":
    app.add_middleware(HTTPSRedirectMiddleware)
app.state.bootstrap_ready = settings.app_env != "production"
if settings.traffic_guard_enabled and settings.app_env != "test":
    app.add_middleware(TrafficGuard, max_active=settings.api_max_active,
                       ip_per_minute=settings.api_ip_per_minute, ip_burst=settings.api_ip_burst,
                       global_per_minute=settings.api_global_per_minute, global_burst=settings.api_global_burst,
                       max_queue=settings.api_max_queue, queue_seconds=settings.api_queue_seconds)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization", "X-Request-ID", "Rndr-Id"],
    expose_headers=["X-Request-ID", "Rndr-Id", "Server-Timing", "Retry-After"],
)

# Compress big text responses (the 740 KB page shrinks to roughly 130 KB) so pages load fast on site-office mobile
# networks; photos, PDFs and spreadsheets are already compressed and pass through (app/core/compression.py).
app.add_middleware(TextGZipMiddleware,minimum_size=1000)

@app.middleware("http")
async def require_bootstrap(request: Request, call_next):
    if settings.app_env == "production" and not app.state.bootstrap_ready and request.url.path not in {"/health", "/health/ready", "/health/version"}:
        return JSONResponse(status_code=503,content={"status":"initializing"})
    return await call_next(request)

@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(self), microphone=(), geolocation=()")
    if request.url.path.startswith(("/assets/", "/static/")):
        # The portal page links every asset as /assets/...?v=<content hash> (and /static/... for the
        # sign-in panel and PWA files). A request carrying the current hash can be cached for a year
        # (a changed file gets a new URL); anything else is revalidated.
        version = request.query_params.get("v")
        current = asset_hash_for_url(request.url.path) if version else None
        if request.url.path.startswith("/assets/fonts/"):
            # Fonts cannot carry ?v=: the <link rel="preload"> in the page and the src: inside
            # assets/css/fonts.css must be the SAME URL or the browser downloads the file twice.
            # They are immutable by convention instead -- a new or updated face gets a NEW
            # FILENAME, never a replacement of these bytes. Without this they would revalidate on
            # every load, which on a slow link costs more than the font is worth.
            response.headers.setdefault("Cache-Control", "public, max-age=31536000, immutable")
        else:
            response.headers.setdefault(
                "Cache-Control",
                "public, max-age=31536000, immutable" if version and version == current else "public, max-age=0, must-revalidate",
            )
    if settings.app_env == "production":
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    if request.url.path == "/":
        response.headers["Cache-Control"] = "no-store"
    elif request.url.path.startswith("/api/"):
        # live, role-scoped data: never kept by the browser or a proxy (routes that set their own policy keep it)
        response.headers.setdefault("Cache-Control", "no-store")
    return response

@app.middleware("http")
async def drop_washing_cache_after_writes(request: Request, call_next):
    response = None
    try:
        response = await call_next(request)
        return response
    finally:
        # Rejected requests must not flush caches under a request flood. Uncertain server
        # failures still invalidate: a mutation might have committed before the error.
        if (request.method not in ("GET", "HEAD", "OPTIONS") and request.url.path.startswith("/api/")
                and (response is None or response.status_code != 429)
                and not (response is not None and response.headers.get("X-Solar91-Overload") == "1")):
            invalidate_overview_cache()
            invalidate_pulse_cache()

from app.core.database import engine as _engine_for_timing
from app.core.observability import install_connection_timing, install_query_counter, make_timing_middleware

install_query_counter(_engine_for_timing)
install_connection_timing(_engine_for_timing)
app.middleware("http")(make_timing_middleware(settings.slow_request_ms))  # added last = outermost, so it times everything

def _size_request_threadpool() -> None:
    """Match the worker threads that run endpoints to the database connections they must share.

    Almost every endpoint here is a plain ``def``, so Starlette runs it in AnyIO's thread pool,
    whose default is 40 threads. The pool of database connections is smaller than that, so at
    saturation threads 21..40 could only sit in ``pool_timeout`` waiting for a connection and then
    fail the request with 503 after eight seconds of holding it. Capping the threads at the
    connection budget means a request waits to START instead of waiting half-done, which is what
    the traffic guard's queue is for. A couple of spare threads cover the endpoints that do no
    database work at all. Never raise this without raising DB_POOL_SIZE with it.
    """
    try:
        from anyio import to_thread
        limiter = to_thread.current_default_thread_limiter()
    except Exception:  # a different async backend, or a version without the limiter: leave the default
        logger.warning("Could not size the request thread pool; leaving the framework default.")
        return
    threads = settings.db_pool_size + settings.db_max_overflow + 2
    if threads < limiter.total_tokens:
        limiter.total_tokens = threads
    logger.info("request_threadpool threads=%d db_connections=%d",
                limiter.total_tokens, settings.db_pool_size + settings.db_max_overflow)


async def _log_database_latency() -> None:
    from app.core.database import engine
    from app.core.observability import measure_database_latency

    rtt = await asyncio.to_thread(measure_database_latency, engine)
    from app.core.observability import pool_status

    pool = pool_status(engine)
    if pool:
        # Connections one process can open. Total against Supabase's limit = instances x workers x this.
        workers = int(os.getenv("WEB_CONCURRENCY", "1") or 1)
        logger.info("database_pool size=%d max_overflow=%d per_process_max=%d workers=%d per_instance_max=%d",
                    pool["size"], pool["max_overflow"], pool["size"] + pool["max_overflow"], workers,
                    workers * (pool["size"] + pool["max_overflow"]))
    if rtt is None:
        logger.warning("database_latency unavailable (database not reachable at startup)")
    else:
        logger.log(logging.WARNING if rtt >= 50 else logging.INFO,
                   "database_latency round_trip_ms=%.0f%s", rtt,
                   " (high: the app and database are probably in different regions; each query costs at least this much)" if rtt >= 50 else "")


async def _run_setup_script(script: str) -> int:
    path = BASE / "scripts" / script
    logger.info("Running deployment setup: %s", script)
    process = await asyncio.create_subprocess_exec(
        sys.executable, str(path), cwd=str(BASE)
    )
    try:
        return await asyncio.wait_for(
            process.wait(), timeout=SETUP_SCRIPT_TIMEOUT_SECONDS
        )
    except asyncio.TimeoutError:
        logger.error(
            "Deployment setup timed out: %s exceeded %s seconds",
            script,
            SETUP_SCRIPT_TIMEOUT_SECONDS,
        )
        process.terminate()
        try:
            await asyncio.wait_for(process.wait(), timeout=5)
        except asyncio.TimeoutError:
            process.kill()
            await process.wait()
        return 3
    except asyncio.CancelledError:
        process.terminate()
        try:
            await asyncio.wait_for(process.wait(), timeout=5)
        except asyncio.TimeoutError:
            process.kill()
            await process.wait()
        raise


async def _run_deploy_setup():
    delay = SETUP_RETRY_INITIAL_SECONDS
    while True:
        try:
            transient_failure = False
            for script in ("preflight.py", "ensure_storage.py"):
                exit_code = await _run_setup_script(script)
                if exit_code == 0:
                    continue
                if exit_code == 3:
                    transient_failure = True
                    break
                logger.error(
                    "Deployment setup failed: %s exited with status %s",
                    script,
                    exit_code,
                )
                return

            if not transient_failure:
                app.state.bootstrap_ready = True
                logger.info("Deployment setup complete; application is ready.")
                return
            logger.warning(
                "Deployment setup encountered a temporary dependency failure; "
                "retrying in %s seconds.",
                delay,
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception(
                "Deployment setup attempt failed; application remains unavailable."
            )
            return

        await asyncio.sleep(delay)
        delay = min(delay * 2, SETUP_RETRY_MAX_SECONDS)

async def _washing_recount_once():
    """Recount every saved washing month once after a deploy that changes the cycle rule (recount_all_months)."""
    def _run():
        from app.core.database import SessionLocal
        from app.scheduled.washing_cycles import recount_all_months
        with SessionLocal() as db:
            return recount_all_months(db)

    while not app.state.bootstrap_ready:
        await asyncio.sleep(10)
    try:
        result = await asyncio.to_thread(_run)
        if not result.get("skipped"):
            logger.info("Washing cycles recounted for the current rule: %s", result)
    except Exception:  # never take the API down; the next start tries again (the marker is only set on success)
        logging.getLogger("solar91.washing").exception("Washing cycle recount failed")


async def _start_pm_daily_job_loop():
    """Hourly PM reminders and washing monthly-target notifications; opt in on one worker only."""
    def _once():
        from app.core.database import SessionLocal
        from app.pmplan.units import run_daily
        with SessionLocal() as db:
            result = run_daily(db)
            from app.scheduled.washing_cycles import check_missed_monthly_targets, check_washing_overdue, check_cycle_compliance_alerts
            result["washing_monthly_targets_notified"] = check_missed_monthly_targets(db)
            result["washing_cycle_compliance_alerts"] = check_cycle_compliance_alerts(db)
            result["washing_overdue_alerts"] = check_washing_overdue(db)
            # Checklist tracking reminders: overdue activities and the approval queue, keyed by
            # the day so the hourly tick cannot repeat them.
            from app.pmplan.tracking import check_pm_tracking_reminders
            result.update(check_pm_tracking_reminders(db))
            return result

    while True:
        if not app.state.bootstrap_ready:
            await asyncio.sleep(30)
            continue
        try:
            await asyncio.to_thread(_once)
        except Exception:  # the job must never take the API down
            logging.getLogger("solar91.pm").exception("Daily PM job failed")
        await asyncio.sleep(3600)


async def _start_photo_retention_daily_job():
    """Check hourly; a waking free-tier worker catches up on the next tick.

    Linked PM, Site Issue and Module Cleaning evidence expires on its fixed 30-day window.
    Full-resolution original cleanup remains separately controlled by the stored policy.
    """
    last_completed = None
    def _run():
        from app.core.database import SessionLocal
        from app.photos.retention import purge_expired_photo_evidence, purge_photo_originals, stored_policy
        if not settings.storage_configured:
            return None
        with SessionLocal() as db:
            expired = purge_expired_photo_evidence(db)
            policy = stored_policy(db)
            enabled = policy.get("automatic", os.getenv("PHOTO_RETENTION_DAILY_JOB", "0") == "1")
            originals = purge_photo_originals(db) if enabled is True else None
            return {"expired_evidence": expired, "expired_originals": originals}

    while True:
        if not app.state.bootstrap_ready:
            await asyncio.sleep(30)
            continue
        today = datetime.now(timezone.utc).date()
        if last_completed != today:
            try:
                result = await asyncio.to_thread(_run)
                if result is not None:
                    last_completed = today
                    logger.info("Daily photo retention complete: %s", result)
            except asyncio.CancelledError:
                raise
            except Exception:
                logging.getLogger("solar91.photos").exception("Daily photo retention failed")
        await asyncio.sleep(3600)

async def _start_generation_daily_job():
    """Pull SolarSmart daily generation once a day into plant_daily_generation.

    Same shape as the photo retention job above: check hourly, keep a per-IST-day marker so a
    waking free-tier worker catches up on the next tick instead of skipping the day. The day is
    taken in Asia/Kolkata because the API reports in IST and the job's window ends at IST
    yesterday.

    The work itself is bounded in app/generation/sync.py — one request per mapped plant, a
    per-run plant cap, per-site retries — and it returns ``{"skipped": "not_configured"}``
    without writing anything when SOLARSMART_API_KEY is absent, so a deployment with no key
    degrades to the tile's em-dash rather than failing.
    """
    last_completed = None
    def _run():
        from app.core.database import SessionLocal
        from app.generation.sync import sync_generation
        if not settings.generation_configured:
            return None
        with SessionLocal() as db:
            return sync_generation(db)

    while True:
        if not app.state.bootstrap_ready:
            await asyncio.sleep(30)
            continue
        from app.core.timeutil import business_today
        today = business_today()
        if last_completed != today:
            try:
                result = await asyncio.to_thread(_run)
                if result is not None:
                    if result.get("skipped") not in {"no_mapped_plants", "client_unavailable"}:
                        last_completed = today
                    if result.get("skipped") == "no_mapped_plants":
                        logger.warning("Daily generation sync skipped: %s", result)
                    else:
                        logger.info("Daily generation sync complete: %s", result)
            except asyncio.CancelledError:
                raise
            except Exception:  # the job must never take the API down
                logging.getLogger("solar91.generation").exception("Daily generation sync failed")
        await asyncio.sleep(3600)

STATIC=BASE/"frontend"/"static"; TEMPLATES=BASE/"frontend"/"templates"
# PrecompressedStaticFiles serves a .br/.gz sibling where the Docker build stage produced one, and
# behaves exactly like StaticFiles where it did not (local development, a plain checkout).
if STATIC.is_dir():
    app.mount("/static",PrecompressedStaticFiles(directory=STATIC),name="static")
# The portal design system (CSS/JS/images) is the application frontend; it is served from /assets.
PORTAL_ASSETS=BASE/"assets"
if PORTAL_ASSETS.is_dir():
    app.mount("/assets",PrecompressedStaticFiles(directory=PORTAL_ASSETS),name="portal-assets")
templates=Jinja2Templates(directory=TEMPLATES)

app.include_router(auth_router)
app.include_router(field_router)
app.include_router(plants_router)
app.include_router(photos_router)
app.include_router(issues_router)
app.include_router(calendar_router)
app.include_router(operations_router)
app.include_router(services_router)
app.include_router(imports_router)
app.include_router(notifications_router)
app.include_router(equipment_router)
app.include_router(audit_router)
app.include_router(scada_router)
app.include_router(scheduled_router)
app.include_router(pmplan_router)
app.include_router(portal_router)
app.include_router(categories_router)
app.include_router(users_router)
app.include_router(users_invites_router)
app.include_router(responsibility_handover_router)
app.include_router(movable_assets_router)
app.include_router(bom_router)
app.include_router(requirements_router)
app.include_router(requirements_catalogue_router)
app.include_router(inventory_router)
app.include_router(relocation_router)

@app.get("/",include_in_schema=False)
def index(request:Request):
    info = build_info(app.version, settings.app_env)
    html = templates.get_template("index.html").render(
        request=request,
        auth_provider="supabase",
        # Public by design: the browser needs both to start the Google sign-in flow.
        supabase_url=settings.supabase_url or "",
        supabase_anon_key=settings.supabase_anon_key,
        build_id=(info["commit_short"] or "local") + "." + info["frontend_bundle"],
        # Absolute origin for the canonical link and the share-preview tags. The configured public
        # URL wins; otherwise the origin actually being browsed, which is always right for a
        # preview. app_url()'s own fallback is deliberately not used here: it can return a
        # localhost origin, and a canonical pointing at localhost is worse than none.
        public_url=settings.app_public_url.rstrip("/") or str(request.base_url).rstrip("/"),
    )
    return HTMLResponse(version_static_urls(html))


# Solar91 is an authenticated operations portal, not a public site: every page behind / needs a
# sign-in, so there is nothing for a crawler to index and being listed only advertises the login.
# Served as a real route because the app answers every path itself (there is no static web root).
ROBOTS_TXT = """User-agent: *
Disallow: /
"""

@app.get("/robots.txt",include_in_schema=False)
def robots():
    return PlainTextResponse(ROBOTS_TXT,headers={"Cache-Control":"public, max-age=86400"})

@app.get("/portal",include_in_schema=False)
def standalone_portal():
    """The portal redesign is now the application itself. Keep old bookmarks working."""
    return RedirectResponse("/",status_code=308)

@app.get("/health",tags=["System"])
def health(): return {"status":"ok","app":settings.app_name,"environment":settings.app_env}

@app.get("/health/version",tags=["System"])
def version():
    """Which code is running: compare ``commit`` with GitHub and ``frontend_bundle`` with scripts/asset_version.py."""
    return build_info(app.version, settings.app_env)

@app.get("/api/ops/runtime",tags=["System"])
def ops_runtime(user: Annotated[User, Depends(get_current_user)]):
    """How close this worker is to its limits. **O&M Head only, never unauthenticated.**

    `/health` and `/health/ready` have to be reachable without a session so Render can call them,
    which is exactly why this is a separate route rather than more fields on those: queue depth and
    pool occupancy tell an outsider when the portal is under strain and how hard to push it.

    Counters only. No paths, no query strings, no user ids, no plant identifiers -- nothing here
    names a person or a record, so it cannot leak operational data even to the one role that can
    read it.
    """
    if not is_head(user):
        raise HTTPException(status_code=403, detail="Permission required: O&M Head")
    from app.core.database import engine as runtime_engine
    from app.core.observability import pool_status, runtime_counters

    guard = current_guard()
    snapshot = guard.snapshot() if guard is not None else None
    threads = None
    try:
        from anyio import to_thread
        limiter = to_thread.current_default_thread_limiter()
        threads = {"total": limiter.total_tokens, "borrowed": limiter.borrowed_tokens,
                   "statistics_available": True}
    except Exception:  # a different async backend, or no running loop
        threads = {"statistics_available": False}
    return {
        "admission": snapshot,
        "threadpool": threads,
        "db_pool": pool_status(runtime_engine),
        "counters": runtime_counters(),
        "slow_request_ms": settings.slow_request_ms,
    }

@app.get("/manifest.webmanifest",include_in_schema=False)
def manifest():
    return FileResponse(STATIC/"pwa"/"manifest.webmanifest",media_type="application/manifest+json",headers={"Cache-Control":"public, max-age=3600"})

@app.get("/sw.js",include_in_schema=False)
def service_worker():
    return FileResponse(STATIC/"pwa"/"sw.js",media_type="text/javascript",headers={"Cache-Control":"no-cache","Service-Worker-Allowed":"/"})

@app.get("/health/ready",tags=["System"])
def ready():
    """Confirms the database is reachable. Use this after deploying."""
    if not app.state.bootstrap_ready:
        return JSONResponse(status_code=503,content={"status":"initializing"})
    from app.core.database import engine
    try:
        with engine.connect() as conn:
            conn.execute(text("select 1"))
            schema_ok = sa_inspect(conn).has_table("users")
    except Exception:
        logger.exception("Readiness check failed")
        return JSONResponse(status_code=503,content={"status":"database_unreachable"})
    if not schema_ok:
        logger.error("Readiness check: the database is reachable but the Solar91 schema (users table) is missing; apply database/migrations.")
        return JSONResponse(status_code=503,content={"status":"schema_missing"})
    return {
        "status": "ready",
        "auth_provider": "supabase",
        "auth_configured": settings.auth_configured,
        "storage_configured": settings.storage_configured,
    }

@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, exc: RequestValidationError):
    route = request.scope.get("route")
    route_path = getattr(route, "path", "<unmatched>")
    logger.warning("Request validation failed on %s %s", request.method, route_path)
    details = [
        {key: error[key] for key in ("loc", "msg", "type") if key in error}
        for error in exc.errors()
    ]
    return JSONResponse(
        status_code=422,
        content=jsonable_encoder(
            {"error": "validation_error", "detail": details},
            custom_encoder={ValueError: str},
        ),
    )

_SCHEMA_MISSING_LOGGED={"at":0.0}

def _is_missing_core_table(message:str)->bool:
    """True when PostgreSQL/SQLite reports that a core Solar91 table does not exist (schema never applied)."""
    return any(f'relation "{name}" does not exist' in message or f"no such table: {name}" in message for name in ("users","plants","issues","om_tasks"))

# Columns whose absence means the consolidated Preventive Maintenance update has not been run;
# those have one file to point at, so they keep their own message.
_PM_PENDING_COLUMNS=("unit_no","cycle_id","units_per_day","pm_unit_config","pm_scope_config","planned_due_on","missed_days","rolled_count","total_units","cycle_day")

def _missing_schema_object(message:str)->str|None:
    """The table or column the database says is absent, or None when that is not the problem.

    Migrations here are applied by hand in Supabase, so code can reach production before its
    migration does. When that happens the operator needs to be told WHICH object is missing —
    naming it is the difference between a one-line fix and a hunt. Matching a fixed list of
    column names (as this once did) silently stops working for every migration added after it,
    which is exactly how a pending migration ends up reading as an unexplained outage."""
    if not ("does not exist" in message or "no such column" in message or "no such table" in message):
        return None
    import re
    match=re.search(r'no such (?:column|table):\s*"?([\w.]+)"?',message) or \
          re.search(r'(?:column|relation)\s+"?([\w.]+)"?\s+does not exist',message)
    return match.group(1) if match else None

@app.exception_handler(SQLAlchemyError)
async def database_error(request:Request,exc:SQLAlchemyError):
    if isinstance(exc, DBPoolTimeout):
        logger.warning("Database pool exhausted on %s", request.url.path)
        return JSONResponse(status_code=503, content={"detail":"The server is busy. Please retry shortly."}, headers={"Retry-After":"3"})
    text=str(getattr(exc,"orig",exc)).lower()
    if _is_missing_core_table(text):
        # One concise line per minute instead of a full traceback on every page refresh.
        import time
        now=time.monotonic()
        if now-_SCHEMA_MISSING_LOGGED["at"]>60:
            _SCHEMA_MISSING_LOGGED["at"]=now
            logger.error("Database schema missing on %s: %s. DATABASE_URL reaches a database without the Solar91 tables; apply database/migrations to that Supabase project.",request.url.path,text.splitlines()[0][:200])
        return JSONResponse(status_code=503,content={"error":"database_schema_missing","detail":"The Solar91 database tables were not found. An administrator must connect the portal to the correct Supabase project or apply the database migrations."})
    logger.exception("Database error on %s",request.url.path)
    missing=_missing_schema_object(text)
    if missing is not None:
        if any(k in text for k in _PM_PENDING_COLUMNS):
            return JSONResponse(status_code=503,content={"error":"database_migration_pending","detail":"The database is missing the latest Preventive Maintenance update. Run database/SUPABASE_RUN_THIS.sql in the Supabase SQL editor, then reload."})
        return JSONResponse(status_code=503,content={"error":"database_migration_pending","detail":f"The database is missing \"{missing}\", which a newer migration adds. Run the newest files in database/migrations in the Supabase SQL editor, then reload."})
    return JSONResponse(status_code=503,content={"error":"database_error","detail":"The database operation could not be completed."})

@app.exception_handler(Exception)
async def unexpected_error(request: Request, exc: Exception):
    logger.exception("Unhandled error on %s: %s", request.url.path, exc)
    return JSONResponse(status_code=500,content={"error":"internal_server_error","detail":"An unexpected server error occurred."})