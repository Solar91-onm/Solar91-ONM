"""Storage API maintenance for full-resolution photo originals."""
from __future__ import annotations

import logging
import os
import uuid
from threading import Lock
from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import release_connection
from app.core.models import AppSetting, AuditLog, Issue, IssueHistory, Plant, SitePhoto, User, WashingDailyReport
from app.storage.service import SupabaseStorage
from app.storage.usage import adjust_bucket_usage

logger = logging.getLogger("solar91.photos")


MAX_PHOTOS_PER_RUN = 5000

# How long a full-size original is kept. The deployment's PHOTO_RETENTION_DAYS is the default;
# an O&M Head can change it from Login access, and that choice is stored here (app_settings,
# the same place the issue deadlines live) so it survives a redeploy and is audited.
RETENTION_SETTING = "photo_retention_days"
MIN_RETENTION_DAYS = 7
MAX_RETENTION_DAYS = 365
# A manual sweep may reach further back than the standing window, but never to today's photos:
# an original uploaded this morning must still be downloadable at full size.
MIN_PURGE_DAYS = 1
CATEGORIES = {"issue", "pm", "washing", "inventory", "safety", "other"}
_SWEEP_LOCK = Lock()


def _scope(category, plant_id):
    if category is not None and category not in CATEGORIES:
        raise ValueError("Choose a valid photo module")
    return category, uuid.UUID(str(plant_id)) if plant_id is not None else None


def stored_policy(db: Session) -> dict:
    row = db.get(AppSetting, RETENTION_SETTING)
    value = row.setting_value if row is not None else None
    return value if isinstance(value, dict) else {}



def retention_days(db: Session) -> int:
    """The window in force: the stored value when it is valid, else the deployment default."""
    row = db.get(AppSetting, RETENTION_SETTING)
    value = row.setting_value if row is not None else None
    if isinstance(value, dict):
        value = value.get("days")
    try:
        days = int(value)
    except (TypeError, ValueError):
        return get_settings().photo_retention_days
    return days if MIN_RETENTION_DAYS <= days <= MAX_RETENTION_DAYS else get_settings().photo_retention_days


def retention_settings(db: Session) -> dict:
    row = db.get(AppSetting, RETENTION_SETTING)
    author = db.get(User, row.updated_by) if row is not None and row.updated_by else None
    return {
        "days": retention_days(db),
        "default_days": get_settings().photo_retention_days,
        "min_days": MIN_RETENTION_DAYS,
        "max_days": MAX_RETENTION_DAYS,
        "min_purge_days": MIN_PURGE_DAYS,
        "source": "portal" if row is not None else "deployment",
        "updated_by": author.display_name if author else None,
        "updated_at": row.updated_at.isoformat() if row is not None and row.updated_at else None,
        "category": stored_policy(db).get("category"),
        "plant_id": stored_policy(db).get("plant_id"),
        "automatic": stored_policy(db).get("automatic", os.getenv("PHOTO_RETENTION_DAILY_JOB", "0") == "1"),
        "plants": [{"id": str(p.id), "label": f"{p.site_code} — {p.plant_name}"}
                   for p in db.execute(select(Plant.id, Plant.site_code, Plant.plant_name).order_by(Plant.site_code))],
    }


