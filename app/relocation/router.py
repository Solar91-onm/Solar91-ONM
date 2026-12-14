from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import delete, select
from sqlalchemy.orm import Session, aliased

from app.core.database import get_db
from app.core.models import Plant, PlantRelocationRequest, User, UserPlantAssignment
from app.core.security import get_current_user, require_csrf, require_permission, user_scoped_plant_ids
from app.plants.codes import find_plant_by_code, normalize_site_code
from app.plants.service import PlantService, listed_site_engineer_names

router = APIRouter(prefix="/api/relocation-requests", tags=["Relocation requests"])

MANAGER_ROLES = {"O&M Head", "Assignee"}


class RelocationRequestCreate(BaseModel):
    from_site_code: str = Field(min_length=1, max_length=80)
    to_site_code: str = Field(min_length=1, max_length=80)
    note: str | None = Field(default=None, max_length=1000)

    @field_validator("note")
    @classmethod
    def clean_note(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        return value or None


class RelocationRequestDecision(BaseModel):
    note: str | None = Field(default=None, max_length=1000)

    @field_validator("note")
    @classmethod
    def clean_note(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        return value or None


class RelocationRequestOut(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: UUID
    user_id: UUID = Field(serialization_alias="userId")
    user_name: str | None = Field(serialization_alias="userName")
    from_site_code: str = Field(serialization_alias="fromSiteCode")
    to_site_code: str = Field(serialization_alias="toSiteCode")
    note: str | None
    status: str
    decided_by_name: str | None = Field(serialization_alias="decidedByName")
    decided_at: datetime | None = Field(serialization_alias="decidedAt")
    decision_note: str | None = Field(serialization_alias="decisionNote")
    created_at: datetime = Field(serialization_alias="createdAt")


def _dict(request: PlantRelocationRequest, user_name: str | None, decided_by_name: str | None) -> dict:
    return {
        "id": request.id,
        "user_id": request.user_id,
        "user_name": user_name,
        "from_site_code": request.from_site_code,
        "to_site_code": request.to_site_code,
        "note": request.note,
        "status": request.status,
        "decided_by_name": decided_by_name,
        "decided_at": request.decided_at,
        "decision_note": request.decision_note,
        "created_at": request.created_at,
    }


@router.get("/plant-options")
def list_plant_options(
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_current_user)],
):
    """Every plant's site code and name, with no portfolio scoping.

    Used only to fill the "current plant" / "new plant" dropdowns on the relocation request
    form: a Site Engineer's own plant list (``/api/portal/plants``) holds only the plant(s)
    already assigned to them, which is exactly the wrong list for picking where they are
    moving to, and the current plant may no longer be the one their account is scoped to
    either. Any signed-in role may read this; a site code and a name are not sensitive.
    """
    rows = db.execute(select(Plant.site_code, Plant.plant_name).order_by(Plant.site_code)).all()
    return [{"site_code": site_code, "plant_name": plant_name} for site_code, plant_name in rows]


@router.get("", response_model=list[RelocationRequestOut])
def list_relocation_requests(
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(require_permission("relocation_requests.manage"))],
    status: Literal["pending", "confirmed", "rejected"] | None = "pending",
):
    requester = aliased(User)
    decider = aliased(User)
    filters = [PlantRelocationRequest.status == status] if status else []
    rows = db.execute(
        select(PlantRelocationRequest, requester.display_name, decider.display_name)
        .join(requester, requester.id == PlantRelocationRequest.user_id)
        .outerjoin(decider, decider.id == PlantRelocationRequest.decided_by)
        .where(*filters)
        .order_by(PlantRelocationRequest.created_at.desc())
    ).all()
    return [_dict(request, requester_name, decider_name) for request, requester_name, decider_name in rows]


@router.post("", response_model=RelocationRequestOut, status_code=201, dependencies=[Depends(require_csrf)])
def create_relocation_request(
    data: RelocationRequestCreate,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(require_permission("relocation_requests.create"))],
):
    from_code = normalize_site_code(data.from_site_code)
    to_code = normalize_site_code(data.to_site_code)
    from_plant = find_plant_by_code(db, from_code)
    if not from_plant:
        raise HTTPException(404, f"No plant with site code {data.from_site_code}")
    to_plant = find_plant_by_code(db, to_code)
    if not to_plant:
        raise HTTPException(404, f"No plant with site code {data.to_site_code}")
    if from_plant.id == to_plant.id:
        raise HTTPException(400, "Choose a different plant to move to")

    scope = user_scoped_plant_ids(db, user)
    if scope is not None and from_plant.id not in scope:
        raise HTTPException(403, "You can only request a move from a plant you are currently assigned to")

    existing = db.scalar(
        select(PlantRelocationRequest).where(
            PlantRelocationRequest.user_id == user.id,
            PlantRelocationRequest.status == "pending",
        )
    )
    if existing:
        raise HTTPException(409, "You already have a relocation request awaiting confirmation")

    request = PlantRelocationRequest(
        user_id=user.id,
        from_site_code=from_plant.site_code,
        to_site_code=to_plant.site_code,
        note=data.note,
        status="pending",
    )
    db.add(request)
    db.commit()
    db.refresh(request)
    return _dict(request, user.display_name, None)


