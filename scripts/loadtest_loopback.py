"""Closed-loop concurrency ramp against a throwaway local server. Loopback only, synthetic only.

This is deliberately NOT part of `loadtests/`. That harness targets an approved HTTPS staging
host and its guards (loadtests/safety.py) make a local target impossible by design; those guards
stay exactly as they are. This script is the other half: it can ONLY talk to 127.0.0.1, on a port
it picks itself, serving a synthetic SQLite fixture it is given. There is no host argument, no URL
argument and no way to supply credentials, so it cannot be aimed at a deployed environment.

What it measures: per-stage p50/p95/p99 wall time, error rate, 503s, X-Solar91-Overload responses,
throughput, and the server worker's RSS. What it cannot measure: PostgreSQL/Supabase round trips,
Render's CPU share, TLS, the public network, or browser render. See
docs/PERFORMANCE_BASELINE_2026-12.md for which numbers are load-bearing and which are upper bounds.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
import time

HOST = "127.0.0.1"  # not configurable, on purpose


# --------------------------------------------------------------------------- server side

def serve(db_path: str, port: int, ip_per_minute: int) -> int:
    """Run one uvicorn worker with authentication overridden by a synthetic fixture user."""
    os.environ["APP_ENV"] = "test"
    os.environ["DEBUG"] = "false"
    os.environ["DATABASE_URL"] = f"sqlite:///{Path(db_path).as_posix()}"
    # A loopback ramp shares one peer address, so the per-IP bucket would stand in for 50 separate
    # users' addresses and limit the run to its own ceiling instead of the server's. Raise the per-IP
    # ceiling only; the global ceiling and api_max_active stay at their configured values.
    os.environ["API_IP_PER_MINUTE"] = str(ip_per_minute)
    os.environ["API_IP_BURST"] = str(ip_per_minute)
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

    # The repository carries a .env. Explicit environment beats a dotenv file in pydantic-settings,
    # but nothing here relies on that precedence: check the resolved setting before any engine can be
    # built, and refuse to serve anything that is not the synthetic fixture this process was handed.
    from app.core.config import get_settings
    expected = f"sqlite:///{Path(db_path).as_posix()}"
    if get_settings().database_url != expected:
        raise SystemExit("refusing to serve: resolved database_url is not the synthetic fixture")

    from sqlalchemy import select
    import uvicorn
    from app.core.database import SessionLocal
    from app.core.models import Plant, User, UserPlantAssignment
    from app.core.security import get_current_user
    from app.main import app as fastapi_app

    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.role == "Assignee").order_by(User.email))
        if user is None:
            raise SystemExit("fixture has no Assignee user")
        have = set(db.scalars(select(UserPlantAssignment.plant_id).where(UserPlantAssignment.user_id == user.id)))
        missing = [p for p in db.scalars(select(Plant.id)) if p not in have]
        if missing:
            db.add_all([UserPlantAssignment(user_id=user.id, plant_id=p, assignment_role="Assignee")
                        for p in missing])
            db.commit()
        user_id = user.id

    def synthetic_user():
        with SessionLocal() as session:
            result = session.get(User, user_id)
            assert result is not None
            return result

    fastapi_app.dependency_overrides[get_current_user] = synthetic_user
    uvicorn.run(fastapi_app, host=HOST, port=port, log_level="warning", access_log=False, workers=1)
    return 0


# --------------------------------------------------------------------------- client side

def mix(site_code: str, plant_id: str, month: str, month_start: str, today: str, trend_start: str):
    """One virtual user's loop: the Dashboard burst, then the pages people open next."""
    dashboard = [
        "/api/portal/overview",
        f"/api/portal/overview/range?start_date={month_start}&end_date={today}",
        f"/api/portal/overview/trend?start_date={trend_start}&end_date={today}",
        "/api/portal/generation",
        "/api/portal/plants",
        "/api/pm-plan/unit-config",
        "/api/pm-plan/unit-config",
        "/api/issues/equipment-summary",
    ]
    return [
        ("dashboard_open", dashboard, 3.0),
        ("issues_page", ["/api/issues?limit=200"], 2.0),
        ("washing_board", [f"/api/scheduled/washing/overview?month={month}&include_reports=false&summary=true"], 2.0),
        ("pm_calendar", [f"/api/portal/calendar?kind=pm&month={month}"], 2.0),
        ("plant_tab", [f"/api/portal/plants/{site_code}", f"/api/issues?limit=200&site_code={site_code}"], 3.0),
    ]


