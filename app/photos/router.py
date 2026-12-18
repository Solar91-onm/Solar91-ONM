"""Authenticated, plant-scoped Photo Intelligence with private Supabase objects.

No public image URLs or browser-side service keys. Submissions are committed only after
all bytes are stored; on a partial failure, newly uploaded objects are cleaned up.
"""
from __future__ import annotations

import base64
from io import BytesIO
import json
import logging
import re
from sqlalchemy import Text
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, Response, UploadFile
from fastapi.routing import APIRoute
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from PIL import Image, ImageDraw
from sqlalchemy import and_, case, cast, func, or_, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError, TimeoutError as DBPoolTimeout
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import get_db, release_connection
from app.core.fastjson import json_response
from app.core.models import AuditLog, InventoryItem, Issue, IssueHistory, OMTask, Plant, PlantResponsibility, SitePhoto, User, WashingConfig, WashingDailyReport, WashingTable
from app.core.security import get_current_user, require_csrf, user_scoped_plant_ids, ensure_plant_scope
from app.photos.imaging import PhotoSettings, header_matches, optimize_photo
from app.photos.retention import (
    PHOTO_EVIDENCE_LINK_TYPES, PHOTO_EVIDENCE_RETENTION_BY_LINK_TYPE,
    PHOTO_EVIDENCE_RETENTION_DAYS, PHOTO_EVIDENCE_SWEEP_ACTIONS,
)
from app.storage.service import SupabaseStorage
from app.storage.usage import adjust_bucket_usage, bucket_usage_bytes

def _reference() -> str:
    """Six characters the engineer can read out and the log can be searched for."""
    return uuid.uuid4().hex[:6].upper()


def _handled_elsewhere(error: Exception) -> bool:
    """Database faults that already have a better answer than anything written here.

    A missing table or column is an administrator's problem and the portal names the migration
    to run; an exhausted pool is a "retry shortly". Both come from app.main's handler, so they
    are left to it. Imported inside the call because app.main imports this module.
    """
    if isinstance(error, DBPoolTimeout):
        return True
    from app.main import _is_missing_core_table, _missing_schema_object

    text = str(getattr(error, "orig", error)).lower()
    return _is_missing_core_table(text) or _missing_schema_object(text) is not None


class _PhotoRoute(APIRoute):
    """No photo action ever answers "The database operation could not be completed."

    That sentence is app.main's catch-all for any unrecognised database error. On a photo it is
    the worst possible answer: the site engineer is holding evidence they cannot save, the words
    suggest the whole portal is broken, and afterwards nothing connects what they saw to a line
    in the server log. Every route on this router -- uploading, deleting, relinking a checkpoint,
    clearing storage -- instead logs the driver's own error against a short reference and gives
    the engineer that reference. The faults that already have a better answer are left alone.
    """

    def get_route_handler(self):
        handle = super().get_route_handler()

        async def guarded(request: Request):
            try:
                return await handle(request)
            except SQLAlchemyError as error:
                if _handled_elsewhere(error):
                    raise
                reference = _reference()
                logging.getLogger("solar91.photos").exception(
                    "Photo database failure ref=%s sqlstate=%s constraint=%s method=%s path=%s",
                    reference, getattr(getattr(error, "orig", None), "sqlstate", None)
                    or getattr(getattr(error, "orig", None), "pgcode", None),
                    getattr(getattr(getattr(error, "orig", None), "diag", None), "constraint_name", None),
                    request.method, request.url.path,
                )
                raise HTTPException(
                    503,
                    "This photo action could not be completed. Try it again; if it keeps failing, "
                    f"give your O&M Head reference {reference}.",
                ) from error

        return guarded


router = APIRouter(prefix="/api/photos", tags=["Photo Intelligence"], route_class=_PhotoRoute)
CATEGORIES = {"issue", "pm", "washing", "inventory", "safety", "other"}
LINK_TYPES = {"issue", "pm", "washing", "washing_draft", "inventory"}
EXTENSIONS = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}
MAX_FILES = 10
MAX_ISSUE_PHOTOS = 4   # one ticket's evidence; the Raise issue form offers the same four
# How many Before and After photos a single PM checkpoint takes. This one number is the rule;
# the slot checks, the per-checkpoint ceiling and the submission gate in app/pmplan/tracking.py
# all derive from it, so the three can never again disagree. It is also the number PM_SLOTS in
# assets/js/pm-tracking.js must carry, and it must not exceed the highest PM slot the
# site_photos_slot_check constraint permits.
# ONE, by the PM checkpoint rule approved for 2026-12-11: a checkpoint takes one Before and
# one After photograph. Slots 2-3 are historical PM slots; migration 060 still permits them,
# so existing photographs remain valid and visible in the recorded-PM gallery. New PM uploads
# write slot 1 only.
PM_CHECKPOINT_SLOTS = 1
PM_SLOT_SET = frozenset(range(1, PM_CHECKPOINT_SLOTS + 1))
PM_SLOT_TUPLE = tuple(sorted(PM_SLOT_SET))
MAX_CHECKPOINT_PHOTOS = PM_CHECKPOINT_SLOTS * 2   # one Before and one After set per checkpoint
# How many photos one Module Cleaning day takes, per phase. The same rule: one number per
# phase, and neither may exceed the highest washing slot site_photos_slot_check permits.
# TWO Before and THREE After, by the requirement of 2026-12-15: the state of the modules before
# the work is proven by two photographs, the work done by three. Migrations 061/068 widened the
# constraint to slots 3-4 for washing and washing_draft in both phases, so the third After slot
# needs no new migration -- it writes a slot the live constraint already accepts. Slot 4 is
# still never written; days recorded while four were offered keep theirs, read-only.
WASHING_SLOTS = 2
WASHING_AFTER_SLOTS = 3
WASHING_SLOT_SET = frozenset(range(1, WASHING_SLOTS + 1))
WASHING_SLOT_TUPLE = tuple(sorted(WASHING_SLOT_SET))
WASHING_AFTER_SLOT_SET = frozenset(range(1, WASHING_AFTER_SLOTS + 1))
WASHING_AFTER_SLOT_TUPLE = tuple(sorted(WASHING_AFTER_SLOT_SET))
WASHING_STAFF_SLOT_SET = frozenset({1})
WASHING_STAFF_SLOT_TUPLE = (1,)


# The cleaning staff's own attendance evidence: one photograph as they arrive, one as they
# leave. Stored on the same day (link_type washing / washing_draft) under their own phase, never
# in a Before or After slot, so staff evidence and site evidence can never be read as each other.
# site_photos_phase_check must name them: database/migrations/070_washing_staff_photo_phases.sql.
WASHING_STAFF_PHASES = ("entry", "exit")
WASHING_SITE_PHASES = ("before", "after")
WASHING_PHASES = WASHING_SITE_PHASES + WASHING_STAFF_PHASES
WASHING_STAFF_SLOTS = 1


def washing_slots(phase: str | None) -> int:
    """How many slots that phase offers. One place decides, for the API and every caller."""
    if phase in WASHING_STAFF_PHASES:
        return WASHING_STAFF_SLOTS
    return WASHING_AFTER_SLOTS if phase == "after" else WASHING_SLOTS


def washing_slot_set(phase: str | None) -> frozenset[int]:
    if phase in WASHING_STAFF_PHASES:
        return WASHING_STAFF_SLOT_SET
    return WASHING_AFTER_SLOT_SET if phase == "after" else WASHING_SLOT_SET


def washing_slot_tuple(phase: str | None) -> tuple[int, ...]:
    if phase in WASHING_STAFF_PHASES:
        return WASHING_STAFF_SLOT_TUPLE
    return WASHING_AFTER_SLOT_TUPLE if phase == "after" else WASHING_SLOT_TUPLE
MAX_SIZE = 15 * 1024 * 1024
MAX_WASHING_PDF_SIZE = 10 * 1024 * 1024
PHOTO_STORAGE_FULL = "Photo storage is full — contact an administrator."


class PMCheckpointPhotoLink(BaseModel):
    activity_id: uuid.UUID
    checklist_item_id: str = Field(min_length=1, max_length=80)
    # Optional so existing callers keep working; the portal always sends it, so an assigned
    # photograph reads as Before or After wherever it is shown.
    phase: Literal["before", "after"] | None = None


def _role(user: User, write=False):
    allowed = (
        {"O&M Head", "Assignee", "Site Engineer"}
        if write else {"O&M Head", "Assignee", "Site Engineer", "Administration", "Supervisor"}
    )
    if not user.is_active or user.role not in allowed:
        raise HTTPException(403, "Photo Intelligence is not available for this account")


def _plant(db: Session, user: User, plant_id: uuid.UUID) -> Plant:
    ensure_plant_scope(db, user, plant_id)
    plant = db.get(Plant, plant_id)
    if not plant:
        raise HTTPException(404, "Plant was not found")
    return plant


def _resolve_link(db: Session, plant_id: uuid.UUID, kind: str | None, ref: str | None):
    kind, ref = (kind or "").strip(), (ref or "").strip()
    if not kind and not ref:
        return None, None
    if kind not in LINK_TYPES or not ref or len(ref) > 120:
        raise HTTPException(422, "Choose a valid linked record or leave both fields empty")
    if kind == "washing_draft":
        from app.photos.washing_drafts import parse_washing_draft_ref
        try:
            draft_plant_id, _report_date = parse_washing_draft_ref(ref)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        if draft_plant_id != plant_id:
            raise HTTPException(422, "The photo draft belongs to another plant")
        return kind, ref
    models = {
        "issue": (Issue, Issue.ticket_no),
        "pm": (OMTask, OMTask.work_order_no),
        "washing": (WashingDailyReport, WashingDailyReport.id),
        "inventory": (InventoryItem, InventoryItem.legacy_id),
    }
    model, field = models[kind]
    washing_draft_date = None
    washing_draft_existing_id = None
    if kind == "washing":
        try:
            val = uuid.UUID(ref)
        except ValueError:
            raise HTTPException(422, "Choose a valid module cleaning report") from None
    else:
        val = ref
    obj = db.scalar(select(model).where(model.plant_id == plant_id, field == val))
    if not obj or (kind == "issue" and obj.deleted_at is not None):
        raise HTTPException(422, "Linked record was not found at the selected plant")
    return kind, ref


def _row(photo: SitePhoto, plant: Plant) -> dict:
    iso = photo.created_at
    if iso.tzinfo is None:
        iso = iso.replace(tzinfo=timezone.utc)
    issue = {"id": photo.link_id, "status": "Linked"} if photo.link_type == "issue" else None
    return {"id": str(photo.id), "source": "server", "plant": plant.plant_name, "plantId": str(plant.id),
            "category": photo.category, "description": photo.description or "", "tags": photo.tags or [],
            "uploader": photo.uploader_name, "uploadedAt": iso.isoformat(),
            "expiresAt": None, "status": "processed", "issue": issue,
            "linkType": photo.link_type, "linkId": photo.link_id,
            "inventoryId": photo.link_id if photo.link_type == "inventory" else "",
            "fileName": photo.file_name, "fileSize": photo.size_bytes, "previewUrl": None,
            "contentType": photo.content_type,
            "thumbnailUrl": f"/api/photos/{photo.id}/image?size=thumb",
            "originalUrl": f"/api/photos/{photo.id}/image?size=original",
            "thumbnailSizeBytes": photo.thumbnail_size_bytes,
            "width": photo.width, "height": photo.height,
            "originalPurgedAt": photo.original_purged_at.isoformat() if photo.original_purged_at else None,
            "phase": photo.phase, "slot": photo.slot,
            "checklistItemId": photo.checklist_item_id}


def _is_own_supplementary_pm_photo(photo: SitePhoto, user: User, activity) -> bool:
    if (user.role not in {"O&M Head", "Assignee"} or photo.link_type != "pm"
            or photo.uploaded_by != user.id
            or activity is None or activity.plant_id != photo.plant_id
            or activity.submitted_at is None):
        return False
    uploaded_at = photo.created_at
    submitted_at = activity.submitted_at
    if uploaded_at.tzinfo is None:
        uploaded_at = uploaded_at.replace(tzinfo=timezone.utc)
    if submitted_at.tzinfo is None:
        submitted_at = submitted_at.replace(tzinfo=timezone.utc)
    return uploaded_at >= submitted_at


def _pm_activity_for_photo(db: Session, photo: SitePhoto):
    if photo.link_type != "pm":
        return None
    try:
        activity_id = uuid.UUID(photo.link_id or "")
    except ValueError:
        return None
    from app.pmplan.tracking import PMTrackingActivity
    return db.get(PMTrackingActivity, activity_id)


@router.get("/plants")
def plants(db: Annotated[Session, Depends(get_db)], user: Annotated[User, Depends(get_current_user)]):
    _role(user)
    allowed = user_scoped_plant_ids(db, user)
    q = select(Plant).order_by(Plant.site_code)
    if allowed is not None:
        q = q.where(Plant.id.in_(allowed))
    return [{"id": str(p.id), "name": p.plant_name, "code": p.site_code} for p in db.scalars(q)]


