"""Read-only portfolio aggregation for the portal frontend.

Why this module exists
----------------------
The portal's Overview and Plants pages need, for every plant in their respective
role scope, the same handful of operational figures: open/closed/critical issue
counts, Preventive Maintenance completion and Washing cycle compliance. Asking
for those one plant at a time is 38 round trips for a 38-plant portfolio, so
every figure here is produced by a **single grouped query across all visible
plants** and then joined in memory.

Business rules are not re-invented. They are imported or mirrored from the
modules that own them, and the source is named at each definition:

* issue open/closed state sets and severity storage — ``app/issues``
* PM status set and the overdue rule                 — ``app/scheduled/router.py``
* washing cycles, target and compliance              — ``app/scheduled/washing_cycles.py``

Missing data stays ``None``. The portal shows "Not available" for a plant with
no records rather than a zero, because a zero reads as "nothing is wrong".
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
import logging
from typing import Any
from uuid import UUID

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.orm import Session, aliased

from app.core.models import (
    AppSetting,
    Issue,
    IssueHistory,
    OMTask,
    PMCyclePlan,
    PMUnitConfig,
    Plant,
    PlantResponsibility,
    User,
    UserPlantAssignment,
    WashingConfig,
    WashingDailyReport,
    WashingTable,
)
from app.core.security import can_view_security_contacts, user_scoped_plant_ids, visible_custom_fields
from app.core.timeutil import BUSINESS_TZ, business_today
# One definition of "closed", shared with the list endpoint the tile's figure links to.
from app.issues.repository import SOLVED_TRANSITION_STATUSES
from app.pmplan.cycle import chained_window, effective_start_day, resolve_cycle

# ── Business rules (mirrored from the owning modules) ────────────────────────

# app/issues/service.py — every state that is not Resolved/Closed is open work.
ISSUE_OPEN_STATES = (
    "Open", "Assigned", "Acknowledged", "In Progress", "Pending Vendor", "Pending Parts/Vendor",
    "Pending Closure",
)
ISSUE_CLOSED_STATES = ("Resolved", "Closed")
# The same three groups the Site Issues screen shows: Unsolved, In Progress, Solved.
ISSUE_UNSOLVED_STATES = ("Open", "Assigned", "Acknowledged")
ISSUE_IN_PROGRESS_STATES = ("In Progress", "Pending Vendor", "Pending Parts/Vendor")

# app/issues/schemas.py :: SEVERITY_STORED_AS — two levels, each with a legacy alias.
SEVERITY_CRITICAL = ("Critical", "High")
SEVERITY_MEDIUM = ("Medium", "Low")

# app/scheduled/router.py — the PM status set and what counts as still-open work.
PM_OPEN_STATES = ("Scheduled", "In Progress")
PM_DONE_STATES = ("Completed",)
PM_CLOSED_STATES = ("Completed", "Cancelled")

# Presentation thresholds for the health chip. The portal never overrides a
# record's own state; these only classify the aggregate for the summary tiles.
HEALTH_THRESHOLDS = {
    "critical_if_open_critical_issues_at_least": 1,
    "attention_if_open_issues_at_least": 2,
    "attention_if_pm_compliance_below": 80,
    "attention_if_washing_compliance_below": 80,
}

ACTIVITY_WINDOW_DAYS = 45
WASHING_PRODUCTIVITY_TARGET_SETTING = "washing_productivity_target_tables_per_person_per_day"
WASHING_PRODUCTIVITY_TARGET_DEFAULT = 3.35
# A different target from the one above: that one is tables cleaned per washer per day: this one
# is the share of the WHOLE portfolio's tables that should get cleaned on a typical day, so that
# a full cleaning cycle finishes roughly on schedule (100% / ~30 days ≈ 3.35%/day). Stored as an
# AppSetting rather than fixed in code so an O&M Head can change it from the Dashboard tile
# itself (see set_daily_cleaning_percent_target below) without a new deploy.
WASHING_DAILY_PERCENT_TARGET_SETTING = "washing_daily_cleaning_target_percent"
WASHING_DAILY_PERCENT_TARGET_DEFAULT = 3.35


def get_daily_cleaning_percent_target(db: Session) -> float:
    setting = db.get(AppSetting, WASHING_DAILY_PERCENT_TARGET_SETTING)
    try:
        return float(setting.setting_value) if setting is not None else WASHING_DAILY_PERCENT_TARGET_DEFAULT
    except (TypeError, ValueError):
        return WASHING_DAILY_PERCENT_TARGET_DEFAULT


def set_daily_cleaning_percent_target(db: Session, user_id, percent: float) -> float:
    """Store the portfolio's daily cleaning-percent target. Caller checks ``washing.manage``."""
    clamped = round(min(max(float(percent), 0.01), 100.0), 2)
    setting = db.get(AppSetting, WASHING_DAILY_PERCENT_TARGET_SETTING)
    if setting is None:
        db.add(AppSetting(setting_key=WASHING_DAILY_PERCENT_TARGET_SETTING,
                          setting_value=clamped, updated_by=user_id))
    else:
        setting.setting_value = clamped
        setting.updated_by = user_id
    db.commit()
    return clamped


# ── Scope ───────────────────────────────────────────────────────────────────

def _visible_plants_stmt(db: Session, user: User):
    """The scoped plant SELECT, or None when the user may see no plant at all."""
    allowed = user_scoped_plant_ids(db, user)
    stmt = select(Plant).order_by(Plant.plant_name)
    if allowed is not None:
        if not allowed:
            return None
        stmt = stmt.where(Plant.id.in_(allowed))
    return stmt


def visible_plants(db: Session, user: User) -> list[Plant]:
    """Plants this user may see, ordered by name. Server-side scope only."""
    stmt = _visible_plants_stmt(db, user)
    return [] if stmt is None else list(db.scalars(stmt))


def overview_plants(db: Session, user: User) -> list[Plant]:
    """Overview is portfolio-wide for portfolio roles and scoped for assigned-plant roles."""
    if user.role not in {"O&M Head", "Assignee", "Administration"}:
        return visible_plants(db, user)
    return list(db.scalars(select(Plant).order_by(Plant.plant_name)))


def _plants_with_people(db: Session, stmt) -> list[tuple[Plant, list[str], str, dict[str, str]]]:
    """Plants from ``stmt`` with their Site Engineers, washing assignee and PM / Health assignees, in **one** query.

    This used to be three statements (plants, then engineers, then washing assignees). Every
    statement costs a full round trip to Supabase, which is the dominant cost of these routes,
    so the two people lookups are outer-joined onto the plant select and folded here instead.

    A plant repeats once per ``user_plant_assignments`` row, which is a handful at most;
    ``washing_config.plant_id`` is that table's primary key, and ``plant_responsibilities`` is
    keyed by (plant, area) and joined once per area, so neither multiplies the result. Name handling is identical to the per-metric helpers this replaces: only active
    Site Engineers count, and the names are sorted.
    """
    engineer = aliased(User)
    washer = aliased(User)
    pm_row, health_row = aliased(PlantResponsibility), aliased(PlantResponsibility)
    pm_user, health_user = aliased(User), aliased(User)
    rows = db.execute(
        stmt.outerjoin(UserPlantAssignment, UserPlantAssignment.plant_id == Plant.id)
        .outerjoin(
            engineer,
            and_(
                engineer.id == UserPlantAssignment.user_id,
                engineer.is_active.is_(True),
                engineer.role == "Site Engineer",
            ),
        )
        .outerjoin(WashingConfig, WashingConfig.plant_id == Plant.id)
        .outerjoin(washer, washer.id == WashingConfig.assigned_user_id)
        .outerjoin(pm_row, and_(pm_row.plant_id == Plant.id, pm_row.area == "pm"))
        .outerjoin(pm_user, pm_user.id == pm_row.assigned_user_id)
        .outerjoin(health_row, and_(health_row.plant_id == Plant.id, health_row.area == "health"))
        .outerjoin(health_user, health_user.id == health_row.assigned_user_id)
        .add_columns(engineer.display_name, washer.display_name, pm_user.display_name, health_user.display_name)
    ).all()

    order: list[Plant] = []
    seen: set[UUID] = set()
    engineers: dict[UUID, list[str]] = {}
    washers: dict[UUID, str] = {}
    responsible: dict[UUID, dict[str, str]] = {}
    for plant, engineer_name, washer_name, pm_name, health_name in rows:
        if plant.id not in seen:
            seen.add(plant.id)
            order.append(plant)
        if engineer_name:
            engineers.setdefault(plant.id, []).append(engineer_name)
        if washer_name:
            washers[plant.id] = washer_name
        if pm_name:
            responsible.setdefault(plant.id, {})["pm"] = pm_name
        if health_name:
            responsible.setdefault(plant.id, {})["health"] = health_name
    for names in engineers.values():
        names.sort()
    return [(plant, engineers.get(plant.id, []), washers.get(plant.id, ""), responsible.get(plant.id, {}))
            for plant in order]


def visible_plants_with_people(db: Session, user: User) -> list[tuple[Plant, list[str], str, dict[str, str]]]:
    """``visible_plants`` plus each plant's Site Engineers and washing assignee, in one query."""
    stmt = _visible_plants_stmt(db, user)
    return [] if stmt is None else _plants_with_people(db, stmt)


def overview_plants_with_people(db: Session, user: User) -> list[tuple[Plant, list[str], str, dict[str, str]]]:
    """``overview_plants`` plus each plant's Site Engineers and washing assignee, in one query."""
    if user.role not in {"O&M Head", "Assignee", "Administration"}:
        return visible_plants_with_people(db, user)
    return _plants_with_people(db, select(Plant).order_by(Plant.plant_name))


def _plant_ids(plants: list[Plant]) -> list[UUID]:
    return [plant.id for plant in plants]


# ── Per-metric grouped queries ──────────────────────────────────────────────

