from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID
import re

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.service import upsert_user_for_claims, verify_session_token
from app.core.database import get_db
from app.core.config import get_settings
from app.core.traffic import TokenBuckets

_user_buckets = TokenBuckets()
from app.core.models import Plant, PlantResponsibility, User, UserPlantAssignment


def _session_token(request: Request) -> str | None:
    auth = request.headers.get("Authorization", "")
    if auth.lower().startswith("bearer "):
        return auth.split(" ", 1)[1].strip()
    return None


def get_current_user(request: Request, db: Annotated[Session, Depends(get_db)]) -> User:
    token = _session_token(request)
    if not token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required")
    claims = verify_session_token(token)
    settings = get_settings()
    if settings.traffic_guard_enabled and settings.app_env != "test":
        # Claims are verified before using the stable Supabase subject, never token text or user input.
        read = request.method in {"GET", "HEAD", "OPTIONS"}
        limit = settings.api_user_reads_per_minute if read else settings.api_user_writes_per_minute
        wait = _user_buckets.take(f"{claims['sub']}:{read}", limit, min(limit, 40 if read else 12))
        if wait:
            raise HTTPException(429, "Too many requests. Please try again shortly.", headers={"Retry-After": str(wait)})
    return upsert_user_for_claims(db, claims, access_token=token)


def require_write_auth(request: Request, user: Annotated[User, Depends(get_current_user)]) -> None:
    """Require an explicit authenticated bearer token for state-changing requests.

    Read-only requests may use the provider's session cookie, but mutations must arrive through
    a valid authenticated API request so ambient browser cookies or stale client state cannot
    create a cross-site write path.
    """
    auth = request.headers.get("Authorization", "")
    if not auth.lower().startswith("bearer ") or not auth.split(" ", 1)[1].strip():
        raise HTTPException(status_code=403, detail="Mutating requests require an authenticated bearer token")
    return None


require_csrf = require_write_auth

ROLE_PERMISSIONS: dict[str, set[str]] = {
    "O&M Head": {
        "plants.view", "plants.manage", "issues.view", "issues.create", "issues.progress", "issues.resolve",
        "issues.manage", "issues.close", "handover.manage", "tasks.view", "tasks.create", "tasks.execute",
        "tasks.manage", "washing.manage", "services.manage", "documents.view", "users.manage", "audit.view",
        "plants.assign", "reports.view", "performance.view", "services.view", "requirements.view", "requirements.create",
        "requirements.manage", "relocation_requests.manage",
        # Approves a Site Engineer's change to a plant's number of items (migration 075).
        "requirements.approve",
        # Takes an existing requirement ticket off the portal for good (migration 078). The O&M
        # Head alone: it removes a record from every list and count, and nobody else needs to.
        "requirements.purge",
        # Deletes an account outright -- row and all -- for one accidentally created. The O&M
        # Head alone, and only while the account has no recorded work: see remove_user().
        "users.purge",
        # Inventory: browse any location, submit operations, and approve other people's.
        "inventory.view", "inventory.submit", "inventory.approve", "inventory.catalogue.manage",
    },
    # Assignees have portfolio-wide plant access; equipment responsibility routes work, not visibility.
    "Assignee": {
        "plants.view", "issues.view", "issues.create", "issues.progress", "issues.resolve",
        "tasks.view", "tasks.create", "tasks.execute", "washing.log", "handover.execute", "documents.view",
        "services.view", "requirements.view", "requirements.create", "requirements.manage",
        "relocation_requests.manage", "requirements.approve",
        # Inventory: an Assignee is an authorised approver, the same as an O&M Head (spec 5A/7B).
        "inventory.view", "inventory.submit", "inventory.approve", "inventory.catalogue.manage",
    },
    # Administration is a read-only Command Center and Reports role.
    "Administration": {
        "plants.view", "issues.view", "tasks.view", "reports.view",
        "plants.assign", "requirements.view", "requirements.manage",
        # Inventory: sees every plant and the warehouse, and may act, per spec 5A/8.
        "inventory.view", "inventory.submit", "inventory.approve", "inventory.catalogue.manage",
    },
    # Supervisors can read operational data for plants assigned to them, but have no write permissions.
    "Supervisor": {
        "plants.view", "issues.view", "tasks.view", "reports.view", "performance.view",
        "requirements.view",
        # Supervisors have no write permission anywhere; inventory is no exception.
        "inventory.view",
    },
    # Assigned plants only; no fleet-wide modules.
    "Site Engineer": {
        "plants.view", "issues.view", "issues.create", "tasks.view", "tasks.execute", "washing.log",
        "requirements.view", "requirements.create", "relocation_requests.create",
        # Inventory: may initiate every operation for an assigned plant, but never approve one
        # and never reach the Central Warehouse (spec 5A/7). No "inventory.approve" here is the
        # permission half of maker-checker; the requester check in the service is the other half.
        "inventory.view", "inventory.submit",
    },
    # Newly signed-in users wait here until an O&M Head assigns one of the four operational roles.
    "Viewer": set(),
}