@router.get("/links")
def links(db: Annotated[Session, Depends(get_db)], user: Annotated[User, Depends(get_current_user)],
          plant_id: uuid.UUID, kind: str, q: str = ""):
    _role(user)
    _plant(db, user, plant_id)
    if kind not in LINK_TYPES or kind == "washing_draft":
        raise HTTPException(422, "Unsupported link type")
    q = q.strip()[:80]
    if kind == "issue":
        stmt = select(Issue).where(Issue.plant_id == plant_id, Issue.deleted_at.is_(None))
        if q: stmt = stmt.where(or_(Issue.ticket_no.ilike(f"%{q}%"), Issue.description.ilike(f"%{q}%")))
        rows = db.scalars(stmt.order_by(Issue.created_at.desc()).limit(60))
        return [{"id": r.ticket_no, "label": f"{r.ticket_no} · {r.description[:65]}"} for r in rows]
    if kind == "pm":
        stmt = select(OMTask).where(OMTask.plant_id == plant_id)
        if q: stmt = stmt.where(or_(OMTask.work_order_no.ilike(f"%{q}%"), OMTask.task_name.ilike(f"%{q}%")))
        return [{"id": r.work_order_no, "label": f"{r.work_order_no} · {r.task_name[:65]}"} for r in db.scalars(stmt.order_by(OMTask.created_at.desc()).limit(60))]
    if kind == "washing":
        stmt = select(WashingDailyReport).where(WashingDailyReport.plant_id == plant_id)
        if q: stmt = stmt.where(WashingDailyReport.remarks.ilike(f"%{q}%"))
        return [{"id": str(r.id), "label": f"{r.report_date} · Cycle {r.cycle_no} · {r.job_status}"} for r in db.scalars(stmt.order_by(WashingDailyReport.report_date.desc()).limit(60))]
    stmt = select(InventoryItem).where(InventoryItem.plant_id == plant_id)
    if q: stmt = stmt.where(or_(InventoryItem.legacy_id.ilike(f"%{q}%"), InventoryItem.item_name.ilike(f"%{q}%")))
    return [{"id": r.legacy_id, "label": f"{r.item_name or 'Inventory'} · {r.sku or r.legacy_id}"} for r in db.scalars(stmt.order_by(InventoryItem.created_at.desc()).limit(60))]


@router.get("")
def list_photos(db: Annotated[Session, Depends(get_db)], user: Annotated[User, Depends(get_current_user)],
                plant: str = "all", q: str = "", category: str = "all", uploader: str = "all", issue: str = "all",
                link: str = "all", link_id: str | None = Query(None, max_length=120),
                window: str = "30d", sort: str = "newest", offset: int = Query(0, ge=0, le=5000), limit: int = Query(60, ge=1, le=120),
                meta: bool = True, cursor: str | None = Query(None, max_length=200),
                phase_slots: bool = False):
    _role(user)
    if phase_slots and (link not in {"washing", "washing_draft"} or not link_id):
        raise HTTPException(422, "Photo slot lookup requires a Module Cleaning link")
    allowed = user_scoped_plant_ids(db, user)
    if allowed is not None and not allowed:
        return {"items": [], "total": 0, "summary": {"inWindow":0,"today":0,"awaiting":0,"unlinked":0}, "days": {}, "facets": {"uploaders":[],"issues":[]},
                "has_more": False, "next_cursor": None}
    now = datetime.now(timezone.utc)
    days = {"24h": 1, "7d": 7, "30d": 30, "all": None}.get(window, 30)
    stmt = select(SitePhoto).join(Plant, SitePhoto.plant_id == Plant.id)
    if days is not None: stmt = stmt.where(SitePhoto.created_at >= now-timedelta(days=days))
    if allowed is not None: stmt = stmt.where(SitePhoto.plant_id.in_(allowed))
    if plant != "all":
        stmt = stmt.where(or_(Plant.id == uuid.UUID(plant) if _valid_uuid(plant) else Plant.id == uuid.UUID(int=0), Plant.plant_name == plant))
    if category != "all": stmt = stmt.where(SitePhoto.category == category)
    if uploader != "all": stmt = stmt.where(SitePhoto.uploader_name == uploader)
    if issue == "linked": stmt = stmt.where(SitePhoto.link_type.is_not(None))
    elif issue == "unlinked": stmt = stmt.where(SitePhoto.link_type.is_(None))
    elif issue != "all": stmt = stmt.where(SitePhoto.link_type == "issue", SitePhoto.link_id == issue)
    if link != "all": stmt = stmt.where(SitePhoto.link_type == link)
    if link_id is not None:
        stmt = stmt.where(SitePhoto.link_id == link_id.strip())
    if phase_slots:
        # Match the washing-slot partial index so opening a daily record doesn't scan
        # the full evidence table as it grows.
        stmt = stmt.where(
            SitePhoto.category == "washing",
            SitePhoto.phase.is_not(None),
            SitePhoto.phase.in_(WASHING_PHASES),
        )
    if q.strip():
        words = q.strip().split()[:8]
        for word in words:
            term = f"%{word[:70]}%"
            stmt = stmt.where(or_(SitePhoto.description.ilike(term), SitePhoto.file_name.ilike(term),
                                  SitePhoto.link_id.ilike(term), Plant.site_code.ilike(term),
                                  Plant.plant_name.ilike(term), SitePhoto.uploader_name.ilike(term),
                                  SitePhoto.tags.cast(Text).ilike(term)))
    oldest = sort == "oldest"
    # Stable order: time, then id for photos saved in the same instant (one submission shares a timestamp).
    ordered = stmt.order_by(*((SitePhoto.created_at.asc(), SitePhoto.id.asc()) if oldest else (SitePhoto.created_at.desc(), SitePhoto.id.desc())))
    page = ordered.add_columns(Plant)
    if cursor:
        # Keyset paging: continue after the last photo shown, however deep, and unaffected by new uploads.
        at, after_id = _decode_cursor(cursor)
        later = (SitePhoto.created_at > at) | ((SitePhoto.created_at == at) & (SitePhoto.id > after_id))
        earlier = (SitePhoto.created_at < at) | ((SitePhoto.created_at == at) & (SitePhoto.id < after_id))
        page = page.where(later if oldest else earlier)
    else:
        page = page.offset(offset)
    # The plant row comes back with each photo from the join already in the query (no second lookup).
    rows = db.execute(page.limit(limit + 1)).all()
    has_more = len(rows) > limit
    rows = rows[:limit]
    items = [_row(photo, p) for photo, p in rows]
    pm_rows = [(photo, plant) for photo, plant in rows if photo.link_type == "pm"]
    if pm_rows:
        from app.pmplan.tracking import PMTrackingActivity

        activity_ids = set()
        for photo, _plant in pm_rows:
            try:
                activity_ids.add(uuid.UUID(photo.link_id or ""))
            except ValueError:
                continue
        activities = {
            str(activity.id): activity
            for activity in db.scalars(select(PMTrackingActivity).where(PMTrackingActivity.id.in_(activity_ids)))
        } if activity_ids else {}
        plant_ids = {plant.id for _photo, plant in pm_rows}
        pm_owners = {
            row.plant_id: row.assigned_user_id for row in db.scalars(
                select(PlantResponsibility).where(
                    PlantResponsibility.area == "pm",
                    PlantResponsibility.plant_id.in_(plant_ids),
                )
            )
        } if plant_ids and user.role == "Assignee" else {}
        for (photo, plant), item in zip(rows, items):
            if photo.link_type != "pm":
                continue
            item["canDelete"] = (
                user.role in {"O&M Head", "Administration"}
                or (user.role == "Assignee" and pm_owners.get(plant.id) == user.id)
                or _is_own_supplementary_pm_photo(photo, user, activities.get(photo.link_id))
            )
    paging = {"has_more": has_more, "next_cursor": _encode_cursor(rows[-1][0]) if has_more else None}
    if not meta:
        # A further page of a gallery that already has its totals, facets and day counts: rows only.
        return json_response({"items": items, **paging})
    # Aggregate within the filtered selection; never pull entire photo metadata into application memory.
    filtered = stmt.order_by(None).subquery()
    today_start = datetime.combine(now.date(), datetime.min.time(), tzinfo=timezone.utc)
    count, today, unlinked = db.execute(select(func.count(filtered.c.id),
        func.sum(case((filtered.c.created_at >= today_start, 1), else_=0)),
        func.sum(case((filtered.c.link_type.is_(None), 1), else_=0)))).one()
    count = int(count or 0)
    summary = {"inWindow": count, "today": int(today or 0), "awaiting": 0, "unlinked": int(unlinked or 0)}
    # Facets from the most recent 200 matches, three columns only; never an unbounded historical register.
    recent = db.execute(select(filtered.c.uploader_name, filtered.c.link_type, filtered.c.link_id)
                        .order_by(filtered.c.created_at.desc()).limit(200)).all()
    uploaders = sorted({name for name, _, _ in recent})
    issues = sorted({ref for _, kind, ref in recent if kind == "issue" and ref})
    dates = {str(date): int(n) for date,n in db.execute(
        select(func.date(filtered.c.created_at),func.count()).group_by(func.date(filtered.c.created_at)))}
    return json_response({"items": items, **paging, "total": count, "summary": summary, "days": dates,
                          "facets": {"uploaders": uploaders, "issues": [{"id": v, "status":"Linked"} for v in issues]}})


def _encode_cursor(photo: SitePhoto) -> str:
    return base64.urlsafe_b64encode(f"{photo.created_at.isoformat()}|{photo.id}".encode()).decode().rstrip("=")


def _decode_cursor(value: str) -> tuple[datetime, uuid.UUID]:
    try:
        at, ident = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4)).decode().split("|")
        return datetime.fromisoformat(at), uuid.UUID(ident)
    except (ValueError, UnicodeDecodeError):
        raise HTTPException(422, "Invalid page cursor; reload the gallery") from None


def _valid_uuid(s):
    try: uuid.UUID(s); return True
    except (ValueError, AttributeError): return False




def _may_assign_pm_checkpoint_photo(db: Session, user: User, plant: Plant, activity) -> bool:
    """Return whether this user may map an unassigned photo on this PM activity."""
    if not user.is_active:
        return False
    if user.role == "O&M Head":
        return True
    if user.role == "Assignee":
        pm_owner = db.scalar(select(PlantResponsibility.assigned_user_id).where(
            PlantResponsibility.plant_id == plant.id,
            PlantResponsibility.area == "pm",
        ))
        return pm_owner == user.id
    if user.role == "Site Engineer":
        return activity.submitted_by == user.id
    return False

def _admin(user: User) -> None:
    if not user.is_active or user.role not in {"O&M Head", "Administration"}:
        raise HTTPException(403, "Administrator access is required")


@router.get("/storage-usage")
def storage_usage(db: Annotated[Session, Depends(get_db)], user: Annotated[User, Depends(get_current_user)],
                  refresh: bool = False):
    # Read-only bucket total. Allowed for everyone who can clear photo storage, so the panel's
    # headline figure loads for an Assignee too; Site Engineers and Supervisors stay out.
    _photo_storage_admin(user)
    release_connection(db)
    settings = get_settings()
    if not settings.storage_configured:
        # Not a failure: show the admin screen a clear configured=false state rather than an error.
        return {
            "configured": False, "used_bytes": None,
            "capacity_bytes": settings.storage_capacity_bytes,
            "warn_bytes": settings.storage_warn_bytes,
            "block_bytes": settings.storage_block_bytes,
        }
    used = bucket_usage_bytes(SupabaseStorage(), force_refresh=refresh)
    return {
        "configured": True, "used_bytes": used,
        "capacity_bytes": settings.storage_capacity_bytes,
        "warn_bytes": settings.storage_warn_bytes,
        "block_bytes": settings.storage_block_bytes,
    }


class RetentionWindow(BaseModel):
    days: int = Field(ge=7, le=365)
    category: str | None = None
    plant_id: uuid.UUID | None = None
    automatic: bool | None = None


class RetentionPurge(BaseModel):
    """An optional age for this one sweep, and a dry run to show what it would remove.

    ``older_than_days`` is what the standing retention sweep uses and is unchanged.
    ``from_date``/``to_date`` select one inclusive calendar range instead; sending both an age
    and a range is refused rather than guessed at.
    """
    older_than_days: int | None = Field(default=None, ge=1, le=365)
    dry_run: bool = False
    category: str | None = None
    plant_id: uuid.UUID | None = None
    from_date: date | None = None
    to_date: date | None = None
    link_type: Literal["pm", "issue", "washing", "inventory", "unlinked"] | None = None


class PhotoBulkDelete(BaseModel):
    """A date range of photos to remove entirely. Measures unless ``dry_run`` is set to false."""
    from_date: date
    to_date: date
    plant_id: uuid.UUID | None = None
    category: str | None = None
    link_type: Literal["pm", "issue", "washing", "inventory", "unlinked"] | None = None
    dry_run: bool = True


# Who may measure and clear photo storage. O&M Head and Administration as before, plus the
# Assignee, who carries portfolio-wide operational responsibility and keeps the bucket under
# control between visits. Deliberately a separate helper: _admin() guards unrelated endpoints
# (and the retention *window*), and widening it would hand those to the Assignee too.
PHOTO_STORAGE_ROLES = {"O&M Head", "Administration", "Assignee"}


def _photo_storage_admin(user: User) -> None:
    if not user.is_active or user.role not in PHOTO_STORAGE_ROLES:
        raise HTTPException(403, "Photo storage management is not available for this account")


