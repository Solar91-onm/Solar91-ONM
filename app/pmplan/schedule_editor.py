"""Transactional editor for the permanent SQL-managed PM schedule.

Schema contract: migration 053 and app/pmplan/recurrence.py. No DDL at runtime.
Preview and commit share the same planner; the commit revalidates under locks.
"""
from __future__ import annotations

from calendar import monthrange
from datetime import date, datetime, timezone
from hashlib import sha256
import json
import re
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session, load_only

from app.core.database import get_db
from app.core.models import AuditLog, OMTask, Plant, PMCyclePlan, PMUnitConfig, SitePhoto, User
from app.core.security import get_current_user, require_csrf
from app.core.timeutil import business_today
from app.pmplan.recurrence import LOCK_KEY, START_MONTH, _add_months
from app.pmplan.tracking import CHECKLISTS, PMTrackingActivity, _bounds

router = APIRouter(prefix="/schedules", tags=["PM schedule editor"])
DB = Annotated[Session, Depends(get_db)]
Actor = Annotated[User, Depends(get_current_user)]
SINGLE = tuple(k for k in CHECKLISTS if k != "Inverter")
LABELS = {k: k + " — plant visit" for k in SINGLE}
LABELS["GSS VCB & Kiosk"] = "GSS VCB & Kiosk — GSS side"
LABELS["GSS Switchyard"] = "GSS Switchyard — GSS side"
ALIASES = {
    "Inverter": ["inverter"], "ACCB": ["accb", "accb panel"],
    "IDT Transformer": ["idt", "idt transformer", "transformer"], "VCB": ["vcb", "vcb panel"],
    "GSS VCB & Kiosk": ["gss vcb & kiosk", "gss visit", "vcb - gss side", "4 pole - gss side"],
    "GSS Switchyard": ["gss switchyard", "gss visit", "switchyard"],
    "4 Pole + ACDB": ["4 pole + acdb", "4 pole + acdb + aux. tx", "4 pole", "acdb"],
    "Aux. Transformer": ["aux. transformer", "auxiliary transformer", "aux. transformer + acdb",
                         "4 pole + acdb + aux. tx"],
    "Transmission line": ["transmission line"], "Earth pit": ["earthing", "earth pit"], "Miscellaneous": ["miscellaneous"],
}
PHASE_CATEGORIES = {
    "Inverter": ["Inverter"], "ACCB": ["ACCB Panel"], "IDT Transformer": ["Transformer"],
    "VCB": ["VCB Panel"], "GSS VCB & Kiosk": ["VCB - GSS side", "4 Pole - GSS side"],
    "GSS Switchyard": ["Switchyard"], "4 Pole + ACDB": ["4 Pole", "ACDB"],
    "Aux. Transformer": ["Aux. Transformer"], "Transmission line": ["Transmission line"],
    "Earth pit": ["Earthing"], "Miscellaneous": ["Miscellaneous"],
}


class Change(BaseModel):
    equipment: str = Field(max_length=100)
    inverter_no: int | None = Field(None, ge=1, le=1000, strict=True)
    day: int | None = Field(None, ge=1, le=31, strict=True)


class ScheduleRequest(BaseModel):
    month: str
    scope: Literal["month", "future"] = "future"
    changes: list[Change] = Field(min_length=1, max_length=1008)
    mode: Literal["create", "edit"]
    token: str | None = Field(None, max_length=64)


def _fail(message, status=409):
    raise HTTPException(status, message)


def _schedule_manager(user):
    if user.role not in {"O&M Head", "Assignee"}:
        _fail("Only an O&M Head or Assignee may manage recurring PM schedules", 403)


def _ready(db):
    if db.get_bind().dialect.name != "postgresql" or not db.scalar(text("""
        SELECT to_regclass('solar91_pm.monthly_rules') IS NOT NULL
           AND to_regclass('solar91_pm.generated_months') IS NOT NULL
           AND to_regprocedure('solar91_pm.ensure_month(date)') IS NOT NULL
    """)):
        _fail("Permanent PM recurrence SQL is not installed", 503)