async def one_user(client, steps, base, deadline, out, think: float, request_timeout: float,
                   stagger: float):
    import httpx
    # Real users do not open the Dashboard on the same tick. Without this every virtual user bursts
    # in lockstep, and the run measures a synchronised spike rather than a concurrency level.
    await asyncio.sleep(stagger)
    step = 0
    while time.monotonic() < deadline:
        name, paths, pause = steps[step % len(steps)]
        step += 1

        async def fire(path):
            start = time.monotonic()
            try:
                response = await client.get(base + path, headers={"Accept-Encoding": "gzip"},
                                            timeout=request_timeout)
                elapsed = (time.monotonic() - start) * 1000
                out.append((name, path, response.status_code, elapsed,
                            response.headers.get("X-Solar91-Overload") == "1", len(response.content)))
            except Exception as exc:  # a timeout or a dropped connection: the user got nothing
                out.append((name, path, 0, (time.monotonic() - start) * 1000, False, 0))
                out.append(("_error", type(exc).__name__, 0, 0.0, False, 0))

        await asyncio.gather(*(fire(p) for p in paths))
        await asyncio.sleep(pause * think)


async def run_stage(base, users: int, seconds: float, steps, think: float, request_timeout: float):
    import httpx
    out: list[tuple] = []
    # The client must never be the bottleneck: one virtual user can have a whole Dashboard burst in
    # flight at once, so allow well over that. A client-side PoolTimeout measures httpx, not Solar91.
    burst = max(len(paths) for _name, paths, _pause in steps)
    ceiling = max(256, users * (burst + 2))
    limits = httpx.Limits(max_connections=ceiling, max_keepalive_connections=ceiling)
    async with httpx.AsyncClient(timeout=request_timeout, limits=limits) as client:
        cycle = sum(pause for _name, _paths, pause in steps) * think or 1.0
        deadline = time.monotonic() + seconds + cycle
        started = time.monotonic()
        await asyncio.gather(*(one_user(client, steps, base, deadline, out, think, request_timeout,
                                        cycle * index / max(1, users))
                               for index, _ in enumerate(range(users))))
        wall = time.monotonic() - started
    return out, wall


def percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    k = (len(ordered) - 1) * pct / 100
    low, high = int(k), min(int(k) + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (k - low)


class RssSampler(threading.Thread):
    def __init__(self, pid: int):
        super().__init__(daemon=True)
        import psutil
        self.proc = psutil.Process(pid)
        self.samples: list[float] = []
        self.stop_flag = threading.Event()

    def run(self):
        while not self.stop_flag.is_set():
            try:
                self.samples.append(self.proc.memory_info().rss / (1024 * 1024))
            except Exception:
                return
            self.stop_flag.wait(0.25)


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind((HOST, 0))
        return probe.getsockname()[1]


def main() -> int:
    parser = argparse.ArgumentParser(description="Loopback-only concurrency ramp (synthetic fixture).")
    parser.add_argument("--serve", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--port", type=int, default=0, help=argparse.SUPPRESS)
    parser.add_argument("--db", required=True, help="Synthetic .sqlite3 fixture under the OS temp directory")
    parser.add_argument("--stages", default="5,10,20,30,50")
    parser.add_argument("--seconds", type=float, default=30.0, help="Load seconds per stage")
    parser.add_argument("--think", type=float, default=1.0, help="Multiplier on the mix's think times")
    parser.add_argument("--request-timeout", type=float, default=20.0,
                        help="Per-request ceiling; a request past this counts as a failure, as a user would treat it")
    parser.add_argument("--ip-per-minute", type=int, default=100000)
    parser.add_argument("--pin-cpu", type=int, default=None,
                        help="Pin the server to one logical CPU, to model a single-vCPU box")
    parser.add_argument("--json", type=Path, help="Write the full result here")
    args = parser.parse_args()

    db = Path(args.db).resolve()
    temp_root = Path(tempfile.gettempdir()).resolve()
    if not db.is_file() or db.suffix.lower() != ".sqlite3" or not db.is_relative_to(temp_root):
        parser.error("--db must be an existing .sqlite3 fixture inside the system temporary directory")

    if args.serve:
        return serve(str(db), args.port, args.ip_per_minute)

    import httpx
    import psutil
    from datetime import date, timedelta

    port = free_port()
    base = f"http://{HOST}:{port}"
    child = subprocess.Popen(
        [sys.executable, "-u", str(Path(__file__).resolve()), "--serve", "--db", str(db),
         "--port", str(port), "--ip-per-minute", str(args.ip_per_minute)],
        cwd=str(Path(__file__).resolve().parents[1]),
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    )
    print(f"server pid {child.pid} on {base}", flush=True)
    result: dict = {"server_pid": child.pid, "database": str(db), "stages": []}
    try:
        worker = psutil.Process(child.pid)
        for _ in range(240):
            if child.poll() is not None:
                print(child.stdout.read())
                raise SystemExit("server exited during boot")
            try:
                if httpx.get(base + "/health", timeout=2.0).status_code < 500:
                    break
            except Exception:
                time.sleep(0.5)
        else:
            raise SystemExit("server never became ready")

        if args.pin_cpu is not None:
            worker.cpu_affinity([args.pin_cpu])
            result["pinned_cpu"] = args.pin_cpu
            # Keep this driver off the server's core, or the load generator and the thing it is
            # measuring share one CPU and the result is about the harness.
            others = [cpu for cpu in range(psutil.cpu_count() or 1) if cpu != args.pin_cpu]
            if others:
                psutil.Process().cpu_affinity(others)
                result["driver_cpu_affinity"] = others
        result["cpu_affinity"] = worker.cpu_affinity()

        today = date.today()
        month_start = today.replace(day=1)
        with httpx.Client(timeout=120.0) as probe:
            plants = probe.get(base + "/api/portal/plants").json()
            rows = plants if isinstance(plants, list) else plants.get("plants") or plants.get("rows") or []
            site_code = rows[0].get("site_code") or rows[0].get("siteCode") or rows[0].get("code")
            plant_id = rows[0].get("id")
            steps = mix(site_code, plant_id, f"{today:%Y-%m}", str(month_start), str(today),
                        str(today - timedelta(days=29)))
            # Preflight: a 4xx would otherwise be measured as a fast "success".
            preflight = {}
            for name, paths, _ in steps:
                for path in paths:
                    preflight[path] = probe.get(base + path).status_code
            result["preflight"] = preflight
            bad = {p: s for p, s in preflight.items() if s != 200}
            if bad:
                raise SystemExit(f"preflight returned non-200: {bad}")
            time.sleep(2.0)

        result["rss_at_rest_mb"] = round(worker.memory_info().rss / (1024 * 1024), 1)
        print(f"RSS at rest: {result['rss_at_rest_mb']} MB", flush=True)

        for users in [int(s) for s in args.stages.split(",") if s.strip()]:
            sampler = RssSampler(child.pid)
            sampler.start()
            records, wall = asyncio.run(run_stage(base, users, args.seconds, steps, args.think,
                                                  args.request_timeout))
            sampler.stop_flag.set()
            sampler.join(timeout=2)

            requests = [r for r in records if r[0] != "_error"]
            latencies = [r[3] for r in requests if r[2] == 200]
            codes: dict[str, int] = {}
            for r in requests:
                codes[str(r[2])] = codes.get(str(r[2]), 0) + 1
            failures: dict[str, int] = {}
            for r in records:
                if r[0] == "_error":
                    failures[r[1]] = failures.get(r[1], 0) + 1
            per_step: dict[str, float] = {}
            for name in {r[0] for r in requests}:
                ok = [r[3] for r in requests if r[0] == name and r[2] == 200]
                per_step[name] = round(percentile(ok, 95), 1)
            stage = {
                "users": users,
                "load_seconds": round(wall, 1),
                "requests": len(requests),
                "rps": round(len(requests) / wall, 1),
                "ok": len(latencies),
                "status_codes": codes,
                "error_rate_pct": round(100 * (len(requests) - len(latencies)) / max(1, len(requests)), 2),
                "overload_header": sum(1 for r in requests if r[4]),
                "p50_ms": round(percentile(latencies, 50), 1),
                "p95_ms": round(percentile(latencies, 95), 1),
                "p99_ms": round(percentile(latencies, 99), 1),
                "max_ms": round(max(latencies), 1) if latencies else 0.0,
                "p95_by_step_ms": per_step,
                "rss_peak_mb": round(max(sampler.samples), 1) if sampler.samples else None,
                "transport_errors": sum(1 for r in records if r[0] == "_error"),
                "transport_error_kinds": failures,
                # Which URL the person was waiting on when it gave out. Without this a 26% error
                # rate is just a number: it does not say whether the whole portal slowed down or
                # one endpoint stalled and took the others' slots with it.
                "failing_paths": sorted(
                    ((path, sum(1 for r in requests if r[2] == 0 and r[1] == path))
                     for path in {r[1] for r in requests if r[2] == 0}),
                    key=lambda item: -item[1])[:10],
                "slowest_ok_paths": sorted(
                    ((path, round(percentile([r[3] for r in requests if r[2] == 200 and r[1] == path], 95), 1))
                     for path in {r[1] for r in requests if r[2] == 200}),
                    key=lambda item: -item[1])[:6],
            }
            result["stages"].append(stage)
            print(json.dumps(stage), flush=True)
            time.sleep(3.0)  # let the queue drain before the next stage
    finally:
        child.terminate()
        try:
            child.wait(timeout=10)
        except subprocess.TimeoutExpired:
            child.kill()

    if args.json:
        args.json.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in result.items() if k != "stages"}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
