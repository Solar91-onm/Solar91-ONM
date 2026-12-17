"""Preventive Maintenance planning: templates, quick add, and Excel plan import.

One code path builds tasks (`_plan_tasks` + `_create_tasks`) for all three entry points:
  * POST /api/pm-plan/tasks                 - "Add PM task" form (optionally saves a template)
  * POST /api/pm-plan/templates/{id}/apply  - run a saved template on chosen plants
  * POST /api/pm-plan/import                - Excel plan (dry_run first, then commit)

A task is created per plant, and per unit when `per_unit` is on. Unit counts come from the
plant's PM unit configuration (`pm_unit_config`); if a plant has none configured, the
sheet's "No. of units" is used; otherwise one task per plant.
"""
from __future__ import annotations

import io
import csv
import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, File, HTTPException, Query, Response, UploadFile
from openpyxl import load_workbook
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.timeutil import business_today, log_stamp
from app.core.database import get_db
from app.core.models import (AuditLog, OMTask, NotificationPreference, PMCyclePlan, PMScopeConfig, PMTemplate,
                             PMUnitConfig, Plant, PlantResponsibility, User)
from app.core.security import (
    get_current_user, plant_scope_matches, require_csrf, user_pm_assigned_plant_ids, user_scoped_plant_ids,
)
from app.plants.codes import find_plant_by_code
from app.pmplan.alerts import PM_ALERT_EVENTS, PM_TEAM_RECIPIENT_MODES, default_pm_preferences, get_pm_preferences
from app.pmplan.cycle import (CYCLE, CYCLE_DAYS, NAMED_TYPES, NOT_IN_PM, ONE_JOB_TYPES, chained_window,
                               cycle_end, in_pm, month_days, one_job, phase_for, phase_index, plan_problem,
                               resolve_cycle, window as cycle_window, window_out)
from app.pmplan import sheets as pm_sheets
from app.pmplan.units import distribute, next_cycle_id, run_daily  # noqa: F401  (next_cycle_id re-exported for the scheduled router)
from app.scheduled.schemas import ALLOWED_ASSETS, ALLOWED_FREQUENCIES

router = APIRouter(prefix="/api/pm-plan", tags=["Preventive Maintenance plan"])

SAFETY_OPTIONS = ["—", "PTW required", "LOTO required", "PTW + LOTO required"]
PLANNER_ROLES = {"O&M Head"}          # templates, apply, Excel import
CREATOR_ROLES = {"O&M Head", "Assignee"}  # quick add (Assignee: own plants only)
# Reading saved unit counts is deliberately wider than editing them: assigned-plant roles need
# these for read-only dashboards. The read is narrowed by user_scoped_plant_ids(); every write
# endpoint keeps the narrower CREATOR_ROLES.
UNIT_CONFIG_READ_ROLES = CREATOR_ROLES | {"Site Engineer", "Supervisor"}
CYCLE_PLAN_READ_ROLES = CREATOR_ROLES | {"Supervisor"}
TEMPLATE_WRITERS = {"O&M Head"}
MAX_TASKS_PER_CALL = 2000
_ASSET_BY_LOWER = {a.casefold(): a for a in ALLOWED_ASSETS}
_FREQ_BY_LOWER = {f.casefold(): f for f in ALLOWED_FREQUENCIES}
_SAFETY_BY_LOWER = {s.casefold(): s for s in SAFETY_OPTIONS}


def _not_in_pm_text(equipment_type: str) -> str:
    return f"{equipment_type} is no longer part of Preventive Maintenance"


class PMAlertEventPreference(BaseModel):
    enabled: bool
    in_app: bool
    email: bool


class PMAlertPreferencesIn(BaseModel):
    plant_id: uuid.UUID | None = None
    events: dict[str, PMAlertEventPreference] = Field(default_factory=dict)
    team_who: Literal["assignee_only", "assignee_and_head", "whole_team"] | None = None


