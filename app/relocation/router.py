from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session, aliased

from app.core.database import get_db
from app.core.models import Plant, PlantRelocationRequest, User, UserPlantAssignment
from app.core.security import get_current_user, require_csrf, require_permission, user_scoped_plant_ids
from app.plants.codes import find_plant_by_code, normalize_site_code
from app.plants.service import PlantService

router = APIRouter(prefix="/api/relocation-requests", tags=["Relocation requests"])

MANAGER_ROLES = {"O&M Head", "Assignee"}
# A Site Engineer may hold access to at most this many plants at a time. Enforced when a request
# is created (not at approval), per product decision: the form itself refuses a selection that
# would push the engineer over the limit, counting the plants they already have.
SITE_ENGINEER_PLANT_CAP = 2


class RelocationRequestCreate(BaseModel):
    from_site_code: str = Field(min_length=1, max_length=80)
    # One row is created per plant here (see create_relocation_request), each independently
    # reviewable. SITE_ENGINEER_PLANT_CAP bounds how many a Site Engineer could ever usefully
    # add in one go; the real limit is the live count check in the endpoint.
    to_site_codes: list[str] = Field(min_length=1, max_length=SITE_ENGINEER_PLANT_CAP)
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


@router.post("", response_model=list[RelocationRequestOut], status_code=201, dependencies=[Depends(require_csrf)])
def create_relocation_request(
    data: RelocationRequestCreate,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(require_permission("relocation_requests.create"))],
):
    from_code = normalize_site_code(data.from_site_code)
    from_plant = find_plant_by_code(db, from_code)
    if not from_plant:
        raise HTTPException(404, f"No plant with site code {data.from_site_code}")

    scope = user_scoped_plant_ids(db, user)
    if scope is not None and from_plant.id not in scope:
        raise HTTPException(403, "You can only request access starting from a plant you are currently assigned to")

    existing = db.scalar(
        select(PlantRelocationRequest).where(
            PlantRelocationRequest.user_id == user.id,
            PlantRelocationRequest.status == "pending",
        )
    )
    if existing:
        raise HTTPException(409, "You already have a plant access request awaiting confirmation")

    current_plant_ids = set(db.scalars(
        select(UserPlantAssignment.plant_id).where(UserPlantAssignment.user_id == user.id)
    ))

    seen_codes: set[str] = set()
    to_plants: list[Plant] = []
    for raw_code in data.to_site_codes:
        code = normalize_site_code(raw_code)
        if code in seen_codes:
            continue
        seen_codes.add(code)
        plant = find_plant_by_code(db, code)
        if not plant:
            raise HTTPException(404, f"No plant with site code {raw_code}")
        if plant.id == from_plant.id:
            raise HTTPException(400, "Choose a plant other than your current one")
        if plant.id in current_plant_ids:
            raise HTTPException(400, f"You already have access to {plant.site_code}")
        to_plants.append(plant)
    if not to_plants:
        raise HTTPException(400, "Choose at least one plant to request")

    if user.role == "Site Engineer":
        total_after = len(current_plant_ids) + len(to_plants)
        if total_after > SITE_ENGINEER_PLANT_CAP:
            remaining = max(0, SITE_ENGINEER_PLANT_CAP - len(current_plant_ids))
            raise HTTPException(
                400,
                f"A Site Engineer may have access to at most {SITE_ENGINEER_PLANT_CAP} plants at "
                f"a time. You already have {len(current_plant_ids)}; choose at most {remaining} more."
            )

    requests = []
    for plant in to_plants:
        request = PlantRelocationRequest(
            user_id=user.id,
            from_site_code=from_plant.site_code,
            to_site_code=plant.site_code,
            note=data.note,
            status="pending",
        )
        db.add(request)
        requests.append(request)
    db.commit()
    for request in requests:
        db.refresh(request)
    return [_dict(request, user.display_name, None) for request in requests]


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

    decision_note = None
    if requester:
        destination = find_plant_by_code(db, request.to_site_code)
        if destination is None:
            raise HTTPException(404, f"No plant with site code {request.to_site_code}")
        # Additive: the account keeps whatever plants it already had. Confirming this request only
        # ever adds the destination -- it never removes the "from" plant this request named, which
        # is here for context (which plant the engineer was already on when they asked), not a
        # plant being given up.
        if not db.get(UserPlantAssignment, (requester.id, destination.id)):
            db.add(UserPlantAssignment(
                user_id=requester.id, plant_id=destination.id, assignment_role=requester.role
            ))
        added = None
        if requester_name:
            service = PlantService(db)
            added = service.add_site_engineer_entry(destination, requester_name)
        decision_note = (
            f"Plant access granted at {request.to_site_code}; \"{requester_name}\" has been added "
            "to its register -- fill in the mobile number, shift and reporting manager there."
            if added else
            f"Plant access granted at {request.to_site_code}."
            + (f" \"{requester_name}\" was already listed in its register." if requester_name else "")
        )
    else:
        decision_note = "The requester's account no longer exists; the register was not changed."

    request.status = "confirmed"
    request.decided_by = user.id
    request.decided_at = datetime.now(timezone.utc)
    request.decision_note = decision_note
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