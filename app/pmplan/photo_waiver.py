"""O&M Head waivers that let a PM record be completed when its checkpoint photos are missing.

PM checkpoint evidence is normally compulsory and paired: both Before photos of a checkpoint
must be on the server before either After photo is accepted (``app/photos/router.py``), and the
submission refuses to go through while an applicable checkpoint is missing either set
(``app/pmplan/tracking.py``). That is what makes a PM record evidence rather than an assertion.

An engineer who finished the work but did not get the photos is then stuck: the visit is done,
the plant is fine, and the record can never be completed. This module is the O&M Head's way
out, kept as narrow as the problem:

* **A window is a range of PM dates, not a range of upload dates.** A waiver covers activities
  whose ``scheduled_on`` falls inside it, so it only ever excuses work that is already in the
  past. It cannot be used to authorise skipping Before photos on work still to come, which is
  what a window keyed to "whenever you upload" would do.
* **The window may not end in the future**, for the same reason.
* **Every window names a reason, and every change is audited**, as is each submission that
  actually relies on one (``audit_waived_submission``), down to which checkpoints had no Before
  photos and which had no After photos. A record completed under a waiver stays identifiable
  afterwards; the waiver hides nothing.
* **Portfolio-wide.** The O&M Head sets dates, not plants: the forgetting is not per plant, and
  a per-plant list would be one more thing to get wrong under time pressure.

**What a waiver costs.** Inside a window both halves are waived, so a PM activity can be
submitted with no checkpoint photographs at all. That is what the O&M Head asked this control
to do, and it is the reason for every limit above: the window cannot reach into the future, it
cannot run longer than ``MAX_WINDOW_DAYS``, it has to say why, and any record that leans on it
is written to the audit log rather than becoming indistinguishable from a fully evidenced one.
The checklist results, the inspection date and the approval route are untouched.
"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.core.models import AppSetting, AuditLog, User
from app.core.timeutil import business_today

#: Where the windows live. One row in ``app_settings``; no migration needed.
WAIVER_SETTING = "pm_photo_evidence_waivers"
#: Caps. A waiver is meant to clear a backlog, not to become the way the portal works.
MAX_WAIVERS = 24
MAX_WINDOW_DAYS = 92
MAX_REASON_LENGTH = 500


def _parse_day(value: Any, field: str) -> date:
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value))
    except (TypeError, ValueError):
        raise HTTPException(422, f"{field} must be a date in YYYY-MM-DD form") from None


def _clean_reason(value: Any) -> str:
    reason = " ".join(str(value or "").split())
    if not reason:
        raise HTTPException(422, "Give the reason these PM dates are being waived")
    if len(reason) > MAX_REASON_LENGTH:
        raise HTTPException(422, f"Keep the reason to {MAX_REASON_LENGTH} characters or fewer")
    return reason


def _stored(db: Session) -> list[dict]:
    """The windows as stored, skipping anything that no longer parses.

    Defensive on read: this is the gate that decides whether evidence may be incomplete, so a
    malformed row is ignored rather than allowed to widen it.
    """
    row = db.get(AppSetting, WAIVER_SETTING)
    value = row.setting_value if row is not None else None
    if not isinstance(value, list):
        return []
    windows: list[dict] = []
    for entry in value:
        if not isinstance(entry, dict):
            continue
        try:
            start = date.fromisoformat(str(entry.get("from")))
            end = date.fromisoformat(str(entry.get("to")))
        except (TypeError, ValueError):
            continue
        if start > end:
            continue
        windows.append({
            "from": start.isoformat(),
            "to": end.isoformat(),
            "reason": str(entry.get("reason") or ""),
            "set_by": str(entry.get("set_by") or ""),
            "set_at": str(entry.get("set_at") or ""),
        })
    return windows


def list_waivers(db: Session, user: User) -> dict:
    """Every window, for the Manage PM panel. Readable by anyone who may record PM evidence."""
    if user.role not in {"Site Engineer", "Assignee", "O&M Head"}:
        raise HTTPException(403, "Only PM recording roles can read the PM photo waivers")
    return {
        "waivers": _stored(db),
        "canEdit": user.role == "O&M Head",
        "maxWaivers": MAX_WAIVERS,
        "maxWindowDays": MAX_WINDOW_DAYS,
        "today": business_today().isoformat(),
    }


def load_windows(db: Session) -> list[dict]:
    """Every window, read once. For a list of activities, so each row is not its own query."""
    return _stored(db)


def window_for(windows: list[dict], scheduled_on: date | None) -> dict | None:
    """The window covering a PM date, or ``None``. ``None`` means the normal photo rules."""
    if scheduled_on is None:
        return None
    day = scheduled_on.isoformat()
    for window in windows:
        if window["from"] <= day <= window["to"]:
            return window
    return None


def waived_on(db: Session, scheduled_on: date | None) -> dict | None:
    """One date against the stored windows, for the two gates that check a single activity."""
    return window_for(_stored(db), scheduled_on)


def add_waiver(db: Session, user: User, start: Any, end: Any, reason: str) -> dict:
    """O&M Head only: waive the checkpoint photo requirement for PM dates ``start``..``end``."""
    if user.role != "O&M Head":
        raise HTTPException(403, "Only the O&M Head can waive the PM photo evidence requirement")
    first, last = _parse_day(start, "The first PM date"), _parse_day(end, "The last PM date")
    reason = _clean_reason(reason)
    if first > last:
        raise HTTPException(422, "The first PM date must be on or before the last")
    today = business_today()
    if last > today:
        # A window reaching into the future would authorise skipping Before photos on work that
        # has not happened yet, which is the opposite of what this is for.
        raise HTTPException(422, f"The last PM date cannot be after {today.isoformat()}: a waiver"
                                 " only covers visits that have already happened")
    if (last - first).days + 1 > MAX_WINDOW_DAYS:
        raise HTTPException(422, f"A waiver covers at most {MAX_WINDOW_DAYS} days; add another"
                                 " window for a longer backlog")
    windows = _stored(db)
    if any(w["from"] == first.isoformat() and w["to"] == last.isoformat() for w in windows):
        raise HTTPException(409, "That date range is already waived")
    if len(windows) >= MAX_WAIVERS:
        raise HTTPException(422, f"Keep to {MAX_WAIVERS} waivers or fewer; remove one that is no"
                                 " longer needed first")
    windows.append({
        "from": first.isoformat(), "to": last.isoformat(), "reason": reason,
        "set_by": user.display_name, "set_at": business_today().isoformat(),
    })
    windows.sort(key=lambda w: (w["from"], w["to"]))
    return _save(db, user, windows, "Waived PM checkpoint photos",
                 {"from": first.isoformat(), "to": last.isoformat(), "reason": reason})


def remove_waiver(db: Session, user: User, start: Any, end: Any) -> dict:
    """O&M Head only: put the checkpoint photo requirement back for those PM dates."""
    if user.role != "O&M Head":
        raise HTTPException(403, "Only the O&M Head can change the PM photo waivers")
    first, last = _parse_day(start, "The first PM date"), _parse_day(end, "The last PM date")
    windows = _stored(db)
    kept = [w for w in windows
            if not (w["from"] == first.isoformat() and w["to"] == last.isoformat())]
    if len(kept) == len(windows):
        raise HTTPException(404, "No waiver covers exactly that date range")
    return _save(db, user, kept, "Removed PM checkpoint photo waiver",
                 {"from": first.isoformat(), "to": last.isoformat()})


def _save(db: Session, user: User, windows: list[dict], action: str, detail: dict) -> dict:
    before = _stored(db)
    row = db.get(AppSetting, WAIVER_SETTING, with_for_update=True)
    if row is None:
        db.add(AppSetting(setting_key=WAIVER_SETTING, setting_value=windows, updated_by=user.id))
    else:
        row.setting_value = windows
        row.updated_by = user.id
    db.add(AuditLog(
        user_id=user.id, actor_name=user.display_name, action=action,
        module="Preventive Maintenance", entity_type="setting", entity_id=WAIVER_SETTING,
        metadata_json={**detail, "from_windows": before, "to_windows": windows},
    ))
    db.commit()
    return {"waivers": windows, "canEdit": True, "maxWaivers": MAX_WAIVERS,
            "maxWindowDays": MAX_WINDOW_DAYS, "today": business_today().isoformat()}


def audit_waived_submission(db: Session, user: User, activity, window: dict,
                            missing_before: list[str], missing_after: list[str]) -> None:
    """Record that a PM activity was submitted with photos missing, and under which window.

    Written by the caller inside the submission's own transaction, so a submission that leans on
    a waiver is never indistinguishable afterwards from one with complete evidence. Both halves
    are listed separately: "no After photos" and "no photographs at all" are different records
    and whoever reads this log later needs to be able to tell them apart.
    """
    db.add(AuditLog(
        user_id=user.id, actor_name=user.display_name,
        action="PM submitted without checkpoint photos (waived)", module="Preventive Maintenance",
        entity_type="pm_tracking_activity", entity_id=str(activity.id),
        metadata_json={
            "plant_id": str(activity.plant_id), "equipment_id": activity.equipment_id,
            "scheduled_on": activity.scheduled_on.isoformat() if activity.scheduled_on else None,
            "checkpoints_without_before_photos": missing_before,
            "checkpoints_without_after_photos": missing_after,
            "waiver": window,
        },
    ))


def expired(windows: list[dict], today: date | None = None) -> list[dict]:
    """Windows whose last date is over a year old, for the panel to offer tidying up."""
    cutoff = (today or business_today()) - timedelta(days=365)
    return [w for w in windows if w["to"] < cutoff.isoformat()]
