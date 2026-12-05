from __future__ import annotations

import csv
import hashlib
import io
import re
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from openpyxl import load_workbook
from pydantic import BaseModel, Field
from sqlalchemy import and_, delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth.emails import canonical_email, is_gmail_family
from app.core.config import get_settings
from app.core.database import get_db
from app.core.models import AuditLog, Issue, OMTask, Plant, User, UserPlantAssignment
from app.core.security import require_csrf, require_permission
from app.plants.codes import normalize_site_code, plant_code_index
from app.users.router import PORTFOLIO_ROLES, _active_head_count, out

from app.notifications.mailer import send_invite_email
from app.users.invite_limits import (
    begin_bulk_import,
    complete_bulk_import,
    get_bulk_import_response,
    reserve_invite_quota,
)

router = APIRouter(prefix="/api/users", tags=["Users"])
settings = get_settings()

# A person added by the O&M Head before signing in is stored as a pending user row whose
# external_subject is "invite:<email>". Adding that row IS the grant of access: there is no
# provider-side invitation to send, because Google sign-in needs none. The first verified
# Supabase sign-in on that address promotes the row (see upsert_supabase_user). The e-mail below
# is a plain notification telling the person to open the portal and press Continue with Google.
INVITE_PREFIX = "invite:"
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

ROLE_ALIASES = {
    "o&m head": "O&M Head", "om head": "O&M Head", "head": "O&M Head", "admin": "O&M Head",
    "assignee": "Assignee", "o&m team": "Assignee", "om team": "Assignee", "team": "Assignee",
    "Administration": "Administration", "ceo": "Administration", "cto": "Administration", "ceo cto": "Administration", "ceo / cto": "Administration",
    "site engineer": "Site Engineer", "engineer": "Site Engineer", "se": "Site Engineer",
    "supervisor": "Supervisor",
    "viewer": "Viewer",
}
HEADER_ALIASES = {
    "name": {"name", "full name", "person", "employee", "employee name"},
    "email": {"email", "email id", "e-mail", "mail", "email address"},
    "role": {"role", "designation", "access", "access level"},
    "plants": {"plants", "plant", "site code", "site codes", "sites", "plant code", "plant codes", "assigned plants"},
}


class InviteIn(BaseModel):
    name: str = Field(default="", max_length=255)
    email: str = Field(max_length=240)
    role: str
    plants: list[str] = Field(default_factory=list, max_length=500)  # site codes or plant names


class ProfileIn(BaseModel):
    """Correct a person's name or (before their first sign-in) email. expected_* is what the editor saw."""
    name: str | None = Field(default=None, max_length=255)
    email: str | None = Field(default=None, max_length=240)
    expected_name: str | None = Field(default=None, max_length=255)
    expected_email: str | None = Field(default=None, max_length=320)


def _norm_code(value) -> str:
    return normalize_site_code(str(value or "").split("(", 1)[0])


def _tokens(value) -> list[str]:
    return [x.strip() for x in re.split(r"[,;/\n|]+", str(value or "")) if x.strip()]


def _role(value) -> str | None:
    key = " ".join(str(value or "").strip().lower().replace("_", " ").split())
    return ROLE_ALIASES.get(key)


def _plant_index(db: Session):
    rows = list(db.scalars(select(Plant)))
    return plant_code_index(rows), {p.plant_name.strip().lower(): p for p in rows}


def _resolve_plants(tokens: list[str], index) -> list:
    by_code, by_name = index
    found, missing = [], []
    for t in tokens:
        if t.strip().lower() in {"all", "*"}:
            continue
        p = by_code.get(_norm_code(t)) or by_name.get(t.strip().lower())
        if p:
            if p.id not in [x.id for x in found]:
                found.append(p)
        else:
            missing.append(t)
    if missing:
        raise ValueError("Unknown plant: " + ", ".join(missing))
    return found