def _issue_counts(db: Session, plant_ids: list[UUID]) -> dict[UUID, dict[str, int]]:
    """Issue counts per plant in one grouped query."""
    if not plant_ids:
        return {}
    is_open = Issue.status.in_(ISSUE_OPEN_STATES)
    rows = db.execute(
        select(
            Issue.plant_id,
            func.count().label("total"),
            func.sum(case((is_open, 1), else_=0)).label("open"),
            func.sum(case((Issue.status.in_(ISSUE_CLOSED_STATES), 1), else_=0)).label("closed"),
            func.sum(case((is_open & Issue.severity.in_(SEVERITY_CRITICAL), 1), else_=0)).label("critical"),
            func.sum(case((is_open & Issue.severity.in_(SEVERITY_MEDIUM), 1), else_=0)).label("medium"),
            func.sum(case((Issue.status.in_(ISSUE_UNSOLVED_STATES), 1), else_=0)).label("unsolved"),
            func.sum(case((Issue.status.in_(ISSUE_IN_PROGRESS_STATES), 1), else_=0)).label("in_progress"),
        )
        .where(Issue.plant_id.in_(plant_ids), Issue.deleted_at.is_(None))
        .group_by(Issue.plant_id)
    ).all()
    return {
        row.plant_id: {
            "total": int(row.total or 0),
            "openIssues": int(row.open or 0),
            "closedIssues": int(row.closed or 0),
            "criticalIssues": int(row.critical or 0),
            "mediumIssues": int(row.medium or 0),
            "unsolvedIssues": int(row.unsolved or 0),
            "inProgressIssues": int(row.in_progress or 0),
        }
        for row in rows
    }


def _pm_counts(db: Session, plant_ids: list[UUID], today: date) -> dict[UUID, dict[str, int]]:
    """Preventive Maintenance counts per plant.

    Overdue mirrors app/scheduled/router.py: the planned date wins when a unit
    has been rolled, and a Completed or Cancelled job is never overdue.
    """
    if not plant_ids:
        return {}
    due = func.coalesce(OMTask.planned_due_on, OMTask.due_on)
    still_open = OMTask.status.in_(PM_OPEN_STATES)
    rows = db.execute(
        select(
            OMTask.plant_id,
            func.count().label("total"),
            func.sum(case((OMTask.status.in_(PM_DONE_STATES), 1), else_=0)).label("completed"),
            func.sum(case((still_open & (due >= today), 1), else_=0)).label("pending"),
            func.sum(case((still_open & (due < today), 1), else_=0)).label("overdue"),
            func.sum(case((still_open & due.is_(None), 1), else_=0)).label("undated"),
            func.sum(case((OMTask.status == "Cancelled", 1), else_=0)).label("cancelled"),
        )
        .where(OMTask.plant_id.in_(plant_ids))
        .group_by(OMTask.plant_id)
    ).all()
    out: dict[UUID, dict[str, int]] = {}
    for row in rows:
        completed = int(row.completed or 0)
        pending = int(row.pending or 0) + int(row.undated or 0)
        overdue = int(row.overdue or 0)
        out[row.plant_id] = {
            "completed": completed,
            "pending": pending,
            "overdue": overdue,
            "cancelled": int(row.cancelled or 0),
            # app/scheduled: compliance divides by live work, never by plan size.
            "compliancePercent": _percent(completed, completed + pending + overdue),
        }
    return out


logger = logging.getLogger("solar91.portal")


def _washing_rows(db: Session, user: User, plant_ids: list[UUID] | None = None,
                  month: str | None = None) -> dict[str, dict[str, Any]] | None:
    """Live washing figures per plant, straight from the module that owns them.

    Reads the overview in summary form: no report list and none of the per-plant day/cycle/productivity lists, which
    build_profile below never looks at (the figures are identical; see washing_cycles._SUMMARY_REPORT_COLUMNS).
    ``plant_ids`` limits the work to those plants (plant details). Returns None when washing could not be read, so the
    caller can say "unavailable" instead of showing zeros that look like real data.
    """
    from app.scheduled.washing_cycles import get_overview

    try:
        overview = get_overview(db, user, include_reports=False, summary=True, month=month,
                                plant_ids=set(plant_ids) if plant_ids is not None else None)
    except Exception as error:  # washing must not take the Overview down, but the failure must be visible
        # PostgreSQL aborts the whole transaction after a failed statement; roll back (this request is read-only)
        # so the remaining Overview queries can still run.
        db.rollback()
        logger.warning("washing_overview_unavailable error=%s", type(error).__name__)
        return None
    return {row["plant_id"]: row for row in overview.get("plants", [])}


def _last_activity(db: Session, plant_ids: list[UUID]) -> dict[UUID, datetime]:
    """Most recent operational write per plant (issue update or PM completion)."""
    if not plant_ids:
        return {}
    latest: dict[UUID, datetime] = {}
    issue_rows = db.execute(
        select(Issue.plant_id, func.max(Issue.updated_at))
        .where(Issue.plant_id.in_(plant_ids))
        .group_by(Issue.plant_id)
    ).all()
    for plant_id, at in issue_rows:
        if at:
            latest[plant_id] = at
    task_rows = db.execute(
        select(OMTask.plant_id, func.max(OMTask.updated_at))
        .where(OMTask.plant_id.in_(plant_ids))
        .group_by(OMTask.plant_id)
    ).all()
    for plant_id, at in task_rows:
        if at and (plant_id not in latest or at > latest[plant_id]):
            latest[plant_id] = at
    return latest


def _checklist_scope(db: Session, user: User, plant_ids: list[UUID]) -> list[UUID]:
    if user.role not in {"O&M Head", "Assignee", "Site Engineer", "Supervisor"}:
        return []
    if user.role == "Assignee":
        assigned = set(db.scalars(
            select(PlantResponsibility.plant_id).where(
                PlantResponsibility.area == "pm",
                PlantResponsibility.assigned_user_id == user.id,
                PlantResponsibility.plant_id.in_(plant_ids),
            )
        ))
        return [plant_id for plant_id in plant_ids if plant_id in assigned]
    # O&M Head has portfolio scope, and callers already scope Site Engineers and Supervisors.
    return plant_ids


def _checklist_counts(db: Session, user: User, plant_ids: list[UUID], month_day: date) -> dict[UUID, dict[str, Any]]:
    """Monthly SQL-assigned checklist progress, separate from legacy work orders."""
    from app.pmplan.tracking import PMTrackingActivity as Activity
    ids = _checklist_scope(db, user, plant_ids)
    if not ids:
        return {}
    first = month_day.replace(day=1)
    following = (first.replace(day=28) + timedelta(days=4)).replace(day=1)
    today = business_today()
    results = db.execute(select(
        Activity.plant_id, func.count().label("scheduled"),
        func.sum(case((Activity.status == "Approved", 1), else_=0)).label("approved"),
        func.sum(case((Activity.status == "Pending approval", 1), else_=0)).label("pending_approval"),
        func.sum(case((and_(Activity.status != "Approved", Activity.scheduled_on < today), 1), else_=0)).label("overdue"),
    ).join(Plant, Plant.id == Activity.plant_id).where(
        Activity.plant_id.in_(ids), Activity.scheduled_on >= first, Activity.scheduled_on < following,
        or_(Plant.status.is_(None), func.lower(Plant.status) != "inactive"),
    ).group_by(Activity.plant_id)).all()
    return {r.plant_id: {"month": first.strftime("%Y-%m"), "scheduled": int(r.scheduled),
        "approved": int(r.approved or 0), "pendingApproval": int(r.pending_approval or 0),
        "overdue": int(r.overdue or 0)} for r in results}


def overview_version(db: Session, user: User, plant_ids: list[UUID] | None = None) -> str:
    """Small, role-scoped change token for the Dashboard's conditional refresh check."""
    ids = plant_ids if plant_ids is not None else _plant_ids(overview_plants(db, user))
    if not ids:
        return business_today().isoformat()
    from app.pmplan.tracking import PMTrackingActivity as Activity
    checklist_ids = _checklist_scope(db, user, ids)
    # How many plants this payload covers. Without it a DELETED plant was invisible to the token:
    # `ids` is rebuilt from the plants that still exist, so MAX(plants.updated_at) over the
    # survivors does not move unless the deleted plant happened to be the most recently touched
    # one, and a plant carrying no issue, task or washing record moves none of the counts below
    # either. The Dashboard then answered 304 and kept showing the old plant count, the old DC/AC
    # capacity and a row for a plant that is gone, while the Plants list -- which is not
    # conditionally cached -- showed the truth. No query: the caller already resolved the scope.
    scope_size = len(ids)
    # Latest change AND row count per source, in one statement. The counts are not redundant:
    # a deleted issue or PM task leaves MAX(updated_at) exactly where it was, so a token built from
    # timestamps alone cannot see a deletion. They also cover a database whose clock is coarser than
    # one write -- SQLite's CURRENT_TIMESTAMP ticks once a second, so two writes in the same second
    # share a timestamp.
    latest = db.execute(select(
        select(func.max(Activity.updated_at)).where(Activity.plant_id.in_(checklist_ids)).scalar_subquery(),
        select(func.max(Plant.updated_at)).where(Plant.id.in_(ids)).scalar_subquery(),
        select(func.max(Issue.updated_at)).where(Issue.plant_id.in_(ids)).scalar_subquery(),
        select(func.max(OMTask.updated_at)).where(OMTask.plant_id.in_(ids)).scalar_subquery(),
        select(func.max(WashingConfig.updated_at)).where(WashingConfig.plant_id.in_(ids)).scalar_subquery(),
        select(func.max(WashingDailyReport.created_at)).where(WashingDailyReport.plant_id.in_(ids)).scalar_subquery(),
        select(func.max(WashingDailyReport.reviewed_at)).where(WashingDailyReport.plant_id.in_(ids)).scalar_subquery(),
        select(func.count()).select_from(Activity).where(Activity.plant_id.in_(checklist_ids)).scalar_subquery(),
        select(func.count()).select_from(Issue).where(Issue.plant_id.in_(ids)).scalar_subquery(),
        select(func.count()).select_from(OMTask).where(OMTask.plant_id.in_(ids)).scalar_subquery(),
        select(func.count()).select_from(WashingDailyReport).where(WashingDailyReport.plant_id.in_(ids)).scalar_subquery(),
        # Each row names its Site Engineers, washing assignee and PM/Health assignees by display
        # name, so a rename, a deactivation or a reassignment changes the payload. None of the
        # sources above moves when that happens, so without these two the Dashboard could keep
        # showing a person who has left the plant until something unrelated changed.
        select(func.max(User.updated_at)).scalar_subquery(),
        select(func.count()).select_from(UserPlantAssignment)
        .where(UserPlantAssignment.plant_id.in_(ids)).scalar_subquery(),
    )).one()
    parts = [value.isoformat() if hasattr(value, "isoformat") else ("" if value is None else str(value))
             for value in latest]
    return business_today().isoformat() + "|" + str(scope_size) + "|" + "|".join(parts)


def _percent(part: int, whole: int) -> int | None:
    """Rounded percentage, or None when there is nothing to measure."""
    if not whole:
        return None
    return round(100 * part / whole)


