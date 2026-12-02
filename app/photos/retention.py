"""Storage API maintenance for full-resolution photo originals."""
from __future__ import annotations

import logging
import os
import uuid
from threading import Lock
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import release_connection
from app.core.models import AppSetting, AuditLog, Plant, SitePhoto, User, WashingDailyReport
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


def _purge_photo_originals(db: Session, *, dry_run: bool = False, batch_size: int = 100,
                          max_photos: int = MAX_PHOTOS_PER_RUN,
                          older_than_days: int | None = None, category=None, plant_id=None,
                          override_scope: bool = False) -> dict:
    """Delete full-size originals older than the window; thumbnails and photo records stay.

    ``older_than_days`` runs this one sweep against a different age than the standing window —
    what Login access sends when an administrator clears space ahead of time. It is bounded the
    same way the setting is, so no call can reach today's uploads.
    """
    if older_than_days is None:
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
    if category is not None:
        conditions.append(SitePhoto.category == category)
    if plant_id is not None:
        conditions.append(SitePhoto.plant_id == plant_id)
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(days=days)
    # Oldest first, and never the whole table at once: a long-neglected backlog must not be
    # read into memory in one go. The sweep is idempotent, so the remainder goes on the next run.
    limit = max(1, int(max_photos))
    rows = list(db.execute(
        select(SitePhoto.id, SitePhoto.storage_path, SitePhoto.size_bytes)
        .where(
            SitePhoto.created_at < cutoff,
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
    if dry_run:
        result = {
            "dry_run": True,
            "photos": len(entries),
            "bytes_reclaimed": bytes_reclaimed,
            "retention_days": days,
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
        "retention_days": days,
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


# ─────────────────────── Module Cleaning (washing) evidence ───────────────────────
# Module Cleaning photographs are short-lived operational evidence, not audit history: the
# washing report keeps its cleaned-table counts, reviewer and review trail forever, while the
# images themselves are removed in full — original, thumbnail and photo record — three days
# after upload, so the Supabase bucket does not grow without bound on the free tier.
#
# This is deliberately different from the originals sweep above, which only drops the full-size
# original and keeps the record and thumbnail. Issue and PM evidence is audit history and is
# never selected here: the sweep matches on link_type == "washing" only.
WASHING_PHOTO_RETENTION_DAYS = 3
WASHING_SWEEP_ACTION = "Automatically deleted module cleaning photo after 3 days"
_WASHING_SWEEP_LOCK = Lock()


def _expired_washing_photos(db: Session, cutoff: datetime, limit: int) -> list[SitePhoto]:
    """Oldest expired Module Cleaning photos first, never the whole table at once."""
    return list(db.scalars(
        select(SitePhoto)
        .where(SitePhoto.link_type == "washing", SitePhoto.created_at < cutoff)
        .order_by(SitePhoto.created_at, SitePhoto.id)
        .limit(limit)
    ))


def _washing_photo_bytes(photo: SitePhoto) -> int:
    """Bytes this photo still occupies: the original only if it has not already been purged."""
    original = 0 if photo.original_purged_at is not None else int(photo.size_bytes or 0)
    return original + int(photo.thumbnail_size_bytes or 0)


def _washing_photo_paths(photo: SitePhoto) -> list[str]:
    original = photo.storage_path if photo.original_purged_at is None else None
    return [path for path in (original, photo.thumbnail_path) if path]


def purge_expired_washing_photos(db: Session, *, dry_run: bool = False,
                                 max_photos: int = MAX_PHOTOS_PER_RUN) -> dict:
    """Delete Module Cleaning evidence completely once it is older than three days.

    Each photo is removed from Storage *before* its row, and committed one photo at a time, so a
    Storage failure leaves that photo's record intact for the next run to retry instead of
    creating a record that points at an object which no longer exists. The washing report's
    ``evidence`` reference is dropped in the same transaction as the row, so no view is left
    pointing at a deleted photo.

    ``dry_run`` reports what would be removed and changes nothing.
    """
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(days=WASHING_PHOTO_RETENTION_DAYS)
    limit = max(1, int(max_photos))
    photos = _expired_washing_photos(db, cutoff, limit)
    more_remaining = len(photos) == limit

    if dry_run:
        reclaimable = sum(_washing_photo_bytes(photo) for photo in photos)
        logger.info("Module cleaning photo retention dry run: photos=%s reclaimable_bytes=%s",
                    len(photos), reclaimable)
        return {
            "dry_run": True,
            "photos": len(photos),
            "bytes_reclaimed": reclaimable,
            "retention_days": WASHING_PHOTO_RETENTION_DAYS,
            "more_remaining": more_remaining,
        }

    if not _WASHING_SWEEP_LOCK.acquire(blocking=False):
        raise ValueError("A Module Cleaning photo cleanup is already running; try again later")
    deleted = 0
    reclaimed_total = 0
    try:
        for photo in photos:
            paths = _washing_photo_paths(photo)
            reclaimed = _washing_photo_bytes(photo)
            plant = db.get(Plant, photo.plant_id)
            report = None
            try:
                report = db.get(WashingDailyReport, uuid.UUID(photo.link_id or ""))
            except ValueError:
                report = None
            if report is not None and report.plant_id != photo.plant_id:
                report = None
            metadata = {
                "photo_id": str(photo.id), "plant_id": str(photo.plant_id),
                "report_id": photo.link_id, "uploader": photo.uploader_name,
                "file_name": photo.file_name, "uploaded_at": photo.created_at.isoformat(),
                "phase": photo.phase, "slot": photo.slot,
                "size_bytes": int(photo.size_bytes or 0),
                "thumbnail_size_bytes": int(photo.thumbnail_size_bytes or 0),
                "retention_days": WASHING_PHOTO_RETENTION_DAYS,
                "reason": f"Removed automatically {WASHING_PHOTO_RETENTION_DAYS} days after upload",
            }
            if plant is not None:
                metadata["plant_code"] = plant.site_code
                metadata["plant_name"] = plant.plant_name

            release_connection(db)
            storage = SupabaseStorage()
            # Storage first: a failure here must not leave a record pointing at a deleted object.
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
            db.add(AuditLog(
                actor_name="System", action=WASHING_SWEEP_ACTION, module="Washing",
                entity_type="site_photo", entity_id=str(photo.id), metadata_json=metadata,
            ))
            db.delete(photo)
            db.commit()
            adjust_bucket_usage(storage, -reclaimed)
            deleted += 1
            reclaimed_total += reclaimed
    finally:
        _WASHING_SWEEP_LOCK.release()

    if deleted:
        # The washing overview counts saved evidence, so its cached figures are now stale.
        try:
            from app.scheduled.washing_cycles import invalidate_overview_cache
            invalidate_overview_cache()
        except Exception:  # pragma: no cover - cache invalidation must never fail a sweep
            logger.warning("Could not invalidate washing overview cache after photo sweep")
    logger.info("Module cleaning photo retention sweep: photos=%s bytes_reclaimed=%s",
                deleted, reclaimed_total)
    return {
        "dry_run": False,
        "photos": deleted,
        "bytes_reclaimed": reclaimed_total,
        "retention_days": WASHING_PHOTO_RETENTION_DAYS,
        "more_remaining": more_remaining,
    }