@router.get("/retention")
def photo_retention(db: Annotated[Session, Depends(get_db)], user: Annotated[User, Depends(get_current_user)]):
    """The window originals are kept for, where it came from and who last changed it."""
    _admin(user)
    from app.photos.retention import retention_settings

    return retention_settings(db)


@router.put("/retention", dependencies=[Depends(require_csrf)])
def set_photo_retention(payload: RetentionWindow, db: Annotated[Session, Depends(get_db)],
                        user: Annotated[User, Depends(get_current_user)]):
    """Change how long originals are kept. Only the O&M Head, and nothing is deleted here."""
    if user.role != "O&M Head":
        raise HTTPException(403, "Only the O&M Head can change the photo retention window")
    from app.photos.retention import set_retention_days

    try:
        return set_retention_days(db, user, payload.days, category=payload.category, plant_id=payload.plant_id,
                                  automatic=payload.automatic, replace_scope=bool({"category", "plant_id"} & payload.model_fields_set))
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


@router.post("/retention/purge", dependencies=[Depends(require_csrf)])
def manual_retention_purge(db: Annotated[Session, Depends(get_db)], user: Annotated[User, Depends(get_current_user)],
                           payload: RetentionPurge | None = None):
    """Free space: delete full-size originals, keep thumbnails and the photo records."""
    _photo_storage_admin(user)
    from app.photos.retention import purge_photo_originals

    request = payload or RetentionPurge()
    try:
        return purge_photo_originals(db, dry_run=request.dry_run, older_than_days=request.older_than_days,
                                     category=request.category, plant_id=request.plant_id,
                                     from_date=request.from_date, to_date=request.to_date,
                                     link_type=request.link_type,
                                     override_scope=bool({"category", "plant_id"} & request.model_fields_set))
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


@router.post("/bulk-delete", dependencies=[Depends(require_csrf)])
def bulk_delete_photos_endpoint(payload: PhotoBulkDelete,
                                db: Annotated[Session, Depends(get_db)],
                                user: Annotated[User, Depends(get_current_user)]):
    """Permanently remove every photo captured in a date range: objects, thumbnails and rows.

    Unlike a purge, nothing survives this — the photographs disappear from the records they are
    attached to. ``dry_run`` defaults to true, so a call that omits it reports what it would
    remove and deletes nothing; the panel shows that figure before it asks for confirmation.
    One call is capped, and ``truncated`` says another is needed.
    """
    _photo_storage_admin(user)
    from app.photos.retention import bulk_delete_photos

    try:
        return bulk_delete_photos(
            db, from_date=payload.from_date, to_date=payload.to_date,
            plant_id=payload.plant_id, category=payload.category,
            link_type=payload.link_type, dry_run=payload.dry_run, actor=user,
        )
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


# The portfolio-wide Photo Gallery is intentionally narrower than record-level evidence access.
# Site Engineers and Supervisors may still capture and view evidence inside the records they are
# authorised to work on, but cannot open this gallery.
PHOTO_GALLERY_ROLES = {"O&M Head", "Assignee", "Administration"}
# Inventory, safety and other unlinked evidence is outside this operational expiry workflow.
GALLERY_LINK_TYPES = PHOTO_EVIDENCE_LINK_TYPES
GALLERY_SOURCE_LABELS = {"issue": "Site Issue", "washing": "Module Cleaning",
                         "pm": "Preventive Maintenance"}
# Which PlantResponsibility area configures the Assignee who may delete a photo of each source.
# Module Cleaning keeps using WashingConfig, exactly as the rest of the washing workflow does.
GALLERY_RESPONSIBILITY_AREA = {"pm": "pm", "issue": "health"}
GALLERY_SWEPT_LINK_TYPES = set(GALLERY_LINK_TYPES)
GALLERY_DELETE_ACTIONS = {"washing": "Deleted module cleaning photo",
                          "issue": "Deleted site issue photo",
                          "pm": "Deleted PM photo"}
GALLERY_DELETE_MODULES = {"washing": "Washing", "issue": "Issues", "pm": "PM"}
# The evidence expiry window and actions are defined beside the scheduled sweep.


def _photo_gallery_role(user: User) -> None:
    if not user.is_active or user.role not in PHOTO_GALLERY_ROLES:
        raise HTTPException(403, "The Photo Gallery is not available for this account")


def _can_delete_gallery_photo(
    db: Session, user: User, plant_id: uuid.UUID, link_type: str, photo: SitePhoto | None = None,
) -> bool:
    """O&M Head and Administration may delete any gallery photo.

    An Assignee may delete for a plant they are configured for, in the area that owns that
    photo's record: WashingConfig for Module Cleaning, PlantResponsibility('pm') for PM and
    PlantResponsibility('health') for Site Issues. They may also remove their own PM photos
    uploaded after the activity was submitted, whether or not they have since been tagged.
    """
    if user.role in {"O&M Head", "Administration"}:
        return True
    if user.role != "Assignee":
        return False
    if photo is not None and _is_own_supplementary_pm_photo(
        photo, user, _pm_activity_for_photo(db, photo)
    ):
        return True
    if link_type == "washing":
        config = db.get(WashingConfig, plant_id)
        return bool(config and config.assigned_user_id == user.id)
    area = GALLERY_RESPONSIBILITY_AREA.get(link_type)
    if area is None:
        return False
    owner = db.get(PlantResponsibility, (plant_id, area))
    return bool(owner and owner.assigned_user_id == user.id)


def _uuid_text_match(column):
    # link_id is text for the shared SitePhoto model; normalize UUID formatting so these joins
    # work with both PostgreSQL UUIDs and SQLite's CHAR(32) test representation.
    return func.replace(cast(column, Text), "-", "") == func.replace(SitePhoto.link_id, "-", "")


def _washing_report_join():
    # Constrained on link_type too: with several photo sources in one query, an unconstrained id
    # comparison could in principle attach a report to a photo of another kind.
    return and_(SitePhoto.link_type == "washing", _uuid_text_match(WashingDailyReport.id))


def _gallery_joins(stmt, activity_model):
    """Plant plus each source's own record, so one page needs no follow-up query per photo."""
    return (stmt
            .join(Plant, SitePhoto.plant_id == Plant.id)
            .outerjoin(WashingDailyReport, _washing_report_join())
            .outerjoin(Issue, and_(SitePhoto.link_type == "issue",
                                   Issue.ticket_no == SitePhoto.link_id,
                                   Issue.deleted_at.is_(None)))
            .outerjoin(activity_model, and_(SitePhoto.link_type == "pm",
                                            _uuid_text_match(activity_model.id))))


@router.get("/gallery")
def photo_gallery(
    db: Annotated[Session, Depends(get_db)], user: Annotated[User, Depends(get_current_user)],
    plant_id: str = "all", q: str = "", uploader: str = "all", phase: str = "all",
    source: str = "all", review_status: str = "all", from_date: date | None = None,
    to_date: date | None = None, sort: str = "newest", offset: int = Query(0, ge=0, le=5000),
    limit: int = Query(48, ge=1, le=100),
):
    """A role-gated, searchable gallery of Site Issue, Module Cleaning and PM evidence."""
    _photo_gallery_role(user)
    from app.pmplan.tracking import PMTrackingActivity   # imported here to avoid an import cycle

    if source not in {"all", *GALLERY_LINK_TYPES}:
        raise HTTPException(422, "Choose a valid photo source")
    if phase not in {"all", "before", "after", "general"}:
        raise HTTPException(422, "Choose a valid photo phase")
    if review_status not in {"all", "Pending", "Confirmed", "Rejected"}:
        raise HTTPException(422, "Choose a valid report status")
    if sort not in {"newest", "oldest"}:
        raise HTTPException(422, "Choose newest or oldest first")
    if from_date and to_date and from_date > to_date:
        raise HTTPException(422, "The start date must be on or before the end date")

    stmt = _gallery_joins(
        select(SitePhoto, Plant, WashingDailyReport, Issue, PMTrackingActivity), PMTrackingActivity
    ).where(SitePhoto.link_type.in_(GALLERY_LINK_TYPES))
    if source != "all":
        stmt = stmt.where(SitePhoto.link_type == source)
    if plant_id != "all":
        if not _valid_uuid(plant_id):
            raise HTTPException(422, "Choose a valid plant")
        stmt = stmt.where(SitePhoto.plant_id == uuid.UUID(plant_id))
    if uploader != "all":
        stmt = stmt.where(SitePhoto.uploader_name == uploader)
    if phase == "general":
        stmt = stmt.where(SitePhoto.phase.is_(None))
    elif phase != "all":
        stmt = stmt.where(SitePhoto.phase == phase)
    if review_status != "all":
        # The review state belongs to a Module Cleaning report, so this also narrows the view to
        # Module Cleaning photographs.
        stmt = stmt.where(SitePhoto.link_type == "washing",
                          WashingDailyReport.review_status == review_status)
    if from_date:
        stmt = stmt.where(SitePhoto.created_at >= datetime.combine(from_date, datetime.min.time(), timezone.utc))
    if to_date:
        stmt = stmt.where(SitePhoto.created_at < datetime.combine(to_date + timedelta(days=1), datetime.min.time(), timezone.utc))
    if q.strip():
        for word in q.strip().split()[:8]:
            term = f"%{word[:70]}%"
            stmt = stmt.where(or_(
                SitePhoto.description.ilike(term), SitePhoto.file_name.ilike(term),
                SitePhoto.uploader_name.ilike(term), Plant.site_code.ilike(term),
                Plant.plant_name.ilike(term), WashingDailyReport.remarks.ilike(term),
                cast(WashingDailyReport.cycle_no, Text).ilike(term),
                Issue.ticket_no.ilike(term), Issue.description.ilike(term),
                Issue.status.ilike(term),
                PMTrackingActivity.equipment.ilike(term),
                PMTrackingActivity.equipment_id.ilike(term),
                PMTrackingActivity.remarks.ilike(term),
            ))

    filtered = stmt.order_by(None).with_only_columns(SitePhoto.id).subquery()
    total = int(db.scalar(select(func.count()).select_from(filtered)) or 0)
    order = ((SitePhoto.created_at.asc(), SitePhoto.id.asc()) if sort == "oldest"
             else (SitePhoto.created_at.desc(), SitePhoto.id.desc()))
    rows = db.execute(stmt.order_by(*order).offset(offset).limit(limit + 1)).all()
    has_more = len(rows) > limit
    rows = rows[:limit]

    # One lookup per responsibility table for the whole page, never one per photo. Only an
    # Assignee needs them: the other two roles may delete regardless.
    configs: dict = {}
    responsibilities: dict = {}
    plant_ids = {plant.id for _, plant, _, _, _ in rows}
    if plant_ids and user.role == "Assignee":
        configs = {row.plant_id: row for row in db.scalars(
            select(WashingConfig).where(WashingConfig.plant_id.in_(plant_ids)))}
        responsibilities = {(row.plant_id, row.area): row for row in db.scalars(
            select(PlantResponsibility).where(PlantResponsibility.plant_id.in_(plant_ids)))}

    def may_delete(photo: SitePhoto, plant: Plant) -> bool:
        if user.role in {"O&M Head", "Administration"}:
            return True
        if user.role != "Assignee":
            return False
        if photo.link_type == "washing":
            config = configs.get(plant.id)
            return bool(config and config.assigned_user_id == user.id)
        area = GALLERY_RESPONSIBILITY_AREA.get(photo.link_type)
        owner = responsibilities.get((plant.id, area)) if area else None
        return bool(owner and owner.assigned_user_id == user.id)

    items = []
    for photo, plant, report, issue, activity in rows:
        item = _row(photo, plant)
        item.update({
            "plantCode": plant.site_code,
            "sourceLabel": GALLERY_SOURCE_LABELS.get(photo.link_type, "Evidence"),
            "canDelete": may_delete(photo, plant),
            "deleteAfterAt": (
                (photo.created_at + timedelta(
                    days=PHOTO_EVIDENCE_RETENTION_BY_LINK_TYPE[photo.link_type]
                )).isoformat()
                if photo.link_type in GALLERY_SWEPT_LINK_TYPES else None
            ),
        })
        if photo.link_type == "washing":
            item.update({
                "recordRef": f"Cycle {report.cycle_no}" if report else "Report unavailable",
                "recordStatus": report.review_status if report else "Report unavailable",
                "reportDate": report.report_date.isoformat() if report else None,
                "cycleMonth": report.cycle_month if report else None,
                "cycleNo": report.cycle_no if report else None,
                "jobStatus": report.job_status if report else None,
                "reviewStatus": report.review_status if report else "Report unavailable",
                "reportedBy": report.reported_by if report else None,
                "reportRemarks": report.remarks if report else None,
            })
        elif photo.link_type == "issue":
            item.update({
                "recordRef": issue.ticket_no if issue else (photo.link_id or "Issue unavailable"),
                "recordStatus": issue.status if issue else "Issue unavailable",
                "reviewStatus": issue.status if issue else "Issue unavailable",
                "issueTicket": issue.ticket_no if issue else photo.link_id,
                "issueStatus": issue.status if issue else None,
                "issueDescription": (issue.description or "")[:280] if issue else None,
                "reportDate": issue.occurred_at.isoformat() if issue and issue.occurred_at else None,
            })
        else:
            checkpoint = None
            if activity is not None and photo.checklist_item_id:
                checkpoint = next(
                    (entry.get("task") for entry in (activity.checklist or [])
                     if isinstance(entry, dict) and entry.get("id") == photo.checklist_item_id),
                    None)
            pm_date = (activity.inspected_on or activity.scheduled_on) if activity else None
            item.update({
                "checkpoint": checkpoint,
                "recordRef": activity.equipment_id if activity else "Activity unavailable",
                "recordStatus": activity.status if activity else "Activity unavailable",
                "reviewStatus": activity.status if activity else "Activity unavailable",
                "pmEquipment": activity.equipment if activity else None,
                "pmEquipmentId": activity.equipment_id if activity else None,
                "pmStatus": activity.status if activity else None,
                "reportDate": activity.scheduled_on.isoformat() if activity else None,
                "pmDate": pm_date.isoformat() if pm_date else None,
                "pmDateLabel": (
                    "Inspection date" if activity and activity.inspected_on else "Scheduled date"
                ) if activity else "PM date unavailable",
            })
        items.append(item)

    uploaders = sorted({name for name in db.scalars(
        select(SitePhoto.uploader_name).where(SitePhoto.link_type.in_(GALLERY_LINK_TYPES))
        .distinct().order_by(SitePhoto.uploader_name)
    ) if name})
    return json_response({
        "items": items, "total": total, "offset": offset, "limit": limit,
        "has_more": has_more, "next_offset": offset + len(items) if has_more else None,
        "uploaders": uploaders, "sources": list(GALLERY_LINK_TYPES),
        "source_labels": GALLERY_SOURCE_LABELS,
        "retention_days": PHOTO_EVIDENCE_RETENTION_DAYS,
        "retention_days_by_source": PHOTO_EVIDENCE_RETENTION_BY_LINK_TYPE,
        "retention_active": get_settings().storage_configured,
        "retention_note": (
            "Module Cleaning photos are permanently deleted from Storage and the photo register "
            "15 days after upload; Site Issue and PM photos are deleted after 30 days. "
            "Operational records and expiry audit history remain."
        ),
    })