def _existing_user_for_email(db: Session, email: str) -> User | None:
    existing = db.scalar(select(User).where(func.lower(User.email) == email.lower()))
    if existing is None and is_gmail_family(email):
        wanted = canonical_email(email)
        existing = next(
            (u for u in db.scalars(select(User).where(
                User.email.ilike("%@gmail.com") | User.email.ilike("%@googlemail.com")))
             if canonical_email(u.email) == wanted),
            None,
        )
    return existing


def _validate_person(
    db: Session,
    actor: User,
    index,
    *,
    email: str,
    role: str,
    plant_tokens: list[str],
) -> tuple[str, list[Plant], User | None]:
    email = (email or "").strip()
    if not EMAIL_RE.match(email) or len(email) > 240:
        raise ValueError("Invalid email address")
    if role not in {"O&M Head", "Assignee", "Administration", "Supervisor", "Site Engineer", "Viewer"}:
        raise ValueError("Unknown role")
    if role == "Supervisor" and plant_tokens:
        raise ValueError("Assign Supervisor plants through Plant team assignments")
    plants = _resolve_plants(plant_tokens, index) if role == "Site Engineer" else []
    if role in PORTFOLIO_ROLES or role == "Viewer":
        _resolve_plants(plant_tokens, index)
    if role == "Site Engineer" and not plants:
        raise ValueError("A Site Engineer needs at least one plant")

    existing = _existing_user_for_email(db, email)
    if existing:
        if existing.id == actor.id and role != "O&M Head":
            raise ValueError("You cannot change your own O&M Head access")
        if existing.role == "O&M Head" and role != "O&M Head" and \
                _active_head_count(db, exclude_id=existing.id) == 0:
            raise ValueError("At least one active O&M Head is required")
    return email, plants, existing


def _upsert_person(
    db: Session, actor: User, index, *, name: str, email: str, role: str,
    plant_tokens: list[str], prepared: tuple[str, list[Plant], User | None] | None = None,
):
    """Create or update one person. Raises ValueError BEFORE changing anything if the row is invalid."""
    email, plants, existing = prepared or _validate_person(
        db, actor, index, email=email, role=role, plant_tokens=plant_tokens
    )
    before = None
    if existing:
        if existing.id == actor.id and role != "O&M Head":
            raise ValueError("You cannot change your own O&M Head access")
        if existing.role == "O&M Head" and role != "O&M Head" and _active_head_count(db, exclude_id=existing.id) == 0:
            raise ValueError("At least one active O&M Head is required")
        before = {
            "role": existing.role,
            "plant_ids": [str(x) for x in db.scalars(
                select(UserPlantAssignment.plant_id).where(UserPlantAssignment.user_id == existing.id)
            )],
            "supervisor_plant_ids": [str(x) for x in db.scalars(
                select(Plant.id).where(Plant.supervisor_user_id == existing.id)
            )],
        }
        user = existing
        user.role = role
        if before["role"] == "Supervisor" and role != "Supervisor":
            db.execute(
                update(Plant)
                .where(Plant.supervisor_user_id == existing.id)
                .values(supervisor_user_id=None)
            )
        if (user.external_subject or "").startswith(INVITE_PREFIX) and name:
            user.display_name = name.strip()
        status = "updated"
    else:
        user = User(
            auth_provider="supabase", external_subject=INVITE_PREFIX + canonical_email(email), email=email,
            display_name=(name or "").strip() or email, role=role, is_active=True,
            metadata_json={"invited_by": actor.display_name},
        )
        db.add(user)
        db.flush()
        status = "created"

    db.execute(delete(UserPlantAssignment).where(UserPlantAssignment.user_id == user.id))
    for p in plants:
        db.add(UserPlantAssignment(user_id=user.id, plant_id=p.id, assignment_role=role))
    db.add(AuditLog(
        user_id=actor.id, actor_name=actor.display_name,
        action="Pre-registered user" if status == "created" else "Changed user access",
        module="Users", entity_type="user", entity_id=str(user.id),
        before_state=before,
        after_state={
            "role": role,
            "plant_ids": [str(p.id) for p in plants],
            "supervisor_plant_ids": (
                before.get("supervisor_plant_ids", []) if before and role == "Supervisor" else []
            ),
        },
        metadata_json={"target_email": email, "via": "invite/import"},
    ))
    return status, user