# ── Profiles ────────────────────────────────────────────────────────────────

def classify_condition(profile: dict[str, Any]) -> str:
    """healthy | attention | critical | unknown — for the health chip only."""
    if profile.get("condition") == "unknown":
        return "unknown"
    t = HEALTH_THRESHOLDS
    if (profile.get("criticalIssues") or 0) >= t["critical_if_open_critical_issues_at_least"]:
        return "critical"
    if (profile.get("openIssues") or 0) >= t["attention_if_open_issues_at_least"]:
        return "attention"
    pm_pct = (profile.get("pm") or {}).get("compliancePercent")
    wash_pct = (profile.get("washing") or {}).get("compliancePercent")
    if pm_pct is not None and pm_pct < t["attention_if_pm_compliance_below"]:
        return "attention"
    washing_activities = (profile.get("washing") or {}).get("monthlyActivities") or {}
    if washing_activities.get("planned", 0) > 0 and wash_pct is not None and \
            wash_pct < t["attention_if_washing_compliance_below"]:
        return "attention"
    return "healthy"


_EMPTY_BLOCK = {
    "completed": None, "pending": None, "overdue": None, "compliancePercent": None,
    "cycleGrades": [], "cycleGradeSummary": None, "monthlyTablesConfirmed": None, "monthlyTablesDue": None,
}


def build_profile(
    plant: Plant,
    issues: dict[str, int] | None,
    pm: dict[str, int] | None,
    washing: dict[str, Any] | None,
    last_at: datetime | None,
) -> dict[str, Any]:
    """One plant's operational profile. No record ⇒ None, never 0."""
    from app.scheduled.washing_cycles import cleaning_activity_metrics

    no_activities = cleaning_activity_metrics(0, 0)
    has_any = bool(issues or pm or washing)
    if not has_any:
        return {
            "siteCode": plant.site_code,
            "condition": "unknown",
            "derivedCondition": "unknown",
            "openIssues": None, "closedIssues": None,
            "criticalIssues": None, "mediumIssues": None,
            "unsolvedIssues": None, "inProgressIssues": None,
            "pm": dict(_EMPTY_BLOCK),
            "washing": dict(_EMPTY_BLOCK, compliancePercent=0.0, monthlyActivities=no_activities),
            "lastReportAt": None,
            "source": "database",
            "note": (
                "Not yet commissioned — no operational records"
                if plant.status and plant.status.lower() != "active"
                else "No operational records for this plant yet"
            ),
        }

    # No washing figures at all (the read failed, or the plant has no cleaning set up): the tile
    # must show "N/A", never 0%, which would read as a plant that cleaned nothing. A plant that IS
    # set up but has nothing planned yet still gets 0.0 from its own activity counts below.
    washing_block = dict(_EMPTY_BLOCK, cycleCompliancePercent=None,
                         compliancePercent=None, monthlyActivities=no_activities)
    if washing:
        if "cycles_this_month" not in washing:
            completed = int(washing.get("completed") or 0)
            pending = int(washing.get("pending") or 0)
            target = int(washing.get("planned") or (completed + pending))
            activities = cleaning_activity_metrics(
                completed, target, int(washing.get("overdue") or 0)
            )
            washing_block = {
                "completed": activities["completed"],
                "pending": activities["pending"],
                "overdue": activities["overdue"],
                "compliancePercent": activities["compliance_percent"],
                "monthlyActivities": activities,
                "cycleCompliancePercent": activities["compliance_percent"],
                "currentCycle": None,
                "monthlyTarget": activities["planned"],
                "overdueDays": None,
                "overdueBucket": None,
                "tableCount": None,
                "assignee": washing.get("assignee_name") or "",
                "thresholdPercent": None,
                "fastWindowDays": washing.get("fast_window_days"),
                "lastReportDate": None,
                "cycleGrades": [],
                "cycleGradeSummary": None,
                "monthlyTablesConfirmed": None,
                "monthlyTablesDue": None,
                "active": True,
            }
        else:
            # A float: a part-wash of the whole plant beyond its cycles counts as a fraction.
            completed = float(washing.get("monthly_activities_completed",
                                          washing.get("cycles_this_month") or 0))
            target = int(washing.get("monthly_activities_planned",
                                     washing.get("monthly_cycles_due") or washing.get("monthly_target") or 0))
            overdue_days = int(washing.get("overdue_days") or 0)
            # This is one plant's own figure, so extra cleaning beyond its cycles reads above 100%.
            activities = cleaning_activity_metrics(
                completed, target, int(washing.get("monthly_activities_overdue") or 0), allow_extra=True
            )
            # The module owns the percentage (it counts the part-finished cycle); the counts here
            # stay whole activities. Recomputing it from whole cycles would drop the work in flight.
            if isinstance(washing.get("monthly_compliance_percent"), (int, float)):
                activities = dict(activities, compliance_percent=washing["monthly_compliance_percent"])
            washing_block = {
                "completed": activities["completed"],
                "pending": activities["pending"],
                "overdue": activities["overdue"],
                "compliancePercent": activities["compliance_percent"],
                "monthlyActivities": activities,
                # Cycles achieved including the part-finished one, so the tile can aggregate the
                # same way the Module Cleaning page does.
                "monthlyCycleProgress": washing.get("monthly_cycle_progress"),
                # The current cycle's own compliance, capped at 100 (_cycle_compliance).
                "cycleCompliancePercent": washing.get("cycle_compliance_percent"),
                "currentCycle": washing.get("current_cycle"),
                "monthlyTarget": target,
                "overdueDays": overdue_days,
                "overdueBucket": washing.get("overdue_bucket"),
                "tableCount": washing.get("table_count"),
                "assignee": washing.get("assignee_name") or "",
                "thresholdPercent": washing.get("compliance_threshold_percent"),
                "fastWindowDays": washing.get("fast_window_days"),
                "lastReportDate": washing.get("last_report_date"),
                "cycleGrades": [
                    {
                        "cycleNo": item.get("cycle_no"),
                        "startDate": item.get("start_date"),
                        "dueDate": item.get("due_date"),
                        "grade": item.get("grade"),
                        "compliancePercent": item.get("compliance_percent"),
                        "daysToTarget": item.get("days_to_target"),
                        "coverageCount": item.get("coverage_count"),
                        "coveragePercent": item.get("coverage_percent"),
                        "requiredTables": item.get("required_tables"),
                        "reportCount": item.get("report_count"),
                        "due": item.get("due"),
                        "tablesDone": item.get("tables_done"),
                        "tablesDue": item.get("tables_due"),
                    }
                    for item in washing.get("cycle_grades") or []
                ],
                "cycleGradeSummary": washing.get("cycle_grade_summary"),
                "monthlyTablesConfirmed": washing.get("monthly_tables_confirmed"),
                "monthlyTablesDue": washing.get("monthly_tables_due"),
                "active": bool(washing.get("active", True)),
            }

    profile = {
        "siteCode": plant.site_code,
        "condition": "known",
        "openIssues": (issues or {}).get("openIssues", 0),
        "closedIssues": (issues or {}).get("closedIssues", 0),
        "criticalIssues": (issues or {}).get("criticalIssues", 0),
        "mediumIssues": (issues or {}).get("mediumIssues", 0),
        "unsolvedIssues": (issues or {}).get("unsolvedIssues", 0),
        "inProgressIssues": (issues or {}).get("inProgressIssues", 0),
        "pm": {
            "completed": (pm or {}).get("completed", 0),
            "pending": (pm or {}).get("pending", 0),
            "overdue": (pm or {}).get("overdue", 0),
            "compliancePercent": (pm or {}).get("compliancePercent"),
        } if pm else dict(_EMPTY_BLOCK),
        "washing": washing_block,
        "lastReportAt": last_at.isoformat() if last_at else None,
        "source": "database",
    }
    profile["derivedCondition"] = classify_condition(profile)
    return profile