# ───────────────────────── schemas ─────────────────────────
class Check(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    unit: str | None = Field(default=None, max_length=40)
    min: float | None = None
    max: float | None = None


class TemplateIn(BaseModel):
    equipment_type: str
    task_name: str = Field(min_length=2, max_length=255)
    steps: str | None = None
    frequency: str = "Monthly"
    safety: str = "—"
    est_hours: float | None = Field(default=None, ge=0, le=999)
    tools: str | None = None
    checks: list[Check] = Field(default_factory=list)
    units_per_day: int | None = Field(default=None, ge=1, le=500)   # default daily capacity; the plant configuration wins

    @field_validator("equipment_type")
    @classmethod
    def _type(cls, v: str) -> str:
        key = (v or "").strip().casefold()
        if key not in _ASSET_BY_LOWER:
            raise ValueError("Unsupported work category")
        if not in_pm(key):
            raise ValueError(_not_in_pm_text(_ASSET_BY_LOWER[key]))
        return _ASSET_BY_LOWER[key]

    @field_validator("frequency")
    @classmethod
    def _freq(cls, v: str) -> str:
        key = (v or "").strip().casefold()
        if key not in _FREQ_BY_LOWER:
            raise ValueError("Unsupported frequency")
        return _FREQ_BY_LOWER[key]

    @field_validator("safety")
    @classmethod
    def _safety(cls, v: str) -> str:
        key = (v or "—").strip().casefold() or "—"
        if key in {"-", "none", "n/a"}:
            key = "—"
        if key not in _SAFETY_BY_LOWER:
            raise ValueError("Unsupported safety option")
        return _SAFETY_BY_LOWER[key]


class ApplyIn(BaseModel):
    plants: list[str] = Field(min_length=1)          # site codes, names, ids, or "All plants"
    start_date: date
    assignees: list[str] = Field(default_factory=list)
    per_unit: bool = True
    units: int | None = Field(default=None, ge=1, le=500)   # legacy alias of total_units (fallback when the register is empty)
    total_units: int | None = Field(default=None, ge=1, le=500)       # Number of Units (overrides the plant configuration)
    units_per_day: int | None = Field(default=None, ge=1, le=500)     # max units maintained per day (overrides it too)
    unit_numbers: list[int] | None = None                              # subset of units to maintain this cycle
    spread_days: int | None = Field(default=None, ge=1, le=366)        # finish every unit within N days; each plant paces its own units
    save_unit_config: bool = False                                     # O&M Head: store total/per-day as the plant default
    follow_cycle: bool = False                                         # start_date is the 30-day PM cycle start; dates come from the category's phase
    dry_run: bool = False


class QuickTaskIn(TemplateIn, ApplyIn):
    save_template: bool = False
    remarks: str | None = Field(default=None, max_length=500)   # e.g. the items a Miscellaneous job covers (Street Light, ERT)


# ───────────────────────── helpers ─────────────────────────
def _require(user: User, roles: set[str], message: str) -> None:
    if user.role not in roles:
        raise HTTPException(403, message)


def _template_out(t: PMTemplate) -> dict[str, Any]:
    return {
        "id": str(t.id), "equipment_type": t.equipment_type, "task_name": t.task_name, "steps": t.steps,
        "frequency": t.frequency, "safety": t.safety or "—",
        "est_hours": float(t.est_hours) if t.est_hours is not None else None,
        "tools": t.tools, "checks": list(t.checks or []), "units_per_day": t.units_per_day,
    }


def _tpl_dict(data: TemplateIn) -> dict[str, Any]:
    return {
        "equipment_type": data.equipment_type, "task_name": data.task_name.strip(), "steps": (data.steps or "").strip() or None,
        "frequency": data.frequency, "safety": data.safety, "est_hours": data.est_hours,
        "tools": (data.tools or "").strip() or None, "checks": [c.model_dump() for c in data.checks],
        "units_per_day": data.units_per_day,
    }


def _resolve_plants(db: Session, values: list[str]) -> list[Plant]:
    vals = [v.strip() for v in values if v and v.strip()]
    if any(v.casefold() in {"all", "all plants"} for v in vals):
        return [p for p in db.scalars(select(Plant).order_by(Plant.site_code)) if (p.status or "").casefold() != "inactive"]
    found: dict[Any, Plant] = {}
    missing: list[str] = []
    for v in vals:
        plant = None
        try:
            plant = db.get(Plant, uuid.UUID(v))
        except Exception:
            plant = None
        if plant is None:
            plant = find_plant_by_code(db, v)
        if plant is None:
            plant = db.scalar(select(Plant).where(func.lower(Plant.plant_name) == v.casefold()))
        if plant is None:
            missing.append(v)
        else:
            found[plant.id] = plant
    if missing:
        raise HTTPException(422, f"Plant not found: {', '.join(missing)}")
    return list(found.values())


def _plant_config(db: Session, plant: Plant, equipment_type: str) -> PMUnitConfig | None:
    return db.scalar(select(PMUnitConfig).where(
        PMUnitConfig.plant_id == plant.id, func.lower(PMUnitConfig.equipment_type) == equipment_type.casefold()))


def _units_for(db: Session, plant: Plant, tpl: dict[str, Any], per_unit: bool, units_hint: int | None,
               plan: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Units to schedule for one plant: [{ref, unit_no, total, day}].

    Total units: request override > plant configuration > legacy hint.
    Units per day: request override > plant configuration > template default > everything on day 1.
    ACCB Panel and Miscellaneous (ONE_JOB_TYPES) are always one unit: ACCB-1 + ACCB-2 is one job.
    """
    plan = plan or {}
    etype = tpl["equipment_type"]
    if not per_unit:
        return [{"ref": None, "unit_no": None, "total": None, "day": None, "due_day": plan.get("phase_days")}]
    cfg = _plant_config(db, plant, etype)
    total = plan.get("total_units") or (cfg.total_units if cfg else None) or units_hint or 0
    if total <= 1 and not (cfg or plan.get("total_units")):
        return [{"ref": None, "unit_no": None, "total": None, "day": None,     # nothing known: one task, as before
                 "due_day": plan.get("phase_days")}]
    if one_job(etype):
        plan = {**plan, "total_units": 1, "unit_numbers": [1], "units_per_day": 1}
        total = 1
    total = max(1, total)
    nums = plan.get("unit_numbers") or list(range(1, total + 1))
    bad = [n for n in nums if n < 1 or n > total]
    if bad:
        raise HTTPException(422, f"Unit number(s) {sorted(set(bad))} are outside 1–{total} for {plant.plant_name}")
    nums = sorted(set(nums))
    # "Finish within N days" works for any plant size: 8 units in 4 days = 2 a day, 1 unit in 4 days = day 1.
    spread = plan.get("spread_days")
    per_day = plan.get("units_per_day") or (-(-len(nums) // spread) if spread else None)         or (cfg.units_per_day if cfg else None) or tpl.get("units_per_day")
    if per_day and per_day > total:
        raise HTTPException(422, f"Units per day ({per_day}) cannot exceed the number of units ({total}) for {plant.plant_name}")

    if plan.get("phase_days") and len(nums) == 1:     # PM cycle: a single unit may use its whole phase (due on the last day)
        return [{"ref": None, "unit_no": nums[0], "total": total, "day": plan["phase_days"], "offset": plan["phase_days"] - 1}]
    return [{"ref": None, "unit_no": n, "total": total, "day": d, "offset": d - 1}
            for n, d, _ in distribute(nums, per_day, date(2000, 1, 1))]


def _checks_text(checks: list[dict[str, Any]]) -> str:
    lines = []
    for c in checks or []:
        limits = []
        if c.get("min") is not None:
            limits.append(f"min {c['min']:g}")
        if c.get("max") is not None:
            limits.append(f"max {c['max']:g}")
        extra = ", ".join(x for x in [c.get("unit") or "", *limits] if x)
        lines.append(f"• {c['name']}" + (f" ({extra})" if extra else ""))
    return "\n".join(lines)


def _find_user(db: Session, cache: dict[str, User | None], name: str) -> User | None:
    key = name.strip().casefold()
    if key not in cache:
        cache[key] = db.scalar(select(User).where(
            User.is_active.is_(True), (func.lower(User.display_name) == key) | (func.lower(User.email) == key)))
    return cache[key]


def _plan_tasks(db: Session, user: User, plants: list[Plant], tpl: dict[str, Any], assignees: list[str],
                per_unit: bool, units_hint: int | None, seen: set[tuple[Any, str, int | None]],
                users_cache: dict[str, User | None], plan: dict[str, Any] | None = None) -> tuple[list[dict[str, Any]], int]:
    """Work out which tasks to create. Writes nothing. Returns (items, skipped_existing)."""
    assignees = [a.strip() for a in assignees if a and a.strip()]
    people = [(a, _find_user(db, users_cache, a)) for a in assignees]
    base_name = tpl["task_name"]
    open_units: set[tuple[Any, int]] = set()
    open_without_units: set[Any] = set()
    for row in db.execute(select(OMTask.plant_id, OMTask.task_name, OMTask.unit_no).where(
            OMTask.task_name.like(base_name + "%"), OMTask.status.not_in(["Completed", "Cancelled"]))):
        if row.task_name == base_name or row.task_name.startswith(base_name + " — "):
            if row.unit_no is None:
                open_without_units.add(row.plant_id)
            else:
                open_units.add((row.plant_id, row.unit_no))
    items: list[dict[str, Any]] = []
    skipped = 0
    n = 0
    for plant_idx, plant in enumerate(plants):
        # One assignee looks after every unit of the equipment at a plant; several assignees share plants.
        who, who_user = people[plant_idx % len(people)] if people else (None, None)
        cycle_id = uuid.uuid4().hex[:8]
        if user.role == "Assignee" and not plant_scope_matches(db, user, plant.id):
            raise HTTPException(403, f"{plant.plant_name} is outside your assigned plants")
        for p_name, p_user in people:
            if p_user and p_user.role != "Assignee":
                raise HTTPException(422, f"PM work can only be assigned to a user with the Assignee role ({p_name} is {p_user.role})")
            if p_user and p_user.role == "Assignee" and not plant_scope_matches(db, p_user, plant.id):
                raise HTTPException(422, f"{p_name} is not assigned to {plant.plant_name}")
        for u in _units_for(db, plant, tpl, per_unit, units_hint, plan):
            ref = u["ref"]
            name = base_name
            unit_no = u["unit_no"]
            key = (plant.id, name, unit_no)
            if plant.id in open_without_units or (unit_no is not None and (plant.id, unit_no) in open_units) or key in seen:
                skipped += 1
                continue
            seen.add(key)
            n += 1
            items.append({"plant": plant, "name": name, "ref": ref, "assignee": who, "assignee_user": who_user,
                          "unit_no": u["unit_no"], "total_units": u["total"], "day": u["day"], "due_day": u.get("due_day"),
                          "cycle_id": cycle_id if u["unit_no"] else None})
            if len(items) > MAX_TASKS_PER_CALL:
                raise HTTPException(422, f"Too many tasks in one go (limit {MAX_TASKS_PER_CALL}). Pick fewer plants.")
    return items, skipped


def _due_date(item: dict[str, Any], start: date) -> date:
    """When one planned task falls due: its WORKING-day ordinal placed on the phase's step spacing.

    `day` and `due_day` are always working-day ordinals (1, 2, 3, ...), so the calendar date of the
    Nth working day of a phase that runs every `step` days is start + (N - 1) * step. Computing it
    in one place keeps the stored due date, the chaining hand-off and the upload preview in step."""
    ordinal = item.get("due_day") or item.get("day") or 1
    return start + timedelta(days=(ordinal - 1) * (item.get("step") or 1))


def _create_tasks(db: Session, user: User, tpl: dict[str, Any], items: list[dict[str, Any]], start: date,
                  template_id: str | None, remarks: str | None = None) -> None:
    hours = tpl.get("est_hours")
    sop = (tpl.get("steps") or "").strip()
    checks = tpl.get("checks") or []
    if checks:
        sop = (sop + "\n\n" if sop else "") + "Readings to record:\n" + _checks_text(checks)
    first_by_user: dict[Any, str] = {}
    counts: dict[Any, int] = {}
    quantity_by_plant: dict[Any, int | None] = {}
    for it in items:
        job_start = it.get("start") or start      # PM cycle: each plant has its own turn (_fit_to_cycle)
        due = _due_date(it, job_start)
        wo = "WO-" + uuid.uuid4().hex[:10].upper()
        who_user: User | None = it["assignee_user"]
        if it["plant"].id not in quantity_by_plant:
            cfg = _plant_config(db, it["plant"], tpl["equipment_type"])
            quantity_by_plant[it["plant"].id] = cfg.total_units if cfg else None
        registered_quantity = quantity_by_plant[it["plant"].id]
        db.add(OMTask(
            work_order_no=wo, plant_id=it["plant"].id, task_name=it["name"], task_type=tpl["equipment_type"],
            frequency=tpl["frequency"], due_on=due, start_on=job_start, assignee_text=it["assignee"],
            quantity=it.get("total_units") if it.get("unit_no") is not None else registered_quantity,
            unit_no=it.get("unit_no"), total_units=it.get("total_units"), cycle_id=it.get("cycle_id"),
            cycle_day=it.get("day"), planned_due_on=due if it.get("unit_no") else None,
            assignee_user_id=who_user.id if who_user else None, status="Scheduled", sop=sop or None,
            safety=tpl.get("safety") or "—", tools=tpl.get("tools"),
            duration=f"{hours:g} hrs" if hours else "2 hrs", completion=None, evidence=[],
            problem_source="PM template",
            log=[{"at": log_stamp(),
                  "text": "Created from PM plan" + (f" — {it['day']} day workload" if it.get("unit_no") else ""),
                  "actor": user.display_name}]
                + ([{"at": log_stamp(), "text": f"Remarks: {remarks}", "actor": user.display_name}] if remarks else []),
            legacy_payload={"template_id": template_id, "checks": checks}, created_by=user.id))
        if who_user:
            first_by_user.setdefault(who_user.id, wo)
            counts[who_user.id] = counts.get(who_user.id, 0) + 1
    db.add(AuditLog(user_id=user.id, actor_name=user.display_name, action="Created PM tasks from plan", module="Scheduled O&M",
                    metadata_json={"equipment_type": tpl["equipment_type"], "task": tpl["task_name"], "count": len(items)}))
    db.flush()
    first_due = min((it.get("start") or start for it in items), default=start)
    try:
        from app.notifications.service import create_notification
        batch = uuid.uuid4().hex[:8]
        for uid, n in counts.items():
            create_notification(db, user_id=uid, event_type="task_assigned",
                                title=f"{n} PM task(s) assigned — {tpl['task_name']}",
                                message=f"{tpl['equipment_type']} · first due {first_due.isoformat()}",
                                target_type="task", target_id=first_by_user[uid], dedupe_key=f"pm-plan:{batch}:{uid}")
    except Exception:  # notifications must never block planning
        pass


def _summary(items: list[dict[str, Any]], skipped: int, dry_run: bool, db: Session | None = None,
             tpl: dict[str, Any] | None = None) -> dict[str, Any]:
    days: dict[Any, set[int]] = {}
    for i in items:
        if i.get("day"):
            days.setdefault(i["plant"].id, set()).add(i["day"])
    legacy = 0     # open tasks for this job created before unit scheduling: left untouched, but flagged
    if db is not None and tpl is not None and items:
        legacy = db.scalar(select(func.count(OMTask.id)).where(
            OMTask.plant_id.in_({i["plant"].id for i in items}), OMTask.task_type == tpl["equipment_type"],
            OMTask.task_name.like(tpl["task_name"] + "%"), OMTask.status != "Completed", OMTask.unit_no.is_(None))) or 0
    return {
        "dry_run": dry_run, "count": len(items), "skipped": skipped,
        "plants": len({i["plant"].id for i in items}),
        "days": max((len(v) for v in days.values()), default=0),
        "open_without_units": legacy,
        "sample": [{"plant": i["plant"].site_code, "name": i["name"], "assignee": i["assignee"],
                    "unit_no": i.get("unit_no"), "day": i.get("day")} for i in items[:8]],
        "skipped_plants": [],
    }


def _upsert_template(db: Session, user: User, tpl: dict[str, Any]) -> PMTemplate:
    row = db.scalar(select(PMTemplate).where(
        func.lower(PMTemplate.equipment_type) == tpl["equipment_type"].casefold(),
        func.lower(PMTemplate.task_name) == tpl["task_name"].casefold()))
    if row is None:
        row = PMTemplate(equipment_type=tpl["equipment_type"], task_name=tpl["task_name"], created_by=user.id)
        db.add(row)
    row.steps, row.frequency, row.safety = tpl["steps"], tpl["frequency"], tpl["safety"]
    row.est_hours, row.tools, row.checks = tpl["est_hours"], tpl["tools"], tpl["checks"]
    row.units_per_day = tpl.get("units_per_day")
    db.flush()
    return row


def _plan_of(payload: ApplyIn) -> dict[str, Any]:
    return {"total_units": payload.total_units, "units_per_day": payload.units_per_day,
            "unit_numbers": payload.unit_numbers, "spread_days": payload.spread_days}


def _start_and_plan(payload: ApplyIn, equipment_type: str) -> tuple[date, dict[str, Any], dict[str, Any] | None]:
    """First date and pacing for a job: as given, or from the equipment's phase of the 30-day PM cycle."""
    plan = _plan_of(payload)
    if not payload.follow_cycle:
        return payload.start_date, plan, None
    w = cycle_window(equipment_type, payload.start_date)
    plan["phase_days"] = w["days"]
    plan["spread_days"] = plan["spread_days"] or w["days"]
    return w["start"], plan, w


_UNCHAINED_FREQUENCIES = ("Daily", "Weekly")    # short-period checks are not part of the monthly phase order
# Shown wherever PM work is listed or counted for a plant with no row in pm_cycle_plans. It is a
# STATE, not a failure: 29 of 42 plants have no tracker yet and must not read as a broken portal.
PAUSED_LABEL = "PM paused - no cycle plan configured"
PAUSED_HINT = ("Configure a cycle plan for this plant to start generating PM. "
               "Work orders already generated are not affected.")


def _derived_phase_days(db: Session, plant_ids: list[Any]) -> dict[Any, dict[str, int]]:
    """{plant: {"Inverter": working days}} from pm_unit_config: ceil(total_units / units_per_day).

    The Inverter phase's length is the one a plan does not state, because it follows the plant's
    unit count rather than a number typed into the tracker."""
    out: dict[Any, dict[str, int]] = {}
    if not plant_ids:
        return out
    for pid, total, per_day in db.execute(
            select(PMUnitConfig.plant_id, PMUnitConfig.total_units, PMUnitConfig.units_per_day)
            .where(PMUnitConfig.plant_id.in_(plant_ids),
                   func.lower(PMUnitConfig.equipment_type) == "inverter")):
        if total and per_day and per_day > 0:
            out.setdefault(pid, {})["Inverter"] = -(-total // per_day)
    return out


def _plant_cycles(db: Session, plant_ids: list[Any]) -> dict[Any, list[dict[str, Any]]]:
    """Each plant's resolved cycle plan, worked out ONCE per request and passed down.

    A plant with no stored plan (or an empty one) is absent from the result: it is paused and
    generates no new PM cycles. Callers treat "not in this dict" as paused."""
    ids = list(dict.fromkeys(plant_ids))
    if not ids:
        return {}
    derived = _derived_phase_days(db, ids)
    out: dict[Any, list[dict[str, Any]]] = {}
    for row in db.scalars(select(PMCyclePlan).where(PMCyclePlan.plant_id.in_(ids))):
        if row.phases:
            out[row.plant_id] = resolve_cycle(row.phases, derived.get(row.plant_id))
    return out


def _cycle_month_start(value: date) -> date:
    """The cycle `value` belongs to: cycles run from the first day of a calendar month."""
    return value.replace(day=1)


def _booked(db: Session, plant_ids: list[Any], cycle_start: date,
            planned: list[tuple[Any, int, date]],
            cycles: dict[Any, list[dict[str, Any]]] | None = None) -> dict[Any, dict[int, date]]:
    """Last due date booked per plant and cycle phase in the cycle from `cycle_start` (its month).

    Counts PM work already in the register (any status but Cancelled, not Daily/Weekly; e.g. inverters set
    up earlier from Add PM task) plus `planned` (plant, phase, last due) from earlier rows of the same upload.
    For the Miscellaneous phase only the Miscellaneous job itself counts from the register, because that phase
    also holds every other equipment type; those count only when planned in the same request.

    A phase index means a position in ONE plant's cycle, so each plant's own plan does the lookup."""
    cycles = cycles or {}
    # A cycle is a calendar month: the 1st to that month's real last day, not a rolling 30 days.
    lo, hi = _cycle_month_start(cycle_start), cycle_end(cycle_start)
    out: dict[Any, dict[int, date]] = {}

    def add(pid: Any, idx: int, end: date) -> None:
        if lo <= end <= hi:
            row = out.setdefault(pid, {})
            row[idx] = max(row.get(idx, end), end)

    if plant_ids:
        for pid, etype, end in db.execute(
                select(OMTask.plant_id, OMTask.task_type, func.max(OMTask.due_on))
                .where(OMTask.plant_id.in_(plant_ids), OMTask.task_type.in_(NAMED_TYPES),
                       OMTask.problem_source == "PM template", OMTask.status != "Cancelled",
                       OMTask.frequency.not_in(_UNCHAINED_FREQUENCIES), OMTask.due_on.between(lo, hi))
                .group_by(OMTask.plant_id, OMTask.task_type)):
            add(pid, phase_index(etype, cycles.get(pid)), end)
    for pid, idx, end in planned:
        if pid in plant_ids:
            add(pid, idx, end)
    return out


def _fit_to_cycle(db: Session, items: list[dict[str, Any]], equipment_type: str, cycle_start: date,
                  planned: list[tuple[Any, int, date]] | None = None,
                  cycles: dict[Any, list[dict[str, Any]]] | None = None) -> dict[Any, dict[str, Any]]:
    """Give each plant's tasks its own turn in its own cycle, after the work already booked there.

    Sets item["start"] from chained_window() against that plant's plan, and item["due_day"] from the
    plant's own phase length where the job fills its phase. With `planned`, records each plant's last
    due date so later rows chain after it.

    `cycles` must already exclude paused plants; items for a plant that is not in it are dropped by
    the caller, so nothing here plans work for a plant without a tracker.

    A cycle is a calendar MONTH, so whatever date the caller asked for, the plan is laid out from the
    1st of that month: day 16 of the plan means the 16th, not 16 days after a mid-month start."""
    cycles = cycles if cycles is not None else {}
    cycle_start = _cycle_month_start(cycle_start)
    pids = list(dict.fromkeys(it["plant"].id for it in items))
    booked = _booked(db, pids, cycle_start, planned or [], cycles)
    wins = {pid: chained_window(equipment_type, cycle_start, booked.get(pid), cycles.get(pid)) for pid in pids}
    for it in items:
        pid = it["plant"].id
        cycle = cycles.get(pid)
        win = wins[pid]
        it["start"] = win["start"]
        it["step"] = win.get("step_days") or 1
        # A job that fills its phase is due on the phase's last working day, which is the plant's
        # own length, not the built-in one.
        if it.get("due_day"):
            it["due_day"] = win["days"]
        if planned is not None:
            planned.append((pid, phase_index(equipment_type, cycle), _due_date(it, it["start"])))
    return wins


def _cycle_out(nominal: dict[str, Any] | None, wins: dict[Any, dict[str, Any]], items: list[dict[str, Any]]) -> dict[str, Any]:
    """`cycle`: the first plant's turn (standard turn if nothing is created); `cycle_moved`: plants whose turn moved."""
    if not nominal:
        return {"cycle": None, "cycle_moved": []}
    names = {it["plant"].id: it["plant"].plant_name for it in items}
    first = next(iter(wins.values()), nominal)
    return {"cycle": window_out(first),
            "cycle_moved": [{"plant": names[pid], **window_out(w)} for pid, w in wins.items() if w["moved_days"]]}


def _asks_all_plants(values: list[str]) -> bool:
    return any((v or "").strip().casefold() in {"all", "all plants"} for v in values)


def _split_paused(db: Session, plants: list[Plant]) -> tuple[list[Plant], list[Plant], dict[Any, list[dict[str, Any]]]]:
    """(planned, paused, resolved cycles): which plants have a cycle plan and which do not.

    Only plants with a tracker are planned, by the O&M Head's decision. A plant with no plan is
    PAUSED: it is reported, not failed, and the work orders it already has are left alone."""
    cycles = _plant_cycles(db, [p.id for p in plants])
    return ([p for p in plants if p.id in cycles],
            [p for p in plants if p.id not in cycles], cycles)


def _paused_out(paused: list[Plant]) -> dict[str, Any]:
    """How a paused plant is reported: a state with an action, never a silent zero."""
    return {"paused": len(paused), "paused_reason": PAUSED_LABEL, "paused_hint": PAUSED_HINT,
            "paused_plants": [{"plant": p.plant_name, "site_code": p.site_code} for p in paused]}


def _equipped_plants(db: Session, plants: list[Plant], equipment_type: str) -> tuple[list[Plant], list[Plant]]:
    """For an "All plants" job, keep only plants with a saved unit count for this category.

    If no plant has a unit count configured, every plant is kept, as before, so a portfolio
    without any unit configuration still gets its jobs."""
    kind = equipment_type.casefold()
    have = {pid for (pid,) in db.execute(select(PMUnitConfig.plant_id).where(
        func.lower(PMUnitConfig.equipment_type) == kind, PMUnitConfig.total_units > 0))}
    if not have:
        return plants, []
    return [p for p in plants if p.id in have], [p for p in plants if p.id not in have]


# A field the caller did not send must stay as stored. `None` means "clear it", which is a
# different instruction, so omission cannot be spelled with None -- it is spelled with this.
KEEP: Any = object()


def _save_config(db: Session, user: User, plant: Plant, etype: str, total: int | None, per_day: int | None,
                 maker: Any = KEEP, capacity_kw: Any = KEEP) -> PMUnitConfig | None:
    if not total or not per_day:
        return None
    if per_day > total:
        raise HTTPException(422, "Units per day cannot exceed the number of units")
    row = _plant_config(db, plant, etype)
    if row is None:
        row = PMUnitConfig(plant_id=plant.id, equipment_type=etype, total_units=total, units_per_day=per_day)
        db.add(row)
    row.total_units, row.units_per_day, row.updated_by = total, per_day, user.id
    if maker is not KEEP:
        row.maker = maker
    if capacity_kw is not KEEP:
        row.capacity_kw = capacity_kw
    db.flush()
    return row


# ───────────────────────── templates ─────────────────────────
@router.get("/templates")
def list_templates(db: Annotated[Session, Depends(get_db)], user: Annotated[User, Depends(get_current_user)]):
    _require(user, CREATOR_ROLES, "PM templates are available to the O&M Head and Assignees")
    rows = db.scalars(select(PMTemplate).order_by(PMTemplate.equipment_type, PMTemplate.task_name))
    return [_template_out(t) for t in rows]


@router.post("/templates", status_code=201, dependencies=[Depends(require_csrf)])
def create_template(payload: TemplateIn, db: Annotated[Session, Depends(get_db)], user: Annotated[User, Depends(get_current_user)]):
    _require(user, TEMPLATE_WRITERS, "Only the O&M Head can manage PM templates")
    tpl = _tpl_dict(payload)
    exists = db.scalar(select(PMTemplate.id).where(
        func.lower(PMTemplate.equipment_type) == tpl["equipment_type"].casefold(),
        func.lower(PMTemplate.task_name) == tpl["task_name"].casefold()))
    if exists:
        raise HTTPException(409, "A template with this equipment type and task name already exists")
    row = _upsert_template(db, user, tpl)
    db.commit()
    return _template_out(row)


@router.put("/templates/{template_id}", dependencies=[Depends(require_csrf)])
def update_template(template_id: uuid.UUID, payload: TemplateIn, db: Annotated[Session, Depends(get_db)],
                    user: Annotated[User, Depends(get_current_user)]):
    _require(user, TEMPLATE_WRITERS, "Only the O&M Head can manage PM templates")
    row = db.get(PMTemplate, template_id)
    if not row:
        raise HTTPException(404, "Template not found")
    tpl = _tpl_dict(payload)
    row.equipment_type, row.task_name = tpl["equipment_type"], tpl["task_name"]
    row.steps, row.frequency, row.safety = tpl["steps"], tpl["frequency"], tpl["safety"]
    row.est_hours, row.tools, row.checks = tpl["est_hours"], tpl["tools"], tpl["checks"]
    row.units_per_day = tpl.get("units_per_day")
    db.commit()
    return _template_out(row)


@router.delete("/templates/{template_id}", status_code=204, dependencies=[Depends(require_csrf)])
def delete_template(template_id: uuid.UUID, db: Annotated[Session, Depends(get_db)], user: Annotated[User, Depends(get_current_user)]):
    _require(user, TEMPLATE_WRITERS, "Only the O&M Head can manage PM templates")
    row = db.get(PMTemplate, template_id)
    if not row:
        raise HTTPException(404, "Template not found")
    db.delete(row)  # tasks already created keep their own copy of the steps/readings
    db.commit()


@router.post("/templates/{template_id}/apply", dependencies=[Depends(require_csrf)])
def apply_template(template_id: uuid.UUID, payload: ApplyIn, db: Annotated[Session, Depends(get_db)],
                   user: Annotated[User, Depends(get_current_user)]):
    _require(user, PLANNER_ROLES, "Only the O&M Head can bulk-create PM tasks")
    row = db.get(PMTemplate, template_id)
    if not row:
        raise HTTPException(404, "Template not found")
    tpl = {k: v for k, v in _template_out(row).items() if k != "id"}
    if not in_pm(tpl["equipment_type"]):
        raise HTTPException(422, _not_in_pm_text(tpl["equipment_type"]))
    plants = _resolve_plants(db, payload.plants)
    without: list[Plant] = []
    if _asks_all_plants(payload.plants):
        plants, without = _equipped_plants(db, plants, tpl["equipment_type"])
    paused: list[Plant] = []
    cycles: dict[Any, list[dict[str, Any]]] = {}
    if payload.follow_cycle:          # a cycle can only be planned for a plant that has a plan
        plants, paused, cycles = _split_paused(db, plants)
    start, plan, w = _start_and_plan(payload, tpl["equipment_type"])
    items, skipped = _plan_tasks(db, user, plants, tpl, payload.assignees, payload.per_unit, payload.units, set(), {}, plan)
    wins = _fit_to_cycle(db, items, tpl["equipment_type"], payload.start_date, None, cycles) if w else {}
    if not payload.dry_run and items:
        _create_tasks(db, user, tpl, items, start, str(row.id))
        db.commit()
    return {**_summary(items, skipped, payload.dry_run, db, tpl), "skipped_plants": [p.plant_name for p in without],
            **_paused_out(paused), **_cycle_out(w, wins, items)}


# ───────────────────────── quick add ("Add PM task") ─────────────────────────
@router.post("/tasks", dependencies=[Depends(require_csrf)])
def quick_add(payload: QuickTaskIn, db: Annotated[Session, Depends(get_db)], user: Annotated[User, Depends(get_current_user)]):
    _require(user, CREATOR_ROLES, "Only the O&M Head and Assignees can add PM tasks")
    if payload.save_template:
        _require(user, TEMPLATE_WRITERS, "Only the O&M Head can save PM templates")
    tpl = _tpl_dict(payload)
    plants = _resolve_plants(db, payload.plants)
    without: list[Plant] = []
    if _asks_all_plants(payload.plants):
        # An "All plants" Inverter job goes to plants that have inverters, not to every plant in the portfolio.
        plants, without = _equipped_plants(db, plants, tpl["equipment_type"])
    if payload.save_unit_config:
        _require(user, TEMPLATE_WRITERS, "Only the O&M Head can save plant unit configuration")
    paused: list[Plant] = []
    cycles: dict[Any, list[dict[str, Any]]] = {}
    if payload.follow_cycle:          # a cycle can only be planned for a plant that has a plan
        plants, paused, cycles = _split_paused(db, plants)
    start, plan, w = _start_and_plan(payload, tpl["equipment_type"])
    items, skipped = _plan_tasks(db, user, plants, tpl, payload.assignees, payload.per_unit, payload.units, set(), {}, plan)
    wins = _fit_to_cycle(db, items, tpl["equipment_type"], payload.start_date, None, cycles) if w else {}
    if not payload.dry_run and items:
        tid = str(_upsert_template(db, user, tpl).id) if payload.save_template else None
        _create_tasks(db, user, tpl, items, start, tid, (payload.remarks or "").strip() or None)
        if payload.save_unit_config:
            spread = plan["spread_days"]
            spread_pace = -(-payload.total_units // spread) if payload.total_units and spread else None
            for plant in plants:
                _save_config(db, user, plant, tpl["equipment_type"], payload.total_units, payload.units_per_day or spread_pace or tpl.get("units_per_day"))
        db.commit()
    return {**_summary(items, skipped, payload.dry_run, db, tpl), "skipped_plants": [p.plant_name for p in without],
            **_paused_out(paused), **_cycle_out(w, wins, items)}


@router.get("/cycle")
def get_cycle(db: Annotated[Session, Depends(get_db)], user: Annotated[User, Depends(get_current_user)],
              plant: str | None = None):
    """The 30-day PM cycle used when a job or upload follows the cycle.

    With `plant`, that plant's own stored plan, or `paused` when it has none. Without one, the
    built-in cycle, which is what a caller with no plant in hand (a side template, the generic
    view) wants."""
    _require(user, CREATOR_ROLES, "The PM cycle is available to the O&M Head and Assignees")
    out: dict[str, Any] = {"cycle_days": CYCLE_DAYS, "phases": CYCLE, "one_job_types": list(ONE_JOB_TYPES),
                           "not_in_pm": list(NOT_IN_PM), "plant": None, "paused": False, "source": "default"}
    if plant is None:
        return out
    row = _resolve_plants(db, [plant])[0]
    allowed = user_scoped_plant_ids(db, user)
    if allowed is not None and row.id not in allowed:
        raise HTTPException(403, f"{row.plant_name} is outside your assigned plants")
    cycles = _plant_cycles(db, [row.id])
    plan = cycles.get(row.id)
    out.update({"plant": {"id": str(row.id), "plant": row.plant_name, "site_code": row.site_code},
                "paused": plan is None, "source": "plant" if plan else "paused",
                "phases": plan if plan else []})
    if plan is None:
        out.update({"paused_reason": PAUSED_LABEL, "paused_hint": PAUSED_HINT})
    return out


# ───────────────────────── maintenance scope library (editable by the O&M Head) ─────────────────────────
SCOPE_KEYS = ("pv", "plant", "gss")      # everything else is Miscellaneous


class ScopeIn(BaseModel):
    sections: dict[str, list[str]]
    hidden: list[str] = Field(default_factory=list)
    known: list[str] = Field(default_factory=list)   # every type the editor showed; types added later get their standard section

    @field_validator("sections")
    @classmethod
    def _sections(cls, v: dict[str, list[str]]) -> dict[str, list[str]]:
        if set(v) - set(SCOPE_KEYS):
            raise ValueError("Sections must be pv, plant or gss (Miscellaneous is everything else)")
        return {k: list(v.get(k, [])) for k in SCOPE_KEYS}


def _scope_clean(payload: ScopeIn) -> dict[str, Any]:
    seen: set[str] = set()
    sections: dict[str, list[str]] = {}
    for key in SCOPE_KEYS:
        out = []
        for name in payload.sections.get(key, []):
            canon = _ASSET_BY_LOWER.get((name or "").strip().casefold())
            if not canon:
                raise HTTPException(422, f"Unknown equipment type: {name}")
            if canon in seen:
                raise HTTPException(422, f"{canon} is listed in more than one section")
            seen.add(canon); out.append(canon)
        sections[key] = out
    hidden = []
    for name in payload.hidden:
        canon = _ASSET_BY_LOWER.get((name or "").strip().casefold())
        if not canon:
            raise HTTPException(422, f"Unknown equipment type: {name}")
        if canon in seen:
            raise HTTPException(422, f"{canon} cannot be both in a section and hidden")
        if canon not in hidden:
            hidden.append(canon)
    known = list(dict.fromkeys(c for c in (_ASSET_BY_LOWER.get((n or "").strip().casefold()) for n in payload.known) if c))
    return {"sections": sections, "hidden": hidden, "known": known}


@router.get("/scope")
def get_scope(db: Annotated[Session, Depends(get_db)], user: Annotated[User, Depends(get_current_user)]):
    # Assignees create PM jobs too and need the same equipment grouping; only the O&M Head can change it.
    _require(user, CREATOR_ROLES, "The maintenance scope is available to the O&M Head and Assignees")
    row = db.scalar(select(PMScopeConfig))
    return {"customised": bool(row and row.config), **(row.config if row and row.config else {})}


@router.put("/scope", dependencies=[Depends(require_csrf)])
def save_scope(payload: ScopeIn, db: Annotated[Session, Depends(get_db)], user: Annotated[User, Depends(get_current_user)]):
    _require(user, TEMPLATE_WRITERS, "Only the O&M Head can edit the maintenance scope")
    cfg = _scope_clean(payload)
    row = db.scalar(select(PMScopeConfig))
    if row is None:
        row = PMScopeConfig(config=cfg, updated_by=user.id)
        db.add(row)
    row.config, row.updated_by = cfg, user.id
    db.add(AuditLog(user_id=user.id, actor_name=user.display_name, action="Edited maintenance scope library", module="Scheduled O&M",
                    metadata_json={"hidden": cfg["hidden"], "sections": {k: len(v) for k, v in cfg["sections"].items()}}))
    db.commit()
    return {"customised": True, **cfg}


@router.delete("/scope", status_code=204, dependencies=[Depends(require_csrf)])
def reset_scope(db: Annotated[Session, Depends(get_db)], user: Annotated[User, Depends(get_current_user)]):
    _require(user, TEMPLATE_WRITERS, "Only the O&M Head can edit the maintenance scope")
    row = db.scalar(select(PMScopeConfig))
    if row:
        db.delete(row); db.commit()


# ───────────────────────── plant unit configuration ─────────────────────────
class UnitConfigIn(BaseModel):
    plant: str
    equipment_type: str
    total_units: int = Field(ge=1, le=500)
    units_per_day: int = Field(ge=1, le=500)
    # Optional (migration 044). OMITTED is not the same as null: an omitted field keeps the
    # stored value, an explicit null clears it. `model_fields_set` tells the two apart, so the
    # existing Inverter Health form -- which posts only the two counts -- cannot wipe them.
    maker: str | None = Field(default=None, max_length=120)
    capacity_kw: Decimal | None = Field(default=None, gt=0, max_digits=10, decimal_places=2)

    @field_validator("maker")
    @classmethod
    def _maker(cls, v: str | None) -> str | None:
        return (v or "").strip() or None

    @field_validator("equipment_type")
    @classmethod
    def _type(cls, v: str) -> str:
        key = (v or "").strip().casefold()
        if key not in _ASSET_BY_LOWER:
            raise ValueError("Unsupported work category")
        if not in_pm(key):
            raise ValueError(_not_in_pm_text(_ASSET_BY_LOWER[key]))
        return _ASSET_BY_LOWER[key]


def _config_out(c: PMUnitConfig, plant: Plant | None) -> dict[str, Any]:
    cap = max(1, c.units_per_day)
    return {"id": str(c.id), "plant_id": str(c.plant_id), "plant": plant.plant_name if plant else "",
            "site_code": plant.site_code if plant else "", "equipment_type": c.equipment_type,
            "total_units": c.total_units, "units_per_day": c.units_per_day, "days": -(-c.total_units // cap),
            "maker": c.maker, "capacity_kw": float(c.capacity_kw) if c.capacity_kw is not None else None}


@router.get("/unit-config")
def list_unit_config(db: Annotated[Session, Depends(get_db)], user: Annotated[User, Depends(get_current_user)]):
    _require(user, UNIT_CONFIG_READ_ROLES, "Unit configuration is available to the O&M team")
    plants = {p.id: p for p in db.scalars(select(Plant))}
    allowed = user_scoped_plant_ids(db, user)
    def visible(pid: Any) -> bool:
        return allowed is None or pid in allowed
    configs = [_config_out(c, plants.get(c.plant_id)) for c in db.scalars(select(PMUnitConfig))
               if visible(c.plant_id)]
    # The per-asset register is gone: the saved unit counts are the only source of unit numbers.
    return {"configs": sorted(configs, key=lambda c: (c["plant"], c["equipment_type"])), "register": []}


@router.put("/unit-config", dependencies=[Depends(require_csrf)])
def save_unit_config(payload: UnitConfigIn, db: Annotated[Session, Depends(get_db)], user: Annotated[User, Depends(get_current_user)]):
    _require(user, {"O&M Head", "Assignee"}, "Only the O&M Head or an Assignee can edit plant unit configuration")
    plant = _resolve_plants(db, [payload.plant])[0]
    if user.role == "Assignee" and not plant_scope_matches(db, user, plant.id):
        raise HTTPException(403, f"{plant.plant_name} is outside your assigned plants")
    sent = payload.model_fields_set
    row = _save_config(db, user, plant, payload.equipment_type, payload.total_units, payload.units_per_day,
                       maker=payload.maker if "maker" in sent else KEEP,
                       capacity_kw=payload.capacity_kw if "capacity_kw" in sent else KEEP)
    logged = {"plant": plant.plant_name, "equipment_type": payload.equipment_type,
              "total_units": payload.total_units, "units_per_day": payload.units_per_day}
    if "maker" in sent:
        logged["maker"] = payload.maker
    if "capacity_kw" in sent:
        logged["capacity_kw"] = float(payload.capacity_kw) if payload.capacity_kw is not None else None
    db.add(AuditLog(user_id=user.id, actor_name=user.display_name, action="Saved PM unit configuration", module="Scheduled O&M",
                    metadata_json=logged))
    db.commit()
    return _config_out(row, plant)


@router.delete("/unit-config/{config_id}", status_code=204, dependencies=[Depends(require_csrf)])
def delete_unit_config(config_id: uuid.UUID, db: Annotated[Session, Depends(get_db)], user: Annotated[User, Depends(get_current_user)]):
    _require(user, {"O&M Head", "Assignee"}, "Only the O&M Head or an Assignee can edit plant unit configuration")
    row = db.get(PMUnitConfig, config_id)
    if not row:
        raise HTTPException(404, "Configuration not found")
    if user.role == "Assignee" and not plant_scope_matches(db, user, row.plant_id):
        raise HTTPException(403, "This plant is outside your assigned plants")
    db.delete(row)      # tasks already scheduled keep their unit numbers
    db.commit()


# ───────────────────────── per-plant monthly cycle plan (migration 049) ─────────────────────────
class CyclePhaseIn(BaseModel):
    """One phase of a plant's cycle: the categories done as a single visit, and when."""
    phase: str = Field(min_length=1, max_length=120)
    area: str = "Plant side"
    categories: list[str] = Field(min_length=1, max_length=20)
    start_day: int = Field(ge=1, le=CYCLE_DAYS)
    days: int | None = Field(default=None, ge=1, le=CYCLE_DAYS)     # null on the Inverter phase (pm_unit_config)
    step_days: int = Field(default=1, ge=1, le=CYCLE_DAYS)

    @field_validator("area")
    @classmethod
    def _area(cls, v: str) -> str:
        key = (v or "").strip().casefold()
        for name in ("Plant side", "GSS side"):
            if key == name.casefold():
                return name
        raise ValueError("Area must be Plant side or GSS side")

    @field_validator("categories")
    @classmethod
    def _categories(cls, v: list[str]) -> list[str]:
        out: list[str] = []
        for name in v:
            canon = _ASSET_BY_LOWER.get((name or "").strip().casefold())
            if not canon:
                raise ValueError(f"Unknown work category: {name}")
            if not in_pm(canon):
                raise ValueError(_not_in_pm_text(canon))
            if canon not in out:
                out.append(canon)
        if not out:
            raise ValueError("Choose at least one work category")
        return out


class CyclePlanIn(BaseModel):
    phases: list[CyclePhaseIn] = Field(min_length=1, max_length=CYCLE_DAYS)
    notes: str | None = Field(default=None, max_length=2000)
    # The `updated_at` the editor loaded (null = the plant had no plan). When sent, a save is refused
    # if the stored plan has changed since, so two planners cannot silently overwrite each other.
    expected_updated_at: str | None = None


def _plan_phases(payload: CyclePlanIn) -> list[dict[str, Any]]:
    """The stored shape: exactly the keys the loader SQL writes, in the order the phases run."""
    return [{"phase": p.phase.strip(), "area": p.area, "categories": list(p.categories),
             "start_day": p.start_day, "days": p.days, "step_days": p.step_days} for p in payload.phases]


def _version(row: PMCyclePlan | None) -> str | None:
    return row.updated_at.isoformat() if row is not None and row.updated_at else None


def _cycle_plan_out(plant: Plant, phases: list[dict[str, Any]] | None, notes: str | None,
                    resolved: list[dict[str, Any]] | None, chained: list[dict[str, Any]] | None = None,
                    updated_at: str | None = None, updated_by: str | None = None,
                    can_edit: bool = False) -> dict[str, Any]:
    """A plant's plan as stored, as the engine resolves it, and (when asked) as chaining will run it.

    `updated_by` / `updated_at` are who last moved a day and when, so the tracker can say it on the
    page instead of leaving a changed schedule unattributable. `can_edit` is the caller's own right
    to change this plant's plan (O&M Head, or the Assignee of this plant)."""
    out: dict[str, Any] = {
        "plant": {"id": str(plant.id), "plant": plant.plant_name, "site_code": plant.site_code},
        "cycle_days": CYCLE_DAYS, "configured": phases is not None, "paused": phases is None,
        "phases": phases or [], "notes": notes, "resolved": resolved or [],
        "effective_from": "next cycle", "updated_at": updated_at, "updated_by": updated_by,
        "can_edit": bool(can_edit),
    }
    if phases is None:
        out.update({"paused_reason": PAUSED_LABEL, "paused_hint": PAUSED_HINT})
    if chained is not None:
        out["chained"] = chained
    return out


def _chained_preview(cycle: list[dict[str, Any]], cycle_start: date) -> list[dict[str, Any]]:
    """What the engine will actually produce once chaining is applied, so colliding phases show up.

    Nothing is booked here: this is the plan running clean, which is what a planner is checking
    against the day numbers they typed."""
    return [{**window_out(chained_window(p["equipment_types"][0], cycle_start, None, cycle)),
             "categories": list(p["equipment_types"])} for p in cycle]


def _cycle_plan_scope(db: Session, user: User, plant: Plant) -> None:
    if user.role == "Assignee":
        responsibility = db.get(PlantResponsibility, {"plant_id": plant.id, "area": "pm"})
        if responsibility is None or responsibility.assigned_user_id != user.id:
            raise HTTPException(403, f"{plant.plant_name} is outside your assigned PM plants")
    elif user.role == "Supervisor":
        if plant.id not in (user_scoped_plant_ids(db, user) or set()):
            raise HTTPException(403, f"{plant.plant_name} is outside your assigned plants")
    elif user.role != "O&M Head":
        raise HTTPException(403, f"{plant.plant_name} is outside your assigned plants")


def _can_edit_cycle_plan(db: Session, user: User, plant: Plant) -> bool:
    """Whether this caller may change THIS plant's days: the O&M Head, or its own Assignee.

    The write endpoints enforce the same thing (`CREATOR_ROLES` + `_cycle_plan_scope`); an Assignee
    edits only plants assigned to them for PM, while the O&M Head can edit the full portfolio."""
    if user.role not in CREATOR_ROLES:
        return False
    if user.role == "O&M Head":
        return True
    responsibility = db.get(PlantResponsibility, {"plant_id": plant.id, "area": "pm"})
    return responsibility is not None and responsibility.assigned_user_id == user.id


def _updated_by_name(db: Session, row: PMCyclePlan | None) -> str | None:
    """Display name of whoever last saved the plan, for "Last changed by <name> on <date>"."""
    if row is None or row.updated_by is None:
        return None
    user = db.get(User, row.updated_by)
    return user.display_name if user else None


@router.get("/cycle-plans")
def list_cycle_plans(
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_current_user)],
    assigned_plants: bool = False,
):
    """Every plant in the caller's scope with its cycle-plan state, and the paused count.

    A paused plant is listed, not hidden: the O&M Head needs to see how much of the portfolio has
    no tracker yet. Paused plants are NOT counted as zero-compliance anywhere."""
    _require(user, CYCLE_PLAN_READ_ROLES, "Cycle plans are not available to your role")
    allowed = user_scoped_plant_ids(db, user)
    if assigned_plants:
        if user.role != "Assignee":
            raise HTTPException(403, "Assigned-plant PM view is only available to Assignees")
        assigned_scope = user_pm_assigned_plant_ids(db, user)
        allowed = assigned_scope if allowed is None else allowed & assigned_scope
    plants = [p for p in db.scalars(select(Plant).order_by(Plant.site_code))
              if (allowed is None or p.id in allowed) and (p.status or "").casefold() != "inactive"]
    stored = {r.plant_id: r for r in db.scalars(select(PMCyclePlan).where(
        PMCyclePlan.plant_id.in_([p.id for p in plants]))) } if plants else {}
    rows = []
    for p in plants:
        row = stored.get(p.id)
        has = bool(row and row.phases)
        rows.append({"plant_id": str(p.id), "plant": p.plant_name, "site_code": p.site_code,
                     "configured": has, "paused": not has,
                     "phases": len(row.phases) if has else 0,
                     "notes": row.notes if row else None,
                     "updated_at": row.updated_at.isoformat() if row and row.updated_at else None})
    paused = [r for r in rows if r["paused"]]
    return {"cycle_days": CYCLE_DAYS, "plans": rows, "configured": len(rows) - len(paused),
            "paused": len(paused), "total": len(rows), "paused_reason": PAUSED_LABEL,
            "paused_hint": PAUSED_HINT, "categories": sorted(a for a in ALLOWED_ASSETS if in_pm(a)),
            "default_phases": [{"phase": p["phase"], "area": p["area"], "categories": list(p["equipment_types"]),
                                "start_day": p["start_day"],
                                "days": None if p["phase"] == "Inverter" else p["days"],
                                "step_days": p.get("step_days", 1)} for p in CYCLE]}


@router.get("/cycle-plans/{plant_key}")
def get_cycle_plan(plant_key: str, db: Annotated[Session, Depends(get_db)],
                   user: Annotated[User, Depends(get_current_user)], cycle_start: date | None = None):
    """One plant's stored plan, how it resolves, and the calendar chaining will produce for its month."""
    _require(user, CYCLE_PLAN_READ_ROLES, "Cycle plans are not available to your role")
    plant = _resolve_plants(db, [plant_key])[0]
    _cycle_plan_scope(db, user, plant)
    editable = _can_edit_cycle_plan(db, user, plant)
    row = db.scalar(select(PMCyclePlan).where(PMCyclePlan.plant_id == plant.id))
    if row and "[PM_TRACKING_START=" in (row.notes or ""):
        editable = False
    if not (row and row.phases):
        return _cycle_plan_out(plant, None, row.notes if row else None, None, updated_at=_version(row),
                               updated_by=_updated_by_name(db, row), can_edit=editable)
    resolved = _plant_cycles(db, [plant.id]).get(plant.id) or []
    start = _cycle_month_start(cycle_start or business_today())
    return _cycle_plan_out(plant, list(row.phases), row.notes, resolved, _chained_preview(resolved, start),
                           updated_at=_version(row), updated_by=_updated_by_name(db, row), can_edit=editable)


@router.put("/cycle-plans/{plant_key}", dependencies=[Depends(require_csrf)])
def save_cycle_plan(plant_key: str, payload: CyclePlanIn, db: Annotated[Session, Depends(get_db)],
                    user: Annotated[User, Depends(get_current_user)], cycle_start: date | None = None):
    """Store a plant's cycle plan. Takes effect from the NEXT cycle; work already generated is never rewritten.

    The Assignee runs the month, so they edit the days for their PM-responsibility plants as well as
    the O&M Head. `_cycle_plan_scope` enforces that assignment; a read-only UI is never the only
    thing stopping a write."""
    _require(user, CREATOR_ROLES, "Only the O&M Head or the plant's Assignee can edit a cycle plan")
    plant = _resolve_plants(db, [plant_key])[0]
    _cycle_plan_scope(db, user, plant)
    phases = _plan_phases(payload)
    problem = plan_problem(phases)
    if problem:
        raise HTTPException(422, problem)
    db.scalar(select(Plant.id).where(Plant.id == plant.id).with_for_update())
    row = db.scalar(select(PMCyclePlan).where(PMCyclePlan.plant_id == plant.id).with_for_update())
    if row and "[PM_TRACKING_START=" in (row.notes or ""):
        raise HTTPException(409, "Use Manage PM schedule for this recurring plant")
    if "expected_updated_at" in payload.model_fields_set and _version(row) != payload.expected_updated_at:
        raise HTTPException(409, f"{plant.plant_name}'s cycle plan was changed by someone else after you opened "
                                 "it. Reload it to see the latest version, then make your change again.")
    was_paused = row is None or not (row.phases or [])
    if row is None:
        row = PMCyclePlan(plant_id=plant.id, phases=phases)
        db.add(row)
    row.phases, row.notes, row.updated_by = phases, (payload.notes or "").strip() or None, user.id
    db.add(AuditLog(user_id=user.id, actor_name=user.display_name,
                    action="Saved PM cycle plan" if not was_paused else "Configured PM cycle plan",
                    module="Scheduled O&M",
                    metadata_json={"plant": plant.plant_name, "site_code": plant.site_code,
                                   "phases": len(phases),
                                   "categories": sum(len(p["categories"]) for p in phases)}))
    db.commit()
    db.refresh(row)
    resolved = _plant_cycles(db, [plant.id]).get(plant.id) or []
    start = _cycle_month_start(cycle_start or business_today())
    return _cycle_plan_out(plant, phases, row.notes, resolved, _chained_preview(resolved, start),
                           updated_at=_version(row), updated_by=user.display_name, can_edit=True)


@router.post("/cycle-plans/{plant_key}/preview", dependencies=[Depends(require_csrf)])
def preview_cycle_plan(plant_key: str, payload: CyclePlanIn, db: Annotated[Session, Depends(get_db)],
                       user: Annotated[User, Depends(get_current_user)], cycle_start: date | None = None):
    """Validate and resolve a plan WITHOUT saving it, for the editor's calendar.

    The stored plan and what the engine will really do are different things once chaining is
    applied, so the editor shows both before a planner commits a day number."""
    _require(user, CREATOR_ROLES, "Only the O&M Head or the plant's Assignee can edit a cycle plan")
    plant = _resolve_plants(db, [plant_key])[0]
    _cycle_plan_scope(db, user, plant)
    phases = _plan_phases(payload)
    problem = plan_problem(phases)
    if problem:
        raise HTTPException(422, problem)
    derived = _derived_phase_days(db, [plant.id]).get(plant.id)
    resolved = resolve_cycle(phases, derived)
    start = _cycle_month_start(cycle_start or business_today())
    return {**_cycle_plan_out(plant, phases, (payload.notes or "").strip() or None, resolved,
                              _chained_preview(resolved, start), can_edit=True),
            "saved": False, "inverter_days": (derived or {}).get("Inverter"),
            "cycle_length": month_days(start), "cycle_start": start.isoformat(),
            "cycle_end": cycle_end(start).isoformat()}


@router.delete("/cycle-plans/{plant_key}", status_code=204, dependencies=[Depends(require_csrf)])
def delete_cycle_plan(plant_key: str, db: Annotated[Session, Depends(get_db)],
                      user: Annotated[User, Depends(get_current_user)]):
    """Remove a plant's plan, which pauses it: no NEW cycles are generated for it.

    Work orders already generated are deliberately left exactly as they are -- pausing stops new
    cycles, it does not withdraw planned work."""
    _require(user, CREATOR_ROLES, "Only the O&M Head or the plant's Assignee can edit a cycle plan")
    plant = _resolve_plants(db, [plant_key])[0]
    _cycle_plan_scope(db, user, plant)
    db.scalar(select(Plant.id).where(Plant.id == plant.id).with_for_update())
    row = db.scalar(select(PMCyclePlan).where(PMCyclePlan.plant_id == plant.id).with_for_update())
    if row and "[PM_TRACKING_START=" in (row.notes or ""):
        raise HTTPException(409, "Use Manage PM schedule for this recurring plant")
    if not row:
        raise HTTPException(404, "This plant has no cycle plan")
    db.delete(row)
    db.add(AuditLog(user_id=user.id, actor_name=user.display_name, action="Paused PM cycle plan", module="Scheduled O&M",
                    metadata_json={"plant": plant.plant_name, "site_code": plant.site_code,
                                   "effect": "no new PM cycles; existing work orders untouched"}))
    db.commit()


def _check_pm_alert_preference_scope(
    db: Session,
    user: User,
    plant_id: uuid.UUID | None,
    team_rule: bool = False,
) -> None:
    if user.role not in {"O&M Head", "Assignee"}:
        raise HTTPException(403, "Your role cannot access PM alert settings")
    if team_rule and user.role != "O&M Head":
        raise HTTPException(403, "Only the O&M Head can change team alert settings")
    if plant_id is None:
        return
    if not db.get(Plant, plant_id):
        raise HTTPException(404, "Plant not found")
    allowed = user_scoped_plant_ids(db, user)
    if allowed is not None and plant_id not in allowed:
        raise HTTPException(403, "This plant is outside your PM alert settings scope")


@router.get("/alert-preferences")
def get_alert_preferences(
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_current_user)],
    plant_id: uuid.UUID | None = None,
):
    _check_pm_alert_preference_scope(db, user, plant_id)
    return {
        "module": "pm",
        "plant_id": str(plant_id) if plant_id else None,
        "defaults": default_pm_preferences(),
        "preferences": get_pm_preferences(db, user.id, plant_id),
    }


@router.put("/alert-preferences", dependencies=[Depends(require_csrf)])
def save_alert_preferences(
    payload: PMAlertPreferencesIn,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_current_user)],
):
    _check_pm_alert_preference_scope(
        db, user, payload.plant_id, team_rule="team_who" in payload.model_fields_set,
    )
    unknown_events = set(payload.events) - set(PM_ALERT_EVENTS)
    if unknown_events:
        raise HTTPException(422, f"Unknown PM alert event: {sorted(unknown_events)[0]}")
    criteria = [
        NotificationPreference.user_id == user.id,
        NotificationPreference.module == "pm",
    ]
    criteria.append(
        NotificationPreference.plant_id.is_(None)
        if payload.plant_id is None
        else NotificationPreference.plant_id == payload.plant_id
    )
    row = db.scalar(select(NotificationPreference).where(*criteria))
    if row is None:
        row = NotificationPreference(
            user_id=user.id, module="pm", plant_id=payload.plant_id, preferences={},
        )
        db.add(row)
    saved = dict(row.preferences or {})
    events = dict(saved.get("events") or {})
    for event, choice in payload.events.items():
        events[event] = choice.model_dump()
    saved["events"] = events
    if "team_who" in payload.model_fields_set:
        if payload.team_who is not None and payload.team_who not in PM_TEAM_RECIPIENT_MODES:
            raise HTTPException(422, "Choose a valid PM team recipient mode")
        saved["team_who"] = payload.team_who
    row.preferences = saved
    db.commit()
    return {
        "module": "pm",
        "plant_id": str(payload.plant_id) if payload.plant_id else None,
        "defaults": default_pm_preferences(),
        "preferences": get_pm_preferences(db, user.id, payload.plant_id),
    }


