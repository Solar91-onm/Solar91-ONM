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
    return {"ok": True, "provider": "clerk"}


@router.get("/api/auth/config")
def auth_config():
    return {
        "provider": "clerk",
        "configured": settings.clerk_configured,
        "publishable_key": settings.clerk_publishable_key,
        "frontend_api": settings.clerk_frontend_api,
    }


def _scoped_plant(db: Session, user: User) -> dict[str, str] | None:
    """The one plant this user is tied to, or None when they see the whole portfolio.

    A Site Engineer is scoped to exactly one plant, and the portal needs to say which one -- on
    the topbar, in the document title and when deciding where to open on launch. O&M Head,
    Assignee and Administration see every plant, so there is no single plant to name and this
    returns None. A Site Engineer whose assignment has not been made yet also returns None; that
    is the pending-access state, not an error.

    `user_scoped_plant_ids` is the one authority for this. It raises 403 for a Site Engineer
    wrongly assigned more than one plant, and that is deliberately left to propagate rather than
    being softened into a null here.
    """
    scoped = user_scoped_plant_ids(db, user)
    if scoped is None or len(scoped) != 1:
        return None
    plant = db.get(Plant, next(iter(scoped)))
    if plant is None:
        return None
    return {"id": str(plant.id), "site_code": plant.site_code, "plant_name": plant.plant_name}


@router.get("/api/auth/session")
def session_info(user: Annotated[User, Depends(get_current_user)],
                 db: Annotated[Session, Depends(get_db)]):
    return {
        "authenticated": True,
        "provider": "clerk",
        "user": {
            "id": str(user.id),
            "external_id": user.external_subject,
            "name": user.display_name,
            "email": user.email,
            "role": user.role,
        },
        # The single plant a Site Engineer is scoped to, or null for a portfolio-wide role.
        "plant": _scoped_plant(db, user),
        "role_model": ["O&M Head", "Assignee", "Administration", "Site Engineer"],
        # What the portal may offer this user; the API still enforces every permission itself.
        "permissions": sorted(ROLE_PERMISSIONS.get(user.role, set())),
    }