def set_retention_days(db: Session, user: User, days: int, *, category=None, plant_id=None,
                       automatic: bool | None = None, replace_scope: bool = False) -> dict:
    """Store the window and record who changed it. Nothing is deleted by this call."""
    if not MIN_RETENTION_DAYS <= int(days) <= MAX_RETENTION_DAYS:
        raise ValueError(f"Keep originals for {MIN_RETENTION_DAYS}-{MAX_RETENTION_DAYS} days")
    previous = stored_policy(db).copy()
    before = {"days": retention_days(db), **{k: v for k, v in previous.items() if k != "days"}}
    value = {**previous, "days": int(days)}
    if replace_scope:
        category, plant_id = _scope(category, plant_id)
        if plant_id is not None and db.get(Plant, plant_id) is None:
            raise ValueError("Plant not found")
        value.update(category=category, plant_id=str(plant_id) if plant_id else None)
    if automatic is not None:
        value["automatic"] = automatic
    row = db.get(AppSetting, RETENTION_SETTING)
    if row is None:
        db.add(AppSetting(setting_key=RETENTION_SETTING, setting_value=value, updated_by=user.id))
    else:
        row.setting_value = value
        row.updated_by = user.id
    db.add(AuditLog(
        user_id=user.id, actor_name=user.display_name, action="Changed photo retention window",
        module="Photos", entity_type="app_setting", entity_id=RETENTION_SETTING,
        before_state=before, after_state=value,
    ))
    db.commit()
    return retention_settings(db)


def day_window(from_date, to_date) -> tuple[datetime, datetime]:
    """An inclusive calendar range as a half-open UTC instant pair.

    ``to_date`` is inclusive, so the upper bound is midnight at the *start of the next day*:
    a photo taken at 23:50 on the end date is inside the range.
    """
    if from_date is None or to_date is None:
        raise ValueError("Choose both a from and a to date")
    if from_date > to_date:
        raise ValueError("The from date must not be after the to date")
    start = datetime(from_date.year, from_date.month, from_date.day, tzinfo=timezone.utc)
    end = datetime(to_date.year, to_date.month, to_date.day, tzinfo=timezone.utc) + timedelta(days=1)
    return start, end