@router.get("/gallery/activity")
def photo_gallery_activity(
    db: Annotated[Session, Depends(get_db)], user: Annotated[User, Depends(get_current_user)],
    limit: int = Query(100, ge=1, le=200),
):
    _photo_gallery_role(user)
    actions = (
        "Uploaded washing photo evidence", "Removed washing photo evidence",
        "Uploaded Module Cleaning Before photo draft", "Removed Module Cleaning Before photo draft",
        "Uploaded site issue photo evidence", "Uploaded PM photo evidence",
        "Linked PM photo to checklist checkpoint", "Replaced PM checkpoint photo",
        "Deleted module cleaning photo", *PHOTO_EVIDENCE_SWEEP_ACTIONS.values(),
        "Deleted site issue photo", "Deleted PM photo",
    )
    rows = list(db.scalars(select(AuditLog).where(
        AuditLog.action.in_(actions)
    ).order_by(AuditLog.created_at.desc(), AuditLog.id.desc()).limit(limit)))
    report_ids = set()
    plant_ids = set()
    for row in rows:
        metadata = row.metadata_json or {}
        if row.entity_type == "washing_daily_report":
            try:
                report_ids.add(uuid.UUID(row.entity_id or ""))
            except ValueError:
                pass
        if metadata.get("plant_id") and _valid_uuid(metadata.get("plant_id")):
            plant_ids.add(uuid.UUID(metadata["plant_id"]))
    reports = {report.id: report for report in db.scalars(
        select(WashingDailyReport).where(WashingDailyReport.id.in_(report_ids))
    )} if report_ids else {}
    plant_ids.update(report.plant_id for report in reports.values())
    plants = {plant.id: plant for plant in db.scalars(
        select(Plant).where(Plant.id.in_(plant_ids))
    )} if plant_ids else {}
    result = []
    for row in rows:
        metadata = dict(row.metadata_json or {})
        report = None
        if row.entity_type == "washing_daily_report":
            try:
                report = reports.get(uuid.UUID(row.entity_id or ""))
            except ValueError:
                report = None
        plant_id = uuid.UUID(metadata["plant_id"]) if metadata.get("plant_id") and _valid_uuid(metadata.get("plant_id")) else (report.plant_id if report else None)
        plant = plants.get(plant_id) if plant_id else None
        if plant:
            metadata.setdefault("plant_code", plant.site_code)
            metadata.setdefault("plant_name", plant.plant_name)
        if report:
            metadata.setdefault("report_date", report.report_date.isoformat())
            metadata.setdefault("cycle_no", report.cycle_no)
            metadata.setdefault("cycle_month", report.cycle_month)
            metadata.setdefault("review_status", report.review_status)
        if "photos" not in metadata and isinstance(metadata.get("photo_ids"), list):
            metadata["photos"] = [{"id": photo_id} for photo_id in metadata["photo_ids"]]
        result.append({
            "id": str(row.id), "action": row.action, "actor": row.actor_name or "System",
            "at": row.created_at.isoformat() if row.created_at else None,
            "entityId": row.entity_id, "metadata": metadata,
        })
    return result


@router.delete("/gallery/{photo_id}", dependencies=[Depends(require_csrf)])
def delete_gallery_photo(
    photo_id: uuid.UUID, db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_current_user)],
):
    """Permanently remove one gallery photo from private Storage and the photo register.

    The operational record it belonged to is never changed: a Module Cleaning report keeps its
    counts and review trail, an issue keeps its history (and gains a line recording the removal),
    and a PM activity keeps its checklist. Only the photograph goes.
    """
    _photo_gallery_role(user)
    photo = db.scalar(select(SitePhoto).where(SitePhoto.id == photo_id).with_for_update())
    if photo is None or photo.link_type not in GALLERY_LINK_TYPES:
        raise HTTPException(404, "Gallery photo was not found")
    plant = db.get(Plant, photo.plant_id)
    if plant is None:
        raise HTTPException(404, "The photo's plant was not found")
    if not _can_delete_gallery_photo(db, user, plant.id, photo.link_type, photo):
        raise HTTPException(403, "Only the configured Assignee for this plant, O&M Head, Administration or the supplementary uploader can delete this photo")

    report = None
    issue = None
    if photo.link_type == "washing":
        try:
            report = db.get(WashingDailyReport, uuid.UUID(photo.link_id or ""))
        except ValueError:
            report = None
        if report is not None and report.plant_id != plant.id:
            report = None
    elif photo.link_type == "issue":
        issue = db.scalar(select(Issue).where(Issue.ticket_no == photo.link_id,
                                             Issue.deleted_at.is_(None)))
        if issue is not None and issue.plant_id != plant.id:
            issue = None

    metadata = {
        "photo_id": str(photo.id), "plant_id": str(plant.id), "plant_code": plant.site_code,
        "plant_name": plant.plant_name, "source": photo.link_type,
        "record_id": photo.link_id, "uploader": photo.uploader_name,
        "file_name": photo.file_name, "uploaded_at": photo.created_at.isoformat(),
        "phase": photo.phase, "slot": photo.slot, "size_bytes": photo.size_bytes,
        "thumbnail_size_bytes": int(photo.thumbnail_size_bytes or 0),
        "reason": "Manually deleted from the Photo Gallery",
    }
    if photo.link_type == "washing":
        metadata["report_id"] = photo.link_id
    paths = [path for path in (photo.storage_path if photo.original_purged_at is None else None,
                               photo.thumbnail_path) if path]
    reclaimed = (0 if photo.original_purged_at is not None else int(photo.size_bytes or 0)) + int(photo.thumbnail_size_bytes or 0)
    link_type, link_id, photo_pk = photo.link_type, photo.link_id, str(photo.id)
    release_connection(db)
    storage = SupabaseStorage()
    # Storage deletion must succeed before the database row is removed. A failed Storage call
    # leaves the gallery row intact so the operator can retry instead of creating an orphan.
    storage.remove_strict(paths)
    if report is not None:
        report.evidence = [entry for entry in (report.evidence or [])
                           if not isinstance(entry, dict) or
                           (entry.get("photo_id") or entry.get("id")) != photo_pk]
    if issue is not None:
        # The issue's own action log must show that evidence was removed, and by whom.
        db.add(IssueHistory(
            issue_id=issue.id, action="issue.photo_removed",
            note="Removed linked evidence photo from the Photo Gallery", actor_id=user.id,
            actor_name=user.display_name, metadata_json={"photo_id": photo_pk},
        ))
    db.add(AuditLog(
        user_id=user.id, actor_name=user.display_name,
        action=GALLERY_DELETE_ACTIONS[link_type], module=GALLERY_DELETE_MODULES[link_type],
        entity_type="site_photo", entity_id=photo_pk, metadata_json=metadata,
    ))
    db.delete(photo)
    db.commit()
    adjust_bucket_usage(storage, -reclaimed)
    issue_photo_count = _sync_issue_photo_count(db, link_id) if link_type == "issue" else None
    pm_photo_count = int(db.scalar(select(func.count(SitePhoto.id)).where(
        SitePhoto.link_type == "pm", SitePhoto.link_id == link_id
    )) or 0) if link_type == "pm" else None
    if link_type == "washing":
        try:
            from app.scheduled.washing_cycles import invalidate_overview_cache
            invalidate_overview_cache()
        except Exception:
            pass
    return {"deleted": True, "photo_id": str(photo_id), "plant": plant.site_code,
            "source": link_type, "issue_photo_count": issue_photo_count,
            "pm_photo_count": pm_photo_count,
            "bytes_reclaimed": reclaimed}


@router.delete("/{photo_id}", dependencies=[Depends(require_csrf)])
def delete_photo(photo_id: uuid.UUID, db: Annotated[Session, Depends(get_db)],
                 user: Annotated[User, Depends(get_current_user)]):
    _role(user, write=True)
    photo = db.get(SitePhoto, photo_id)
    if photo is None:
        raise HTTPException(404, "Photo not found")
    plant = _plant(db, user, photo.plant_id)
    link_type, link_id = photo.link_type, photo.link_id
    if link_type == "pm" and not _can_delete_gallery_photo(
        db, user, plant.id, link_type, photo
    ):
        raise HTTPException(403, "Only the PM Assignee, O&M Head or the supplementary photo uploader can delete this PM photo")
    if photo.link_type == "washing":
        report = _check_washing_photo_write(db, user, link_id)
        _refuse_orphaning_after_photo(db, photo)
        report.evidence = [
            entry for entry in (report.evidence or [])
            if not isinstance(entry, dict) or (entry.get("photo_id") or entry.get("id")) != str(photo.id)
        ]
        db.add(AuditLog(
            user_id=user.id, actor_name=user.display_name,
            action="Removed washing photo evidence", module="Washing",
            entity_type="washing_daily_report", entity_id=str(link_id),
            metadata_json={"photo_id": str(photo.id), "plant_id": str(photo.plant_id),
                           "uploader": photo.uploader_name, "file_name": photo.file_name},
        ))
    elif photo.link_type == "washing_draft":
        _check_washing_draft_write(db, user, photo.plant_id, link_id)
        _refuse_orphaning_after_photo(db, photo)
        db.add(AuditLog(
            user_id=user.id, actor_name=user.display_name,
            action="Removed Module Cleaning photo draft", module="Washing",
            entity_type="washing_photo_draft", entity_id=str(link_id),
            metadata_json={"photo_id": str(photo.id), "plant_id": str(photo.plant_id),
                           "phase": photo.phase, "slot": photo.slot,
                           "uploader": photo.uploader_name, "file_name": photo.file_name},
        ))
    elif photo.link_type == "issue":
        issue = db.scalar(select(Issue).where(Issue.ticket_no == link_id, Issue.deleted_at.is_(None)))
        if issue is None or issue.plant_id != plant.id:
            raise HTTPException(404, "Linked issue was not found")
        db.add(IssueHistory(
            issue_id=issue.id, action="issue.photo_removed",
            note="Removed linked evidence photo", actor_id=user.id,
            actor_name=user.display_name, metadata_json={"photo_id": str(photo_id)},
        ))
    release_connection(db)
    paths = [path for path in (
        photo.storage_path if photo.original_purged_at is None else None,
        photo.thumbnail_path,
    ) if path]
    reclaimed = (0 if photo.original_purged_at is not None else int(photo.size_bytes or 0)) + int(
        photo.thumbnail_size_bytes or 0
    )
    if link_type in {"pm", "issue"}:
        db.add(AuditLog(
            user_id=user.id, actor_name=user.display_name,
            action=GALLERY_DELETE_ACTIONS[link_type],
            module=GALLERY_DELETE_MODULES[link_type],
            entity_type="pm_tracking_activity" if link_type == "pm" else "issue",
            entity_id=link_id,
            metadata_json={
                "photo_id": str(photo.id), "plant_id": str(plant.id),
                "plant_code": plant.site_code, "plant_name": plant.plant_name,
                "source": link_type, "record_id": link_id,
                "uploader": photo.uploader_name, "file_name": photo.file_name,
                "uploaded_at": photo.created_at.isoformat(),
                "phase": photo.phase, "slot": photo.slot,
                "reason": "Removed from the record's photo evidence",
            },
        ))
    db.delete(photo)
    try:
        db.commit()
    except Exception:
        db.rollback()
        raise
    storage = SupabaseStorage()
    warning = None
    try:
        storage.remove_strict(paths)
        adjust_bucket_usage(storage, -reclaimed)
    except HTTPException as exc:
        warning = exc.detail
    issue_photo_count = _sync_issue_photo_count(db, link_id) if link_type == "issue" else None
    return {"deleted": True, "cleanup_warning": warning, "issue_photo_count": issue_photo_count}


