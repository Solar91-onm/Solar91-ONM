from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends
from fastapi.responses import RedirectResponse

from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import get_db
from app.core.models import Plant, User
from app.core.security import ROLE_PERMISSIONS, get_current_user, user_scoped_plant_ids

router = APIRouter(tags=["Authentication"])
settings = get_settings()


@router.get("/auth/login", include_in_schema=False)
def login_entry():
    # The browser renders sign-in for the active provider on the homepage.
    return RedirectResponse(url="/?signin=1", status_code=303)


@router.post("/auth/logout")
def logout_entry():
    return {"ok": True, "provider": "supabase"}


@router.get("/api/auth/config")
def auth_config():
    """Public sign-in configuration for the browser.

    Only the anon (publishable) key is ever returned. SUPABASE_SERVICE_ROLE_KEY is a
    server-only Storage credential and must never leave the server.
    """
    return {
        "provider": "supabase",
        "configured": settings.supabase_auth_configured,
        "url": settings.supabase_url or "",
        "anon_key": settings.supabase_anon_key,
    }


def _scoped_plant(db: Session, scoped: set[UUID] | None) -> dict[str, str] | None:
    """The assigned plant when the scoped user has exactly one.

    The portal can name a plant only when the scope contains exactly one. Portfolio roles and
    users assigned to zero or multiple plants return None.

    `user_scoped_plant_ids` is the authority for this scope.
    """
    if scoped is None or len(scoped) != 1:
        return None
    plant = db.get(Plant, next(iter(scoped)))
    if plant is None:
        return None
    return {"id": str(plant.id), "site_code": plant.site_code, "plant_name": plant.plant_name}


@router.get("/api/auth/session")
def session_info(user: Annotated[User, Depends(get_current_user)],
                 db: Annotated[Session, Depends(get_db)]):
    scoped = user_scoped_plant_ids(db, user)
    return {
        "authenticated": True,
        "provider": "supabase",
        "user": {
            "id": str(user.id),
            "external_id": user.external_subject,
            "name": user.display_name,
            "email": user.email,
            "role": user.role,
        },
        # A unique assigned plant, or null for multi-plant, portfolio, and unassigned scopes.
        "plant": _scoped_plant(db, scoped),
        "plant_count": len(scoped) if scoped is not None else None,
        "role_model": ["O&M Head", "Assignee", "Administration", "Supervisor", "Site Engineer"],
        # What the portal may offer this user; the API still enforces every permission itself.
        "permissions": sorted(ROLE_PERMISSIONS.get(user.role, set())),
    }