def _purge_photo_originals(db: Session, *, dry_run: bool = False, batch_size: int = 100,
                          max_photos: int = MAX_PHOTOS_PER_RUN,
                          older_than_days: int | None = None, category=None, plant_id=None,
                          override_scope: bool = False, from_date=None, to_date=None,
                          link_type=None) -> dict:
    """Delete full-size originals older than the window; thumbnails and photo records stay.

    ``older_than_days`` runs this one sweep against a different age than the standing window —
    what Login access sends when an administrator clears space ahead of time. It is bounded the
    same way the setting is, so no call can reach today's uploads.

    ``from_date``/``to_date`` select one inclusive calendar range instead of an age, for clearing
    a known batch (a rollout's test photos, say). The two are alternatives, never combined, so a
    caller cannot half-express two different intents. The range is held to the same
    ``MIN_PURGE_DAYS`` floor as an age: this sweep never reaches an original uploaded today.
    """
    ranged = from_date is not None or to_date is not None
    if ranged and older_than_days is not None:
        raise ValueError("Choose either a date range or an age in days, not both — "
                         "send from_date and to_date, or older_than_days")
    days = None
    if ranged:
        start, end = day_window(from_date, to_date)
    elif older_than_days is None:
        days = retention_days(db)
    else:
        days = int(older_than_days)
        if not MIN_PURGE_DAYS <= days <= MAX_RETENTION_DAYS:
            raise ValueError(f"Purge originals older than {MIN_PURGE_DAYS}-{MAX_RETENTION_DAYS} days")
    if not override_scope:
        policy = stored_policy(db)
        category, plant_id = policy.get("category"), policy.get("plant_id")
    category, plant_id = _scope(category, plant_id)
    conditions = []
    conditions.append(or_(
        SitePhoto.link_type.is_(None),
        SitePhoto.link_type != "washing_draft",
    ))
    if category is not None:
        conditions.append(SitePhoto.category == category)
    if plant_id is not None:
        conditions.append(SitePhoto.plant_id == plant_id)
    # The same record-type filter the Photo storage panel applies to a bulk delete, so one set of
    # filters cannot mean two different things across the panel's two actions. Note the deliberate
    # asymmetry: a bulk delete *excludes* issue and washing unless named, because it destroys
    # evidence and their bookkeeping; a purge has nothing to protect — the record and its
    # thumbnail survive — so leaving the filter unset here means every type, as it always has.
    if link_type == "unlinked":
        conditions.append(SitePhoto.link_type.is_(None))
    elif link_type is not None:
        if link_type not in BULK_DELETE_LINK_TYPES:
            raise ValueError("Choose a valid record type")
        conditions.append(SitePhoto.link_type == link_type)
    now = datetime.now(timezone.utc)
    if ranged:
        # The floor that protects today's uploads applies to a range too. Refused rather than
        # silently narrowed: an operator must see that the end date moved.
        floor = now - timedelta(days=MIN_PURGE_DAYS)
        if end > floor:
            raise ValueError(
                f"A purge keeps originals from the last {MIN_PURGE_DAYS} day(s): "
                f"choose a to date on or before {(floor - timedelta(days=1)).date().isoformat()}, "
                "or use Delete permanently for a recent batch")
        conditions.extend([SitePhoto.created_at >= start, SitePhoto.created_at < end])
    else:
        conditions.append(SitePhoto.created_at < now - timedelta(days=days))
    # Oldest first, and never the whole table at once: a long-neglected backlog must not be
    # read into memory in one go. The sweep is idempotent, so the remainder goes on the next run.
    limit = max(1, int(max_photos))
    rows = list(db.execute(
        select(SitePhoto.id, SitePhoto.storage_path, SitePhoto.size_bytes)
        .where(
            SitePhoto.original_purged_at.is_(None),
            SitePhoto.thumbnail_path.is_not(None),
            SitePhoto.thumbnail_path != SitePhoto.storage_path,
            SitePhoto.content_type.like("image/%"),
            *conditions,
        )
        .order_by(SitePhoto.created_at, SitePhoto.id)
        .limit(limit)
    ))
    entries = [(photo_id, path, int(size or 0)) for photo_id, path, size in rows]
    more_remaining = len(entries) == limit
    bytes_reclaimed = sum(size for _, _, size in entries)
    # `retention_days` stays in the payload for the age path exactly as before; a ranged sweep
    # reports the range instead, so a caller can never read a meaningless age off a range result.
    window = ({"from_date": from_date.isoformat(), "to_date": to_date.isoformat()}
              if ranged else {"retention_days": days})
    if dry_run:
        result = {
            "dry_run": True,
            "photos": len(entries),
            "bytes_reclaimed": bytes_reclaimed,
            **window,
            "more_remaining": more_remaining,
        }
        logger.info("Photo retention dry run: photos=%s reclaimable_bytes=%s", len(entries), bytes_reclaimed)
        return result

    release_connection(db)
    storage = SupabaseStorage()
    purged = 0
    for offset in range(0, len(entries), max(1, batch_size)):
        batch = entries[offset:offset + max(1, batch_size)]
        storage.remove_strict([path for _, path, _ in batch])
        adjust_bucket_usage(storage, -sum(size for _, _, size in batch))
        ids = [photo_id for photo_id, _, _ in batch]
        db.execute(
            update(SitePhoto)
            .where(SitePhoto.id.in_(ids), SitePhoto.original_purged_at.is_(None))
            .values(original_purged_at=now)
        )
        db.commit()
        purged += len(batch)
    result = {
        "dry_run": False,
        "photos": purged,
        "bytes_reclaimed": bytes_reclaimed,
        **window,
        # True when this run hit its ceiling: run it again to continue the backlog.
        "more_remaining": more_remaining,
    }
    logger.info("Photo retention sweep: photos=%s bytes_reclaimed=%s", purged, bytes_reclaimed)
    return result


def purge_photo_originals(db: Session, **kwargs) -> dict:
    if kwargs.get("dry_run"):
        return _purge_photo_originals(db, **kwargs)
    if not _SWEEP_LOCK.acquire(blocking=False):
        raise ValueError("A photo cleanup is already running; try again later")
    try:
        return _purge_photo_originals(db, **kwargs)
    finally:
        _SWEEP_LOCK.release()