def _scope_text(db: Session, user: User) -> str:
    if user.role == "Assignee":
        return "All plants"
    if user.role == "Site Engineer":
        names = list(db.scalars(
            select(Plant.plant_name)
            .join(UserPlantAssignment, UserPlantAssignment.plant_id == Plant.id)
            .where(UserPlantAssignment.user_id == user.id)
            .order_by(Plant.site_code)
        ))
        return ", ".join(names) if names else "No plants assigned yet"
    if user.role == "Supervisor":
        names = list(db.scalars(
            select(Plant.plant_name).where(Plant.supervisor_user_id == user.id).order_by(Plant.plant_name)
        ))
        return ", ".join(names) if names else "No plants assigned yet"
    if user.role in {"O&M Head", "Administration"}:
        return "All plants"
    return "Access will be set by your O&M Head"


def _email_invite(
    db: Session, actor: User, user: User, *, reserved: bool = False, channel: str = "direct",
) -> tuple[bool, str]:
    if not user.email:
        return False, "No email address"
    if not reserved:
        reserve_invite_quota(db, actor.id, [user.email], channel=channel)
    return send_invite_email(to_email=user.email, name=user.display_name, role=user.role,
                             scope=_scope_text(db, user), invited_by=actor.display_name)


@router.post("/{user_id}/resend-invite", dependencies=[Depends(require_csrf)])
def resend_invite(
    user_id: UUID,
    db: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, Depends(require_permission("users.manage"))],
):
    target = db.get(User, user_id)
    if not target:
        raise HTTPException(404, "User not found")
    if not (target.external_subject or "").startswith(INVITE_PREFIX):
        raise HTTPException(409, "This person has already signed in")
    sent, reason = _email_invite(db, actor, target, channel="resend")
    return {"email_sent": sent, "email_note": reason}


def _email_owner(db: Session, email: str, exclude_id: UUID) -> User | None:
    """Another user who already has this mailbox (same rule as sign-in: case-insensitive, Gmail dots/+tags ignored)."""
    found = db.scalar(select(User).where(func.lower(User.email) == email.lower(), User.id != exclude_id))
    if found is None and is_gmail_family(email):
        wanted = canonical_email(email)
        found = next((u for u in db.scalars(select(User).where(
            User.id != exclude_id, User.email.ilike("%@gmail.com") | User.email.ilike("%@googlemail.com")))
            if canonical_email(u.email) == wanted), None)
    return found


def _carry_name_to_assignments(db: Session, user: User, old_name: str, new_name: str) -> int:
    """Issues and PM tasks keep the assignee's name as text, and scope checks match on it. Rename that text on the
    person's own rows, plus unlinked rows carrying exactly the old name when no one else has that name.
    updated_at is kept: a name correction is not ticket activity."""
    key = old_name.strip().casefold()
    if not key:
        return 0
    name_is_unique = not db.scalar(select(func.count()).select_from(User).where(
        User.id != user.id, func.lower(func.trim(User.display_name)) == key))
    changed = 0
    for model, link in ((Issue, Issue.assigned_to), (OMTask, OMTask.assignee_user_id)):
        same_text = func.lower(func.trim(func.coalesce(model.assignee_text, ""))) == key
        owned = link == user.id
        where = or_(owned, and_(link.is_(None), same_text)) if name_is_unique else owned
        result = db.execute(update(model).where(where, same_text)
                            .values(assignee_text=new_name, updated_at=model.updated_at)
                            .execution_options(synchronize_session=False))
        changed += result.rowcount or 0
    return changed