@router.post("/run-daily", dependencies=[Depends(require_csrf)])
def run_daily_now(db: Annotated[Session, Depends(get_db)], user: Annotated[User, Depends(get_current_user)]):
    """Roll missed units, send due reminders and escalations. Also runs automatically once a day."""
    _require(user, PLANNER_ROLES, "Only the O&M Head can run the daily PM job")
    return run_daily(db)


# ───────────────────────── bring old work orders in line with the PM rules ─────────────────────────
@router.post("/tidy", dependencies=[Depends(require_csrf)])
def tidy_open_work(db: Annotated[Session, Depends(get_db)], user: Annotated[User, Depends(get_current_user)],
                   dry_run: bool = True):
    """Open work orders created before NOT_IN_PM / ONE_JOB_TYPES: cancel MCCB work, cancel extra units (2, 3, ...)
    of one-job equipment and make unit 1 "1 of 1". Nothing is deleted and completed work is never touched."""
    _require(user, PLANNER_ROLES, "Only the O&M Head can apply PM rule changes to existing work orders")
    open_rows = select(OMTask).where(OMTask.status.not_in(["Completed", "Cancelled"]))
    removed = list(db.scalars(open_rows.where(func.lower(OMTask.task_type).in_([t.casefold() for t in NOT_IN_PM]))))
    one = list(db.scalars(open_rows.where(func.lower(OMTask.task_type).in_([t.casefold() for t in ONE_JOB_TYPES]),
                                          OMTask.unit_no.is_not(None),
                                          (OMTask.unit_no > 1) | (OMTask.total_units > 1))))
    extra = [t for t in one if t.unit_no > 1]
    first = [t for t in one if t.unit_no == 1]
    out = {"dry_run": dry_run, "cancelled_not_in_pm": len(removed), "cancelled_extra_units": len(extra),
           "made_single_unit": len(first),
           "by_type": _count_types(removed + extra)}
    if dry_run or not (removed or extra or first):
        return out
    for t in removed + extra:
        why = (f"{t.task_type} is no longer part of Preventive Maintenance" if t in removed
               else f"{t.task_type} is one job per plant; extra unit removed")
        t.status = "Cancelled"
        t.log = [{"at": log_stamp(), "text": f"Cancelled: {why}; kept as history", "actor": user.display_name}, *(t.log or [])]
    for t in first:
        t.total_units, t.quantity = 1, 1
        t.log = [{"at": log_stamp(), "text": f"{t.task_type} is one job per plant: now 1 of 1 unit", "actor": user.display_name},
                 *(t.log or [])]
    db.add(AuditLog(user_id=user.id, actor_name=user.display_name, action="Applied PM rule changes to open work orders",
                    module="Scheduled O&M", metadata_json={k: v for k, v in out.items() if k != "dry_run"}))
    db.commit()
    return out