# Plant custom_fields that hold document links (Design/MDL folder, Liasoning documents): only these roles receive them.
DESIGN_LINK_ROLES = {"O&M Head", "Assignee", "Administration"}
DESIGN_LINK_KEY = "design_link"
LIASONING_KEY = "liasoning"
RESTRICTED_CUSTOM_FIELDS = (DESIGN_LINK_KEY, LIASONING_KEY)
SECURITY_CONTACT_KEYS = ("security_guard", "security_contacts")
SECURITY_CONTACT_ROLES = {"O&M Head", "Assignee", "Administration"}


def can_view_design_link(user: User | None) -> bool:
    return bool(user is not None and user.is_active and user.role in DESIGN_LINK_ROLES)


def can_view_security_contacts(user: User | None) -> bool:
    """True when this role may see site engineer / guard phone numbers."""
    return bool(user and user.is_active and user.role in SECURITY_CONTACT_ROLES)


def visible_custom_fields(fields: dict[str, Any] | None, user: User | None) -> dict[str, Any]:
    """Return plant fields redacted for roles that cannot view restricted contacts or links.

    Always returns a new dict, so the ORM object's stored value is never changed by redaction.
    """
    out = dict(fields or {})
    if not can_view_design_link(user):
        for key in RESTRICTED_CUSTOM_FIELDS:
            out.pop(key, None)
    if not can_view_security_contacts(user):
        for key in SECURITY_CONTACT_KEYS:
            out.pop(key, None)
    return out


def require_permission(permission: str):
    def dependency(user: Annotated[User, Depends(get_current_user)]) -> User:
        permissions = ROLE_PERMISSIONS.get(user.role, set())
        if permission in permissions:
            return user
        raise HTTPException(status_code=403, detail=f"Permission required: {permission}")
    return dependency


def is_head(user: User) -> bool:
    return user.role == "O&M Head"


def has_portfolio_scope(user: User) -> bool:
    return user.role in {"O&M Head", "Assignee", "Administration"}


def _identity_values(user: User) -> list[str]:
    values = [user.display_name]
    if user.email:
        values.append(user.email)
    return [v.strip().lower() for v in values if v and v.strip()]


WASHING_TYPE = "Modules cleaning"

# The work-category taxonomy. These are the categories a Site Issue is raised
# against (``issues.vertical``) and the sections a Preventive Maintenance cycle
# is planned in (``pm_templates.equipment_type``, ``pm_unit_config.equipment_type``,
# ``om_tasks.task_type``). They are plain strings and are NOT an asset register:
# the per-asset register (makers, serial numbers, warranties) was removed, and
# these categories are what remains of the taxonomy.
def _norm_type(value: str | None) -> str:
    return (value or "").strip().casefold()


# The work-category taxonomy now lives in the ``work_categories`` table, not in code.
#
# It is the list a Site Issue is raised against (``issues.vertical``) and the
# sections a Preventive Maintenance cycle is planned in (``pm_templates.equipment_type``,
# ``pm_unit_config.equipment_type``, ``om_tasks.task_type``).
#
# The table ships EMPTY. The previous hard-coded list of 32 entries was incomplete and
# inconsistent, so it was removed with the asset register. Fill the table either in
# Supabase directly or from the portal (Settings -> Categories, which any O&M Head or
# Assignee can edit) and every category dropdown picks it up with no code change.
#
# `work_categories()` reads it; call it instead of importing a constant, so a category
# added a moment ago is visible on the next request.
def work_categories(db: Session, *, include_inactive: bool = False) -> list[str]:
    """Every configured work category, in display order. Empty until the table is filled."""
    from app.core.models import WorkCategory

    stmt = select(WorkCategory.name).order_by(WorkCategory.sort_order, WorkCategory.name)
    if not include_inactive:
        stmt = stmt.where(WorkCategory.active.is_(True))
    return list(db.scalars(stmt))