def _pending_request(db: Session, request_id: UUID) -> PlantRelocationRequest:
    request = db.get(PlantRelocationRequest, request_id)
    if request is None:
        raise HTTPException(404, "Relocation request not found")
    if request.status != "pending":
        raise HTTPException(400, f"This request has already been {request.status}")
    return request


@router.post("/{request_id}/confirm", response_model=RelocationRequestOut, dependencies=[Depends(require_csrf)])
def confirm_relocation_request(
    request_id: UUID,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(require_permission("relocation_requests.manage"))],
):
    if user.role not in MANAGER_ROLES:
        raise HTTPException(403, "Only an O&M Head or Assignee can confirm a relocation request")
    request = _pending_request(db, request_id)
    requester = db.get(User, request.user_id)
    requester_name = requester.display_name if requester else None

    moved_note = None
    if requester_name:
        service = PlantService(db)
        source, destination, person = service.move_site_engineer_by_name(
            request.from_site_code, request.to_site_code, requester_name
        )
        if person is None:
            # Nothing to carry over, but the engineer is at the destination all the same, so the
            # register there is given an entry for them rather than left to be updated by hand.
            # Only their name is known from the account; the rest of the row stays empty.
            added = service.add_site_engineer_entry(destination, requester_name)
            # Name the engineers the register does hold at that plant. The register's only link
            # to an account is the name someone typed into it, so the usual reason for no match
            # is a different spelling, not a missing person -- and seeing both spellings side by
            # side is what tells a reviewer which it is, instead of leaving them to go and look.
            listed = listed_site_engineer_names(source)
            arrival = (
                f"\"{requester_name}\" has been added to {request.to_site_code}; fill in the "
                "mobile number, shift and reporting manager there."
                if added else
                f"\"{requester_name}\" was already listed at {request.to_site_code}."
            )
            if listed:
                shown = ", ".join(listed[:6]) + (", …" if len(listed) > 6 else "")
                moved_note = (
                    f"Plant access has moved, and {arrival} Nothing was removed from "
                    f"{request.from_site_code}: no Site Engineer named \"{requester_name}\" is "
                    f"listed there — it has {shown}. If that is the same person under another "
                    "spelling, delete the old entry by hand."
                )
            else:
                moved_note = (
                    f"Plant access has moved, and {arrival} {request.from_site_code} had no Site "
                    "Engineer listed at all, so nothing was removed from it."
                )
        # The account's own plant access moves too -- this used to be a manual step on the Login
        # access (Settings) page: remove the assignment to the old plant, grant one to the new
        # plant with the same role, leave any other plant the account is assigned to untouched.
        db.execute(
            delete(UserPlantAssignment).where(
                UserPlantAssignment.user_id == requester.id,
                UserPlantAssignment.plant_id == source.id,
            )
        )
        if not db.get(UserPlantAssignment, (requester.id, destination.id)):
            db.add(UserPlantAssignment(
                user_id=requester.id, plant_id=destination.id, assignment_role=requester.role
            ))
    else:
        moved_note = "The requester's account no longer exists; the register was not changed."

    request.status = "confirmed"
    request.decided_by = user.id
    request.decided_at = datetime.now(timezone.utc)
    request.decision_note = moved_note
    db.commit()
    db.refresh(request)
    return _dict(request, requester_name, user.display_name)


@router.post("/{request_id}/reject", response_model=RelocationRequestOut, dependencies=[Depends(require_csrf)])
def reject_relocation_request(
    request_id: UUID,
    data: RelocationRequestDecision,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(require_permission("relocation_requests.manage"))],
):
    if user.role not in MANAGER_ROLES:
        raise HTTPException(403, "Only an O&M Head or Assignee can reject a relocation request")
    request = _pending_request(db, request_id)
    requester = db.get(User, request.user_id)

    request.status = "rejected"
    request.decided_by = user.id
    request.decided_at = datetime.now(timezone.utc)
    request.decision_note = data.note
    db.commit()
    db.refresh(request)
    return _dict(request, requester.display_name if requester else None, user.display_name)