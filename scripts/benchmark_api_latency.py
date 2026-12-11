"""Measure authenticated FastAPI reads on a fresh synthetic SQLite database only."""
from __future__ import annotations

import argparse
from contextlib import redirect_stdout
from collections import defaultdict
import io
import json
import logging
import os
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory
from time import perf_counter


def percentile(values: list[float], pct: int) -> float:
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, (len(ordered) * pct + 99) // 100 - 1))
    return round(ordered[index], 2)


def _metric(header: str, name: str) -> float | None:
    match = re.search(rf"(?:^|,\s*){re.escape(name)};dur=([0-9.]+)", header)
    return float(match.group(1)) if match else None


def seed_daily_washing(db, days: int = 90) -> int:
    """Realistic washing history: one report per plant per day for `days` days (synthetic, isolated SQLite only).

    The base fixture spreads a handful of reports over a year, which hides the cost of the washing overview's
    90-day window. Real plants report daily, each report naming the tables cleaned and carrying photo metadata.
    """
    from datetime import timedelta
    from uuid import uuid4
    from sqlalchemy import select
    from app.core.models import Plant, WashingDailyReport, WashingTable
    from app.core.timeutil import business_today

    today = business_today()
    added = 0
    for plant in db.scalars(select(Plant)):
        codes = [c for (c,) in db.execute(select(WashingTable.table_code).where(WashingTable.plant_id == plant.id))]
        if not codes:
            continue
        per_day = max(1, len(codes) // 10)
        for offset in range(days):
            day = today - timedelta(days=offset)
            cycle_no = 1 if day.day <= 10 else 2 if day.day <= 20 else 3
            start = (offset * per_day) % len(codes)
            db.add(WashingDailyReport(
                plant_id=plant.id, cycle_month=day.strftime("%Y-%m"), cycle_no=cycle_no, report_date=day,
                job_status="Done", tables_cleaned=per_day,
                cleaned_table_codes=(codes[start:] + codes[:start])[:per_day],
                remarks="Synthetic daily washing", evidence=[
                    {"id": str(uuid4()), "kind": kind, "file_name": f"{kind}.jpg", "content_type": "image/jpeg",
                     "storage_path": f"synthetic/{plant.site_code}/{day.isoformat()}-{kind}.jpg", "size": 182_000}
                    for kind in ("before", "after")],
                reported_by="Synthetic Washer", review_status="Pending" if offset < 2 else "Confirmed",
                cycle_completed=day.day in (10, 20, 28),
            ))
            added += 1
    db.commit()
    return added


def main() -> int:
    parser = argparse.ArgumentParser(description="Benchmark representative read APIs with isolated synthetic data.")
    parser.add_argument("--scale", type=int, choices=(1, 5, 10), required=True)
    parser.add_argument("--runs", type=int, default=20)
    parser.add_argument("--prefix", default="APILT")
    parser.add_argument("--set", choices=("portal", "legacy", "all"), default="portal",
                        help="portal = the endpoints the current portal calls (default); legacy = old bootstrap/state routes")
    parser.add_argument("--daily-washing", action="store_true",
                        help="add one washing report per plant per day for 90 days (realistic washing history)")
    args = parser.parse_args()
    if not 10 <= args.runs <= 200:
        parser.error("--runs must be between 10 and 200")
    if not args.prefix.replace("-", "").isalnum() or len(args.prefix) > 16:
        parser.error("--prefix must contain at most 16 letters, digits, or hyphens")

    # This harness does not accept a URL or a caller-provided database path.
    with TemporaryDirectory(prefix="solar91-api-bench-") as temp_dir:
        database = (Path(temp_dir) / "synthetic.sqlite3").resolve()
        os.environ["APP_ENV"] = "test"
        os.environ["DEBUG"] = "false"
        os.environ["PM_DAILY_JOB"] = "0"
        os.environ["DATABASE_URL"] = f"sqlite:///{database.as_posix()}"
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        sys.path.insert(0, str(Path(__file__).resolve().parent))

        from sqlalchemy import func, select
        from fastapi.testclient import TestClient
        from app.core.database import Base, SessionLocal, engine
        from app.core.models import Issue, OMTask, Plant, User, UserPlantAssignment
        from app.core.security import get_current_user
        from app.main import app as fastapi_app
        from generate_scale_fixture import seed_synthetic_data
        import app.core.models as _models  # noqa: F401

        logging.getLogger("httpx").setLevel(logging.WARNING)

        Base.metadata.create_all(engine)
        with SessionLocal() as db:
            with redirect_stdout(io.StringIO()):
                counts = seed_synthetic_data(db, args.scale, args.prefix)
            if args.daily_washing:
                counts["daily_washing_reports"] = seed_daily_washing(db)
            user = db.scalar(select(User).where(User.external_subject == f"{args.prefix}-assignee"))
            assert user is not None
            # Assignee scope is plant-based: give the benchmark user every seeded plant.
            db.add_all([
                UserPlantAssignment(user_id=user.id, plant_id=plant_id, assignment_role="Assignee")
                for plant_id in db.scalars(select(Plant.id))
            ])
            db.commit()
            user_id = user.id
            first_code = db.scalar(select(Plant.site_code).order_by(Plant.plant_name))
            first_plant_id = db.scalar(select(Plant.id).order_by(Plant.plant_name))

        def synthetic_user():
            with SessionLocal() as db:
                result = db.get(User, user_id)
                assert result is not None
                return result

        old_override = fastapi_app.dependency_overrides.get(get_current_user)
        fastapi_app.dependency_overrides[get_current_user] = synthetic_user
        from datetime import timedelta
        from app.core.timeutil import business_today
        today = business_today()
        month_start = today.replace(day=1)
        portal_paths = [
            # What the current portal requests: sign-in, Overview, Details, Health, PM/Washing calendars.
            ("auth_session", "/api/auth/session"),
            ("portal_plants", "/api/portal/plants"),
            ("portal_overview", "/api/portal/overview"),
            ("overview_range_month", f"/api/portal/overview/range?start_date={month_start}&end_date={today}"),
            ("overview_trend_30d", f"/api/portal/overview/trend?start_date={today - timedelta(days=29)}&end_date={today}"),
            ("portal_activity", "/api/portal/activity?limit=25"),
            ("plant_details", f"/api/portal/plants/{first_code}"),
            ("calendar_pm", f"/api/portal/calendar?kind=pm&month={today:%Y-%m}"),
            ("calendar_washing", f"/api/portal/calendar?kind=washing&month={today:%Y-%m}"),
            ("issues_health_page", "/api/issues?limit=200"),
            ("issues_plant_tab", f"/api/issues?limit=200&site_code={first_code}"),
            (
                "washing_board_summary",
                f"/api/scheduled/washing/overview?month={today:%Y-%m}&include_reports=false&summary=true",
            ),
            # what the plant tab's Module Cleaning page asks for (one plant, no report list)
            ("washing_plant_tab", f"/api/scheduled/washing/overview?month={today:%Y-%m}&plant_id={first_plant_id}&include_reports=false"),
            ("bom_list", "/api/bom?limit=200"),
            ("movable_assets", "/api/movable-assets"),
        ]
        legacy_paths = [
            ("bootstrap_full", "/api/bootstrap"),
            ("bootstrap_lite", "/api/bootstrap?lite=1"),
            ("state_collections_issues", "/api/state/collections?keys=issues"),
            # what 34-live-refresh.js fetches when the issue pulse changes (it used to fetch bootstrap_lite)
            ("live_refresh_issues", "/api/state/collections?keys=plants,events,issues"),
            ("field_overview", "/api/field/overview?limit=15"),
            ("issue_list", "/api/issues?limit=50"),
            ("issue_pulse", "/api/issues/pulse"),
            ("scheduled_tasks", "/api/scheduled/tasks"),
            ("washing_full_overview", "/api/scheduled/washing/overview"),
            ("plant_list", "/api/plants?limit=50"),
            ("photo_list", "/api/photos?limit=60"),
        ]
        paths = {"portal": portal_paths, "legacy": legacy_paths, "all": portal_paths + legacy_paths}[args.set]
        samples: dict[str, dict[str, list[float]]] = {
            name: defaultdict(list) for name, _ in paths
        }
        errors: dict[str, int] = {name: 0 for name, _ in paths}
        payload_bytes: dict[str, list[int]] = {name: [] for name, _ in paths}
        transfer_bytes: dict[str, list[int]] = {name: [] for name, _ in paths}
        status_codes: dict[str, set[int]] = {name: set() for name, _ in paths}
        try:
            with TestClient(fastapi_app) as client:
                for _, path in paths:
                    warm = client.get(path, headers={"Accept-Encoding": "gzip"})
                    if warm.status_code != 200:
                        raise RuntimeError(f"warm-up {path} returned HTTP {warm.status_code}: {warm.text[:200]}")
                for _ in range(args.runs):
                    for name, path in paths:
                        started = perf_counter()
                        response = client.get(path, headers={"Accept-Encoding": "gzip"})
                        wall_ms = (perf_counter() - started) * 1000
                        status_codes[name].add(response.status_code)
                        if response.status_code != 200:
                            errors[name] += 1
                            continue
                        payload_bytes[name].append(len(response.content))
                        # httpx decodes gzip for us; Content-Length is what actually crossed the network
                        transfer_bytes[name].append(int(response.headers.get("content-length") or len(response.content)))
                        timing = response.headers.get("server-timing", "")
                        samples[name]["wall_ms"].append(wall_ms)
                        for metric in ("total", "app", "db"):
                            value = _metric(timing, metric)
                            if value is not None:
                                samples[name][metric + "_ms"].append(value)
                        queries = re.search(r'desc="(\d+) queries"', timing)
                        if queries:
                            samples[name]["db_queries"].append(float(queries.group(1)))

            with SessionLocal() as db:
                row_counts = {
                    "plants": int(db.scalar(select(func.count()).select_from(Plant)) or 0),
                    "issues": int(db.scalar(select(func.count()).select_from(Issue)) or 0),
                    "pm_tasks": int(db.scalar(select(func.count()).select_from(OMTask)) or 0),
                    **counts,
                }
            results = {}
            for name, _ in paths:
                fields = {}
                for metric, values in samples[name].items():
                    fields[metric] = {
                        "p50": percentile(values, 50),
                        "p95": percentile(values, 95),
                    }
                fields["decoded_payload_bytes_p50"] = percentile(payload_bytes[name], 50) if payload_bytes[name] else None
                fields["transfer_bytes_p50"] = percentile(transfer_bytes[name], 50) if transfer_bytes[name] else None
                fields["status_codes"] = sorted(status_codes[name])
                fields["errors"] = errors[name]
                fields["samples"] = len(samples[name].get("wall_ms", []))
                results[name] = fields
            print(json.dumps({
                "environment": "local FastAPI TestClient + isolated SQLite; synthetic only",
                "scale": args.scale,
                "endpoint_set": args.set,
                "daily_washing": args.daily_washing,
                "runs_per_endpoint": args.runs,
                "row_counts": row_counts,
                "results": results,
                "limitations": "One local process, warmed reads, no external network, PostgreSQL/Supabase, storage, browser render, or concurrent users. TestClient wall time is not production latency.",
            }, indent=2))
        finally:
            if old_override is None:
                fastapi_app.dependency_overrides.pop(get_current_user, None)
            else:
                fastapi_app.dependency_overrides[get_current_user] = old_override
            engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