# Expire Module Cleaning evidence after 15 days and PM / Site Issue evidence after one month.
# Operational records and workflow history remain; only photo objects and SitePhoto rows expire.
PHOTO_EVIDENCE_RETENTION_DAYS = 30
WASHING_PHOTO_RETENTION_DAYS = 15
PHOTO_EVIDENCE_LINK_TYPES = ("washing", "issue", "pm")
PHOTO_EVIDENCE_RETENTION_BY_LINK_TYPE = {
    "washing": WASHING_PHOTO_RETENTION_DAYS,
    "issue": PHOTO_EVIDENCE_RETENTION_DAYS,
    "pm": PHOTO_EVIDENCE_RETENTION_DAYS,
}
PHOTO_EVIDENCE_SWEEP_ACTIONS = {
    "washing": "Automatically deleted module cleaning photo after 15 days",
    "issue": "Automatically deleted site issue photo after 30 days",
    "pm": "Automatically deleted PM photo after 30 days",
}
PHOTO_EVIDENCE_SWEEP_MODULES = {"washing": "Washing", "issue": "Issues", "pm": "PM"}
WASHING_SWEEP_ACTION = PHOTO_EVIDENCE_SWEEP_ACTIONS["washing"]
_PHOTO_EVIDENCE_SWEEP_LOCK = Lock()
_WASHING_SWEEP_LOCK = _PHOTO_EVIDENCE_SWEEP_LOCK


def _expired_photo_evidence(db: Session, now: datetime, limit: int) -> list[SitePhoto]:
    """Oldest expired linked evidence first, never the whole table at once."""
    washing_cutoff = now - timedelta(days=WASHING_PHOTO_RETENTION_DAYS)
    record_cutoff = now - timedelta(days=PHOTO_EVIDENCE_RETENTION_DAYS)
    return list(db.scalars(
        select(SitePhoto)
        .where(or_(
            and_(SitePhoto.link_type == "washing", SitePhoto.created_at < washing_cutoff),
            and_(SitePhoto.link_type.in_(("issue", "pm")), SitePhoto.created_at < record_cutoff),
        ))
        .order_by(SitePhoto.created_at, SitePhoto.id)
        .limit(limit)
    ))


def _photo_evidence_bytes(photo: SitePhoto) -> int:
    original = 0 if photo.original_purged_at is not None else int(photo.size_bytes or 0)
    return original + int(photo.thumbnail_size_bytes or 0)


def _photo_evidence_paths(photo: SitePhoto) -> list[str]:
    original = photo.storage_path if photo.original_purged_at is None else None
    return [path for path in (original, photo.thumbnail_path) if path]