@router.patch("/{user_id}/profile", dependencies=[Depends(require_csrf)])
def update_profile(
    user_id: UUID,
    data: ProfileIn,
    db: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, Depends(require_permission("users.manage"))],
):
    """Fix a wrongly typed name or email. Email can only change before the person's first sign-in: after that
    their Google-verified address is their login identity."""
    target = db.get(User, user_id)
    if not target:
        raise HTTPException(404, "User not found")
    if (data.expected_name is not None and data.expected_name != (target.display_name or "")) or \
            (data.expected_email is not None and data.expected_email != (target.email or "")):
        raise HTTPException(409, "This person was changed by someone else. Reload the list and try again.")

    name = " ".join((data.name or "").split()) if data.name is not None else target.display_name
    email = (data.email or "").strip() if data.email is not None else (target.email or "")
    if not name:
        raise HTTPException(422, "Name cannot be empty")
    name_changed = name != target.display_name
    email_changed = email != (target.email or "")
    if not name_changed and not email_changed:
        return {**out(target), "email_sent": False, "email_note": "Nothing changed", "renamed_assignments": 0}

    invited = (target.external_subject or "").startswith(INVITE_PREFIX)
    if email_changed:
        if not invited:
            raise HTTPException(409, "This person already signs in with this verified email, so it cannot be changed here. "
                                     "To use a different address, add them again with the new email.")
        if not EMAIL_RE.match(email):
            raise HTTPException(422, "Invalid email address")
        other = _email_owner(db, email, target.id)
        if other:
            raise HTTPException(409, f"{other.display_name or other.email} already uses this email")
    if name_changed:
        clash = db.scalar(select(User).where(
            User.id != target.id, User.is_active.is_(True), func.lower(func.trim(User.display_name)) == name.casefold()))
        if clash:
            raise HTTPException(409, f"Another active person is already called {name}. Add a surname or initial so "
                                     "their tickets cannot be mixed up.")
    if email_changed and target.is_active:
        reserve_invite_quota(db, actor.id, [email], channel="profile")

    before = {"name": target.display_name, "email": target.email}
    renamed = 0
    if name_changed:
        renamed = _carry_name_to_assignments(db, target, target.display_name or "", name)
        target.display_name = name
        # Keep the corrected name when the person later links their sign-in (see upsert_supabase_user).
        target.metadata_json = {**(target.metadata_json or {}), "name_set_by_head": True}
    if email_changed:
        target.email = email
        target.external_subject = INVITE_PREFIX + canonical_email(email)
    db.add(AuditLog(
        user_id=actor.id, actor_name=actor.display_name, action="Edited user details",
        module="Users", entity_type="user", entity_id=str(target.id),
        before_state=before, after_state={"name": target.display_name, "email": target.email},
        metadata_json={"target_email": target.email, "renamed_assignments": renamed},
    ))
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "Another person already uses this email") from exc
    db.refresh(target)
    sent, reason = False, "Email not changed"
    if email_changed and target.is_active:
        sent, reason = _email_invite(db, actor, target, reserved=True)
    return {**out(target), "email_sent": sent, "email_note": reason, "renamed_assignments": renamed}