@router.patch("/{photo_id}/checkpoint", dependencies=[Depends(require_csrf)])
def link_pm_photo_to_checkpoint(photo_id: uuid.UUID, payload: PMCheckpointPhotoLink,
                                db: Annotated[Session, Depends(get_db)],
                                user: Annotated[User, Depends(get_current_user)]):
    """Attach an older, unclassified PM photo to a verified checklist point."""
    _role(user, write=True)
    photo = db.get(SitePhoto, photo_id)
    if photo is None:
        raise HTTPException(404, "Photo not found")
    if photo.link_type != "pm" or photo.category != "pm":
        raise HTTPException(422, "Only PM activity photographs can be linked to a checklist point")
    if photo.phase is not None or photo.slot is not None:
        raise HTTPException(409, "A phase-specific PM photograph cannot be reassigned")
    plant = _plant(db, user, photo.plant_id)
    try:
        from app.pmplan.tracking import PMTrackingActivity, _checklist_item_id, _checks_for
        db.scalar(select(Plant.id).where(Plant.id == plant.id).with_for_update())
        activity = db.scalar(select(PMTrackingActivity).where(
            PMTrackingActivity.id == payload.activity_id
        ).with_for_update())
    except Exception as exc:
        raise HTTPException(503, "PM checklist service is unavailable") from exc
    if activity is None or activity.plant_id != plant.id or photo.link_id != str(activity.id):
        raise HTTPException(404, "PM activity was not found for this photograph")
    photo = db.scalar(select(SitePhoto).where(SitePhoto.id == photo_id).with_for_update())
    if photo is None:
        raise HTTPException(404, "Photo not found")
    if photo.link_type != "pm" or photo.category != "pm" or photo.link_id != str(activity.id):
        raise HTTPException(409, "This photograph changed; refresh and try again")
    if photo.phase is not None or photo.slot is not None:
        raise HTTPException(409, "A phase-specific PM photograph cannot be reassigned")
    if not any(isinstance(item, dict) and item.get("result") for item in (activity.checklist or [])):
        raise HTTPException(409, "Legacy photographs can only be assigned to an already recorded PM checklist")
    # Checkpoint mapping is a PM workflow action, not an unrestricted photo edit.
    # The O&M Head can map evidence portfolio-wide; an Assignee can do so only for
    # plants where they hold the PM responsibility; a Site Engineer can map only
    # evidence on the checklist they personally submitted.
    if not _may_assign_pm_checkpoint_photo(db, user, plant, activity):
        raise HTTPException(
            403,
            "Only the O&M Head, this plant's PM Assignee or the submitting Site Engineer can assign this photograph",
        )
    valid_items = {_checklist_item_id(activity.id, task): task for task in _checks_for(activity)}
    task = valid_items.get(payload.checklist_item_id)
    if task is None:
        raise HTTPException(422, "Choose a checkpoint from this PM activity's recorded checklist")
    if photo.checklist_item_id in valid_items:
        raise HTTPException(409, "This photograph is already linked to a valid checklist point")
    slot = {"before": 1, "after": 1}.get(payload.phase or "")
    if slot is not None:
        taken = db.scalar(select(SitePhoto.id).where(
            SitePhoto.link_type == "pm", SitePhoto.link_id == str(activity.id),
            SitePhoto.checklist_item_id == payload.checklist_item_id,
            SitePhoto.phase == payload.phase, SitePhoto.slot == slot, SitePhoto.id != photo.id,
        ))
        if taken is not None:
            raise HTTPException(409, f"This checkpoint already has a {payload.phase} photograph")
    photo.checklist_item_id = payload.checklist_item_id
    photo.phase = payload.phase
    photo.slot = slot
    db.add(photo)
    db.add(AuditLog(
        user_id=user.id, actor_name=user.display_name,
        action="Linked PM photo to checklist checkpoint", module="PM",
        entity_type="pm_tracking_activity", entity_id=str(activity.id),
        metadata_json={"photo_id": str(photo.id), "checklist_item_id": payload.checklist_item_id,
                      "checkpoint": task, "phase": payload.phase,
                      "previously_unassigned": True, "source": "pm",
                      "plant_id": str(plant.id), "plant_code": plant.site_code,
                      "plant_name": plant.plant_name, "record_id": str(activity.id),
                      "photos": [{"id": str(photo.id)}]},
    ))
    db.commit()
    db.refresh(photo)
    return _row(photo, plant)


# How many thumbnails one batched call will answer for. A record under review shows eight.
MAX_THUMBNAIL_BATCH = 16
# How long each thumbnail URL stays valid. Long enough that a reviewer working through a record
# does not hit expiry part-way, short enough that a URL that leaks out of a browser is not a
# lasting hole: it grants one thumbnail, and only for the rest of the hour.
THUMBNAIL_URL_TTL_SECONDS = 3600


@router.get("/thumbnails")
def thumbnails(ids: Annotated[str, Query(max_length=16 * 40)],
               db: Annotated[Session, Depends(get_db)],
               user: Annotated[User, Depends(get_current_user)]):
    """Where to read every thumbnail of one record, in one authenticated round trip.

    Approving a day's work meant one request per photo: eight browser round trips, each of which
    then waited on its own Supabase download while holding a request slot. Worse, the bytes came
    back through this process -- read from Storage, base64-inflated by a third, and re-encoded
    into JSON -- so the reviewer paid for every photo twice over the wire.

    The access check is unchanged and still happens here: the role, and plant scope for every
    plant the batch touches. What is handed back is no longer the bytes but a short-lived signed
    URL per photo, so the browser reads each object from Storage directly and in parallel, and
    can cache it. The objects stay private and the service-role key stays on the server; a signed
    URL grants one thumbnail until it expires.
    """
    _role(user)
    requested: list[uuid.UUID] = []
    seen: set[uuid.UUID] = set()
    for raw in ids.split(","):
        raw = raw.strip()
        if not raw:
            continue
        try:
            photo_id = uuid.UUID(raw)
        except ValueError:
            raise HTTPException(422, "Invalid photo id") from None
        if photo_id not in seen:
            seen.add(photo_id)
            requested.append(photo_id)
    if not requested:
        raise HTTPException(422, "Choose at least one photo")
    if len(requested) > MAX_THUMBNAIL_BATCH:
        raise HTTPException(422, f"Ask for at most {MAX_THUMBNAIL_BATCH} thumbnails at a time")
    rows = {row.id: row for row in db.scalars(select(SitePhoto).where(SitePhoto.id.in_(requested)))}
    if len(rows) != len(requested):
        raise HTTPException(404, "Photo not found")
    # One scope check per plant, not per photo, and the same check the single-photo route makes.
    for plant_id in {row.plant_id for row in rows.values()}:
        _plant(db, user, plant_id)
    wanted = [(photo_id, rows[photo_id].thumbnail_path or rows[photo_id].storage_path)
              for photo_id in requested]
    missing = [str(photo_id) for photo_id, path in wanted if not path]
    if missing:
        raise HTTPException(404, "Photo not found")
    release_connection(db)  # nothing below touches the database; the pooled connection goes back now

    storage = SupabaseStorage()
    items = []
    for photo_id, path in wanted:
        try:
            url = storage.signed_url(path, THUMBNAIL_URL_TTL_SECONDS)
        except HTTPException:
            # One object the batch cannot sign must not cost the reviewer the other seven: it is
            # left out, and the browser asks for that one on its own.
            continue
        items.append({"id": str(photo_id), "url": url})
    # The URLs expire, so this list must never be cached or replayed; the images they point at
    # are still immutable and cacheable, in the browser, from Storage.
    return json_response({"items": items, "expiresIn": THUMBNAIL_URL_TTL_SECONDS},
                         headers={"Cache-Control": "no-store",
                                  "X-Content-Type-Options": "nosniff"})


@router.get("/{photo_id}")
def detail(photo_id: uuid.UUID, db: Annotated[Session, Depends(get_db)], user: Annotated[User, Depends(get_current_user)]):
    _role(user)
    obj = db.get(SitePhoto, photo_id)
    if not obj: raise HTTPException(404, "Photo not found")
    p = _plant(db, user, obj.plant_id)
    return _row(obj, p)


@router.get("/{photo_id}/image")
def image(photo_id: uuid.UUID, db: Annotated[Session, Depends(get_db)], user: Annotated[User, Depends(get_current_user)], size: str = "thumb"):
    if size not in {"thumb", "original"}: raise HTTPException(422, "Invalid image size")
    _role(user)
    obj = db.get(SitePhoto, photo_id)
    if not obj: raise HTTPException(404, "Photo not found")
    _plant(db, user, obj.plant_id)
    original_purged = size == "original" and obj.original_purged_at is not None
    path = obj.thumbnail_path if (size == "thumb" or original_purged) and obj.thumbnail_path else obj.storage_path
    release_connection(db)  # a gallery fetches several thumbnails at once; none of them may hold a pooled connection
    contents, mime = SupabaseStorage().download(path)
    headers = {"Cache-Control": "private, max-age=31536000, immutable", "X-Content-Type-Options": "nosniff"}
    if original_purged:
        headers["X-Photo-Original-Purged"] = "true"
    if size == "original" and not original_purged and obj.content_type == "application/pdf":
        mime = "application/pdf"
        headers["Content-Disposition"] = 'attachment; filename="module-cleaning-evidence.pdf"'
    return Response(content=contents, media_type=mime, headers=headers)


def _photo_settings(category: str = "") -> PhotoSettings:
    s = get_settings()
    field_evidence = category.casefold() in {"washing", "issue"}
    return PhotoSettings(max_side=max(256, s.photo_max_side), quality=min(95, max(40, s.photo_webp_quality)),
                         thumb_side=480 if field_evidence else max(160, min(s.photo_thumb_side, s.photo_max_side)),
                         thumb_quality=65 if field_evidence else min(90, max(30, s.photo_thumb_quality)),
                         method=min(6, max(0, s.photo_webp_method)),
                         max_bytes=max(0, s.photo_max_bytes),
                         min_quality=min(75, max(30, s.photo_min_quality)))