def purge_expired_photo_evidence(db: Session, *, dry_run: bool = False,
                                 max_photos: int = MAX_PHOTOS_PER_RUN) -> dict:
    """Permanently delete linked Module Cleaning photos after 15 days and PM / Site Issue after 30.

    Storage is removed before each database row is committed. A failed storage call leaves that
    photo and its operational record references intact for the next scheduled run to retry.
    """
    now = datetime.now(timezone.utc)
    limit = max(1, int(max_photos))
    photos = _expired_photo_evidence(db, now, limit)
    more_remaining = len(photos) == limit
    by_source = {source: sum(photo.link_type == source for photo in photos)
                 for source in PHOTO_EVIDENCE_LINK_TYPES}

    if dry_run:
        reclaimable = sum(_photo_evidence_bytes(photo) for photo in photos)
        logger.info("Photo evidence expiry dry run: photos=%s reclaimable_bytes=%s",
                    len(photos), reclaimable)
        return {
            "dry_run": True, "photos": len(photos), "by_source": by_source,
            "bytes_reclaimed": reclaimable,
            "retention_days": PHOTO_EVIDENCE_RETENTION_DAYS,
            "retention_days_by_source": PHOTO_EVIDENCE_RETENTION_BY_LINK_TYPE.copy(),
            "more_remaining": more_remaining,
        }

    if not _PHOTO_EVIDENCE_SWEEP_LOCK.acquire(blocking=False):
        raise ValueError("A photo evidence cleanup is already running; try again later")
    deleted = 0
    reclaimed_total = 0
    deleted_washing = False
    try:
        for photo in photos:
            paths = _photo_evidence_paths(photo)
            reclaimed = _photo_evidence_bytes(photo)
            plant = db.get(Plant, photo.plant_id)
            report = None
            issue = None
            if photo.link_type == "washing":
                try:
                    report = db.get(WashingDailyReport, uuid.UUID(photo.link_id or ""))
                except ValueError:
                    report = None
                if report is not None and report.plant_id != photo.plant_id:
                    report = None
            elif photo.link_type == "issue":
                issue = db.scalar(select(Issue).where(Issue.ticket_no == photo.link_id))
                if issue is not None and issue.plant_id != photo.plant_id:
                    issue = None

            action = PHOTO_EVIDENCE_SWEEP_ACTIONS[photo.link_type]
            retention_days = PHOTO_EVIDENCE_RETENTION_BY_LINK_TYPE[photo.link_type]
            metadata = {
                "photo_id": str(photo.id), "plant_id": str(photo.plant_id),
                "record_id": photo.link_id, "source": photo.link_type,
                "uploader": photo.uploader_name, "file_name": photo.file_name,
                "uploaded_at": photo.created_at.isoformat(),
                "phase": photo.phase, "slot": photo.slot,
                "size_bytes": int(photo.size_bytes or 0),
                "thumbnail_size_bytes": int(photo.thumbnail_size_bytes or 0),
                "retention_days": retention_days,
                "reason": f"Removed automatically {retention_days} days after upload",
            }
            if photo.link_type == "washing":
                metadata["report_id"] = photo.link_id
            if plant is not None:
                metadata.update(plant_code=plant.site_code, plant_name=plant.plant_name)

            release_connection(db)
            storage = SupabaseStorage()
            if paths:
                try:
                    storage.remove_strict(paths)
                except Exception:
                    db.rollback()
                    raise
            if report is not None:
                report.evidence = [
                    entry for entry in (report.evidence or [])
                    if not isinstance(entry, dict)
                    or (entry.get("photo_id") or entry.get("id")) != str(photo.id)
                ]
                deleted_washing = True
            if issue is not None:
                issue.photo_count = int(db.scalar(select(func.count(SitePhoto.id)).where(
                    SitePhoto.link_type == "issue", SitePhoto.link_id == issue.ticket_no,
                    SitePhoto.id != photo.id,
                )) or 0) + len([
                    entry for entry in (issue.legacy_payload or {}).get("evidence", [])
                    if isinstance(entry, dict)
                ])
                db.add(IssueHistory(
                    issue_id=issue.id, action="issue.photo_expired",
                    note=f"Evidence photo automatically deleted after {retention_days} days",
                    actor_name="System", metadata_json={
                        "photo_id": str(photo.id), "retention_days": retention_days,
                    },
                ))
            db.add(AuditLog(
                actor_name="System", action=action, module=PHOTO_EVIDENCE_SWEEP_MODULES[photo.link_type],
                entity_type="site_photo", entity_id=str(photo.id), metadata_json=metadata,
            ))
            db.delete(photo)
            db.commit()
            adjust_bucket_usage(storage, -reclaimed)
            deleted += 1
            reclaimed_total += reclaimed
    finally:
        _PHOTO_EVIDENCE_SWEEP_LOCK.release()

    if deleted_washing:
        try:
            from app.scheduled.washing_cycles import invalidate_overview_cache
            invalidate_overview_cache()
        except Exception:  # pragma: no cover - cache invalidation must never fail a sweep
            logger.warning("Could not invalidate washing overview cache after photo expiry")
    logger.info("Photo evidence expiry sweep: photos=%s bytes_reclaimed=%s",
                deleted, reclaimed_total)
    return {
        "dry_run": False, "photos": deleted, "by_source": by_source,
        "bytes_reclaimed": reclaimed_total,
        "retention_days": PHOTO_EVIDENCE_RETENTION_DAYS,
        "retention_days_by_source": PHOTO_EVIDENCE_RETENTION_BY_LINK_TYPE.copy(),
        "more_remaining": more_remaining,
    }


