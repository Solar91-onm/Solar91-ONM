"""Create a synthetic 1x/5x/10x SQLite fixture in the system temp directory only.

This is a local query/data-volume fixture, not a production seeder and not a substitute
for exercising the authenticated API against a staging deployment.
"""
from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sys
import tempfile
from uuid import uuid4


BASE_PROFILE = {
    "plants": 5,
    "issues_per_plant": 20,
    "pm_tasks_per_plant": 15,
    "washing_tables_per_plant": 10,
    "washing_reports_per_plant": 8,
    "handovers_per_plant": 1,
    "items_per_handover": 3,
}


def seed_synthetic_data(db, scale: int, prefix: str = "LT") -> dict[str, int]:
    """Add a deterministic distribution (apart from IDs) to an empty test database."""
    if scale not in {1, 5, 10}:
        raise ValueError("scale must be 1, 5, or 10")

    from app.core.models import (
        Handover, HandoverItem, Issue, OMTask, Plant, PMUnitConfig, User,
        WashingConfig, WashingDailyReport, WashingHistory, WashingTable,
    )
    # The real cycle count, so the fixture cannot invent a cycle the portal has no concept of.
    from app.scheduled.washing_cycles import MONTHLY_CYCLE_TARGET

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    today = date.today()
    user = User(
        auth_provider="synthetic",
        external_subject=f"{prefix}-assignee",
        email=f"{prefix.lower()}-assignee@example.invalid",
        display_name="Synthetic Assignee",
        role="Assignee",
        is_active=True,
    )
    db.add(user)
    db.flush()
    counts = {key: 0 for key in (
        "plants", "issues", "pm_tasks", "washing_tables",
        "washing_history", "washing_reports", "handovers", "handover_items",
    )}

    for plant_no in range(1, BASE_PROFILE["plants"] * scale + 1):
        plant = Plant(
            site_code=f"{prefix}{plant_no:05d}",
            plant_name=f"Synthetic Plant {plant_no:05d}",
            status="active",
            source="synthetic-load-fixture",
        )
        db.add(plant)
        db.flush()
        counts["plants"] += 1
        db.add(WashingConfig(plant_id=plant.id, team=[user.display_name], assigned_user_id=user.id))
        # /api/pm-plan/unit-config feeds the Health panel's "x of y running" denominators. Without
        # a row per equipment type the panel has nothing to divide by and renders blank.
        for equipment_type, total, per_day, maker in (
            ("Inverter", 40, 4, "Sungrow"), ("String", 600, 60, "Trina"), ("Transformer", 4, 1, "ABB"),
        ):
            db.add(PMUnitConfig(plant_id=plant.id, equipment_type=equipment_type, total_units=total,
                                units_per_day=per_day, maker=maker, updated_by=user.id))
        issues = []
        for n in range(BASE_PROFILE["issues_per_plant"] * scale):
            # vertical / serial_no / equipment_running were missing, so every issue came out with
            # vertical=None. The Inverter and String Health panels filter on exactly that, so a
            # "10x" fixture answered their reads with an empty list and made them look instant.
            # A measurement taken against that fixture is a measurement of nothing.
            vertical = ("Inverter", "String", "Transformer")[n % 3]
            issues.append(Issue(
                ticket_no=f"{prefix}-{plant_no:05d}-ISS-{n:06d}",
                plant_id=plant.id,
                description=f"Synthetic inverter observation {n % 7}",
                severity=("Critical", "High", "Medium", "Low")[n % 4],
                status=("Open", "Assigned", "In Progress", "Resolved")[n % 4],
                occurred_at=now - timedelta(days=n % 730),
                assigned_to=user.id,
                assignee_text=user.display_name,
                created_by=user.id,
                vertical=vertical,
                subcategory=("Overheating", "No output", "Communication", "Physical damage")[n % 4],
                serial_no=f"{vertical[:3].upper()}-{plant_no:05d}-{n % 40:03d}",
                supplier_maker=("Sungrow", "SMA", "Huawei", "Delta")[n % 4],
                unit_count=1 + (n % 3),
                # An inverter can run with a fault; the Health table's "down" split depends on it.
                equipment_running=(n % 5 != 0),
            ))
        db.add_all(issues)
        counts["issues"] += len(issues)

        tasks = [
            OMTask(
                work_order_no=f"{prefix}-{plant_no:05d}-PM-{n:06d}",
                plant_id=plant.id,
                task_name=f"Synthetic preventive check {n % 5}",
                task_type="Inverter",
                due_on=today + timedelta(days=(n % 31) - 15),
                assignee_text=user.display_name,
                assignee_user_id=user.id,
                status=("Pending", "In Progress", "Completed")[n % 3],
                completion={"date": today.isoformat()} if n % 3 == 2 else None,
                evidence=[],
                log=[],
            )
            for n in range(BASE_PROFILE["pm_tasks_per_plant"] * scale)
        ]
        db.add_all(tasks)
        counts["pm_tasks"] += len(tasks)

        tables = [
            WashingTable(
                legacy_id=f"{prefix}-{plant_no:05d}-WT-{n:05d}",
                plant_id=plant.id,
                inverter_no=(n // 5) + 1,
                table_code=f"T-{n + 1:05d}",
                next_due_on=today + timedelta(days=n % 14),
                legacy_payload={"synthetic_fixture": True},
            )
            for n in range(BASE_PROFILE["washing_tables_per_plant"] * scale)
        ]
        db.add_all(tables)
        db.flush()
        counts["washing_tables"] += len(tables)
        histories = [
            WashingHistory(
                washing_table_id=table.id,
                event_type="washed",
                event_date=today - timedelta(days=index % 60),
                actor=user.display_name,
                payload={"synthetic_fixture": True},
            )
            for index, table in enumerate(tables)
        ]
        db.add_all(histories)
        counts["washing_history"] += len(histories)

        for n in range(BASE_PROFILE["washing_reports_per_plant"] * scale):
            db.add(WashingDailyReport(
                plant_id=plant.id,
                cycle_month=(today - timedelta(days=30 * (n % 12))).strftime("%Y-%m"),
                # 1..MONTHLY_CYCLE_TARGET, the same range the washing writer produces; the
                # old (n // 12) + 1 climbed past it and generated months no plant can have.
                cycle_no=(n % MONTHLY_CYCLE_TARGET) + 1,
                report_date=today - timedelta(days=n % 365),
                job_status=("Completed", "Partial", "Exception")[n % 3],
                tables_cleaned=n % (len(tables) + 1),
                cleaned_table_codes=[tables[n % len(tables)].table_code] if n % 2 == 0 else [],
                remarks="Synthetic scale fixture",
                evidence=[{
                    "id": str(uuid4()),
                    "file_name": "synthetic-evidence-metadata.png",
                    "content_type": "image/png",
                    "storage_path": f"synthetic-fixture/{prefix}/{plant_no}/{n}.png",
                    "synthetic_metadata_only": True,
                }] if n % 2 == 0 else [],
                reported_by_id=user.id,
                reported_by=user.display_name,
                review_status=("Pending", "Approved", "Rejected")[n % 3],
                reviewed_by_id=user.id if n % 3 else None,
                reviewed_by=user.display_name if n % 3 else None,
                reviewed_at=now if n % 3 else None,
                cycle_completed=n % 3 == 1,
            ))
            counts["washing_reports"] += 1

        for n in range(BASE_PROFILE["handovers_per_plant"] * scale):
            handover = Handover(
                legacy_id=f"{prefix}-{plant_no:05d}-HO-{n:04d}",
                handover_no=f"{prefix}-HOV-{plant_no:05d}-{n:04d}",
                plant_id=plant.id,
                project_name=f"Synthetic handover {plant_no}-{n}",
                status=("in_progress", "active_om", "pending_checklist")[n % 3],
                log=[],
                legacy_payload={"synthetic_fixture": True},
            )
            db.add(handover)
            db.flush()
            for item_no in range(BASE_PROFILE["items_per_handover"]):
                db.add(HandoverItem(
                    handover_id=handover.id,
                    legacy_id=f"{prefix}-{plant_no:05d}-{n:04d}-ITEM-{item_no:02d}",
                    title=f"Synthetic checklist item {item_no}",
                    status=("not_started", "submitted", "completed")[item_no % 3],
                    assignee_text=user.display_name,
                    evidence=[{"synthetic_metadata_only": True}] if item_no == 2 else [],
                ))
                counts["handover_items"] += 1
            counts["handovers"] += 1

        db.commit()
        if plant_no % 25 == 0:
            print(f"Seeded {plant_no} / {BASE_PROFILE['plants'] * scale} synthetic plants")

    db.commit()
    return counts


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
    parser = argparse.ArgumentParser(description="Build an isolated synthetic SQLite scale fixture.")
    parser.add_argument("--scale", type=int, choices=(1, 5, 10), required=True)
    parser.add_argument("--output", type=Path, help="New .sqlite3 file under the OS temp directory")
    parser.add_argument("--prefix", default="LT", help="Short synthetic ID prefix (letters/digits/hyphens)")
    parser.add_argument("--daily-washing", action="store_true",
                        help="Also seed 90 days of daily washing reports per plant")
    args = parser.parse_args()
    if not args.prefix.replace("-", "").isalnum() or len(args.prefix) > 16:
        parser.error("--prefix must contain at most 16 letters, digits, or hyphens")

    temp_root = Path(tempfile.gettempdir()).resolve()
    output = args.output or (temp_root / f"solar91-scale-{args.scale}x-{uuid4().hex[:8]}.sqlite3")
    output = output.resolve()
    if output.suffix.lower() != ".sqlite3" or not output.is_relative_to(temp_root):
        parser.error("--output must be a .sqlite3 file within the system temporary directory")
    if output.exists():
        parser.error("Refusing to overwrite an existing fixture database")
    output.parent.mkdir(parents=True, exist_ok=True)

    os.environ["APP_ENV"] = "test"
    os.environ["DEBUG"] = "false"
    os.environ["DATABASE_URL"] = f"sqlite:///{output.as_posix()}"
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from app.core.database import Base, SessionLocal, engine
    import app.core.models  # noqa: F401  Register the ORM metadata before creating tables.
    # PM tracking is the one mapped table defined outside app/core/models.py. Without it the
    # fixture is missing pm_tracking_activities and every endpoint that reads PM tracking --
    # the Dashboard's own /api/portal/overview among them -- fails against the fixture.
    import app.pmplan.tracking  # noqa: F401

    Base.metadata.create_all(engine)
    try:
        with SessionLocal() as db:
            counts = seed_synthetic_data(db, args.scale, args.prefix)
            if args.daily_washing:
                counts["daily_washing_reports"] = seed_daily_washing(db)
        summary = {
            "database": str(output),
            "scale": f"{args.scale}x",
            "base_profile": BASE_PROFILE,
            "counts": counts,
            "total_records": sum(counts.values()),
            "evidence_files_uploaded": 0,
        }
        print(json.dumps(summary, indent=2))
    except Exception:
        engine.dispose()
        output.unlink(missing_ok=True)
        raise
    engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