def plant_out(
    plant: Plant, engineers: list[str], washing_assignee: str, user: User,
    responsible: dict[str, str] | None = None,
    site_contacts: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """A plant record as the portal reads it: stored columns, nothing invented.

    ``user`` is required so the Design/MDL folder link is only sent to roles allowed to open it.
    """
    site_contacts = site_contacts if site_contacts is not None else site_engineer_contacts(plant, engineers, user)
    return {
        "id": str(plant.id),
        "site_code": plant.site_code,
        "display_code": plant.site_code,
        "plant_name": plant.plant_name,
        "project_company": plant.project_company,
        "district": plant.district,
        "discom": plant.discom,
        "address": plant.address,
        "location": plant.location,
        "latitude": float(plant.latitude) if plant.latitude is not None else None,
        "longitude": float(plant.longitude) if plant.longitude is not None else None,
        "dc_capacity_kw": float(plant.dc_capacity_kw) if plant.dc_capacity_kw is not None else None,
        "ac_capacity_kw": float(plant.ac_capacity_kw) if plant.ac_capacity_kw is not None else None,
        "commissioned_on": plant.commissioned_on.isoformat() if plant.commissioned_on else None,
        "status": plant.status,
        "assigned_engineer": plant.assigned_engineer,
        "supervisor": plant.supervisor,
        "site_engineers": engineers,
        "site_engineer_contacts": site_contacts,
        "washing_assignee": washing_assignee,
        "pm_assignee": (responsible or {}).get("pm", ""),
        "health_assignee": (responsible or {}).get("health", ""),
        "custom_fields": visible_custom_fields(plant.custom_fields, user),
        "created_at": plant.created_at.isoformat() if getattr(plant, "created_at", None) else None,
        "updated_at": plant.updated_at.isoformat() if getattr(plant, "updated_at", None) else None,
    }


def site_engineers_by_plant(db: Session, plant_ids: list[UUID]) -> dict[UUID, list[str]]:
    """Assigned Site Engineers per plant, from the assignment table (not free text)."""
    if not plant_ids:
        return {}
    rows = db.execute(
        select(UserPlantAssignment.plant_id, User.display_name)
        .join(User, User.id == UserPlantAssignment.user_id)
        .where(
            UserPlantAssignment.plant_id.in_(plant_ids),
            User.is_active.is_(True),
            User.role == "Site Engineer",
        )
    ).all()
    out: dict[UUID, list[str]] = {}
    for plant_id, name in rows:
        if name:
            out.setdefault(plant_id, []).append(name)
    for names in out.values():
        names.sort()
    return out


def site_engineer_contacts(plant: Plant, assigned: list[str], user: User | None) -> list[dict[str, str]]:
    """Register contacts for the Sites Engineer column, with assignment fallback names.

    The register is the source of truth for names and mobile numbers. If the plant has no register
    entry, the assignment table still provides names so the column does not empty out for legacy data.
    """
    seen: set[str] = set()
    entries: list[dict[str, str]] = []
    fields = plant.custom_fields or {}
    contacts = fields.get("security_contacts") if isinstance(fields, dict) else None
    if isinstance(contacts, dict):
        for person in contacts.get("site_engineers", []) or []:
            if not isinstance(person, dict):
                continue
            name = str(person.get("name") or "").strip()
            if not name or name in seen:
                continue
            seen.add(name)
            mobile = str(person.get("mobile_no") or "").strip()
            if not can_view_security_contacts(user):
                mobile = ""
            entries.append({"name": name, "mobile": mobile})

    if entries:
        return entries

    for name in sorted(set((n or "").strip() for n in assigned if (n or "").strip())):
        if name in seen:
            continue
        seen.add(name)
        entries.append({"name": name, "mobile": ""})
    return entries


def responsibilities_by_plant(db: Session, plant_ids: list[UUID]) -> dict[UUID, dict[str, str]]:
    """Responsible Preventive Maintenance / Health Assignee names per plant: {plant_id: {"pm": name, "health": name}}."""
    if not plant_ids:
        return {}
    rows = db.execute(
        select(PlantResponsibility.plant_id, PlantResponsibility.area, User.display_name)
        .join(User, User.id == PlantResponsibility.assigned_user_id)
        .where(PlantResponsibility.plant_id.in_(plant_ids))
    ).all()
    out: dict[UUID, dict[str, str]] = {}
    for plant_id, area, name in rows:
        if name:
            out.setdefault(plant_id, {})[area] = name
    return out


def washing_assignees_by_plant(db: Session, plant_ids: list[UUID]) -> dict[UUID, str]:
    if not plant_ids:
        return {}
    rows = db.execute(
        select(WashingConfig.plant_id, User.display_name)
        .join(User, User.id == WashingConfig.assigned_user_id)
        .where(WashingConfig.plant_id.in_(plant_ids))
    ).all()
    return {plant_id: name or "" for plant_id, name in rows}


# ── Portfolio ───────────────────────────────────────────────────────────────

def overview_scope(db: Session, user: User) -> tuple[list, list[UUID], str]:
    """The plants this reader may see, their ids, and the change token for them.

    A conditional read needs the token before it can decide whether to rebuild the payload, and
    `portfolio` needs the same two reads to build it. Returning all three from one place lets the
    route hoist them out and hand them back, so answering `304 Not Modified` costs exactly what the
    version check already cost and a rebuild costs no more than it did before.
    """
    people = overview_plants_with_people(db, user)
    ids = _plant_ids([plant for plant, *_rest in people])
    return people, ids, overview_version(db, user, ids)


def portfolio(db: Session, user: User, *, scope: tuple[list, list[UUID], str] | None = None) -> dict[str, Any]:
    """Every visible plant with its profile, plus portfolio totals.

    Bounded cost: four grouped queries plus the washing overview, regardless of
    how many plants the user can see.

    `scope` is an `overview_scope` result the caller has already paid for; omitted, it is read here,
    which is what every existing caller does.
    """
    people, ids, version = scope if scope is not None else overview_scope(db, user)
    today = business_today()

    issues = _issue_counts(db, ids)
    pm = _pm_counts(db, ids, today)
    checklist = _checklist_counts(db, user, ids, today)
    washing_rows = _washing_rows(db, user)
    washing = washing_rows or {}
    last_at = _last_activity(db, ids)

    rows = []
    for plant, engineers, washer, responsible in people:
        profile = build_profile(
            plant,
            issues.get(plant.id),
            pm.get(plant.id),
            washing.get(str(plant.id)),
            last_at.get(plant.id),
        )
        profile["pmChecklist"] = checklist.get(plant.id)
        rows.append({
            "plant": plant_out(plant, engineers, washer, user, responsible),
            "profile": profile,
        })

    return {
        "rows": rows,
        "totals": aggregate(rows),
        "asOf": datetime.now(timezone.utc).isoformat(),
        "dataVersion": version,
        "businessDate": today.isoformat(),
        "scope": "assigned" if user.role in {"Site Engineer", "Supervisor"} else "portfolio",
        # A section that could not be read is named here; its figures are absent (shown as "Not available").
        "warnings": ["washing_unavailable"] if washing_rows is None else [],
    }


# The periods the Overview's Range selector offers, resolved against the business date so the
# browser never has to guess it. "all" reaches back ten years, the limit the route already allows.
RANGE_PERIODS = ("today", "yesterday", "week", "month", "last-month", "all")


def resolve_range_period(period: str, today: date | None = None) -> tuple[date, date]:
    """Start and end dates for a named period, as the Overview's quick selector means them."""
    end = today or business_today()
    if period == "yesterday":
        day = end - timedelta(days=1)
        return day, day
    if period == "today":
        return end, end
    if period == "week":
        return end - timedelta(days=end.weekday()), end
    if period == "month":
        return end.replace(day=1), end
    if period == "last-month":
        last = end.replace(day=1) - timedelta(days=1)
        return last.replace(day=1), last
    if period == "all":
        return end - timedelta(days=3650), end
    raise ValueError("Unknown period")


def portfolio_for_range(db: Session, user: User, start: date, end: date,
                        plant_id: UUID | None = None, *, plants: list[Plant] | None = None,
                        version: str | None = None) -> dict[str, Any]:
    """Portfolio metrics for records due/reported in an inclusive business-date range.

    `plants` and `version` are this reader's `overview_plants` and whole-scope `overview_version`
    when the caller has already read them; omitted, they are read here.
    """
    if plants is None:
        plants = overview_plants(db, user)
    if plant_id is not None:
        plants = [plant for plant in plants if plant.id == plant_id]
        version = None  # the caller's token covers every plant; this payload's covers just one
    plant_ids = _plant_ids(plants)
    if version is None:
        version = overview_version(db, user, plant_ids)
    if not plant_ids:
        return {"rows": [], "totals": aggregate([]), "startDate": start.isoformat(), "endDate": end.isoformat(),
                "businessDate": business_today().isoformat(),
                "dataVersion": version,
                "scope": "assigned" if user.role in {"Site Engineer", "Supervisor"} else "portfolio"}

    start_at = datetime.combine(start, time.min, tzinfo=BUSINESS_TZ)
    end_at = datetime.combine(end + timedelta(days=1), time.min, tzinfo=BUSINESS_TZ)
    # The business day (IST), expressed in UTC. Postgres compares instants either way; SQLite
    # drops the offset and compares wall-clock text, so handing it IST bounds silently shifted
    # the window by 5h30. The register's day link (app/issues/repository.py :: _as_utc) does
    # the same, so the tile and the list it opens agree on both engines.
    selected_start_at = datetime.combine(end, time.min, tzinfo=BUSINESS_TZ).astimezone(timezone.utc)
    selected_end_at = datetime.combine(end + timedelta(days=1), time.min, tzinfo=BUSINESS_TZ).astimezone(timezone.utc)
    is_open_issue = Issue.status.in_(ISSUE_OPEN_STATES)
    is_closed_in_range = (
        Issue.status.in_(ISSUE_CLOSED_STATES)
        & (Issue.occurred_at >= start_at)
        & (Issue.occurred_at < end_at)
    )
    issue_rows = db.execute(
        select(
            Issue.plant_id,
            func.count().label("total"),
            func.sum(case((is_open_issue, 1), else_=0)).label("open"),
            func.sum(case((is_closed_in_range, 1), else_=0)).label("closed"),
            func.sum(case((is_open_issue & Issue.severity.in_(SEVERITY_CRITICAL), 1), else_=0)).label("critical"),
            func.sum(case((is_open_issue & Issue.severity.in_(SEVERITY_MEDIUM), 1), else_=0)).label("medium"),
            func.sum(case((Issue.status.in_(ISSUE_UNSOLVED_STATES), 1), else_=0)).label("unsolved"),
            func.sum(case((Issue.status.in_(ISSUE_IN_PROGRESS_STATES), 1), else_=0)).label("in_progress"),
        )
        .where(
            Issue.plant_id.in_(plant_ids),
            Issue.deleted_at.is_(None),
        )
        .group_by(Issue.plant_id)
    ).all()
    issue_counts = {
        row.plant_id: {
            "total": int(row.total or 0),
            "openIssues": int(row.open or 0),
            "closedIssues": int(row.closed or 0),
            "criticalIssues": int(row.critical or 0),
            "mediumIssues": int(row.medium or 0),
            "unsolvedIssues": int(row.unsolved or 0),
            "inProgressIssues": int(row.in_progress or 0),
        }
        for row in issue_rows
    }

    # The dashboard's date metrics are anchored to the selected reporting date (range end),
    # not to the range start or to a status snapshot.
    raised_today = db.scalar(
        select(func.count(Issue.id))
        .where(
            Issue.plant_id.in_(plant_ids),
            Issue.deleted_at.is_(None),
            Issue.created_at >= selected_start_at,
            Issue.created_at < selected_end_at,
        )
    ) or 0
    solved_issue_ids = db.scalars(
        select(IssueHistory.issue_id)
        .join(Issue, Issue.id == IssueHistory.issue_id)
        .where(
            Issue.plant_id.in_(plant_ids),
            Issue.deleted_at.is_(None),
            IssueHistory.created_at >= selected_start_at,
            IssueHistory.created_at < selected_end_at,
            IssueHistory.status_to.in_(SOLVED_TRANSITION_STATUSES),
        )
        .distinct()
    ).all()
    solved_today = len(set(solved_issue_ids))

    # Physical table denominator: the configured tables-per-cycle value is authoritative;
    # registered WashingTable rows remain the fallback for older plants.
    # Read every washing config for these plants once, not the active ones here and all of them
    # again further down for the cycle counts: the second read asked for a superset of this one,
    # so one query answers both and the active-only view is a dict comprehension. Each query
    # saved is a full round trip to the database, which is in another region from the server.
    all_config_rows = db.execute(
        select(WashingConfig, Plant)
        .join(Plant, Plant.id == WashingConfig.plant_id)
        .where(WashingConfig.plant_id.in_(plant_ids))
    ).all()
    all_configs = {plant.id: config for config, plant in all_config_rows}
    configs = {pid: config for pid, config in all_configs.items() if config.active}
    # Table counts likewise: keyed by plant for every config, so the active-only lookups below
    # read the same dict rather than repeating the GROUP BY for a subset of the same rows.
    registered_counts: dict[UUID, int] = {}
    if all_configs:
        for row_plant_id, count in db.execute(
            select(WashingTable.plant_id, func.count(WashingTable.id))
            .where(WashingTable.plant_id.in_(list(all_configs)))
            .group_by(WashingTable.plant_id)
        ).all():
            registered_counts[row_plant_id] = int(count or 0)
    # The whole portfolio's tables, not just the tables at the plants that happened to report
    # that day: a day's cleaning is always a small slice of the whole, and comparing it against
    # only the plants that reported made the tile's percentage answer a different question each
    # day (whatever plants reported, out of themselves) instead of the one the target is set
    # against (today's slice, out of everything there is to clean).
    total_pv_tables = sum(
        int(config.tables_per_cycle or registered_counts.get(plant_id, 0))
        for plant_id, config in configs.items()
    )

    # The day before the range ends, not the range's last day itself. On the default view that
    # last day is today, and a day's cleaning is only reported and confirmed as the day goes on,
    # so the tile spent every morning showing a near-empty count of work that had not happened
    # yet. The previous day is settled: what it shows is the whole day's cleaning, confirmed.
    # The response keys below keep their old names so an older frontend still reads them.
    washing_day = end - timedelta(days=1)
    day_before_that = washing_day - timedelta(days=1)
    # Both days in one query (not one query per day, which the portfolio-growth budget test
    # caps): the Dashboard tile's day-over-day arrow is the only thing that needs the second day,
    # so it is cheap only if reading it costs nothing extra.
    two_day_rows = db.execute(
        select(
            WashingDailyReport.plant_id,
            WashingDailyReport.report_date,
            WashingDailyReport.tables_cleaned,
            WashingDailyReport.cleaned_table_codes,
            WashingDailyReport.reported_by,
            WashingDailyReport.reported_by_id,
        )
        .where(
            WashingDailyReport.plant_id.in_(plant_ids),
            WashingDailyReport.report_date.in_((washing_day, day_before_that)),
            WashingDailyReport.job_status == "Done",
            WashingDailyReport.review_status == "Confirmed",
        )
    ).all() if configs else []

    def _cleaned_from(rows):
        """Tables cleaned portfolio-wide from a set of already-fetched report rows, and who
        reported them. ``any_reports`` is False only when the set is empty, which is what tells
        the caller a comparison has nothing to compare against (as opposed to a real, confirmed
        zero)."""
        reporting_plant_ids = {row.plant_id for row in rows}
        cleaned_codes_by_plant: dict[UUID, set[str]] = {}
        reporters: set[str] = set()
        fallback_by_plant: dict[UUID, int] = {}
        for row in rows:
            if row.reported_by_id:
                reporters.add(str(row.reported_by_id))
            elif row.reported_by:
                reporters.add(str(row.reported_by).strip())
            codes = [str(code).strip() for code in (row.cleaned_table_codes or []) if str(code).strip()]
            if codes:
                cleaned_codes_by_plant.setdefault(row.plant_id, set()).update(codes)
            else:
                fallback_by_plant[row.plant_id] = fallback_by_plant.get(row.plant_id, 0) + int(row.tables_cleaned or 0)
        cleaned = sum(
            min(
                len(cleaned_codes_by_plant.get(plant_id, set())) + fallback_by_plant.get(plant_id, 0),
                int(configs[plant_id].tables_per_cycle or registered_counts.get(plant_id, 0)),
            )
            for plant_id in reporting_plant_ids
        )
        return cleaned, reporters, reporting_plant_ids, bool(rows)

    washing_day_rows = [row for row in two_day_rows if row.report_date == washing_day]
    previous_day_rows = [row for row in two_day_rows if row.report_date == day_before_that]
    pv_tables_cleaned, reporters, reported_plant_ids, _ = _cleaned_from(washing_day_rows)
    previous_cleaned, _, _, previous_had_reports = _cleaned_from(previous_day_rows)

    # Both targets in one query: the productivity-per-person target this app already had, and the
    # new portfolio-percent target, are unrelated numbers that happen to both live in AppSetting.
    target_rows = {
        row.setting_key: row.setting_value
        for row in db.execute(
            select(AppSetting).where(AppSetting.setting_key.in_(
                (WASHING_PRODUCTIVITY_TARGET_SETTING, WASHING_DAILY_PERCENT_TARGET_SETTING)
            ))
        ).scalars()
    }
    try:
        productivity_target = float(target_rows[WASHING_PRODUCTIVITY_TARGET_SETTING]) \
            if WASHING_PRODUCTIVITY_TARGET_SETTING in target_rows else WASHING_PRODUCTIVITY_TARGET_DEFAULT
    except (TypeError, ValueError):
        productivity_target = WASHING_PRODUCTIVITY_TARGET_DEFAULT
    try:
        pv_tables_percent_target = float(target_rows[WASHING_DAILY_PERCENT_TARGET_SETTING]) \
            if WASHING_DAILY_PERCENT_TARGET_SETTING in target_rows else WASHING_DAILY_PERCENT_TARGET_DEFAULT
    except (TypeError, ValueError):
        pv_tables_percent_target = WASHING_DAILY_PERCENT_TARGET_DEFAULT
    productivity_actual = round(pv_tables_cleaned / len(reporters), 2) if reporters else None
    pv_tables_percent = round(100 * pv_tables_cleaned / total_pv_tables, 1) if total_pv_tables else 0.0
    pv_tables_percent_previous = (
        round(100 * previous_cleaned / total_pv_tables, 1)
        if previous_had_reports and total_pv_tables else None
    )

    due = func.coalesce(OMTask.planned_due_on, OMTask.due_on)
    task_rows = db.execute(
        select(
            OMTask.plant_id,
            func.sum(case((OMTask.status.in_(PM_DONE_STATES), 1), else_=0)).label("completed"),
            func.sum(case((OMTask.status.in_(PM_OPEN_STATES) & (due >= end), 1), else_=0)).label("pending"),
            func.sum(case((OMTask.status.in_(PM_OPEN_STATES) & (due < end), 1), else_=0)).label("overdue"),
        )
        .where(OMTask.plant_id.in_(plant_ids), due >= start, due <= end)
        .group_by(OMTask.plant_id)
    ).all()
    pm_counts = {
        row.plant_id: {
            "completed": int(row.completed or 0),
            "pending": int(row.pending or 0),
            "overdue": int(row.overdue or 0),
            "compliancePercent": _percent(
                int(row.completed or 0),
                int(row.completed or 0) + int(row.pending or 0) + int(row.overdue or 0),
            ),
        }
        for row in task_rows
    }

    washing_counts: dict[UUID, dict[str, int]] = {}
    if user.role in {"O&M Head", "Assignee", "Site Engineer", "Supervisor"}:
        from app.scheduled.washing_cycles import _cycle_due_dates, _cycle_start_dates

        # Both already read above, for every config of these plants and not only the active
        # ones, which is exactly what this block wants: two round trips saved per request.
        configs = all_configs
        table_counts = registered_counts

        first_month = start.strftime("%Y-%m")
        last_month = end.strftime("%Y-%m")
        completed_cycles = {}
        if configs:
            completion_rows = db.execute(
                select(
                    WashingDailyReport.plant_id,
                    WashingDailyReport.cycle_month,
                    WashingDailyReport.cycle_no,
                    func.min(WashingDailyReport.report_date),
                )
                .where(
                    WashingDailyReport.plant_id.in_(list(configs)),
                    WashingDailyReport.cycle_month >= first_month,
                    WashingDailyReport.cycle_month <= last_month,
                    WashingDailyReport.report_date <= end,
                    WashingDailyReport.cycle_completed.is_(True),
                    WashingDailyReport.review_status == "Confirmed",
                )
                .group_by(
                    WashingDailyReport.plant_id,
                    WashingDailyReport.cycle_month,
                    WashingDailyReport.cycle_no,
                )
            ).all()
            completed_cycles = {
                (plant_id, cycle_month, cycle_no): completed_on
                for plant_id, cycle_month, cycle_no, completed_on in completion_rows
            }

        cursor = start.replace(day=1)
        while cursor <= end:
            month_key = cursor.strftime("%Y-%m")
            for plant_id, config in configs.items():
                if not (config.tables_per_cycle or table_counts.get(plant_id, 0)):
                    continue
                counts = washing_counts.setdefault(
                    plant_id, {"planned": 0, "completed": 0, "pending": 0, "overdue": 0}
                )
                starts = _cycle_start_dates(cursor, config.cycle_overrides)
                dues = _cycle_due_dates(cursor, config.cycle_overrides)
                for cycle_no, (start_date, due_date) in enumerate(zip(starts, dues), 1):
                    if not start <= start_date <= end:
                        continue
                    counts["planned"] += 1
                    if completed_cycles.get((plant_id, month_key, cycle_no)):
                        counts["completed"] += 1
                    else:
                        counts["pending"] += 1
                        if due_date < end:
                            counts["overdue"] += 1
            cursor = (cursor.replace(day=28) + timedelta(days=4)).replace(day=1)

    # Module Cleaning is reported per month, so read the month the selected range ends in (never
    # past today). Picking a range inside an earlier month reports that month's cleaning, and the
    # figures still come from the one calculation the Module Cleaning page uses.
    range_month = min(end, business_today()).strftime("%Y-%m")
    checklist = _checklist_counts(db, user, plant_ids, min(end, business_today()))
    washing_monthly = _washing_rows(db, user, month=range_month)
    monthly_washing_by_plant = washing_monthly or {}
    engineers = site_engineers_by_plant(db, plant_ids)
    washers = washing_assignees_by_plant(db, plant_ids)
    responsible = responsibilities_by_plant(db, plant_ids)
    rows = []
    for plant in plants:
        range_washing = washing_counts.get(plant.id)
        monthly_washing = monthly_washing_by_plant.get(str(plant.id))
        profile = build_profile(
            plant,
            issue_counts.get(plant.id, {"openIssues": 0, "closedIssues": 0, "criticalIssues": 0, "mediumIssues": 0,
                                        "unsolvedIssues": 0, "inProgressIssues": 0}),
            pm_counts.get(plant.id),
            monthly_washing if monthly_washing is not None else range_washing,
            None,
        )
        # Module Cleaning is reported for the month, not for the selected date range: its
        # percentage and its completed / pending / overdue counts all come from the same monthly
        # calculation the Module Cleaning page shows, so the two can never disagree. (The counts
        # used to be narrowed to the range while the percentage stayed monthly, which made the
        # tile contradict itself.)
        if monthly_washing is None and washing_monthly is None \
                and profile["washing"].get("compliancePercent") is not None:
            profile["washing"]["compliancePercent"] = None
            profile["washing"]["cycleCompliancePercent"] = None
        profile["pmChecklist"] = checklist.get(plant.id)
        rows.append({
            "plant": plant_out(plant, engineers.get(plant.id, []), washers.get(plant.id, ""), user, responsible.get(plant.id)),
            "profile": profile,
        })
    totals = aggregate(rows)
    totals.update({
        "plantsCleanedToday": len(reported_plant_ids),
        "eligiblePlants": len(configs),
        "pvTablesCleaned": pv_tables_cleaned,
        "totalPvTables": total_pv_tables,
        "pvTablesCleanedPercent": pv_tables_percent,
        "pvTablesCleanedPercentTarget": pv_tables_percent_target,
        "pvTablesCleanedPercentPrevious": pv_tables_percent_previous,
        "productivityActual": productivity_actual,
        "productivityTarget": productivity_target,
        "productivityUnit": "tables/person/day",
        "issuesRaisedToday": int(raised_today),
        "issuesSolvedToday": solved_today,
    })
    return {
        "rows": rows,
        "totals": totals,
        "startDate": start.isoformat(),
        "endDate": end.isoformat(),
        # The browser needs the business date to drive its own date controls. Sending it here lets
        # the Overview open on one request instead of reading the whole portfolio first just to
        # learn today's date.
        "businessDate": business_today().isoformat(),
        "dataVersion": version,
        "scope": "assigned" if user.role in {"Site Engineer", "Supervisor"} else "portfolio",
        "warnings": ["washing_unavailable"] if washing_monthly is None else [],
    }


def _trend_buckets(start: date, end: date) -> tuple[str, list[date]]:
    days = (end - start).days + 1
    if days <= 31:
        return "day", [start + timedelta(days=offset) for offset in range(days)]
    if days <= 366:
        count = (days + 6) // 7
        return "week", [start + timedelta(days=offset * 7) for offset in range(count)]
    buckets = []
    current = start.replace(day=1)
    while current <= end:
        buckets.append(current)
        current = (current.replace(day=28) + timedelta(days=4)).replace(day=1)
    return "month", buckets


def _trend_bucket_index(day: date, start: date, bucket: str) -> int:
    if bucket == "day":
        return (day - start).days
    if bucket == "week":
        return (day - start).days // 7
    return (day.year - start.year) * 12 + day.month - start.month


def _trend_day_expression(db: Session, column):
    if db.bind and db.bind.dialect.name == "postgresql":
        return func.date(column.op("AT TIME ZONE")("Asia/Kolkata"))
    return func.date(column)


def _trend_day(value: Any) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


def _add_trend_value(values: list[int], day_value: Any, start: date, bucket: str, amount: int) -> None:
    day = _trend_day(day_value)
    index = _trend_bucket_index(day, start, bucket)
    if 0 <= index < len(values):
        values[index] += amount


def portfolio_trend(
    db: Session,
    plant_ids: list[UUID],
    start: date,
    end: date,
) -> dict[str, Any]:
    """Return date buckets for PM/washing compliance and the issues still active at the end of each bucket."""
    bucket, dates = _trend_buckets(start, end)
    pm_expected = [0] * len(dates)
    pm_on_time = [0] * len(dates)
    washing_expected = [0] * len(dates)
    washing_on_time = [0] * len(dates)
    active_issues = [0] * len(dates)
    solved_issues = [0] * len(dates)
    if plant_ids:
        due_day = func.coalesce(OMTask.planned_due_on, OMTask.due_on)
        pm_rows = db.execute(
            select(
                due_day.label("event_day"),
                func.count().label("expected"),
                func.sum(case((
                    (OMTask.status == "Completed") &
                    OMTask.actual_completed_on.is_not(None) &
                    (OMTask.actual_completed_on <= due_day),
                    1,
                ), else_=0)).label("on_time"),
            )
            .where(
                OMTask.plant_id.in_(plant_ids),
                OMTask.status != "Cancelled",
                due_day >= start,
                due_day <= end,
            )
            .group_by(due_day)
        ).all()
        for row in pm_rows:
            index = _trend_bucket_index(_trend_day(row.event_day), start, bucket)
            if 0 <= index < len(dates):
                pm_expected[index] += int(row.expected or 0)
                pm_on_time[index] += int(row.on_time or 0)

        from app.scheduled.washing_cycles import _cycle_due_dates

        config_rows = db.execute(
            select(WashingConfig, Plant)
            .join(Plant, Plant.id == WashingConfig.plant_id)
            .where(WashingConfig.plant_id.in_(plant_ids))
        ).all()
        configs = {plant.id: config for config, plant in config_rows}
        table_counts: dict[UUID, int] = {}
        if configs:
            for plant_id, count in db.execute(
                select(WashingTable.plant_id, func.count(WashingTable.id))
                .where(WashingTable.plant_id.in_(list(configs)))
                .group_by(WashingTable.plant_id)
            ).all():
                table_counts[plant_id] = int(count or 0)

        cycle_completions: dict[tuple[UUID, str, int], date] = {}
        if configs:
            completion_rows = db.execute(
                select(
                    WashingDailyReport.plant_id,
                    WashingDailyReport.cycle_month,
                    WashingDailyReport.cycle_no,
                    func.min(WashingDailyReport.report_date).label("completed_on"),
                )
                .where(
                    WashingDailyReport.plant_id.in_(list(configs)),
                    WashingDailyReport.cycle_month >= start.strftime("%Y-%m"),
                    WashingDailyReport.cycle_month <= end.strftime("%Y-%m"),
                    WashingDailyReport.report_date <= end,
                    WashingDailyReport.cycle_completed.is_(True),
                    WashingDailyReport.review_status == "Confirmed",
                )
                .group_by(
                    WashingDailyReport.plant_id,
                    WashingDailyReport.cycle_month,
                    WashingDailyReport.cycle_no,
                )
            ).all()
            cycle_completions = {
                (row.plant_id, row.cycle_month, row.cycle_no): row.completed_on
                for row in completion_rows
            }

        month_cursor = start.replace(day=1)
        while month_cursor <= end:
            month_key = month_cursor.strftime("%Y-%m")
            for plant_id, config in configs.items():
                if not (config.tables_per_cycle or table_counts.get(plant_id, 0)):
                    continue
                for cycle_no, due_date in enumerate(_cycle_due_dates(month_cursor, config.cycle_overrides), 1):
                    if not start <= due_date <= end:
                        continue
                    index = _trend_bucket_index(due_date, start, bucket)
                    if 0 <= index < len(dates):
                        washing_expected[index] += 1
                        completed_on = cycle_completions.get((plant_id, month_key, cycle_no))
                        if completed_on and completed_on <= due_date:
                            washing_on_time[index] += 1
            month_cursor = (month_cursor.replace(day=28) + timedelta(days=4)).replace(day=1)

        # Active issues is a running level, not a count of new tickets: an issue is active from the
        # day it occurred until it is Resolved/Closed, so it keeps showing on every later bucket
        # (including today) until then. Same scope as the Open Site Issues tile: issues that
        # occurred inside the range, so the last bucket equals that tile when the range ends today.
        issue_day = _trend_day_expression(db, Issue.occurred_at)
        start_at = datetime.combine(start, time.min, tzinfo=BUSINESS_TZ)
        end_at = datetime.combine(end + timedelta(days=1), time.min, tzinfo=BUSINESS_TZ)
        in_scope = (
            Issue.plant_id.in_(plant_ids),
            Issue.deleted_at.is_(None),
            Issue.occurred_at >= start_at,
            Issue.occurred_at < end_at,
        )
        raised_rows = db.execute(
            select(issue_day.label("event_day"), func.count().label("count"))
            .where(*in_scope).group_by(issue_day)
        ).all()
        # Resolved on the day the fix was recorded; older rows without one fall back to the
        # day the ticket was last updated. A resolution after the range end is outside the
        # buckets, so the issue still counts as active at the end date.
        solved_day = func.coalesce(Issue.fixed_on, Issue.closed_on, _trend_day_expression(db, Issue.updated_at))
        solved_rows = db.execute(
            select(solved_day.label("event_day"), func.count().label("count"))
            .where(*in_scope, Issue.status.in_(ISSUE_CLOSED_STATES)).group_by(solved_day)
        ).all()
        raised = [0] * len(dates)
        solved = [0] * len(dates)
        for row in raised_rows:
            _add_trend_value(raised, row.event_day, start, bucket, int(row.count or 0))
        for row in solved_rows:
            _add_trend_value(solved, row.event_day, start, bucket, int(row.count or 0))
        raised_so_far = solved_so_far = 0
        for index in range(len(dates)):
            raised_so_far += raised[index]
            solved_so_far += solved[index]
            active_issues[index] = max(0, raised_so_far - solved_so_far)
            solved_issues[index] = solved_so_far      # running total: the "solved so far" line

    def compliance(numerator: list[int], denominator: list[int]) -> list[int | None]:
        """Compliance so far, bucket by bucket: on-time to date over expected to date.

        Per-bucket compliance cannot be drawn as a trend. Washing has three cycle due dates in a
        month and PM only as many as there are tasks due, so on a daily range almost every bucket
        expects nothing and the series was mostly null — three dots, not a line. Running it
        cumulatively gives a reading on every bucket from the first expectation to the end of the
        range, and the last bucket is the compliance for the whole range, which is the figure the
        tiles above the chart already show.

        Buckets before anything was due stay null: nothing was expected yet, so 0% would be a
        verdict the data does not support.
        """
        values: list[int | None] = []
        complete_so_far = expected_so_far = 0
        for complete, expected in zip(numerator, denominator):
            complete_so_far += complete
            expected_so_far += expected
            values.append(round(100 * complete_so_far / expected_so_far) if expected_so_far else None)
        return values

    labels = [
        item.strftime("%d %b") if bucket != "month" else item.strftime("%b %Y")
        for item in dates
    ]
    return {
        "bucket": bucket,
        "startDate": start.isoformat(),
        "endDate": end.isoformat(),
        "labels": labels,
        "series": [
            {
                "key": "washing",
                "label": "Module Cleaning compliance",
                "axis": "percent",
                "values": compliance(washing_on_time, washing_expected),
            },
            {
                "key": "pm",
                "label": "PM compliance",
                "axis": "percent",
                "values": compliance(pm_on_time, pm_expected),
            },
            {
                "key": "issues",
                "label": "Active site issues",
                "axis": "count",
                "values": active_issues,
            },
            {
                "key": "solved",
                "label": "Solved site issues",
                "axis": "count",
                "values": solved_issues,
            },
        ],
    }


def aggregate(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Portfolio totals. A plant with no records counts as unknown, not as zero."""
    totals = {
        "totalPlants": len(rows),
        "healthyPlants": 0, "attentionPlants": 0, "criticalPlants": 0, "unknownPlants": 0,
        "openIssues": 0, "closedIssues": 0, "criticalIssues": 0, "mediumIssues": 0,
        "unsolvedIssues": 0, "inProgressIssues": 0,
        "plantsWithOpenIssues": 0,
        "pmCompleted": 0, "pmPending": 0, "pmOverdue": 0,
        "washingCompleted": 0, "washingPending": 0, "washingOverdue": 0,
        "dcCapacityMw": 0.0, "acCapacityMw": 0.0,
        "commissionedPlants": 0,
    }
    from app.scheduled.washing_cycles import cleaning_activity_metrics

    cycle_work: dict[int, dict[str, int]] = {n: {"done": 0, "due": 0, "plants": 0} for n in (1, 2, 3)}

    def add_work(target: dict[str, int], done: Any, due: Any) -> None:
        done_n = max(0, int(done or 0))
        due_n = max(0, int(due or 0))
        target["done"] += min(done_n, due_n)
        target["due"] += due_n
        target["plants"] += 1

    def work_percent(work: dict[str, int]) -> int | None:
        if not work["plants"]:
            return None
        return round(100 * work["done"] / work["due"], 1) if work["due"] else 0.0

    for row in rows:
        plant, profile = row["plant"], row["profile"]
        condition = profile.get("derivedCondition") or "unknown"
        totals[{
            "healthy": "healthyPlants", "attention": "attentionPlants",
            "critical": "criticalPlants",
        }.get(condition, "unknownPlants")] += 1

        for key in ("openIssues", "closedIssues", "criticalIssues", "mediumIssues", "unsolvedIssues", "inProgressIssues"):
            value = profile.get(key)
            if isinstance(value, int):
                totals[key] += value
        if (profile.get("openIssues") or 0) > 0:
            totals["plantsWithOpenIssues"] += 1

        for block, prefix in (("pm", "pm"), ("washing", "washing")):
            data = profile.get(block) or {}
            for field, suffix in (("completed", "Completed"), ("pending", "Pending"), ("overdue", "Overdue")):
                value = data.get(field)
                # Cleaning counts can be fractional: part of an extra wash of the whole plant.
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    totals[prefix + suffix] += value
        washing = profile.get("washing") or {}
        for grade in washing.get("cycleGrades") or []:
            cycle_no = grade.get("cycleNo")
            # Upcoming cycles carry no score and are never counted.
            if cycle_no in cycle_work and isinstance(grade.get("compliancePercent"), (int, float)) and \
                    isinstance(grade.get("tablesDue"), int):
                add_work(cycle_work[cycle_no], grade.get("tablesDone"), grade.get("tablesDue"))

        if plant.get("dc_capacity_kw"):
            totals["dcCapacityMw"] += plant["dc_capacity_kw"] / 1000
        if plant.get("ac_capacity_kw"):
            totals["acCapacityMw"] += plant["ac_capacity_kw"] / 1000
        if plant.get("commissioned_on"):
            totals["commissionedPlants"] += 1

    pm_total = totals["pmCompleted"] + totals["pmPending"] + totals["pmOverdue"]
    totals["pmCompliancePercent"] = _percent(totals["pmCompleted"], pm_total)
    checks = [row["profile"]["pmChecklist"] for row in rows if row["profile"].get("pmChecklist")]
    totals["pmChecklist"] = None
    if checks:
        totals["pmChecklist"] = {"month": checks[0]["month"], **{
            key: sum(item[key] for item in checks) for key in ("scheduled", "approved", "pendingApproval", "overdue")}}
        item = totals["pmChecklist"]
        item["approvedPercent"] = _percent(item["approved"], item["scheduled"])
    # The tile reads one calculation, the same one the Module Cleaning page shows: each plant's
    # monthly activity counts, aggregated. (The per-row completed/pending above may have been
    # narrowed to the selected date range, which would not agree with the monthly percentage.)
    washing_blocks = [(row["profile"].get("washing") or {}) for row in rows]
    monthly = [(block.get("monthlyActivities") or {}) for block in washing_blocks]
    washing_planned = sum(int(item.get("planned") or 0) for item in monthly)
    single_plant = len(rows) == 1
    if washing_planned:
        # Cycles achieved, counting a part-finished cycle by how much of it is cleaned, so the
        # tile moves with the work rather than only when a cycle closes. Across plants each plant
        # counts at most its own plan, so one plant's extra cannot hide another's shortfall.
        def plant_progress(index):
            block = washing_blocks[index]
            done = block.get("monthlyCycleProgress")
            if not isinstance(done, (int, float)):
                done = monthly[index].get("completed") or 0
            return float(done)

        washing_done = sum(
            plant_progress(index) if single_plant
            else min(plant_progress(index), int(monthly[index].get("planned") or 0))
            for index in range(len(monthly))
        )
        washing_over = sum(int(item.get("overdue") or 0) for item in monthly)
    else:   # no monthly figures (an older payload): fall back to the row counts
        washing_planned = totals["washingCompleted"] + totals["washingPending"]
        washing_done = totals["washingCompleted"]
        washing_over = totals["washingOverdue"]
    washing_metrics = cleaning_activity_metrics(
        washing_done, washing_planned, washing_over,
        # Extra cleaning reads above 100% only when a single plant is in view.
        allow_extra=single_plant,
    )
    totals["washingCompliancePercent"] = washing_metrics["compliance_percent"]
    totals["washingWork"] = {
        "done": washing_metrics["completed"],
        "completed": totals["washingCompleted"],   # whole finished activities, for the legend
        "due": washing_metrics["planned"],
        "pending": washing_metrics["pending"],
        "overdue": washing_metrics["overdue"],
        "plants": sum(1 for row in rows
                      if (row["profile"].get("washing") or {}).get("monthlyActivities", {}).get("planned", 0) > 0),
    }
    totals["washingCycleWork"] = {str(n): work for n, work in cycle_work.items()}
    totals["washingCycleCompliancePercentByCycle"] = {
        str(cycle_no): work_percent(work) for cycle_no, work in cycle_work.items()
    }
    totals["dcCapacityMw"] = round(totals["dcCapacityMw"], 2)
    totals["acCapacityMw"] = round(totals["acCapacityMw"], 2)
    return totals


# ── Activity feed ───────────────────────────────────────────────────────────

def activity(db: Session, user: User, plant_ids: list[UUID], limit: int = 25) -> list[dict[str, Any]]:
    """Recent real events: issue opens/closes and PM completions. Bounded."""
    if not plant_ids:
        return []
    limit = max(1, min(int(limit), 100))
    since = business_today() - timedelta(days=ACTIVITY_WINDOW_DAYS)
    codes, names = _plant_labels(db, plant_ids)

    events: list[dict[str, Any]] = []

    issue_rows = db.execute(
        select(Issue.plant_id, Issue.ticket_no, Issue.status, Issue.severity,
               Issue.description, Issue.updated_at, Issue.vertical)
        .where(Issue.plant_id.in_(plant_ids), Issue.updated_at.is_not(None))
        .order_by(Issue.updated_at.desc())
        .limit(limit * 2)
    ).all()
    for row in issue_rows:
        closed = row.status in ISSUE_CLOSED_STATES
        events.append({
            "kind": "issue.closed" if closed else "issue.opened",
            "title": f"{row.ticket_no} — {(row.description or '').strip()[:90] or 'Site issue'}",
            "status": row.status,
            "severity": "Critical" if row.severity in SEVERITY_CRITICAL else "Medium",
            "category": row.vertical or "",
            "at": row.updated_at.isoformat() if row.updated_at else None,
            "plantSiteCode": codes.get(row.plant_id),
            "plantName": names.get(row.plant_id),
            "source": "database",
        })

    task_rows = db.execute(
        select(OMTask.plant_id, OMTask.work_order_no, OMTask.task_name, OMTask.status,
               OMTask.actual_completed_on, OMTask.updated_at)
        .where(
            OMTask.plant_id.in_(plant_ids),
            or_(OMTask.actual_completed_on >= since, OMTask.status.in_(PM_OPEN_STATES)),
        )
        .order_by(OMTask.updated_at.desc())
        .limit(limit * 2)
    ).all()
    for row in task_rows:
        events.append({
            "kind": "pm.completed" if row.status == "Completed" else "pm.scheduled",
            "title": f"{row.work_order_no} — {row.task_name}",
            "status": row.status,
            "severity": None,
            "category": "Preventive Maintenance",
            "at": row.updated_at.isoformat() if row.updated_at else None,
            "plantSiteCode": codes.get(row.plant_id),
            "plantName": names.get(row.plant_id),
            "source": "database",
        })

    events = [e for e in events if e["at"]]
    events.sort(key=lambda e: e["at"], reverse=True)
    return events[:limit]


# ── Calendar ────────────────────────────────────────────────────────────────

CALENDAR_LIMIT = 4000


def _plant_labels(db: Session, plant_ids: list[UUID]) -> tuple[dict[UUID, str], dict[UUID, str]]:
    """Site code and name per plant in one round trip (was two separate queries)."""
    codes: dict[UUID, str] = {}
    names: dict[UUID, str] = {}
    for plant_id, site_code, plant_name in db.execute(
        select(Plant.id, Plant.site_code, Plant.plant_name).where(Plant.id.in_(plant_ids))
    ).all():
        codes[plant_id] = site_code
        names[plant_id] = plant_name
    return codes, names


# How far either side of the business month the PM month index looks. Bounds the response to at
# most 2 * PM_MONTH_INDEX_MONTHS + 1 entries however much work is loaded.
PM_MONTH_INDEX_MONTHS = 36


def _shift_month(anchor: date, months: int) -> date:
    """The first of the month ``months`` away from ``anchor``'s month."""
    index = anchor.year * 12 + (anchor.month - 1) + months
    return date(index // 12, index % 12 + 1, 1)


def pm_months(db: Session, plant_ids: list[UUID]) -> list[dict[str, Any]]:
    """Which months hold PM work for these plants, earliest first, as ``[{"month", "count"}]``.

    The PM portfolio page needs this to open on a month that has something in it and to bound its
    month picker: PM is forward-looking work, and a plan loaded for next year must be reachable.
    Grouped by due date rather than by a formatted month so the same query runs on PostgreSQL and
    SQLite; the window keeps the group count in the low hundreds.
    """
    if not plant_ids:
        return []
    today = business_today()
    first = _shift_month(today, -PM_MONTH_INDEX_MONTHS)
    last = _shift_month(today, PM_MONTH_INDEX_MONTHS + 1) - timedelta(days=1)
    due = func.coalesce(OMTask.planned_due_on, OMTask.due_on)
    counts: dict[str, int] = {}
    for row in db.execute(
        select(due.label("due_on"), func.count().label("total"))
        .where(OMTask.plant_id.in_(plant_ids), due >= first, due <= last,
               OMTask.status.not_in(("Cancelled",)))
        .group_by(due)
    ).all():
        if row.due_on is None:
            continue
        key = row.due_on.strftime("%Y-%m") if hasattr(row.due_on, "strftime") else str(row.due_on)[:7]
        counts[key] = counts.get(key, 0) + int(row.total or 0)
    return [{"month": key, "count": counts[key]} for key in sorted(counts)]


def calendar_page(db: Session, user: User, kind: str, month: str, plant_ids: list[UUID],
                  limit: int = CALENDAR_LIMIT, include_months: bool = False) -> dict[str, Any]:
    """``calendar`` plus whether the month held more than ``limit`` entries, so a capped month is never shown as
    complete. One extra row is read to tell.

    ``include_months`` adds the PM month index (see :func:`pm_months`). It is opt-in so the operations
    calendar, which asks for one month at a time and does not need it, pays nothing for it.
    """
    entries = calendar(db, user, kind, month, plant_ids, limit=limit + 1)
    page: dict[str, Any] = {"entries": entries[:limit], "truncated": len(entries) > limit, "limit": limit}
    if include_months and kind == "pm":
        page["months"] = pm_months(db, plant_ids)
    return page


def _cycle_plan_calendar(
    db: Session,
    user: User,
    plant_ids: list[UUID],
    first: date,
    last: date,
    codes: dict[UUID, str],
    names: dict[UUID, str],
    limit: int,
) -> list[dict[str, Any]]:
    """Calendar markers for authorized plans, including nominal and chained work days."""
    if user.role not in {"O&M Head", "Assignee", "Site Engineer", "Supervisor"} or not plant_ids or limit <= 0:
        return []

    derived: dict[UUID, dict[str, int]] = {}
    for plant_id, total, per_day in db.execute(
        select(PMUnitConfig.plant_id, PMUnitConfig.total_units, PMUnitConfig.units_per_day)
        .where(
            PMUnitConfig.plant_id.in_(plant_ids),
            func.lower(PMUnitConfig.equipment_type) == "inverter",
        )
    ):
        if total and per_day and per_day > 0:
            derived.setdefault(plant_id, {})["Inverter"] = -(-total // per_day)

    plans = db.scalars(
        select(PMCyclePlan)
        .where(PMCyclePlan.plant_id.in_(plant_ids))
        .order_by(PMCyclePlan.plant_id)
    )
    from app.pmplan.recurrence import START_MONTH

    entries: list[dict[str, Any]] = []
    for row in plans:
        if not row.phases:
            continue
        phases = resolve_cycle(row.phases, derived.get(row.plant_id))
        for phase_index, phase in enumerate(phases):
            equipment = phase["equipment_types"]
            if not equipment:
                continue
            nominal_start = first + timedelta(
                days=effective_start_day(phase, first) - 1
            )
            chained = chained_window(equipment[0], first, cycle=phases)
            step_days = int(phase["step_days"])
            visible_days = max(0, (last - nominal_start).days // step_days + 1)
            for work_day in range(min(int(phase["days"]), visible_days)):
                nominal_date = nominal_start + timedelta(days=work_day * step_days)
                scheduled_date = chained["start"] + timedelta(
                    days=work_day * step_days
                )
                if nominal_date > last and scheduled_date > last:
                    continue
                tracking_categories = (
                    phase.get("tracking_categories") if first >= START_MONTH else None
                ) or [phase["phase"]]
                for category_index, tracking_category in enumerate(tracking_categories):
                    activity_id = f"{row.id}:{phase_index}:{work_day}:{category_index}"
                    base = {
                        "planActivityId": activity_id,
                        "planPhase": tracking_category,
                        "trackingCategories": [tracking_category],
                        "categories": list(equipment),
                        "equipmentType": tracking_category,
                        "frequency": "Monthly cycle",
                        "title": tracking_category,
                        "taskName": tracking_category,
                        "status": "Planned",
                        "reference": "Cycle plan",
                        "plantSiteCode": codes.get(row.plant_id),
                        "plantName": names.get(row.plant_id),
                        "plannedDate": nominal_date.isoformat(),
                        "scheduledDate": scheduled_date.isoformat(),
                        "source": "cycle_plan",
                    }
                    if first <= nominal_date <= last:
                        entries.append({
                            **base,
                            "id": activity_id + ":planned",
                            "date": nominal_date.isoformat(),
                            "cyclePlanState": "planned",
                        })
                    if scheduled_date != nominal_date and first <= scheduled_date <= last:
                        entries.append({
                            **base,
                            "id": activity_id + ":chained",
                            "date": scheduled_date.isoformat(),
                            "cyclePlanState": "chained",
                        })
    return sorted(
        entries,
        key=lambda event: (
            event["date"], event.get("plantName") or "", event.get("title") or "",
            event["id"],
        ),
    )[:limit]


def calendar(db: Session, user: User, kind: str, month: str, plant_ids: list[UUID],
             limit: int = CALENDAR_LIMIT, *, scheduled_date: date | None = None) -> list[dict[str, Any]]:
    """Dated PM/Washing records and authorized PM cycle-plan days for one month."""
    if kind not in {"pm", "washing"}:
        raise ValueError("Calendar activity requires kind=pm or kind=washing")
    try:
        year_s, month_s = month.split("-")
        year, month_no = int(year_s), int(month_s)
        first = date(year, month_no, 1)
    except (ValueError, AttributeError):
        raise ValueError("Calendar activity requires a YYYY-MM month")
    last = date(year + (month_no == 12), (month_no % 12) + 1, 1) - timedelta(days=1)
    if not plant_ids:
        return []

    codes, names = _plant_labels(db, plant_ids)
    today = business_today()

    if kind == "pm":
        due = func.coalesce(OMTask.planned_due_on, OMTask.due_on)
        # The assignee is a user record where one is set; assignee_text is the free-text fallback for
        # work booked against a name the portal has no account for.
        assignee = aliased(User)
        rows = db.execute(
            select(OMTask.id, OMTask.plant_id, OMTask.work_order_no, OMTask.task_name,
                   OMTask.task_type, OMTask.frequency, OMTask.status, due.label("due_on"), OMTask.actual_completed_on,
                   OMTask.assignee_text, OMTask.unit_no, OMTask.total_units,
                   assignee.display_name.label("assignee_name"))
            .outerjoin(assignee, assignee.id == OMTask.assignee_user_id)
            .where(OMTask.plant_id.in_(plant_ids), due >= (scheduled_date or first), due <= (scheduled_date or last))
            .order_by(due, OMTask.id)
            .limit(limit)
        ).all()
        out = []
        for row in rows:
            overdue = (
                row.due_on and row.due_on < today and row.status not in PM_CLOSED_STATES
            )
            status = "Overdue" if overdue else row.status
            out.append({
                "id": str(row.id),
                "kind": "pm.overdue" if overdue else ("pm.completed" if row.status == "Completed" else "pm.scheduled"),
                "title": row.task_name + (f" · unit {row.unit_no}/{row.total_units}" if row.unit_no and row.total_units else ""),
                "taskName": row.task_name,
                "reference": row.work_order_no,
                "equipmentType": row.task_type or "",
                "frequency": row.frequency or "",
                "unitNo": row.unit_no,
                "totalUnits": row.total_units,
                "status": status,
                "assignee": (row.assignee_name or row.assignee_text or ""),
                "date": row.due_on.isoformat(),
                "completedOn": row.actual_completed_on.isoformat() if row.actual_completed_on else None,
                "plantSiteCode": codes.get(row.plant_id),
                "plantName": names.get(row.plant_id),
                "source": "database",
            })
        out.extend(entry for entry in _cycle_plan_calendar(db, user, plant_ids, first, last, codes, names, limit)
                   if scheduled_date is None or entry["date"] == scheduled_date.isoformat())
        return sorted(
            out,
            key=lambda event: (
                event["date"], event.get("plantName") or "", event.get("title") or "",
                event.get("source") or "",
            ),
        )[:limit]

    from app.core.models import WashingDailyReport
    from app.scheduled.washing_cycles import format_table_codes

    rows = db.execute(
        select(WashingDailyReport.id, WashingDailyReport.plant_id, WashingDailyReport.report_date,
               WashingDailyReport.job_status, WashingDailyReport.cycle_no, WashingDailyReport.tables_cleaned,
               WashingDailyReport.review_status, WashingDailyReport.reported_by,
               WashingDailyReport.exception_reason, WashingDailyReport.cycle_completed,
               WashingDailyReport.cleaned_table_codes)
        .where(
            WashingDailyReport.plant_id.in_(plant_ids),
            WashingDailyReport.report_date >= first,
            WashingDailyReport.report_date <= last,
        )
        .order_by(WashingDailyReport.report_date, WashingDailyReport.id)
        .limit(limit)
    ).all()
    return [
        {
            "id": str(row.id),
            "kind": "washing.excused" if row.exception_reason else (
                "washing.done" if row.cycle_completed else "washing.reported"
            ),
            "title": f"Cycle {row.cycle_no} · {row.tables_cleaned} tables cleaned",
            "reference": f"Cycle {row.cycle_no}",
            "status": row.review_status or row.job_status,
            "assignee": row.reported_by or "",
            "date": row.report_date.isoformat(),
            "exceptionReason": row.exception_reason,
            "tablesCleaned": row.tables_cleaned,
            "tablesList": format_table_codes(row.cleaned_table_codes),
            "plantSiteCode": codes.get(row.plant_id),
            "plantName": names.get(row.plant_id),
            "source": "database",
        }
        for row in rows
    ]