def purge_expired_washing_photos(db: Session, *, dry_run: bool = False,
                                 max_photos: int = MAX_PHOTOS_PER_RUN) -> dict:
    """Compatibility wrapper for callers of the former washing-only expiry job."""
    return purge_expired_photo_evidence(db, dry_run=dry_run, max_photos=max_photos)


# ── Bulk delete: a chosen date range, removed entirely ─────────────────────────
#
# This is the destructive counterpart to purge_photo_originals. A purge frees space but leaves
# the thumbnail, so the photo still appears in its record; this removes the object, the thumbnail
# and the SitePhoto row, so the evidence is gone from every view that reads it.
#
# One call is capped. Supabase's pooler is shared with every request the portal serves, so an
# unbounded delete over a year of photos is not an option: the caller repeats the call until
# `truncated` comes back false.
BULK_DELETE_MAX_PHOTOS = 2000
# Site Issue and Module Cleaning photos carry bookkeeping outside site_photos (issues.photo_count
# and a washing report's evidence JSON). They are excluded unless a caller names one explicitly,
# so a careless "clear December" cannot quietly desynchronise an operational record.
BULK_DELETE_PROTECTED_LINK_TYPES = ("issue", "washing", "washing_draft")
BULK_DELETE_LINK_TYPES = ("pm", "issue", "washing", "inventory", "unlinked")
BULK_DELETE_ACTIONS = {
    "washing": "Bulk deleted module cleaning photo",
    "issue": "Bulk deleted site issue photo",
    "pm": "Bulk deleted PM photo",
    "inventory": "Bulk deleted inventory photo",
    None: "Bulk deleted unlinked photo",
}
BULK_DELETE_MODULES = {"washing": "Washing", "issue": "Issues", "pm": "PM",
                       "inventory": "Inventory", None: "Photos"}
_BULK_DELETE_LOCK = Lock()


def _bulk_delete_conditions(*, start, end, plant_id, category, link_type):
    conditions = [SitePhoto.created_at >= start, SitePhoto.created_at < end]
    if plant_id is not None:
        conditions.append(SitePhoto.plant_id == plant_id)
    if category is not None:
        conditions.append(SitePhoto.category == category)
    if link_type == "unlinked":
        conditions.append(SitePhoto.link_type.is_(None))
    elif link_type is not None:
        conditions.append(SitePhoto.link_type == link_type)
    else:
        # NULL link_type must survive a NOT IN, which is itself NULL for a NULL column.
        conditions.append(or_(SitePhoto.link_type.is_(None),
                              SitePhoto.link_type.not_in(BULK_DELETE_PROTECTED_LINK_TYPES)))
    return conditions