@router.post("/invite", status_code=201, dependencies=[Depends(require_csrf)])
def invite_person(
    data: InviteIn,
    db: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, Depends(require_permission("users.manage"))],
):
    role = _role(data.role) or data.role
    try:
        index = _plant_index(db)
        prepared = _validate_person(
            db, actor, index, email=data.email, role=role, plant_tokens=data.plants,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    _, _, existing = prepared
    if (existing is None or (existing.external_subject or "").startswith(INVITE_PREFIX)) and \
            (existing is None or existing.is_active):
        reserve_invite_quota(db, actor.id, [prepared[0]], channel="direct")
    try:
        status, user = _upsert_person(
            db, actor, index, name=data.name, email=data.email, role=role,
            plant_tokens=data.plants, prepared=prepared,
        )
    except ValueError as exc:
        db.rollback()
        raise HTTPException(422, str(exc)) from exc
    db.commit()
    db.refresh(user)
    sent, reason = False, "Already signed in \u2014 no invite needed"
    if (user.external_subject or "").startswith(INVITE_PREFIX) and user.is_active:
        sent, reason = _email_invite(db, actor, user, reserved=True)
    return {**out(user), "status": status, "email_sent": sent, "email_note": reason}


def _read_matrix(filename: str, data: bytes) -> list[list]:
    if filename.lower().endswith(".csv"):
        try:
            return list(csv.reader(io.StringIO(data.decode("utf-8-sig"))))
        except Exception as exc:
            raise HTTPException(422, "CSV could not be read") from exc
    try:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        return [list(r) for r in wb.active.iter_rows(values_only=True)]
    except Exception as exc:
        raise HTTPException(422, "Workbook could not be read") from exc


@router.post("/import", dependencies=[Depends(require_csrf)])
async def import_people(
    db: Annotated[Session, Depends(get_db)],
    actor: Annotated[User, Depends(require_permission("users.manage"))],
    file: UploadFile = File(...),
):
    name = file.filename or ""
    if not name.lower().endswith((".xlsx", ".xlsm", ".csv")):
        raise HTTPException(415, "Upload an .xlsx, .xlsm or .csv file")
    max_bytes = settings.max_upload_mb * 1024 * 1024
    data = await file.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise HTTPException(413, "File is too large")
    payload_hash = hashlib.sha256(data).hexdigest()
    cached_response = get_bulk_import_response(db, actor.id, payload_hash)
    if cached_response is not None:
        return cached_response
    matrix = _read_matrix(name, data)
    if not matrix:
        raise HTTPException(422, "File is empty")
    headers = [" ".join(str(x or "").strip().lower().replace("_", " ").split()) for x in matrix[0]]
    col: dict[str, int] = {}
    for field, aliases in HEADER_ALIASES.items():
        for i, h in enumerate(headers):
            if h in aliases:
                col[field] = i
                break
    missing = [f for f in ("email", "role") if f not in col]
    if missing:
        raise HTTPException(422, detail={"message": "Missing required column(s): " + ", ".join(missing),
                                         "found": headers})
    if len(matrix) - 1 > 500:
        raise HTTPException(422, "Too many rows (max 500 per import)")

    index = _plant_index(db)
    created = updated = 0
    errors: list[dict] = []
    seen: set[str] = set()
    new_people: list[User] = []
    prepared_rows: list[tuple[int, str, str, str, list[str], tuple[str, list[Plant], User | None]]] = []

    def cell(row, field):
        i = col.get(field)
        return row[i] if i is not None and i < len(row) else None

    for n, row in enumerate(matrix[1:], start=2):
        email = str(cell(row, "email") or "").strip()
        if not email and not str(cell(row, "name") or "").strip():
            continue
        email_key = canonical_email(email).casefold() if EMAIL_RE.match(email) else email.casefold()
        if email_key in seen:
            errors.append({"row": n, "email": email, "error": "Duplicate email in file"})
            continue
        seen.add(email_key)
        role = _role(cell(row, "role"))
        if not role:
            errors.append({"row": n, "email": email, "error": f"Unknown role '{cell(row, 'role')}'"})
            continue
        name_value = str(cell(row, "name") or "")
        plant_tokens = _tokens(cell(row, "plants"))
        try:
            prepared = _validate_person(
                db, actor, index, email=email, role=role, plant_tokens=plant_tokens,
            )
        except ValueError as exc:
            errors.append({"row": n, "email": email, "error": str(exc)})
            continue
        prepared_rows.append((n, name_value, prepared[0], role, plant_tokens, prepared))

    invitees = [prepared[2] for prepared in prepared_rows if prepared[5][2] is None]
    cached_response = begin_bulk_import(db, actor.id, payload_hash, invitees)
    if cached_response is not None:
        return cached_response

    for n, name_value, email, role, plant_tokens, prepared in prepared_rows:
        try:
            status, person = _upsert_person(
                db, actor, index, name=name_value, email=email, role=role,
                plant_tokens=plant_tokens, prepared=prepared,
            )
        except ValueError as exc:
            errors.append({"row": n, "email": email, "error": str(exc)})
            continue
        created += status == "created"
        updated += status == "updated"
        if status == "created":
            new_people.append(person)
    db.commit()
    emailed = 0
    for person in new_people:
        db.refresh(person)
        emailed += bool(_email_invite(db, actor, person, reserved=True)[0])
    response = {"filename": name, "created": created, "updated": updated, "errors": errors, "emailed": emailed}
    complete_bulk_import(db, actor.id, payload_hash, response)
    return response