def _lock(db):
    db.execute(text("SET LOCAL lock_timeout = '3s'"))
    db.execute(text("SET LOCAL statement_timeout = '20s'"))
    if not db.scalar(text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": LOCK_KEY}):
        _fail("PM recurrence or another schedule edit is running. Retry shortly.")


def _plant(db, code, lock=False):
    stmt = select(Plant).options(load_only(Plant.id, Plant.site_code, Plant.plant_name, Plant.status)).where(Plant.site_code == code)
    p = db.scalar(stmt.with_for_update() if lock else stmt)
    if p is None:
        _fail("Plant not found", 404)
    if (p.status or "").casefold() == "inactive":
        _fail(f"{code}: plant is inactive")
    return p


def _key(equipment, inverter_no=None):
    return equipment, inverter_no if equipment == "Inverter" else None


def _label(key):
    return f"Inverter {key[1]}" if key[0] == "Inverter" else key[0]


def _new_id(key):
    return f"INV {key[1]}" if key[0] == "Inverter" else LABELS[key[0]]


def _date(month, day):
    return month.replace(day=min(day, monthrange(month.year, month.month)[1]))


def _rule_rows(db, pid):
    return [dict(r) for r in db.execute(text("""
        SELECT equipment, equipment_id, day_no, inverter_no FROM solar91_pm.monthly_rules
        WHERE plant_id = CAST(:pid AS uuid) ORDER BY equipment, inverter_no, equipment_id
    """), {"pid": str(pid)}).mappings()]


def _rule_map(rows):
    result = {}
    for r in rows:
        k = _key(r["equipment"], r["inverter_no"])
        if k in result or k[0] not in CHECKLISTS or (k[0] == "Inverter" and k[1] is None):
            _fail(f"Existing rule collision or invalid equipment: {_label(k)}; reconcile before editing")
        result[k] = r
    return result


def _unit_count(db, pid, lock=False):
    """How many inverters this plant has, or 0 when none is configured yet.

    A plant that has just been added has no Inverter ``pm_unit_config`` at all. That is not a
    misconfiguration, it is a plant whose inverter count nobody has entered yet, and refusing to
    open the editor for it left a new plant with no way to be given a PM schedule at all. Zero
    means "no inverter rounds": the ten single-visit equipment types can still be scheduled, and
    the inverters are added later, by Edit, once the count is saved.

    A plant with more than one Inverter row, or a count outside 1..1000, is still refused: that
    is a real collision, and guessing which row is meant would schedule the wrong rounds.
    """
    stmt = select(PMUnitConfig).where(PMUnitConfig.plant_id == pid,
        func.lower(func.trim(PMUnitConfig.equipment_type)) == "inverter")
    configs = list(db.scalars(stmt.with_for_update() if lock else stmt))
    if not configs:
        return 0
    if len(configs) != 1 or not 1 <= configs[0].total_units <= 1000:
        _fail("Expected exactly one valid Inverter pm_unit_config (1–1000 units)")
    return configs[0].total_units


def _months(db):
    return list(db.scalars(text("SELECT month_start FROM solar91_pm.generated_months ORDER BY month_start")))


_RECORDED_FIELDS = ("inspected_on", "submitted_at", "reviewed_at", "requested_at", "authorised_at",
    "submitted_by", "reviewed_by", "requested_by", "authorised_by", "remarks", "review_note",
    "permission_reason", "authorisation_note", "submitted_name", "reviewed_name", "requested_name",
    "authorised_name")


def _protection(row, photos):
    """Why this activity cannot be re-dated: ``(code, sentence)``, or ``(None, None)``.

    ``_protected`` is the yes/no the planner needs; this is the same five rules, in the same
    order, each able to say which one it is. "Protected" on its own tells someone staring at a
    disabled dropdown nothing they can act on -- an activity held by an approval is a different
    problem from one held by a photograph, and only one of those is theirs to resolve.

    The code exists so the editor can offer the remedy for the one case that has a
    self-service one: photographs, which an O&M Head (or the plant's PM Assignee) may delete,
    after which the activity is movable again.
    """
    if row.status != "Scheduled":
        return "status", f"already {row.status.lower()}"
    if row.permission != "None":
        return "permission", f"has a permission request ({row.permission.lower()})"
    if any(not isinstance(c, dict) or c.get("result") or c.get("note") for c in (row.checklist or [])):
        return "checklist", "has checklist results recorded against it"
    recorded = [f for f in _RECORDED_FIELDS if getattr(row, f) is not None]
    if recorded:
        return "recorded", "has recorded work (" + ", ".join(recorded[:3]).replace("_", " ") + ")"
    if str(row.id) in photos:
        return "photos", "has PM photographs attached"
    return None, None


def _protection_reason(row, photos):
    return _protection(row, photos)[1]


def _protected(row, photos):
    return _protection(row, photos)[0] is not None


def _activity_key(row, rules, inverter_ids=None):
    if row.equipment != "Inverter":
        return _key(row.equipment)
    if inverter_ids is None:
        inverter_ids = {r["equipment_id"]: k for k, r in rules.items() if k[0] == "Inverter"}
    if row.equipment_id in inverter_ids:
        return inverter_ids[row.equipment_id]
    match = re.fullmatch(r"(?:INV(?:ERTER)?)[\s_-]*0*(\d+)", row.equipment_id, re.I)
    if not match:
        _fail(f"Unrecognized inverter ID {row.equipment_id}; reconcile before editing")
    return _key("Inverter", int(match.group(1)))


def _changes(payload, count):
    result = {}
    for c in payload.changes:
        if c.equipment not in CHECKLISTS or (c.equipment == "Inverter") != (c.inverter_no is not None):
            _fail(f"Invalid equipment or inverter number: {c.equipment}", 422)
        k = _key(c.equipment, c.inverter_no)
        if k in result:
            _fail(f"Duplicate equipment assignment: {_label(k)}", 422)
        if k[0] == "Inverter" and (c.day is None or not 1 <= k[1] <= count):
            _fail(f"{_label(k)}: inverter must be numbered 1..{count} and cannot be removed", 422)
        result[k] = c.day
    return result


def _validate_inverters(rules, count):
    """Creation: a day for every inverter, 1..count, and nothing else."""
    nums = {k[1] for k in rules if k[0] == "Inverter"}
    if nums != set(range(1, count + 1)):
        _fail(f"Inverter numbers must be contiguous 1..{count}; found {sorted(nums)} (pm_unit_config)", 422)


def _check_create_shape(changes, count, require_inverters=True):
    """What a plant's first schedule must contain.

    Always the ten single-visit equipment types, each with a day. Inverters as well, when the
    plant has a saved inverter count AND the caller wants them:

    * a plant with no count saved has no inverter rounds to schedule yet -- that is a new plant,
      and demanding days for inverters nobody has counted left it with no schedule at all;
    * the all-plants batch sets the ten types for every plant and leaves the inverters out on
      purpose, because each plant's count differs and the rounds belong in its own editor.

    Either way the inverters are added later, by Edit, which ``_validate_existing_inverters``
    now allows. Any inverter day that IS sent must still name a real inverter.
    """
    wants_inverters = bool(count) and require_inverters
    required = set(SINGLE) | ({"Inverter"} if wants_inverters else set())
    if any(day is None for day in changes.values()) or {k[0] for k in changes} != required:
        _fail("Creation requires " + ("every inverter and " if wants_inverters else "")
              + "all ten single-visit equipment types", 422)
    if wants_inverters or any(k[0] == "Inverter" for k in changes):
        _validate_inverters(changes, count)


def _validate_existing_inverters(rules, count):
    """Editing: no rule may name an inverter the plant does not have.

    Equality is the wrong test here. A plant created before its inverter count was saved has no
    inverter rules at all, and a plant whose count has just been raised has rules for the old
    inverters only; both are ordinary states that the editor exists to resolve, and refusing to
    open it leaves the gap it is meant to fill unreachable. A rule ABOVE the count is the
    dangerous direction -- the count was lowered and rounds were left behind for inverters that
    are gone -- and that is still refused.
    """
    nums = {k[1] for k in rules if k[0] == "Inverter"}
    extra = sorted(n for n in nums if not 1 <= n <= count)
    if extra:
        _fail(f"Inverter rules exist for {extra}, beyond the {count} configured inverters "
              f"(pm_unit_config); reconcile before editing", 422)


def _target_months(payload, selected, generated, today):
    if selected < START_MONTH:
        _fail("PM schedules start in December 2026", 422)
    if payload.mode == "create":
        if payload.scope != "future":
            _fail("Create requires recurring scope", 422)
        return generated
    if payload.scope == "month":
        if selected not in generated:
            _fail("Selected month has not been generated; use recurring scope or generate it first")
        return [selected]
    effective = max(START_MONTH, today.replace(day=1))
    if selected != effective:
        _fail(f"From now on starts {effective:%Y-%m}; select that period or use this month only")
    # ensure_month uses current rules for missing months. Never rewrite a historical gap.
    probe = START_MONTH
    while probe < effective:
        if probe not in generated:
            _fail(f"Historical month {probe:%Y-%m} is missing; generate it before changing recurring rules")
        probe = _add_months(probe, 1)
    return [m for m in generated if m >= effective]


def _read_activities(db, pid, months, rules, lock=False):
    if not months:
        return {}, set()
    stmt = select(PMTrackingActivity).where(PMTrackingActivity.plant_id == pid,
        PMTrackingActivity.scheduled_on >= min(months), PMTrackingActivity.scheduled_on < _add_months(max(months), 1))
    rows = list(db.scalars(stmt.with_for_update() if lock else stmt))
    # Single bounded photo lookup, no per-row queries.
    photos = set(db.scalars(select(SitePhoto.link_id).where(SitePhoto.plant_id == pid, SitePhoto.link_type == "pm")))
    result = {}
    inverter_ids = {r["equipment_id"]: k for k, r in rules.items() if k[0] == "Inverter"}
    for row in rows:
        month = row.scheduled_on.replace(day=1)
        if month not in months:
            continue
        k = _activity_key(row, rules, inverter_ids)
        index = (month, k)
        if index in result:
            _fail(f"{month:%Y-%m}: multiple activities for {_label(k)}; reconcile the collision first")
        result[index] = row
    return result, photos


def _legacy_conflict(tasks, month, key):
    return any((task.task_type or "").strip().lower() in ALIASES[key[0]] and
        any(d and d.replace(day=1) == month for d in (task.due_on, task.planned_due_on, task.start_on)) for task in tasks)


def _plan_operations(months, changes, rules, activities, photos, tasks):
    """Turn requested day assignments into activity operations.

    Only an O&M Head or an Assignee reaches this (``_schedule_manager``), and by product
    decision they may re-date any activity regardless of what history it carries: a visit that
    was approved, photographed, permitted or part-recorded can still be moved. Re-dating never
    deletes anything -- the activity row keeps its id, so its evidence, checklist and approval
    stay attached and travel with it, and the audit log records the before and after.

    So history no longer refuses an operation; it is reported on it as ``carried`` instead, and
    the caller surfaces that. The one thing still refused is an overlapping legacy PM work
    order, which is not a history rule: moving onto it would create a duplicate visit.
    """
    operations, refused = [], []
    for month in months:
        for k, day in changes.items():
            row = activities.get((month, k))
            target = _date(month, day) if day is not None else None
            if (row is None and target is None) or (row is not None and row.scheduled_on == target):
                continue
            detail = {"month": month.strftime("%Y-%m"), "equipment": _label(k),
                "from": row.scheduled_on.isoformat() if row else None, "to": target.isoformat() if target else None}
            code, why = _protection(row, photos) if row is not None else (None, None)
            if why is not None:
                # Moved anyway, but never silently: the batch says what it re-dated and what
                # that activity was carrying, and the audit entry keeps the same note.
                detail = {**detail, "carried": why, "carried_code": code}
            if target is not None and _legacy_conflict(tasks, month, k):
                refused.append({**detail, "reason": "Overlapping legacy PM work order"})
                continue
            equipment_id = row.equipment_id if row else rules.get(k, {}).get("equipment_id", _new_id(k))
            operations.append((k, row, target, equipment_id, detail))
    return operations, refused


def _prepare(db, plant, payload, lock=False, require_inverters=True):
    selected, _ = _bounds(payload.month)
    count = _unit_count(db, plant.id, lock)
    rules = _rule_map(_rule_rows(db, plant.id))
    generated = _months(db)
    months = _target_months(payload, selected, generated, business_today())
    changes = _changes(payload, count)
    if payload.mode == "create":
        if rules:
            _fail("Plant already has recurring PM rules; use Edit")
        if db.scalar(select(PMTrackingActivity.id).where(PMTrackingActivity.plant_id == plant.id).limit(1)):
            _fail("Plant already has PM activity history; creation refused")
        if db.scalar(select(OMTask.id).where(OMTask.plant_id == plant.id).limit(1)):
            _fail("Plant already has legacy PM work orders; reconcile history before creation")
        _check_create_shape(changes, count, require_inverters)
    else:
        if not rules:
            _fail("No recurring PM rules exist; use Create")
        _validate_existing_inverters(rules, count)
    activities, photos = _read_activities(db, plant.id, months, rules, lock)
    tasks = list(db.scalars(select(OMTask).options(load_only(OMTask.task_type, OMTask.due_on, OMTask.planned_due_on, OMTask.start_on)).where(OMTask.plant_id == plant.id))) if months else []
    ops, refused = _plan_operations(months, changes, rules, activities, photos, tasks)
    # Rule changes are explicit; a protected occurrence stays at its original date,
    # but later occurrences follow the new rule. Current month-only never changes rules.
    rule_changes = []
    if payload.scope == "future":
        for k, day in changes.items():
            old = rules.get(k)
            if (old["day_no"] if old else None) != day:
                rule_changes.append({"equipment": _label(k), "from_day": old["day_no"] if old else None, "to_day": day})
    details = [op[-1] for op in ops]
    public = {"months": [m.strftime("%Y-%m") for m in months], "changes": details,
        "refused": refused, "rule_changes": rule_changes, "scope": payload.scope}
    fingerprint = {**public, "plant": str(plant.id), "mode": payload.mode, "month": payload.month,
        "requested": [c.model_dump() for c in payload.changes], "existing_rules": list(rules.values()),
        "rows": sorted((str(r.id), r.scheduled_on.isoformat(), r.status, r.permission, _protected(r, photos)) for r in activities.values())}
    public["token"] = sha256(json.dumps(fingerprint, sort_keys=True).encode()).hexdigest()
    return public, ops, rules, changes, months


@router.get("")
def plants(db: DB, user: Actor):
    _schedule_manager(user); _ready(db)
    return [{"site_code": code, "name": name} for code, name in db.execute(select(Plant.site_code, Plant.plant_name)
        .where(or_(Plant.status.is_(None), func.lower(Plant.status) != "inactive")).order_by(Plant.plant_name))]


# ── Setting up the plants that have no PM schedule at all ───────────────────────────────────
#
# A plant added to the portfolio starts with no recurring rules, so its whole row on the PM
# matrix reads "Not planned" and every cell "Not scheduled". Until now the only way to give it a
# schedule was one plant at a time, and only if somebody had already saved its inverter count --
# which is why new plants stayed unplanned. These three routes are the other half of the
# editor: list the plants that have none, and give them all the same ten single-visit days in
# one batch.
#
# Inverters are deliberately NOT part of a batch. Every plant has its own number of them, and
# the rounds have to fall on days that suit that plant; a count invented for a site that does
# not have it would schedule visits to inverters that do not exist. So the batch sets the ten
# single-visit equipment types, and each plant's inverter rounds are added afterwards in the
# per-plant editor, where its own count is known.
#
# Nothing that already has a schedule is touched: the batch only ever reaches plants with no
# recurring rules at all, and a plant that cannot be created cleanly (history of its own, a
# legacy work order) is reported as skipped rather than forced.

BULK_MAX_PLANTS = 25


class BulkRequest(BaseModel):
    month: str
    changes: list[Change] = Field(min_length=1, max_length=10)
    site_codes: list[str] | None = Field(default=None, max_length=BULK_MAX_PLANTS)
    token: str | None = Field(None, max_length=64)


def _bulk_targets(db):
    """Active plants with no recurring PM rule of any kind, in site-code order."""
    return [dict(r) for r in db.execute(text("""
        SELECT p.id, p.site_code, p.plant_name,
               (SELECT c.total_units FROM pm_unit_config c
                 WHERE c.plant_id = p.id AND lower(btrim(c.equipment_type)) = 'inverter'
                 LIMIT 1) AS inverter_count
        FROM plants p
        WHERE (p.status IS NULL OR lower(p.status) <> 'inactive')
          AND NOT EXISTS (SELECT 1 FROM solar91_pm.monthly_rules r WHERE r.plant_id = p.id)
        ORDER BY p.site_code
    """)).mappings()]


def _bulk_changes(payload):
    """The batch's day per equipment: all ten single-visit types, no inverters."""
    seen = {}
    for c in payload.changes:
        if c.equipment == "Inverter" or c.inverter_no is not None:
            _fail("Inverters are set per plant, in that plant's own editor, not in a batch", 422)
        if c.equipment not in SINGLE:
            _fail(f"Invalid equipment: {c.equipment}", 422)
        if c.day is None:
            _fail(f"{c.equipment}: choose a day", 422)
        if c.equipment in seen:
            _fail(f"Duplicate equipment assignment: {c.equipment}", 422)
        seen[c.equipment] = c.day
    missing = sorted(set(SINGLE) - set(seen))
    if missing:
        _fail("Choose a day for every equipment type; still unset: " + ", ".join(missing), 422)
    return seen


def _bulk_plan(db, payload, user, lock=False, write=False):
    """Plan (and with ``write``, apply) the batch. The caller holds the lock and commits."""
    equipment = _bulk_changes(payload)
    targets = _bulk_targets(db)
    if payload.site_codes is not None:
        wanted = {code.strip() for code in payload.site_codes if code and code.strip()}
        if not wanted:
            _fail("Select at least one plant", 422)
        found = {t["site_code"] for t in targets}
        unknown = sorted(wanted - found)
        if unknown:
            _fail("Already scheduled, inactive or unknown: " + ", ".join(unknown[:5]), 422)
        targets = [t for t in targets if t["site_code"] in wanted]
    if not targets:
        _fail("Every active plant already has a PM schedule; there is nothing to set up", 422)
    if len(targets) > BULK_MAX_PLANTS:
        _fail(f"{len(targets)} plants have no schedule, more than the {BULK_MAX_PLANTS} one batch "
              f"may set up at once. Select up to {BULK_MAX_PLANTS} and run the batch again for the rest.", 422)
    one = ScheduleRequest(month=payload.month, scope="future", mode="create",
                          changes=payload.changes, token=None)
    planned, skipped = [], []
    for target in targets:
        mark = db.begin_nested()
        try:
            # Inside the savepoint: a plant deactivated or removed between the listing and here
            # is one more plant to report as skipped, not a reason to lose the whole batch.
            plant = _plant(db, target["site_code"], lock)
            if write:
                result = _apply(db, plant, one, user, check_token=False, require_inverters=False)
            else:
                result = _prepare(db, plant, one, lock, require_inverters=False)[0]
        except HTTPException as refusal:
            # One plant that cannot be set up cleanly must not cost the others their batch.
            mark.rollback()
            skipped.append({"site_code": target["site_code"], "name": target["plant_name"],
                            "reason": refusal.detail})
            continue
        mark.commit()
        planned.append({"site_code": target["site_code"], "name": target["plant_name"],
                        "inverter_count": target["inverter_count"] or 0,
                        "activities": len(result["changes"]), "months": result["months"]})
    public = {"equipment": equipment, "plants": planned, "skipped": skipped,
              "months": planned[0]["months"] if planned else []}
    public["token"] = sha256(json.dumps(
        {**public, "month": payload.month, "by": str(user.id)}, sort_keys=True).encode()).hexdigest()
    return public


@router.get("/bulk/unplanned")
def bulk_unplanned(db: DB, user: Actor):
    """The plants with no PM schedule at all -- the ones a batch can set up."""
    _schedule_manager(user); _ready(db)
    targets = _bulk_targets(db)
    return {"max": BULK_MAX_PLANTS, "equipment": list(SINGLE),
            "labels": {k: LABELS[k] for k in SINGLE},
            "plants": [{"site_code": t["site_code"], "name": t["plant_name"],
                        "inverter_count": t["inverter_count"] or 0} for t in targets]}


@router.post("/bulk/preview", dependencies=[Depends(require_csrf)])
def bulk_preview(payload: BulkRequest, db: DB, user: Actor):
    _schedule_manager(user); _ready(db)
    db.execute(text("SET LOCAL statement_timeout = '20s'"))
    try:
        return _bulk_plan(db, payload, user)
    finally:
        db.rollback()


@router.post("/bulk/save", dependencies=[Depends(require_csrf)])
def bulk_save(payload: BulkRequest, db: DB, user: Actor):
    """Give every selected unplanned plant the same ten single-visit days, in one transaction."""
    _schedule_manager(user); _ready(db)
    try:
        _lock(db)
        result = _bulk_plan(db, payload, user, lock=True, write=True)
        if not payload.token or payload.token != result["token"]:
            _fail("The plants or their history changed after preview. Preview again before saving.")
        if not result["plants"]:
            _fail("No plant could be set up; nothing was saved.")
        db.add(AuditLog(user_id=user.id, actor_name=user.display_name,
            action="PM schedule: create for plants with none", module="Preventive Maintenance",
            entity_type="pm_schedule_batch", entity_id=str(user.id),
            before_state=None, after_state={"plants": result["plants"], "skipped": result["skipped"]},
            metadata_json={"month": payload.month, "equipment": result["equipment"]}))
        db.commit()
    except IntegrityError:
        db.rollback(); _fail("Schedule collision detected; no plant was set up. Preview again.")
    except DBAPIError:
        db.rollback(); _fail("Database rejected the batch or is busy; no plant was set up. Retry.", 503)
    except HTTPException:
        db.rollback(); raise
    _invalidate_caches()
    return result


@router.get("/{site_code}")
def read_schedule(site_code: str, month: str, db: DB, user: Actor):
    _schedule_manager(user); _ready(db)
    p = _plant(db, site_code)
    selected, _ = _bounds(month)
    count = _unit_count(db, p.id)
    rules = _rule_map(_rule_rows(db, p.id))
    generated = _months(db)
    activities, photos = _read_activities(db, p.id, [selected], rules)
    items = []
    for k in [*(('Inverter', n) for n in range(1, count+1)), *((e, None) for e in SINGLE)]:
        rule = rules.get(k)
        row = activities.get((selected, k))
        items.append({"equipment": k[0], "inverter_no": k[1], "rule_day": rule["day_no"] if rule else None,
            "day": row.scheduled_on.day if row else None, "protected": bool(row and _protected(row, photos)),
            "protected_code": _protection(row, photos)[0] if row else None,
            "protected_reason": _protection(row, photos)[1] if row else None,
            "equipment_id": row.equipment_id if row else rule["equipment_id"] if rule else _new_id(k)})
    return {"site_code": p.site_code, "name": p.plant_name, "inverter_count": count, "exists": bool(rules),
        "month_generated": selected in generated, "items": items, "start_month": START_MONTH.strftime("%Y-%m"),
        "effective_month": max(START_MONTH, business_today().replace(day=1)).strftime("%Y-%m")}


@router.post("/{site_code}/preview", dependencies=[Depends(require_csrf)])
def preview(site_code: str, payload: ScheduleRequest, db: DB, user: Actor):
    _schedule_manager(user); _ready(db)
    db.execute(text("SET LOCAL statement_timeout = '10s'"))
    return _prepare(db, _plant(db, site_code), payload)[0]


def _sync_legacy_marker(db, plant, rules, user):
    """Keep old planning metadata recognizable; tracking rows remain the date authority."""
    plan = db.scalar(select(PMCyclePlan).where(PMCyclePlan.plant_id == plant.id).with_for_update())
    if plan is None:
        plan = PMCyclePlan(plant_id=plant.id, phases=[]); db.add(plan)
    notes = plan.notes or ""
    if "[PM_TRACKING_START=" not in notes:
        notes += "\n[PM_TRACKING_START=2026-12-01]"
    if "[PM_PORTAL_EDITOR]" not in notes:
        notes += "\n[PM_PORTAL_EDITOR]"
    plan.notes = notes.strip()
    plan.updated_by = user.id
    # Preserve phase data for unrelated legacy equipment, but remove stale covered phases.
    # Legacy cycle engine cannot accurately represent grouped/irregular inverter days.
    managed_phase_names = set(CHECKLISTS) | {"4 Pole + ACDB + Aux. TX", "GSS visit"}
    phases = [p for p in (plan.phases or [])
              if p.get("phase") not in managed_phase_names and not p.get("tracking_categories")]
    inverter_days = [r["day_no"] for k, r in rules.items() if k[0] == "Inverter"]
    if inverter_days:
        phases.append({"phase": "Inverter", "area": "Plant side", "categories": ["Inverter"],
            "tracking_categories": ["Inverter"], "start_day": min(inverter_days), "days": None,
            "step_days": 1, "days_list": inverter_days})
    by_day = {}
    for equipment in CHECKLISTS:
        if equipment == "Inverter":
            continue
        rule = rules.get((equipment, None))
        if rule is not None:
            by_day.setdefault(rule["day_no"], []).append(equipment)
    for day, equipment_types in by_day.items():
        legacy_categories = list(dict.fromkeys(
            category for equipment in equipment_types for category in PHASE_CATEGORIES[equipment]
        ))
        phases.append({
            "phase": " + ".join(equipment_types),
            "area": "GSS side" if all(equipment.startswith("GSS ") for equipment in equipment_types) else "Plant side",
            "categories": legacy_categories,
            "tracking_categories": equipment_types,
            "start_day": day,
            "days": 1,
            "step_days": 1,
        })
    plan.phases = sorted(phases, key=lambda p: p["start_day"])


def _apply(db, plant, payload, user, check_token=True, require_inverters=True):
    """Write one plant's schedule. The caller holds the advisory lock and commits.

    Split out of ``save`` so the all-plants batch writes each plant exactly the way a single
    plant is written -- same planner, same rule rows, same activities, same ledger update and
    the same audit entry -- rather than through a second, parallel implementation that could
    drift from it.
    """
    result, ops, rules, changes, months = _prepare(db, plant, payload, True, require_inverters)
    if check_token and (not payload.token or payload.token != result["token"]):
        _fail("Schedule or activity history changed after preview. Preview again before saving.")
    pid = str(plant.id)
    if payload.scope == "future":
        for k, day in changes.items():
            old = rules.get(k)
            if old and day is None:
                db.execute(text("DELETE FROM solar91_pm.monthly_rules WHERE plant_id=CAST(:pid AS uuid) AND equipment=:equipment AND equipment_id=:equipment_id"), {"pid": pid, **{f: old[f] for f in ("equipment", "equipment_id")}})
                del rules[k]
            elif day is not None and (not old or old["day_no"] != day):
                r = {"equipment": k[0], "equipment_id": old["equipment_id"] if old else _new_id(k), "day_no": day, "inverter_no": k[1]}
                db.execute(text("""INSERT INTO solar91_pm.monthly_rules(plant_id,equipment,equipment_id,day_no,inverter_no)
                    VALUES(CAST(:pid AS uuid),:equipment,:equipment_id,:day_no,:inverter_no)
                    ON CONFLICT(plant_id,equipment,equipment_id) DO UPDATE SET day_no=EXCLUDED.day_no"""), {"pid": pid, **r})
                rules[k] = r
    inserted = {}
    for k, row, target, equipment_id, detail in ops:
        if row is None:
            db.add(PMTrackingActivity(plant_id=plant.id, equipment=k[0], equipment_id=equipment_id, scheduled_on=target))
            inserted[detail["month"]] = inserted.get(detail["month"], 0) + 1
        elif target is None:
            db.delete(row)
        else:
            row.scheduled_on = target
            row.updated_at = datetime.now(timezone.utc)
    db.flush()
    if result["rule_changes"]:
        _sync_legacy_marker(db, plant, rules, user)
    # Actual ledger count, not a hardcoded 33-plant or 556-activity target.
    if ops:
        touched = sorted({detail["month"] for *_, detail in ops})
        db.execute(text("""UPDATE solar91_pm.generated_months g SET activity_count=(
            SELECT count(*) FROM public.pm_tracking_activities a WHERE a.scheduled_on>=g.month_start
            AND a.scheduled_on<(g.month_start+interval '1 month')::date), inserted_count=g.inserted_count+:added
            WHERE g.month_start=CAST(:month AS date)"""), [{"month": m+"-01", "added": inserted.get(m, 0)} for m in touched])
    db.add(AuditLog(user_id=user.id, actor_name=user.display_name, action="PM schedule: "+payload.mode,
        module="Preventive Maintenance", entity_type="pm_schedule", entity_id=pid,
        before_state={"scope": payload.scope}, after_state={"changes": result["changes"], "rule_changes": result["rule_changes"], "refused": result["refused"]},
        metadata_json={"month": payload.month, "months": result["months"]}))
    return result


def _invalidate_caches():
    """Cache failure must not report a committed transaction as a failed save."""
    try:
        from app.scheduled.washing_cycles import invalidate_overview_cache
        from app.issues.router import invalidate_pulse_cache
        invalidate_overview_cache(); invalidate_pulse_cache()
    except Exception:
        import logging
        logging.getLogger(__name__).warning("PM schedule committed; cache invalidation failed")


@router.post("/{site_code}/save", dependencies=[Depends(require_csrf)])
def save(site_code: str, payload: ScheduleRequest, db: DB, user: Actor):
    _schedule_manager(user); _ready(db)
    try:
        _lock(db)
        result = _apply(db, _plant(db, site_code, True), payload, user)
        db.commit()
    except IntegrityError:
        db.rollback(); _fail("Schedule collision detected; no changes saved. Preview again.")
    except DBAPIError:
        db.rollback(); _fail("Database rejected the schedule or is busy; no changes saved. Verify recurring schema and retry.", 503)
    except HTTPException:
        db.rollback(); raise
    _invalidate_caches()
    return result