def _pdf_thumbnail(settings: PhotoSettings) -> bytes:
    width = settings.thumb_side
    height = round(width * 3 / 4)
    image = Image.new("RGB", (width, height), "#f1f4f8")
    draw = ImageDraw.Draw(image)
    left, top = round(width * 0.35), round(height * 0.12)
    right, bottom = round(width * 0.65), round(height * 0.88)
    draw.rounded_rectangle((left, top, right, bottom), radius=max(4, width // 40),
                           fill="#ffffff", outline="#cbd5e1", width=max(1, width // 160))
    draw.polygon(
        [(right - width // 12, top), (right, top + height // 10), (right - width // 12, top + height // 10)],
        fill="#e2e8f0",
    )
    badge_top = top + height // 3
    draw.rounded_rectangle((left, badge_top, right, badge_top + height // 5),
                           radius=max(3, width // 60), fill="#b42318")
    line_left = left + width // 18
    line_right = right - width // 18
    for offset in (height // 2, height * 3 // 5, height * 7 // 10):
        draw.rounded_rectangle((line_left, top + offset, line_right, top + offset + max(2, width // 100)),
                               radius=max(1, width // 120), fill="#cbd5e1")
    output = BytesIO()
    image.save(output, format="WEBP", quality=settings.thumb_quality, method=settings.method)
    return output.getvalue()


def _check_washing_photo_write(db: Session, user: User, link_id: str | None) -> WashingDailyReport:
    try:
        report_id = uuid.UUID(link_id or "")
    except ValueError:
        raise HTTPException(422, "Choose a valid module cleaning report") from None
    report = db.get(WashingDailyReport, report_id)
    if report is None:
        raise HTTPException(404, "Daily module cleaning report not found")
    config = db.get(WashingConfig, report.plant_id)
    from app.scheduled.washing_cycles import _can_access_plant, _can_add_washing_evidence

    if not config or not _can_access_plant(db, user, report.plant_id, config):
        raise HTTPException(403, "This module cleaning report is outside your plant scope")
    if not _can_add_washing_evidence(user, report, config):
        raise HTTPException(403, "Only the report submitter, the O&M Head or this plant's module cleaning Assignee can add evidence before review")
    return report


def _check_washing_draft_write(
    db: Session, user: User, plant_id: uuid.UUID, link_id: str | None
) -> date:
    from app.photos.washing_drafts import parse_washing_draft_ref
    from app.scheduled.washing_cycles import (
        _locked_report_plant, _validate_report_date,
    )

    try:
        draft_plant_id, report_date = parse_washing_draft_ref(link_id or "")
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if draft_plant_id != plant_id:
        raise HTTPException(422, "The photo draft belongs to another plant")
    plant, _config, manager, _total_tables = _locked_report_plant(db, user, plant_id)
    _validate_report_date(user, manager, report_date)
    existing_report = db.scalar(select(WashingDailyReport.id).where(
        WashingDailyReport.plant_id == plant.id,
        WashingDailyReport.report_date == report_date,
    ).limit(1))
    if existing_report is not None:
        raise HTTPException(409, "A Module Cleaning entry already exists for this date")
    return report_date


def _refuse_orphaning_after_photo(db: Session, photo: SitePhoto) -> None:
    """Removing a Before photo whose After photo exists would leave evidence that proves nothing.

    After slots 1 to WASHING_SLOTS are the pair of the Before slot with the same number. The
    After slots above that (there is no Before photograph numbered the same) rest on the whole
    Before set, so any Before photo still holding one up is refused too.
    """
    if photo.phase != "before" or photo.slot is None:
        return
    held = db.scalars(select(SitePhoto.slot).where(
        SitePhoto.link_type == photo.link_type, SitePhoto.link_id == photo.link_id,
        SitePhoto.phase == "after", SitePhoto.slot.is_not(None),
    )).all()
    paired = next((slot for slot in sorted(held) if slot == photo.slot or slot > WASHING_SLOTS), None)
    if paired is not None:
        raise HTTPException(409, f"Remove After photo {paired} first; it rests on this Before photo")


def _require_saved_before_photo(db: Session, kind: str, ref: str, slot: int) -> None:
    """Module Cleaning evidence is a pair: the After photo of a slot needs its Before photo saved first.

    Before and After used to arrive together at the end of the day, which proved nothing about the state
    of the modules before the work. The Before photo now has to be on the server -- as a draft on the day,
    or on the entry once it exists -- before its After photo is accepted.

    After slot 1 to WASHING_SLOTS pairs with the Before slot of the same number. A day takes more
    After photographs than Before ones, and the extra After slots have no numbered pair: each of
    those waits for the whole Before set, so the work can still only be photographed as finished
    once the state it started from is on the server.
    """
    required = [slot] if slot <= WASHING_SLOTS else list(WASHING_SLOT_TUPLE)
    saved = set(db.scalars(select(SitePhoto.slot).where(
        SitePhoto.link_type == kind, SitePhoto.link_id == ref,
        SitePhoto.phase == "before", SitePhoto.slot.in_(required),
    )).all())
    missing = [value for value in required if value not in saved]
    if missing:
        if slot <= WASHING_SLOTS:
            raise HTTPException(409, f"Capture and save Before photo {slot} before the After photo for that slot")
        wanted = ", ".join(str(value) for value in missing)
        raise HTTPException(409, f"Capture and save Before photo {wanted} before After photo {slot}")


def _sync_issue_photo_count(db: Session, ticket_no: str | None) -> int | None:
    if not ticket_no:
        return None
    issue = db.scalar(select(Issue).where(Issue.ticket_no == ticket_no).with_for_update())
    if issue is None:
        return None
    linked_count = db.scalar(select(func.count(SitePhoto.id)).where(
        SitePhoto.link_type == "issue", SitePhoto.link_id == ticket_no
    )) or 0
    legacy_count = len([
        entry for entry in (issue.legacy_payload or {}).get("evidence", [])
        if isinstance(entry, dict)
    ])
    issue.photo_count = int(linked_count) + legacy_count
    db.commit()
    return issue.photo_count


def _upload_size(file: UploadFile) -> int:
    handle = file.file
    handle.seek(0, 2); size = handle.tell(); handle.seek(0)
    return size


def _existing_submission(db: Session, user: User, submission: uuid.UUID, plant: Plant,
                         kind: str | None, ref: str | None, category: str,
                         phase: str | None, slot: int | None,
                         checklist_item_id: str | None, file_count: int) -> list[dict] | None:
    rows = list(db.scalars(select(SitePhoto).where(SitePhoto.uploaded_by == user.id, SitePhoto.submission_id == submission)
                           .order_by(SitePhoto.submission_index)))
    if not rows:
        return None
    if len(rows) != file_count or any(
        r.plant_id != plant.id or r.link_type != kind or r.link_id != ref or r.category != category
        or r.phase != phase or r.slot != slot or r.checklist_item_id != checklist_item_id
        for r in rows
    ):
        raise HTTPException(409, "This upload ID was already used for a different photo submission")
    return [_row(r, plant) for r in rows]


# A photo slot the application writes but the live database refuses. The CHECK constraint on
# site_photos.slot is established and widened by migrations, and migrations here are applied by
# hand in Supabase, so the code can reach production ahead of its migration. When that happens a
# Before photo fails for every engineer, on every plant, for ever: a retry cannot help, so it
# must not be offered one. Every slot the portal writes is now 1 or 2, which is the range
# migration 042 establishes, so 042 is the migration a refusal points to for all three kinds.
_SLOT_CONSTRAINT = "site_photos_slot_check"
_SLOT_MIGRATIONS = {
    "washing": "042_site_photo_phase_retention.sql",
    "washing_draft": "042_site_photo_phase_retention.sql",
    "pm": "042_site_photo_phase_retention.sql",
}


def _constraint_name(error: Exception) -> str | None:
    orig = getattr(error, "orig", None)
    name = getattr(getattr(orig, "diag", None), "constraint_name", None)
    if name:
        return name
    # SQLite and some drivers only put the constraint's name in the message text.
    text = str(orig or error)
    return _SLOT_CONSTRAINT if _SLOT_CONSTRAINT in text else None


def _slot_not_permitted_by_database(error: Exception, kind: str | None, slot: int | None) -> str | None:
    """The message for a slot the database's own CHECK constraint rejects, or None.

    Named rather than guessed: only the constraint that governs ``slot`` produces this answer, so
    an unrelated check violation still goes down the reference path.
    """
    if _constraint_name(error) != _SLOT_CONSTRAINT:
        return None
    migration = _SLOT_MIGRATIONS.get(kind or "")
    if migration is None:
        return None
    return (
        f"Photo slot {slot} is not enabled in this database yet, so this photo cannot be saved and "
        "retrying will not help. Give your O&M Head reference {reference}: an administrator must "
        f"apply database/migrations/{migration} in Supabase."
    )


_PHASE_CONSTRAINT = "site_photos_phase_check"


def _staff_phase_not_permitted_by_database(error: Exception, phase: str | None) -> bool:
    """True when the database refused a staff Entry/Exit photo because migration 070 is not applied."""
    if phase not in WASHING_STAFF_PHASES:
        return False
    orig = getattr(error, "orig", None)
    name = getattr(getattr(orig, "diag", None), "constraint_name", None)
    return name == _PHASE_CONSTRAINT or _PHASE_CONSTRAINT in str(orig or error)


def _photo_database_failure(error: Exception, *, user: User, plant: Plant, kind: str | None,
                            ref: str | None, phase: str | None, slot: int | None) -> HTTPException:
    """Name a photo-upload database failure so it can be found afterwards.

    The portal's global SQLAlchemy handler answers every database error with one sentence --
    "The database operation could not be completed." -- which tells the site engineer nothing and
    leaves nobody able to say afterwards which upload it was. The driver's own error code, the
    constraint it tripped and the upload's details go to the log against a short reference, and
    the engineer is given that reference. One failed photo then names one log line.

    Only identifiers go to the log: no photo, no file contents, no email address.
    """
    reference = _reference()
    orig = getattr(error, "orig", None)
    sqlstate = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
    constraint = getattr(getattr(orig, "diag", None), "constraint_name", None)
    logging.getLogger("solar91.photos").exception(
        "Photo upload database failure ref=%s sqlstate=%s constraint=%s user_id=%s role=%s "
        "plant=%s link_type=%s link_id=%s phase=%s slot=%s",
        reference, sqlstate, constraint, user.id, user.role, plant.site_code, kind, ref, phase, slot,
    )
    if _staff_phase_not_permitted_by_database(error, phase):
        return HTTPException(
            503,
            "Staff Entry/Exit photos are not enabled in this database yet, so this photo cannot be "
            f"saved and retrying will not help. Give your O&M Head reference {reference}: an "
            "administrator must apply database/migrations/070_washing_staff_photo_phases.sql in Supabase.",
        )
    pending_migration = _slot_not_permitted_by_database(error, kind, slot)
    if pending_migration is not None:
        return HTTPException(503, pending_migration.format(reference=reference))
    return HTTPException(503, "This photo could not be saved. Try it again; if it keeps failing, "
                              f"give your O&M Head reference {reference}.")


@router.post("", status_code=201, dependencies=[Depends(require_csrf)])
def create_photos(db: Annotated[Session, Depends(get_db)], user: Annotated[User, Depends(get_current_user)],
                  plant_id: uuid.UUID = Form(...), category: str = Form(...), description: str = Form(""),
                  tags: str = Form("[]"), link_type: str = Form(""), link_id: str = Form(""),
                  submission_id: uuid.UUID | None = Form(None), phase: str | None = Form(None),
                  slot: int | None = Form(None),
                  checklist_item_id: str | None = Form(None),
                  replace_photo_id: uuid.UUID | None = Form(None),
                  upload_source: Literal["camera", "gallery"] | None = Form(None),
                  files: list[UploadFile] = File(...)):
    _role(user, write=True)
    upload_source = (upload_source or "camera").strip().lower()
    if upload_source not in {"camera", "gallery"}:
        raise HTTPException(422, "Choose camera or gallery upload")
    if link_type == "pm" and upload_source == "gallery" and user.role not in {"Assignee", "O&M Head"}:
        raise HTTPException(403, "Gallery and desktop file uploads are not available for this account")
    # Direct Python callers do not receive FastAPI form defaults.
    replace_photo_id = replace_photo_id if isinstance(replace_photo_id, uuid.UUID) else None
    if replace_photo_id and (link_type != "pm" or not checklist_item_id or len(files) != 1):
        raise HTTPException(422, "Replacement requires one PM checkpoint photo")
    plant = _plant(db, user, plant_id)
    if category not in CATEGORIES: raise HTTPException(422, "Choose a valid photo category")
    if len(description) > 300: raise HTTPException(422, "Remark cannot exceed 300 characters")
    if not 1 <= len(files) <= MAX_FILES: raise HTTPException(422, "Choose between 1 and 10 photos")
    checklist_item_id = (checklist_item_id or "").strip() or None
    if checklist_item_id and len(checklist_item_id) > 80:
        raise HTTPException(422, "Invalid checklist item id")
    try: parsed_tags = json.loads(tags)
    except (ValueError, TypeError): raise HTTPException(422, "Invalid tags") from None
    if not isinstance(parsed_tags, list) or len(parsed_tags) > 8 or any(not isinstance(t, str) or not re.fullmatch(r"[a-z0-9-]{1,24}", t) for t in parsed_tags):
        raise HTTPException(422, "Use up to eight short tags")
    # Tracking activities use UUID links; legacy PM work orders retain their work-order links.
    pm_activity_model = None
    pm_tracking_activity = False
    if link_type == "pm":
        from app.pmplan.tracking import PMTrackingActivity as _PMActivity
        pm_activity_model = _PMActivity
        if checklist_item_id:
            kind, ref = "pm", link_id.strip()
            pm_tracking_activity = True
        else:
            try:
                activity_id = uuid.UUID(link_id.strip())
            except ValueError:
                activity_id = None
            activity = db.get(_PMActivity, activity_id) if activity_id else None
            if activity is not None and activity.plant_id == plant.id:
                kind, ref = "pm", str(activity.id)
                pm_tracking_activity = True
            else:
                kind, ref = _resolve_link(db, plant.id, link_type, link_id)
    else:
        kind, ref = _resolve_link(db, plant.id, link_type, link_id)
    phase = (phase or "").strip().lower() or None
    washing_report = None
    if kind == "washing":
        if phase is not None or slot is not None:
            if category != "washing" or phase not in WASHING_PHASES or slot is None:
                raise HTTPException(422, "Module cleaning photos require category, phase and slot")
            if slot not in washing_slot_set(phase):
                occupied = sorted(db.scalars(select(SitePhoto.slot).where(
                    SitePhoto.link_type == "washing", SitePhoto.link_id == ref,
                    SitePhoto.phase == phase, SitePhoto.slot.is_not(None)
                )))
                used = ", ".join(str(value) for value in occupied) or "none"
                raise HTTPException(409, f"Only slots 1 to {washing_slots(phase)} are available for {phase}; occupied slots: {used}")
            if len(files) != 1:
                raise HTTPException(409, f"Upload one photo at a time to {phase} slot {slot}")
            washing_report = _check_washing_photo_write(db, user, ref)
            if phase == "after":
                _require_saved_before_photo(db, "washing", ref, slot)
        elif category == "other":
            # A generic attachment through the report evidence flow uses the same write scope.
            washing_report = _check_washing_photo_write(db, user, ref)
    elif kind == "washing_draft":
        if category != "washing" or phase not in WASHING_PHASES or slot not in washing_slot_set(phase) or len(files) != 1:
            raise HTTPException(422, "A Module Cleaning draft accepts one photo per slot: Before slots 1 to "
                                     f"{WASHING_SLOTS}, After slots 1 to {WASHING_AFTER_SLOTS}, "
                                     "Staff entry and Staff exit slot 1")
        washing_draft_date = _check_washing_draft_write(db, user, plant.id, ref)
        if phase == "after":
            _require_saved_before_photo(db, "washing_draft", ref, slot)
        occupied = db.scalar(select(SitePhoto).where(
            SitePhoto.link_type == "washing_draft", SitePhoto.link_id == ref,
            SitePhoto.phase == phase, SitePhoto.slot == slot,
        ))
        washing_draft_existing_id = occupied.id if occupied else None
    if pm_tracking_activity:
        if user.role not in {"Site Engineer", "Assignee", "O&M Head"} or (plant.status or "").casefold() == "inactive":
            raise HTTPException(403, "Only a scoped Site Engineer, Assignee or O&M Head can record PM evidence")
        try:
            activity_for_submission = db.get(pm_activity_model, uuid.UUID(ref))
        except ValueError:
            raise HTTPException(422, "Invalid PM activity ID") from None
        if activity_for_submission is None or activity_for_submission.plant_id != plant.id:
            raise HTTPException(404, "PM activity not found at this plant")
        ref = str(activity_for_submission.id)
    if submission_id and (saved := _existing_submission(
        db, user, submission_id, plant, kind, ref, category, phase, slot,
        checklist_item_id, len(files)
    )) is not None:
        duplicate = {"records": saved, "persisted": True, "duplicate": True}
        if kind == "issue":
            issue = db.scalar(select(Issue).where(Issue.ticket_no == ref))
            linked_count = db.scalar(select(func.count(SitePhoto.id)).where(
                SitePhoto.link_type == "issue", SitePhoto.link_id == ref
            )) or 0
            legacy_count = len([
                entry for entry in (issue.legacy_payload or {}).get("evidence", [])
                if isinstance(entry, dict)
            ]) if issue else 0
            duplicate["issue_photo_count"] = linked_count + legacy_count
        if pm_tracking_activity:
            duplicate["pm_photo_count"] = db.scalar(select(func.count(SitePhoto.id)).where(
                SitePhoto.link_type == "pm", SitePhoto.link_id == ref
            )) or 0
        return JSONResponse(duplicate, status_code=200)
    if kind == "pm" and checklist_item_id:
        if category != "pm" or phase not in {"before", "after"} or slot not in PM_SLOT_SET or len(files) != 1:
            raise HTTPException(422, "Choose one Before or After PM checkpoint photo")
    elif pm_tracking_activity and (phase is not None or slot is not None or category != "pm"):
        raise HTTPException(422, "PM activity evidence must be uploaded without checkpoint slots")
    elif kind not in {"washing", "washing_draft"} and (phase is not None or slot is not None):
        raise HTTPException(422, "Photo phase and slot are only valid for module cleaning or PM checkpoints")
    if kind == "issue":
        if len(files) < 2:
            raise HTTPException(422, "Attach at least 2 photos when submitting issue photo evidence")
        # A ticket carries at most four photos. The form caps it too, but a cap only the
        # browser applies is not a cap: this is what keeps the bucket's per-ticket cost fixed.
        attached = db.scalar(select(func.count(SitePhoto.id)).where(
            SitePhoto.link_type == "issue", SitePhoto.link_id == ref
        )) or 0
        if attached + len(files) > MAX_ISSUE_PHOTOS:
            raise HTTPException(
                409,
                f"A ticket can carry {MAX_ISSUE_PHOTOS} photos; {attached} are already attached",
            )
    pm_activity_snapshot = None
    pm_before_photo_ids = None
    # The most photographs this checkpoint may hold once this upload is done. Normally
    # MAX_CHECKPOINT_PHOTOS, but never fewer than the checkpoint already held when the request
    # arrived: a checkpoint recorded while three slots per phase were offered carries six, the
    # rule is now four, and those six stay exactly as they are. Holding such a checkpoint to
    # two would refuse a RETAKE of one of its own photographs -- an older record made
    # uneditable because the rule changed under it. So what is forbidden is GROWTH, which is
    # what the ceiling is for: a replacement passes, a further photograph does not.
    checkpoint_ceiling = MAX_CHECKPOINT_PHOTOS
    if pm_tracking_activity:
        from app.pmplan.tracking import (
            _checks_for, _checklist_item_id, _bounds, _blocker, _supported_checklist_activity,
        )
        from app.core.timeutil import business_today

        def validate_pm_activity(activity_row):
            today = business_today()
            if activity_row is None or activity_row.plant_id != plant.id:
                raise HTTPException(404, "PM activity not found at this plant")
            if user.role not in {"Site Engineer", "Assignee", "O&M Head"} or (plant.status or "").casefold() == "inactive":
                raise HTTPException(403, "Only a scoped Site Engineer, Assignee or O&M Head can record PM evidence")
            first, last = _bounds(activity_row.scheduled_on.strftime("%Y-%m"))
            first_open = db.scalar(select(_PMActivity).where(_PMActivity.plant_id == plant.id,
                _PMActivity.scheduled_on.between(first, last), _PMActivity.status != "Approved")
                .order_by(_PMActivity.scheduled_on, _PMActivity.id).limit(1))
            rectification = (activity_row.status in {"Pending approval", "Approved"}
                             and phase == "after" and slot in PM_SLOT_SET and checklist_item_id
                             and any(c.get("id") == checklist_item_id and c.get("result") == "Not OK"
                                     for c in (activity_row.checklist or [])))
            # Supplementary evidence on a submitted or approved PM record is intentionally
            # separate from checklist recording. O&M Head and Assignees may add it as general
            # PM evidence without changing status, answers or completion percentage.
            supplementary = (not checklist_item_id
                             and activity_row.status in {"Pending approval", "Approved"}
                             and user.role in {"Assignee", "O&M Head"})
            if not rectification and not supplementary and (activity_row.status not in {"Scheduled", "Returned"} or activity_row.scheduled_on > today
                    or not _supported_checklist_activity(activity_row) or
                    _blocker(activity_row, first_open, today)):
                raise HTTPException(409, "PM activity is not open for recording")
            if checklist_item_id:
                item_ids = {_checklist_item_id(activity_row.id, task) for task in _checks_for(activity_row)}
                if checklist_item_id not in item_ids:
                    raise HTTPException(422, "Checklist item not found on this activity — refresh and try again")
                before_slots = set(db.scalars(select(SitePhoto.slot).where(
                    SitePhoto.link_type == "pm", SitePhoto.link_id == ref, SitePhoto.plant_id == plant.id,
                    SitePhoto.checklist_item_id == checklist_item_id, SitePhoto.phase == "before",
                    SitePhoto.slot.in_((1, 2, 3)))))
                # The Before photos of a checkpoint must be saved before either After photo,
                # unless the O&M Head has waived that for this activity's PM date. The waiver
                # is keyed to scheduled_on; it does not open the activity before its due date.
                from app.pmplan.photo_waiver import waived_on

                required_before_saved = bool(before_slots)
                waiver = (None if required_before_saved
                          else waived_on(db, activity_row.scheduled_on))
                if rectification and not required_before_saved and waiver is None:
                    raise HTTPException(422, "Rectification requires the Before photo for this checkpoint")
                if phase == "after" and not required_before_saved and waiver is None:
                    raise HTTPException(409, "Capture the Before photo for this checkpoint first")
                occupied = db.scalar(select(SitePhoto.id).where(
                    SitePhoto.link_type == "pm", SitePhoto.link_id == ref,
                    SitePhoto.checklist_item_id == checklist_item_id,
                    SitePhoto.phase == phase, SitePhoto.slot == slot).limit(1))
                if replace_photo_id:
                    if occupied != replace_photo_id:
                        raise HTTPException(409, "Saved photo changed or cannot be replaced; refresh and retry")
                elif occupied:
                    raise HTTPException(409, "This PM checkpoint photo slot is already occupied")

        try:
            activity_row = db.get(pm_activity_model, uuid.UUID(ref))
        except ValueError:
            raise HTTPException(422, "Invalid PM activity ID") from None
        validate_pm_activity(activity_row)
        ref = str(activity_row.id)
        pm_activity_snapshot = (activity_row.id, activity_row.scheduled_on)
        if checklist_item_id and phase == "after":
            pm_before_photo_ids = set(db.scalars(select(SitePhoto.id).where(
                SitePhoto.link_type == "pm", SitePhoto.link_id == ref,
                SitePhoto.checklist_item_id == checklist_item_id, SitePhoto.phase == "before",
                SitePhoto.slot.in_(PM_SLOT_TUPLE),
            )))
        if checklist_item_id:
            # The configured slot limit applies to each Before and After checkpoint set.
            attached_to_item = db.scalar(select(func.count(SitePhoto.id)).where(
                SitePhoto.link_type == "pm", SitePhoto.link_id == ref,
                SitePhoto.checklist_item_id == checklist_item_id
            )) or 0
            checkpoint_ceiling = max(MAX_CHECKPOINT_PHOTOS, attached_to_item)
            if attached_to_item + len(files) - int(bool(replace_photo_id)) > checkpoint_ceiling:
                raise HTTPException(
                    409,
                    f"A checkpoint can carry {MAX_CHECKPOINT_PHOTOS} photos; "
                    f"{attached_to_item} {'is' if attached_to_item == 1 else 'are'} already attached",
                )
    elif checklist_item_id and kind != "pm":
        raise HTTPException(422, "checklist_item_id is only valid for PM photos")
    if category == "washing" and kind not in {"washing", "washing_draft"}:
        raise HTTPException(422, "Module cleaning photos must be linked to a daily report")
    # Cheap checks of every file (type, size, magic bytes) before anything is decoded or stored.
    for file in files:
        mime = (file.content_type or "").lower()
        size = _upload_size(file)
        if mime == "application/pdf":
            if category != "washing" or phase not in {"before", "after"} or slot not in washing_slot_set(phase):
                raise HTTPException(415, "PDF files are only allowed in module cleaning Before/After slots")
            if size > MAX_WASHING_PDF_SIZE:
                raise HTTPException(413, "Each module cleaning PDF must be 10 MB or smaller")
            if size < 8:
                raise HTTPException(422, "PDF file is empty or invalid")
        else:
            if mime not in EXTENSIONS:
                raise HTTPException(415, "Upload JPEG, PNG, WebP photos, or a PDF in a module cleaning slot")
            if size > MAX_SIZE:
                raise HTTPException(413, "Each photo must be 15 MB or smaller")
            if size < 32:
                raise HTTPException(422, "Photo is empty or invalid")
        head = file.file.read(16); file.file.seek(0)
        if mime == "application/pdf":
            if not head.startswith(b"%PDF-"):
                raise HTTPException(415, "The selected file is not a valid PDF")
        elif not header_matches(mime, head):
            raise HTTPException(415, "The selected file is not a valid JPEG, PNG, or WebP photo")
    # Checks are done: hand the pooled connection back while photos are decoded and sent to Storage.
    replacing = None
    if kind in {"washing", "washing_draft"}:
        if phase is not None:
            replacing = db.scalar(select(SitePhoto).where(
                SitePhoto.link_type == kind, SitePhoto.link_id == ref,
                SitePhoto.phase == phase, SitePhoto.slot == slot
            ))
    if replace_photo_id:
        replacing = db.get(SitePhoto, replace_photo_id)
        if (replacing is None or replacing.plant_id != plant.id or replacing.link_type != "pm"
                or replacing.link_id != ref or replacing.checklist_item_id != checklist_item_id
                or replacing.phase != phase or replacing.slot != slot):
            raise HTTPException(409, "Saved photo changed; refresh and retry")
    release_connection(db)
    settings = _photo_settings(category)
    storage = SupabaseStorage()
    usage = bucket_usage_bytes(storage)
    uploaded: list[str] = []
    records: list[SitePhoto] = []
    old_paths = [path for path in (
        replacing.storage_path if replacing and replacing.original_purged_at is None else None,
        replacing.thumbnail_path if replacing else None,
    ) if path]
    replaced_bytes = 0
    if replacing:
        replaced_bytes = (0 if replacing.original_purged_at else replacing.size_bytes) + int(replacing.thumbnail_size_bytes or 0)
    projected_usage = usage
    if replacing:
        projected_usage = max(0, projected_usage - replaced_bytes)
    try:
        # One photo at a time: only one original and its WebP copies are in memory, never the whole batch.
        for index, file in enumerate(files):
            mime = (file.content_type or "").lower()
            data = file.file.read(MAX_SIZE + 1)
            file.file.close()
            if mime == "application/pdf":
                thumbnail = _pdf_thumbnail(settings)
                stored_data = data
                stored_type = mime
                width = settings.thumb_side
                height = round(settings.thumb_side * 3 / 4)
                extension = ".pdf"
            else:
                photo = optimize_photo(data, mime, settings)
                stored_data = photo.data
                thumbnail = photo.thumbnail
                stored_type = photo.content_type
                width = photo.width
                height = photo.height
                extension = ".webp"
            del data
            projected_usage += len(stored_data) + len(thumbnail)
            app_settings = get_settings()
            if projected_usage > app_settings.storage_block_bytes:
                raise HTTPException(507, PHOTO_STORAGE_FULL)
            photo_id = uuid.uuid4()
            path = f"site-photos/{plant.id}/{photo_id}{extension}"
            storage.upload(path, stored_data, stored_type)
            uploaded.append(path)
            thumb_path = f"site-photo-thumbnails/{plant.id}/{photo_id}.webp"
            storage.upload(thumb_path, thumbnail, "image/webp")
            uploaded.append(thumb_path)
            if replacing is not None and not replace_photo_id and kind != "washing_draft":
                db.delete(replacing)
                db.flush()
                replacing = None
            records.append(SitePhoto(id=photo_id, plant_id=plant.id, uploaded_by=user.id,
                            uploader_name=user.display_name, category=category, description=description.strip(),
                            tags=parsed_tags, link_type=kind, link_id=ref, storage_path=path, thumbnail_path=thumb_path,
                            file_name=(file.filename or ("evidence.pdf" if mime == "application/pdf" else "photo"))[:255],
                            content_type=stored_type, size_bytes=len(stored_data),
                            thumbnail_size_bytes=len(thumbnail), width=width, height=height,
                            phase=phase if kind in {"washing", "washing_draft", "pm"} else None,
                            slot=slot if kind in {"washing", "washing_draft", "pm"} else None,
                            checklist_item_id=checklist_item_id if kind == "pm" else None,
                            submission_id=submission_id, submission_index=index if submission_id else None))
            if mime != "application/pdf":
                del photo
            del stored_data, thumbnail
        cleared_after_ids = []
        if pm_activity_snapshot is not None:
            # Do not hold a connection during image/Storage I/O. Serialize the final evidence
            # write with PM schedule edits and workflow actions, then revalidate the snapshot.
            db.scalar(select(Plant.id).where(Plant.id == plant.id).with_for_update())
            current = db.scalar(select(_PMActivity).where(_PMActivity.id == pm_activity_snapshot[0],
                _PMActivity.plant_id == plant.id).with_for_update().execution_options(populate_existing=True))
            if current is None or current.scheduled_on != pm_activity_snapshot[1]:
                raise HTTPException(409, "PM activity changed during upload; refresh and retry")
            validate_pm_activity(current)
            if pm_before_photo_ids is not None:
                current_before_ids = set(db.scalars(select(SitePhoto.id).where(
                    SitePhoto.link_type == "pm", SitePhoto.link_id == ref,
                    SitePhoto.checklist_item_id == checklist_item_id, SitePhoto.phase == "before",
                    SitePhoto.slot.in_(PM_SLOT_TUPLE),
                )))
                if current_before_ids != pm_before_photo_ids:
                    raise HTTPException(409, "Before photos changed during upload; refresh and retry")
            if checklist_item_id and not replace_photo_id and db.scalar(select(SitePhoto.id).where(
                    SitePhoto.link_type == "pm", SitePhoto.link_id == ref,
                    SitePhoto.checklist_item_id == checklist_item_id,
                    SitePhoto.phase == phase, SitePhoto.slot == slot).limit(1)):
                raise HTTPException(409, "This PM checkpoint photo slot is already occupied")
            if replace_photo_id:
                old_photo = db.get(SitePhoto, replace_photo_id)
                if (old_photo is None or old_photo.plant_id != plant.id or old_photo.link_type != "pm"
                        or old_photo.link_id != ref or old_photo.checklist_item_id != checklist_item_id
                        or old_photo.phase != phase or old_photo.slot != slot):
                    raise HTTPException(409, "Saved photo changed; refresh and retry")
                db.delete(old_photo)
                db.flush()
                if phase == "before":
                    after_photos = list(db.scalars(select(SitePhoto).where(
                        SitePhoto.link_type == "pm", SitePhoto.link_id == ref,
                        SitePhoto.checklist_item_id == checklist_item_id,
                        SitePhoto.phase == "after",
                    ).with_for_update()))
                    for after_photo in after_photos:
                        old_paths.extend(path for path in (
                            after_photo.storage_path if after_photo.original_purged_at is None else None,
                            after_photo.thumbnail_path,
                        ) if path)
                        replaced_bytes += (
                            0 if after_photo.original_purged_at else int(after_photo.size_bytes or 0)
                        ) + int(after_photo.thumbnail_size_bytes or 0)
                        cleared_after_ids.append(str(after_photo.id))
                        db.delete(after_photo)
                    db.flush()
                db.add(AuditLog(
                    user_id=user.id, actor_name=user.display_name,
                    action="Replaced PM checkpoint photo", module="PM",
                    entity_type="pm_tracking_activity", entity_id=ref,
                    metadata_json={
                        "old_photo_id": str(replace_photo_id),
                        "new_photo_id": str(records[0].id),
                        "checkpoint_id": checklist_item_id, "phase": phase, "slot": slot,
                        "cleared_after_photo_ids": cleared_after_ids,
                        "source": "pm", "plant_id": str(plant.id),
                        "plant_code": plant.site_code, "plant_name": plant.plant_name,
                        "record_id": ref, "photos": [{"id": str(records[0].id)}],
                    },
                ))
            if checklist_item_id:
                attached = db.scalar(select(func.count(SitePhoto.id)).where(SitePhoto.link_type == "pm",
                    SitePhoto.link_id == ref, SitePhoto.checklist_item_id == checklist_item_id)) or 0
                # The same ceiling as the pre-flight check, decided from what the checkpoint
                # held when the request arrived; by here a replaced photo is already deleted.
                if attached + len(records) > checkpoint_ceiling:
                    raise HTTPException(409, "PM checkpoint photo limit reached; refresh and retry")
                # Pin the exact task list on first checkpoint upload so template changes cannot detach it.
                if not current.checklist:
                    current.checklist = [{"id": _checklist_item_id(current.id, task), "task": task}
                                         for task in _checks_for(current)]
        if kind == "washing_draft":
            _check_washing_draft_write(db, user, plant.id, ref)
            current = db.scalar(select(SitePhoto).where(
                SitePhoto.link_type == "washing_draft", SitePhoto.link_id == ref,
                SitePhoto.phase == phase, SitePhoto.slot == slot,
            ).with_for_update())
            current_id = current.id if current else None
            if current_id != washing_draft_existing_id:
                raise HTTPException(409, f"This {phase.capitalize()} photo slot changed during upload; refresh and retry")
            if phase == "after":
                # Re-checked under the lock: the Before photo could have been removed while this
                # photo was being compressed and sent to Storage.
                _require_saved_before_photo(db, "washing_draft", ref, slot)
            if current is not None:
                db.delete(current)
                db.flush()
        db.add_all(records)
        db.flush()
        issue_photo_count = None
        pm_photo_count = None
        if pm_activity_snapshot is not None:
            pm_photo_count = db.scalar(select(func.count(SitePhoto.id)).where(
                SitePhoto.link_type == "pm", SitePhoto.link_id == ref
            )) or 0
        if kind == "washing" and washing_report:
            if phase == "after":
                _require_saved_before_photo(db, "washing", ref, slot)
            retained = list(washing_report.evidence or [])
            if phase is not None:
                retained = [
                    entry for entry in retained
                    if not isinstance(entry, dict) or not (
                        entry.get("phase") == phase and entry.get("slot") == slot
                    )
                ]
            washing_report.evidence = retained + [{
                "id": str(photo.id),
                "photo_id": str(photo.id),
                "phase": photo.phase,
                "kind": photo.phase or "other",
                "slot": photo.slot,
                "at": photo.created_at.isoformat(),
                "by": user.display_name,
                "name": photo.file_name,
                "size": photo.size_bytes,
            } for photo in records]
            db.add(AuditLog(
                user_id=user.id, actor_name=user.display_name,
                action="Uploaded washing photo evidence", module="Washing",
                entity_type="washing_daily_report", entity_id=str(ref),
                metadata_json={
                    "photo_ids": [str(photo.id) for photo in records],
                    "photos": [{"id": str(photo.id), "file_name": photo.file_name,
                                "phase": photo.phase, "slot": photo.slot,
                                "uploaded_at": photo.created_at.isoformat()} for photo in records],
                    "plant_id": str(plant.id), "plant_code": plant.site_code,
                    "plant_name": plant.plant_name, "report_id": str(ref),
                },
            ))
        elif kind == "washing_draft":
            db.add(AuditLog(
                user_id=user.id, actor_name=user.display_name,
                action=f"Uploaded Module Cleaning {(phase or 'other').capitalize()} photo draft", module="Washing",
                entity_type="washing_photo_draft", entity_id=str(ref),
                metadata_json={
                    "photo_ids": [str(photo.id) for photo in records],
                    "plant_id": str(plant.id), "report_date": washing_draft_date.isoformat(),
                    "phase": phase, "slot": slot,
                    "replaced_photo_id": str(washing_draft_existing_id) if washing_draft_existing_id else None,
                },
            ))
        if kind == "issue":
            issue = db.scalar(select(Issue).where(Issue.ticket_no == ref))
            if issue:
                db.add(IssueHistory(
                    issue_id=issue.id, action="issue.evidence_uploaded",
                    note=f"Uploaded {len(records)} evidence photo(s)",
                    actor_id=user.id, actor_name=user.display_name,
                    metadata_json={"photo_ids": [str(photo.id) for photo in records]},
                ))
            issue_photo_count = _sync_issue_photo_count(db, ref)
        if kind in {"issue", "pm"}:
            is_pm = kind == "pm"
            db.add(AuditLog(
                user_id=user.id, actor_name=user.display_name,
                action="Uploaded PM photo evidence" if is_pm else "Uploaded site issue photo evidence",
                module="PM" if is_pm else "Issues",
                entity_type="pm_tracking_activity" if is_pm else "issue",
                entity_id=ref,
                metadata_json={
                    "source": kind, "record_id": ref, "plant_id": str(plant.id),
                    "plant_code": plant.site_code, "plant_name": plant.plant_name,
                    "uploader_role": user.role, "upload_source": upload_source,
                    "supplementary": bool(pm_tracking_activity and not checklist_item_id
                                         and kind == "pm"),
                    "photo_ids": [str(photo.id) for photo in records],
                    "photos": [{"id": str(photo.id), "file_name": photo.file_name,
                                "phase": photo.phase, "slot": photo.slot,
                                "uploaded_at": photo.created_at.isoformat()} for photo in records],
                    **({"phase": phase, "checkpoint_id": checklist_item_id} if is_pm else {}),
                },
            ))
        result = [_row(x, plant) for x in records]
        db.commit()
        added_bytes = sum(record.size_bytes + int(record.thumbnail_size_bytes or 0) for record in records)
        adjust_bucket_usage(storage, added_bytes)
        cleanup_warning = None
        if old_paths:
            try:
                storage.remove_strict(old_paths)
                adjust_bucket_usage(storage, -replaced_bytes)
            except HTTPException as exc:
                cleanup_warning = exc.detail
        warning = "Photo storage is nearing its limit. Contact an administrator." if projected_usage > get_settings().storage_warn_bytes else None
        response = {
            "records": result, "persisted": True, "storage_warning": warning,
            "cleanup_warning": cleanup_warning, "issue_photo_count": issue_photo_count,
            "pm_photo_count": pm_photo_count,
        }
        if cleared_after_ids:
            response["cleared_photo_ids"] = cleared_after_ids
        return response
    except IntegrityError as error:
        # the same submission finished first in a parallel request: keep that one, discard this copy
        db.rollback()
        storage.remove(uploaded)
        saved = (_existing_submission(
            db, user, submission_id, plant, kind, ref, category, phase, slot,
            checklist_item_id, len(files)
        ) if submission_id else None)
        if saved is None and kind == "pm" and checklist_item_id and phase and slot:
            if db.scalar(select(SitePhoto.id).where(
                    SitePhoto.link_type == "pm", SitePhoto.link_id == ref,
                    SitePhoto.checklist_item_id == checklist_item_id,
                    SitePhoto.phase == phase, SitePhoto.slot == slot).limit(1)):
                raise HTTPException(409, "This PM checkpoint photo slot is already occupied")
        # Same for a Module Cleaning slot. The slot is re-checked under a row lock before the
        # insert, but a lock takes nothing when the row does not exist yet, so two uploads aimed
        # at the same Before or After slot can both pass that check and collide on the unique
        # index. The one that loses told the engineer only "The database operation could not be
        # completed."; it now names the slot and says the photo is already there.
        if saved is None and kind in {"washing", "washing_draft"} and phase and slot:
            if db.scalar(select(SitePhoto.id).where(
                    SitePhoto.link_type == kind, SitePhoto.link_id == ref,
                    SitePhoto.phase == phase, SitePhoto.slot == slot).limit(1)):
                raise HTTPException(
                    409,
                    f"{phase.capitalize()} photo {slot} was already saved by another upload; "
                    "reopen the day to see it")
        if saved is None:
            raise _photo_database_failure(error, user=user, plant=plant, kind=kind, ref=ref,
                                          phase=phase, slot=slot) from error
        response = {"records": saved, "persisted": True, "duplicate": True}
        if pm_tracking_activity:
            response["pm_photo_count"] = int(db.scalar(select(func.count(SitePhoto.id)).where(
                SitePhoto.link_type == "pm", SitePhoto.link_id == ref)) or 0)
        if kind == "issue":
            issue = db.scalar(select(Issue).where(Issue.ticket_no == ref))
            response["issue_photo_count"] = int(db.scalar(select(func.count(SitePhoto.id)).where(
                SitePhoto.link_type == "issue", SitePhoto.link_id == ref)) or 0) + (len([
                    entry for entry in (issue.legacy_payload or {}).get("evidence", []) if isinstance(entry, dict)
                ]) if issue else 0)
        return JSONResponse(response, status_code=200)
    except SQLAlchemyError as error:
        # Any other database failure during the final write. Same treatment: the cause is logged
        # with the upload's details, and the engineer gets a reference rather than a dead end.
        db.rollback()
        storage.remove(uploaded)
        raise _photo_database_failure(error, user=user, plant=plant, kind=kind, ref=ref,
                                      phase=phase, slot=slot) from error
    except Exception:
        db.rollback()
        storage.remove(uploaded)
        raise