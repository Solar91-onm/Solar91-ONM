"""Where a read endpoint's CPU actually goes: SQL, encoding, JSON dump, gzip, or our own code.

The portal runs on 0.5 vCPU. `Server-Timing` already splits total/db, but the residual ("app")
is one number covering row building, `jsonable_encoder`, `json.dumps` and gzip together -- and
you cannot choose between orjson, fewer rows and a smaller payload without knowing which of those
it is. This runs cProfile over warmed requests and attributes cumulative time to each.

Isolated and synthetic only: it builds its own SQLite fixture under the OS temp directory, the
same one scripts/generate_scale_fixture.py makes, and accepts no database URL or target host.
Local CPU shares are NOT Render latency -- on Render the docs measure 265-315 ms per SQL round
trip, which this cannot see at all.

    python scripts/profile_read_endpoints.py --scale 10 --runs 12
"""
from __future__ import annotations

import argparse
import cProfile
import json
import os
import pstats
import sys
import tempfile
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

# Attribution buckets. Each is (label, predicate over cProfile's (filename, function)).
#
# Two traps this avoids:
#   * SQLAlchemy's `_execute_context` CALLS `do_execute`, so counting both cumulative times
#     double-counts and can push a share past 100% (it reported 104% before this was fixed).
#     Only the outer frame is counted.
#   * gzip is a C method. Starlette compresses through gzip.GzipFile.write -> zlib, which
#     cProfile files under "~" as "<method 'compress' of 'zlib.Compress' objects>", so matching
#     on a module path alone silently reports 0.
def _is(fragment: str, func: str):
    frag = fragment.replace("\\", "/").lower()
    return lambda filename, name: frag in filename and name == func


def _builtin(needle: str):
    key = needle.lower()
    return lambda filename, name: key in name.lower()


BUCKETS: list[tuple[str, object]] = [
    # The outer SQLAlchemy execution frame only: driver time plus result processing.
    ("sql_execute", _is("sqlalchemy", "_execute_context")),
    ("jsonable_encoder", _is("fastapi/encoders", "jsonable_encoder")),
    ("json_dumps", _is("json/encoder", "encode")),
    ("orjson_dumps", _is("orjson", "dumps")),
    ("gzip_compress", _builtin("of 'zlib.Compress' objects")),
    ("pydantic_serialize", _builtin("pydantic_core._pydantic_core.to_json")),
]


def bucket_totals(stats: pstats.Stats) -> dict[str, float]:
    """Cumulative seconds per bucket. First matching bucket wins, so nothing is counted twice."""
    out = {label: 0.0 for label, _ in BUCKETS}
    for (filename, _line, func), (_cc, _nc, _tt, ct, _callers) in stats.stats.items():
        normalized = filename.replace("\\", "/").lower()
        for label, matches in BUCKETS:
            if matches(normalized, func):
                out[label] += ct
                break
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scale", type=int, default=10, choices=(1, 5, 10))
    parser.add_argument("--runs", type=int, default=12)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    workdir = Path(tempfile.mkdtemp(prefix="solar91-profile-"))
    database = workdir / f"profile-{args.scale}x-{uuid4().hex[:8]}.sqlite3"
    os.environ["DATABASE_URL"] = f"sqlite:///{database.as_posix()}"
    os.environ.setdefault("APP_ENV", "test")
    os.environ.setdefault("DEBUG", "false")

    from fastapi.testclient import TestClient

    from app.core.database import Base, SessionLocal, engine
    from app.core.models import Plant, User
    from app.core.security import get_current_user
    from app.core.timeutil import business_today
    from app.main import app as fastapi_app
    from generate_scale_fixture import seed_synthetic_data

    Base.metadata.create_all(engine)
    with SessionLocal() as db:
        seed_synthetic_data(db, args.scale)
        head = User(auth_provider="profile", external_subject=f"profile-{uuid4().hex[:8]}",
                    email=f"profile-{uuid4().hex[:6]}@example.com", display_name="Profile Head",
                    role="O&M Head", is_active=True)
        db.add(head)
        db.commit()
        head_id = head.id
        plant = db.query(Plant).order_by(Plant.site_code).first()
        site_code = plant.site_code

    def current():
        with SessionLocal() as db:
            return db.get(User, head_id)

    fastapi_app.dependency_overrides[get_current_user] = current
    today = business_today()
    month_start = today.replace(day=1)
    targets = [
        ("overview_range_month", f"/api/portal/overview/range?start_date={month_start}&end_date={today}"),
        ("portal_overview", "/api/portal/overview"),
        ("washing_board_summary", f"/api/scheduled/washing/overview?month={today:%Y-%m}&include_reports=false&summary=true"),
        ("calendar_pm", f"/api/portal/calendar?kind=pm&month={today:%Y-%m}"),
        ("issues_health_page", "/api/issues?limit=200"),
    ]

    report: dict[str, object] = {
        "environment": "local FastAPI TestClient + isolated synthetic SQLite; no network, no PostgreSQL",
        "scale": args.scale,
        "runs_per_endpoint": args.runs,
        "endpoints": {},
    }
    with TestClient(fastapi_app) as client:
        for name, path in targets:
            for _ in range(3):  # warm: imports, lazy mappers, first-touch caches
                client.get(path)
            profiler = cProfile.Profile()
            profiler.enable()
            for _ in range(args.runs):
                response = client.get(path)
            profiler.disable()
            stats = pstats.Stats(profiler)
            wall = stats.total_tt
            buckets = bucket_totals(stats)
            accounted = sum(buckets.values())
            per_run = {k: round(v / args.runs * 1000, 2) for k, v in buckets.items()}
            report["endpoints"][name] = {
                "status": response.status_code,
                "payload_bytes": len(response.content),
                "profiled_wall_ms_per_run": round(wall / args.runs * 1000, 2),
                "ms_per_run": per_run,
                "other_ms_per_run": round((wall - accounted) / args.runs * 1000, 2),
                # A negative residual would mean two buckets counted the same frames; say so
                # instead of printing a number that quietly cannot be true.
                "attribution_warning": ("buckets exceed measured wall time -- nested frames are "
                                        "being double counted") if accounted > wall * 1.01 else None,
                "pct_of_wall": {k: round(v / wall * 100, 1) if wall else 0.0
                                for k, v in buckets.items()},
            }

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(f"Per-request CPU attribution, {args.scale}x fixture, {args.runs} runs each.")
        print("cProfile adds overhead, so read the SHARES, not the absolute times.\n")
        labels = [label for label, _ in BUCKETS]
        print(f"{'endpoint':24}{'wall ms':>9}" + "".join(f"{l[:11]:>12}" for l in labels) + f"{'other':>9}")
        for name, row in report["endpoints"].items():
            line = f"{name:24}{row['profiled_wall_ms_per_run']:>9.1f}"
            line += "".join(f"{row['ms_per_run'][l]:>12.1f}" for l in labels)
            print(line + f"{row['other_ms_per_run']:>9.1f}")
        print("\nShare of profiled wall time (%):")
        for name, row in report["endpoints"].items():
            parts = ", ".join(f"{l}={row['pct_of_wall'][l]}%" for l in labels if row["pct_of_wall"][l] >= 0.5)
            print(f"  {name:24} {parts or 'nothing above 0.5%'}")
    print(f"\nFixture: {database}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