def is_work_category(db: Session, value: str | None) -> bool:
    """Is this a configured category? Matching ignores case and surrounding spaces."""
    needle = _norm_type(value)
    return bool(needle) and needle in {_norm_type(name) for name in work_categories(db)}




def user_scoped_plant_ids(db: Session, user: User) -> set[UUID] | None:
    """Plants visible to a role. ``None`` means the whole portfolio.

    Assignees and O&M Heads see the whole portfolio. Site Engineers are limited
    to their explicit plant assignments; Supervisors are limited to plants whose
    authoritative supervisor user reference matches their account. Free-text
    plant contact fields are never treated as authorization boundaries.

    * **Site Engineer** — limited to all explicitly assigned plants. Zero is a
      pending-access state.
    * **Supervisor** — zero or more plants, assigned through ``supervisor_user_id``.
    """
    if user.role in {"O&M Head", "Administration", "Assignee"}:
        return None
    if user.role == "Supervisor":
        return set(db.scalars(
            select(Plant.id).where(Plant.supervisor_user_id == user.id)
        ))
    explicit = set(
        db.scalars(
            select(UserPlantAssignment.plant_id).where(
                UserPlantAssignment.user_id == user.id
            )
        )
    )
    return explicit


def user_pm_assigned_plant_ids(db: Session, user: User) -> set[UUID]:
    """Plants whose Preventive Maintenance responsibility is assigned to this user."""
    return set(db.scalars(
        select(PlantResponsibility.plant_id).where(
            PlantResponsibility.area == "pm",
            PlantResponsibility.assigned_user_id == user.id,
        )
    ))


def plant_scope_matches(db: Session, user: User, plant_id: UUID | None) -> bool:
    """Does a record's plant fall inside this user's scope?"""
    if plant_id is None:
        return False
    allowed = user_scoped_plant_ids(db, user)
    return allowed is None or plant_id in allowed


ROLE_MODULES: dict[str, list[str]] = {
    "O&M Head": ["Command Center", "Plants", "Site Issues", "Preventive Maintenance", "Work / Assignments",
                 "Data / Imports", "Settings", "Project Handover", "Extra Services",
                 "Notifications", "Operations Calendar", "Requirements", "My Profile"],
    "Assignee": ["Command Center", "Plants", "Site Issues", "Preventive Maintenance", "Work / Assignments",
                 "Project Handover", "Extra Services", "Notifications", "Operations Calendar", "Requirements",
                 "My Profile"],
    "Administration": ["Command Center", "Operations Calendar", "Requirements", "Settings"],
    "Supervisor": ["Command Center", "Plants", "Site Issues", "Preventive Maintenance",
                   "Operations Calendar", "Requirements", "My Profile"],
    "Site Engineer": ["Command Center", "My Plant", "Site Issues", "Preventive Maintenance", "Notifications",
                      "Operations Calendar", "Requirements", "My Profile"],
    "Viewer": ["Notifications", "My Profile"],
}


_ASSIGNEE_SPLIT = re.compile(r"[;,/&|]|\band\b")


def text_is_current_user(value: str | None, user: User) -> bool:
    """Does a free-text assignee field refer to this user?

    Names must match a whole entry (the field may list several people separated by , ; / & |).
    The old substring test let a user called "Ravi" match "Ravi Kumar" and see their tickets.
    An e-mail address is unique, so it may still appear anywhere in the text.
    """
    if not value:
        return False
    hay = value.strip().lower()
    entries = {part.strip() for part in _ASSIGNEE_SPLIT.split(hay) if part.strip()} | {hay}
    name = (user.display_name or "").strip().lower()
    email = (user.email or "").strip().lower()
    if email and (email in entries or email in hay):
        return True
    return bool(name and name in entries)


def ensure_plant_scope(db: Session, user: User, plant_id: UUID | None) -> None:
    allowed = user_scoped_plant_ids(db, user)
    if allowed is None:
        return
    if plant_id is None or plant_id not in allowed:
        raise HTTPException(status_code=403, detail="This plant is outside your assigned scope")