def bulk_delete_photos(db: Session, *, from_date, to_date, plant_id=None, category=None,
                       link_type=None, dry_run: bool = True, actor: User | None = None,
                       max_photos: int = BULK_DELETE_MAX_PHOTOS) -> dict:
    """Permanently delete every photo captured in an inclusive date range.

    Per photo this does what the single-photo delete does: both Storage objects go, the row goes,
    an AuditLog entry naming the actor is written, the bucket counter is corrected, and a Site
    Issue's photo_count / a washing report's evidence list are brought back into step.

    ``dry_run`` is the default. A caller that forgets it measures instead of deleting.
    """
    if link_type is not None and link_type not in BULK_DELETE_LINK_TYPES:
        raise ValueError("Choose a valid record type")
    start, end = day_window(from_date, to_date)
    category, plant_id = _scope(category, plant_id)
    if plant_id is not None and db.get(Plant, plant_id) is None:
        raise ValueError("Plant not found")
    conditions = _bulk_delete_conditions(start=start, end=end, plant_id=plant_id,
                                         category=category, link_type=link_type)
    limit = max(1, min(int(max_photos), BULK_DELETE_MAX_PHOTOS))
    rows = list(db.execute(
        select(SitePhoto.id, SitePhoto.plant_id, SitePhoto.link_type, SitePhoto.size_bytes,
               SitePhoto.thumbnail_size_bytes, SitePhoto.original_purged_at)
        .where(*conditions)
        .order_by(SitePhoto.created_at, SitePhoto.id)
        .limit(limit)
    ))
    truncated = len(rows) == limit

    def row_bytes(row) -> int:
        original = 0 if row.original_purged_at is not None else int(row.size_bytes or 0)
        return original + int(row.thumbnail_size_bytes or 0)

    window = {"from_date": from_date.isoformat(), "to_date": to_date.isoformat()}
    by_link_type: dict[str, dict] = {}
    for row in rows:
        bucket = by_link_type.setdefault(row.link_type or "unlinked", {"photos": 0, "bytes": 0})
        bucket["photos"] += 1
        bucket["bytes"] += row_bytes(row)
    plant_totals: dict[uuid.UUID, dict] = {}
    for row in rows:
        bucket = plant_totals.setdefault(row.plant_id, {"photos": 0, "bytes": 0})
        bucket["photos"] += 1
        bucket["bytes"] += row_bytes(row)
    labels = {p.id: p for p in db.execute(
        select(Plant.id, Plant.site_code, Plant.plant_name).where(Plant.id.in_(list(plant_totals)))
    )} if plant_totals else {}
    by_plant = sorted(
        [{"plant_id": str(pid), "site_code": getattr(labels.get(pid), "site_code", "—"),
          "plant_name": getattr(labels.get(pid), "plant_name", "Unknown plant"), **totals}
         for pid, totals in plant_totals.items()],
        key=lambda entry: (-entry["photos"], entry["site_code"]),
    )
    measured = {
        "photos": len(rows), "bytes": sum(row_bytes(row) for row in rows),
        "by_plant": by_plant, "by_link_type": by_link_type,
        "truncated": truncated, **window,
    }
    if dry_run:
        logger.info("Photo bulk delete dry run: photos=%s bytes=%s range=%s..%s",
                    len(rows), measured["bytes"], window["from_date"], window["to_date"])
        return {"dry_run": True, **measured}

    if not _BULK_DELETE_LOCK.acquire(blocking=False):
        raise ValueError("A photo deletion is already running; try again later")
    deleted = 0
    reclaimed_total = 0
    deleted_washing = False
    touched_issues: set[str] = set()
    actor_id = actor.id if actor is not None else None
    actor_name = actor.display_name if actor is not None else "System"
    try:
        release_connection(db)
        storage = SupabaseStorage()
        for row in rows:
            # Re-read each row: between the measuring query and here, a photo may already have
            # been deleted by the single-photo path or an expiry sweep.
            photo = db.get(SitePhoto, row.id)
            if photo is None:
                continue
            paths = _photo_evidence_paths(photo)
            reclaimed = _photo_evidence_bytes(photo)
            plant = db.get(Plant, photo.plant_id)
            photo_pk = str(photo.id)
            report = None
            issue = None
            if photo.link_type == "washing":
                try:
                    report = db.get(WashingDailyReport, uuid.UUID(photo.link_id or ""))
                except ValueError:
                    report = None
                if report is not None and report.plant_id != photo.plant_id:
                    report = None
            elif photo.link_type == "issue":
                issue = db.scalar(select(Issue).where(Issue.ticket_no == photo.link_id,
                                                      Issue.deleted_at.is_(None)))
                if issue is not None and issue.plant_id != photo.plant_id:
                    issue = None

            metadata = {
                "photo_id": photo_pk, "plant_id": str(photo.plant_id),
                "source": photo.link_type, "record_id": photo.link_id,
                "uploader": photo.uploader_name, "file_name": photo.file_name,
                "uploaded_at": photo.created_at.isoformat(),
                "phase": photo.phase, "slot": photo.slot,
                "size_bytes": int(photo.size_bytes or 0),
                "thumbnail_size_bytes": int(photo.thumbnail_size_bytes or 0),
                "reason": "Bulk deleted from Photo storage",
                "range_from": window["from_date"], "range_to": window["to_date"],
            }
            if photo.link_type == "washing":
                metadata["report_id"] = photo.link_id
            if plant is not None:
                metadata.update(plant_code=plant.site_code, plant_name=plant.plant_name)

            # Storage first, exactly as the single-photo and expiry paths do: a failed Storage
            # call must leave the row intact to retry, never create an unreachable record.
            if paths:
                try:
                    storage.remove_strict(paths)
                except Exception:
                    db.rollback()
                    raise
            if report is not None:
                report.evidence = [
                    entry for entry in (report.evidence or [])
                    if not isinstance(entry, dict)
                    or (entry.get("photo_id") or entry.get("id")) != photo_pk
                ]
                deleted_washing = True
            if issue is not None:
                db.add(IssueHistory(
                    issue_id=issue.id, action="issue.photo_removed",
                    note="Evidence photo removed by a bulk delete from Photo storage",
                    actor_id=actor_id, actor_name=actor_name,
                    metadata_json={"photo_id": photo_pk},
                ))
                touched_issues.add(issue.ticket_no)
            db.add(AuditLog(
                user_id=actor_id, actor_name=actor_name,
                action=BULK_DELETE_ACTIONS.get(photo.link_type, BULK_DELETE_ACTIONS[None]),
                module=BULK_DELETE_MODULES.get(photo.link_type, BULK_DELETE_MODULES[None]),
                entity_type="site_photo", entity_id=photo_pk, metadata_json=metadata,
            ))
            db.delete(photo)
            db.commit()
            adjust_bucket_usage(storage, -reclaimed)
            deleted += 1
            reclaimed_total += reclaimed
    finally:
        _BULK_DELETE_LOCK.release()

    # Recounted after the rows are gone, so the stored count matches what remains.
    issue_photo_counts = {}
    for ticket_no in sorted(touched_issues):
        issue = db.scalar(select(Issue).where(Issue.ticket_no == ticket_no))
        if issue is None:
            continue
        linked = db.scalar(select(func.count(SitePhoto.id)).where(
            SitePhoto.link_type == "issue", SitePhoto.link_id == ticket_no)) or 0
        legacy = len([entry for entry in (issue.legacy_payload or {}).get("evidence", [])
                      if isinstance(entry, dict)])
        issue.photo_count = int(linked) + legacy
        issue_photo_counts[ticket_no] = issue.photo_count
    if issue_photo_counts:
        db.commit()
    if deleted_washing:
        try:
            from app.scheduled.washing_cycles import invalidate_overview_cache
            invalidate_overview_cache()
        except Exception:  # pragma: no cover - cache invalidation must never fail a delete
            logger.warning("Could not invalidate washing overview cache after a bulk delete")
    logger.info("Photo bulk delete: photos=%s bytes_reclaimed=%s range=%s..%s",
                deleted, reclaimed_total, window["from_date"], window["to_date"])
    return {
        "dry_run": False, "photos": deleted, "bytes": reclaimed_total,
        "by_plant": by_plant, "by_link_type": by_link_type,
        "issue_photo_counts": issue_photo_counts, "truncated": truncated, **window,
    }