def _count_types(rows: list[OMTask]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for t in rows:
        counts[t.task_type or "—"] = counts.get(t.task_type or "—", 0) + 1
    return counts


# ───────────────────────── Excel plan import ─────────────────────────
def _header_key(text: Any) -> str | None:
    h = str(text or "").strip().casefold()
    if not h:
        return None
    if "remark" in h or "current status" in h or "current situation" in h:
        return "remarks"
    if "equipment" in h:
        return "type"
    if "plant" in h:
        return "plants"
    if "per day" in h or "per-day" in h or "/day" in h or "daily capacity" in h:
        return "perday"
    if "unit" in h or "no. of" in h or "count" in h or "quantity" in h:
        return "units"
    if "how" in h or "step" in h:
        return "steps"
    if "task" in h:
        return "task"
    if "freq" in h:
        return "frequency"
    if "start" in h or "first due" in h:
        return "start"
    if "assignee" in h:
        return "assignees"
    if "safety" in h:
        return "safety"
    if "time" in h or "hour" in h:
        return "hours"
    if "reading" in h or "parameter" in h or "check" in h:
        return "checks"
    return None


def _parse_date(value: Any) -> date | None:
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    for fmt in ("%d-%m-%Y", "%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            pass
    raise ValueError(f"Start date '{text}' is not DD-MM-YYYY or YYYY-MM-DD")


def _parse_checks(text: Any) -> list[dict[str, Any]]:
    """'Heatsink temp | C | | 75 ; Insulation | MOhm | 1' -> [{name, unit, min, max}]."""
    out: list[dict[str, Any]] = []
    for part in str(text or "").replace("\n", ";").split(";"):
        if not part.strip():
            continue
        cells = [c.strip() for c in part.split("|")] + ["", "", ""]
        name, unit, lo, hi = cells[0], cells[1], cells[2], cells[3]
        try:
            out.append({"name": name, "unit": unit or None, "min": float(lo) if lo else None, "max": float(hi) if hi else None})
        except ValueError:
            raise ValueError(f"Reading '{name}': min/max must be numbers") from None
    return out


SIDE_KEYWORD = "solar91-pm-side:"      # workbook Keywords of the Plant side / GSS side templates
SIDE_AREAS = {"plant": "Plant side", "gss": "GSS side"}


def _plan_side(wb: Any) -> str | None:
    """'plant' / 'gss' for the side templates (PM_Plant_Side_Template / PM_GSS_Side_Template), else None."""
    words = str(getattr(wb.properties, "keywords", None) or "").casefold()
    side = words.split(SIDE_KEYWORD, 1)[1].split()[0].strip(",;") if SIDE_KEYWORD in words else ""
    return side if side in SIDE_AREAS else None


def _side_error(side: str | None, equipment_type: str) -> str | None:
    """A Plant side file takes no GSS-side equipment and a GSS side file only GSS-side equipment."""
    if not side:
        return None
    area = phase_for(equipment_type)["area"]
    if side == "gss" and area != "GSS side":
        return (f"'{equipment_type}' is not GSS side equipment. This is the GSS side template: use VCB - GSS side, "
                f"4 Pole - GSS side or Switchyard, or move the row to the Plant side template")
    if side == "plant" and area == "GSS side":
        return f"'{equipment_type}' is GSS side equipment. Move this row to the GSS side template"
    return None


def _read_plan(content: bytes) -> list[dict[str, Any]]:
    wb = load_workbook(io.BytesIO(content), data_only=True, read_only=True)
    side = _plan_side(wb)
    ws = wb["PM Tasks"] if "PM Tasks" in wb.sheetnames else wb[wb.sheetnames[0]]
    rows = list(ws.iter_rows(values_only=True))
    if not rows:
        raise HTTPException(422, "The sheet is empty")
    cols: dict[str, int] = {}
    for idx, head in enumerate(rows[0]):
        key = _header_key(head)
        if key and key not in cols:
            cols[key] = idx
    if "type" not in cols or "task" not in cols:
        raise HTTPException(422, "Could not find 'Equipment type' and 'Task' columns in row 1 of the PM Tasks sheet")
    out = []
    for n, raw in enumerate(rows[1:], start=2):
        cell = {k: (raw[i] if i < len(raw) else None) for k, i in cols.items()}
        if all(v in (None, "") for v in cell.values()):
            continue
        if str(cell.get("task") or "").strip().upper().startswith("EXAMPLE"):
            continue
        cell["row"] = n
        cell["side"] = side
        out.append(cell)
    return out


def _read_csv_plan(content: bytes) -> list[dict[str, Any]]:
    """Read RFC-4180 CSV with the same column names and validation as the Excel importer."""
    try:
        source = io.StringIO(content.decode("utf-8-sig"), newline="")
        rows = csv.reader(source, strict=True)
        headers = next(rows, None)
        if not headers:
            raise HTTPException(422, "The CSV file is empty")
        cols: dict[str, int] = {}
        for idx, name in enumerate(headers):
            key = _header_key(name)
            if key and key not in cols:
                cols[key] = idx
        if "type" not in cols or "task" not in cols:
            raise HTTPException(422, "CSV needs 'Equipment type' and 'Task' header columns")
        result = []
        for n, raw in enumerate(rows, start=2):
            if n > 5001:
                raise HTTPException(413, "Limit the CSV to 5000 data rows")
            cell = {k: (raw[i] if i < len(raw) else None) for k, i in cols.items()}
            if all(v in (None, "") for v in cell.values()):
                continue
            if str(cell.get("task") or "").strip().upper().startswith("EXAMPLE"):
                continue
            cell["row"] = n
            result.append(cell)
        return result
    except UnicodeDecodeError:
        raise HTTPException(422, "CSV must be UTF-8 encoded") from None
    except csv.Error:
        raise HTTPException(422, "Could not parse the CSV file; check quoting and delimiters") from None


def _clean_row(cell: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
    errors: list[str] = []
    raw_type = cell.get("type")
    if isinstance(raw_type, (int, float)):
        errors.append(f"Equipment type is the number {raw_type:g}. Type the equipment here (e.g. Inverter, pick from the dropdown) and put the count "
                      f"in the 'No. of units' column (or set it under Unit configuration)")
        raw_type = None
    equipment_type = _ASSET_BY_LOWER.get(str(raw_type or "").strip().casefold())
    if raw_type is not None and not equipment_type:
        errors.append(f"Unknown equipment type '{raw_type}'")
    elif equipment_type and not in_pm(equipment_type):
        errors.append(_not_in_pm_text(equipment_type))
        equipment_type = None
    if raw_type is None and not errors:
        errors.append("Equipment type is empty")
    task = str(cell.get("task") or "").strip()
    if len(task) < 2:
        errors.append("Task is empty")
    freq = _FREQ_BY_LOWER.get(str(cell.get("frequency") or "Monthly").strip().casefold())
    if not freq:
        errors.append(f"Unknown frequency '{cell.get('frequency')}'")
    safety_key = str(cell.get("safety") or "—").strip().casefold()
    safety_key = "—" if safety_key in {"", "-", "none", "n/a"} else safety_key
    safety = _SAFETY_BY_LOWER.get(safety_key)
    if not safety:
        errors.append(f"Unknown safety option '{cell.get('safety')}'")
    hours = None
    if cell.get("hours") not in (None, ""):
        try:
            hours = float(cell["hours"])
        except (TypeError, ValueError):
            errors.append("Est. time must be a number")
    units = None
    if cell.get("units") not in (None, ""):
        try:
            units = int(float(cell["units"]))
            if units < 1:
                raise ValueError
        except (TypeError, ValueError):
            errors.append("No. of units must be a whole number")
    per_day = None
    if cell.get("perday") not in (None, ""):
        try:
            per_day = int(float(cell["perday"]))
            if per_day < 1:
                raise ValueError
        except (TypeError, ValueError):
            errors.append("Units per day must be a whole number")
        if per_day and units and per_day > units:
            errors.append("Units per day cannot exceed No. of units")
    start = None
    try:
        start = _parse_date(cell.get("start"))
    except ValueError as exc:
        errors.append(str(exc))
    checks: list[dict[str, Any]] = []
    try:
        checks = _parse_checks(cell.get("checks"))
    except ValueError as exc:
        errors.append(str(exc))
    if len(str(cell.get("remarks") or "").strip()) > 2000:
        errors.append("Remarks must be 2000 characters or fewer")
    if errors:
        return None, errors
    tpl = {"equipment_type": equipment_type, "task_name": task, "steps": str(cell.get("steps") or "").strip() or None,
           "frequency": freq, "safety": safety, "est_hours": hours, "tools": None, "checks": checks,
           "units_per_day": per_day}
    return tpl, []


XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


@router.get("/import/template")
def pm_plan_template(db: Annotated[Session, Depends(get_db)], user: Annotated[User, Depends(get_current_user)]):
    """Blank PM plan workbook with the columns the importer accepts."""
    _require(user, PLANNER_ROLES, "Only the O&M Head can download the PM plan template")
    return Response(content=pm_sheets.template_bytes(db, user), media_type=XLSX_MEDIA_TYPE,
                    headers={"Content-Disposition": 'attachment; filename="PM_Plan_Template.xlsx"',
                             "Cache-Control": "private, no-store"})


@router.get("/export")
def pm_plan_export(db: Annotated[Session, Depends(get_db)], user: Annotated[User, Depends(get_current_user)],
                   site_code: str | None = None):
    """Download the current PM work order register for the caller's scope."""
    return Response(content=pm_sheets.export_bytes(db, user, site_code=site_code), media_type=XLSX_MEDIA_TYPE,
                    headers={"Content-Disposition": 'attachment; filename="PM_Register.xlsx"',
                             "Cache-Control": "private, no-store"})


@router.get("/tracking/summary/export")
def pm_tracking_summary_export(
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_current_user)],
    month: str = Query(...),
    assigned_plants: bool = False,
):
    """Two-sheet XLSX: plant summary + equipment matrix for one PM month."""
    if assigned_plants and user.role != "Assignee":
        raise HTTPException(403, "Assigned-plant PM export is only available to Assignees")
    return Response(
        content=pm_sheets.export_tracking_summary_bytes(db, user, month, assigned_plants=assigned_plants),
        media_type=XLSX_MEDIA_TYPE,
        headers={
            "Content-Disposition": f'attachment; filename="PM_Summary_{month}.xlsx"',
            "Cache-Control": "private, no-store",
        },
    )


@router.post("/import", dependencies=[Depends(require_csrf)])
async def import_plan(db: Annotated[Session, Depends(get_db)], user: Annotated[User, Depends(get_current_user)],
                      file: UploadFile = File(...), dry_run: bool = True, follow_cycle: bool = False,
                      cycle_start: date | None = None):
    """With follow_cycle, each row's Start date (else cycle_start) is that row's PM cycle start and the
    row's dates come from that plant's own phase for the equipment. Rows run in cycle order and each
    plant's phase starts after the earlier phases' work there (_fit_to_cycle), so a 10-day inverter
    round moves ACCB and everything after it. The Plant side / GSS side templates reject equipment of
    the other side.

    With follow_cycle, a plant with no cycle plan is paused: its rows create nothing and it is listed
    under `paused_plants`. The rest of the file still imports."""
    _require(user, PLANNER_ROLES, "Only the O&M Head can import a PM plan")
    if not (file.filename or "").lower().endswith((".xlsx", ".xlsm", ".csv")):
        raise HTTPException(422, "Upload an .xlsx, .xlsm, or .csv file")
    max_bytes = 5 * 1024 * 1024
    content = await file.read(max_bytes + 1)
    if len(content) > max_bytes:
        raise HTTPException(413, "File is larger than 5 MB")
    try:
        cells = _read_csv_plan(content) if (file.filename or "").lower().endswith(".csv") else _read_plan(content)
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(422, "Could not read the PM plan file") from None
    if not cells:
        raise HTTPException(422, "No task rows found (rows starting with EXAMPLE are ignored)")

    problems: list[dict[str, Any]] = []
    plan: list[tuple[dict[str, Any], dict[str, Any], list[Plant], list[dict[str, Any]], date]] = []
    seen: set[tuple[Any, str, int | None]] = set()
    users_cache: dict[str, User | None] = {}
    templates_only = skipped = 0
    default_start = (cycle_start if follow_cycle and cycle_start else None) or business_today() + timedelta(days=3)
    schedule: dict[tuple[str, date, date], dict[str, Any]] = {}
    planned: list[tuple[Any, int, date]] = []        # (plant, phase, last due) of rows already planned in this file
    paused_by_id: dict[Any, Plant] = {}              # plants in the file that have no cycle plan
    rows = [(cell, *_clean_row(cell)) for cell in cells]
    if follow_cycle:      # cycle order (Inverter first, GSS side last) so each equipment follows the one before it
        rows.sort(key=lambda r: phase_index(r[1]["equipment_type"]) if r[1] else -1)
    for cell, tpl, errs in rows:
        plant_text = str(cell.get("plants") or "").strip()
        plants: list[Plant] = []
        items: list[dict[str, Any]] = []
        start = default_start
        side_err = _side_error(cell.get("side"), tpl["equipment_type"]) if tpl else None
        if side_err:
            errs.append(side_err)
        elif tpl and plant_text:
            try:
                plants = _resolve_plants(db, [p for p in plant_text.split(",")])
                cycles: dict[Any, list[dict[str, Any]]] = {}
                if follow_cycle:
                    plants, row_paused, cycles = _split_paused(db, plants)
                    paused_by_id.update({p.id: p for p in row_paused})
                units_hint = None
                if cell.get("units") not in (None, ""):
                    units_hint = int(float(cell["units"]))
                assignees = [a for a in str(cell.get("assignees") or "").split(",")]
                start = _parse_date(cell.get("start")) or default_start
                row_plan: dict[str, Any] = {"total_units": units_hint, "units_per_day": tpl.get("units_per_day")}
                w = None
                if follow_cycle:
                    w = cycle_window(tpl["equipment_type"], start)
                    cycle_day1, start = start, w["start"]
                    row_plan.update(spread_days=w["days"], phase_days=w["days"])
                items, skip = _plan_tasks(db, user, plants, tpl, assignees, True, units_hint, seen, users_cache, row_plan)
                skipped += skip
                if w:
                    names = {it["plant"].id: it["plant"].plant_name for it in items}
                    for pid, pw in _fit_to_cycle(db, items, tpl["equipment_type"], cycle_day1, planned, cycles).items():
                        n_tasks = sum(1 for it in items if it["plant"].id == pid)
                        last = max(_due_date(it, it["start"]) for it in items if it["plant"].id == pid)
                        entry = schedule.setdefault((tpl["equipment_type"], pw["start"], last), {
                            "equipment_type": tpl["equipment_type"], **window_out(pw), "end": last.isoformat(),
                            "tasks": 0, "plants": []})
                        entry["tasks"] += n_tasks
                        entry["plants"].append(names[pid])
            except HTTPException as exc:
                errs.append(str(exc.detail))
        elif tpl:
            templates_only += 1
        if errs:
            problems.append({"row": cell["row"], "errors": errs})
        elif tpl:
            plan.append((cell, tpl, plants, items, start))
    problems.sort(key=lambda p: p["row"])
    if problems:
        raise HTTPException(422, {"message": f"{len(problems)} row(s) need fixing — nothing was imported", "problems": problems[:50]})

    total = sum(len(p[3]) for p in plan)
    if total > MAX_TASKS_PER_CALL:
        raise HTTPException(422, f"This file would create {total} tasks (limit {MAX_TASKS_PER_CALL}). Split it into smaller files.")
    result = {"dry_run": dry_run, "rows": len(plan), "templates": len(plan), "tasks": total, "skipped": skipped,
              "template_only_rows": templates_only, "follow_cycle": follow_cycle,
              "schedule": sorted(schedule.values(), key=lambda e: (e["start"], phase_index(e["equipment_type"]))),
              **_paused_out(sorted(paused_by_id.values(), key=lambda p: p.site_code or ""))}
    if dry_run:
        return result
    for cell, tpl, plants, items, start in plan:
        row = _upsert_template(db, user, tpl)
        if items:
            _create_tasks(db, user, tpl, items, start, str(row.id), str(cell.get("remarks") or "").strip() or None)
    db.commit()
    return result

# Monthly checklist execution; separate from planning/import and existing work orders.
from app.pmplan.tracking import router as tracking_router
router.include_router(tracking_router)

from app.pmplan.schedule_editor import router as schedule_editor_router
router.include_router(schedule_editor_router)
