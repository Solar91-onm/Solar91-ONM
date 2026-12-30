from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, aliased

from app.core.database import get_db
from app.core.models import Plant, PlantRelocationRequest, User, UserPlantAssignment
from app.core.security import get_current_user, require_csrf, require_permission, user_scoped_plant_ids
from app.notifications.service import notify_users, users_with_role
from app.plants.codes import find_plant_by_code, normalize_site_code
from app.plants.service import PlantService

router = APIRouter(prefix="/api/relocation-requests", tags=["Relocation requests"])

MANAGER_ROLES = {"O&M Head", "Assignee"}
# One "I need access to another plant too" request can name up to this many destination plants,
# each becoming its own independently reviewable row. A Site Engineer covering several nearby
# sites asks once instead of raising a separate request per plant.
#
# It bounds the ADD kind only. A transfer names exactly one destination whatever this is set to
# (_one_destination_for_a_transfer below): a person cannot have moved to three places.
MAX_PLANTS_PER_ACCESS_REQUEST = 3


class RelocationRequestCreate(BaseModel):
    """What a Site Engineer sends: either *"I've moved"* or *"I need another plant too"*.

    ``request_kind="add"`` (the default, and what every request meant before migration 073) may
    name up to ``MAX_PLANTS_PER_ACCESS_REQUEST`` destinations; one independently reviewable row
    is created per plant, and existing assignments do not reduce that limit.

    ``request_kind="transfer"`` may name exactly ONE destination -- a person cannot be in two
    places at once -- and confirming it withdraws access at ``from_site_code``.
    """

    from_site_code: str = Field(min_length=1, max_length=80)
    to_site_codes: list[str] = Field(min_length=1, max_length=MAX_PLANTS_PER_ACCESS_REQUEST)
    request_kind: Literal["add", "transfer"] = "add"
    note: str | None = Field(default=None, max_length=1000)

    @field_validator("note")
    @classmethod
    def clean_note(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        return value or None

    @model_validator(mode="after")
    def _one_destination_for_a_transfer(self) -> "RelocationRequestCreate":
        # Refused here rather than in the endpoint so the 422 names the field, and so a client
        # that never shows the second dropdown for a transfer cannot send one anyway.
        if self.request_kind == "transfer":
            distinct = {normalize_site_code(code) for code in self.to_site_codes}
            if len(distinct) != 1:
                raise ValueError(
                    "A transfer moves you to one plant. Choose a single new plant, or ask for "
                    "additional access instead."
                )
        return self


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
    request_kind: str = Field(serialization_alias="requestKind")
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
        "request_kind": request.request_kind or "add",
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

    requests = []
    for plant in to_plants:
        request = PlantRelocationRequest(
            user_id=user.id,
            from_site_code=from_plant.site_code,
            to_site_code=plant.site_code,
            request_kind=data.request_kind,
            note=data.note,
            status="pending",
        )
        db.add(request)
        requests.append(request)
    db.commit()
    for request in requests:
        db.refresh(request)
    # Told only once the requests are safely stored, and never in a way that can lose one: a
    # notification that cannot be written must not undo a request somebody raised on site. This
    # matches how every other workflow in the portal notifies.
    try:
        _notify_reviewers(db, user, requests)
        db.commit()
    except SQLAlchemyError:
        db.rollback()
    return [_dict(request, user.display_name, None) for request in requests]


def _notify_reviewers(
    db: Session, requester: User, requests: list[PlantRelocationRequest]
) -> None:
    """Tell every O&M Head and Assignee, the moment a request is raised.

    Nothing was sent before: a reviewer learned of a request only by opening the Site Engineer
    and Security page and looking, so people kept re-checking a page that was empty almost every
    time. The notification row is the durable record -- it reaches the bell, the panel and the
    unread count like any other -- and the dashboard's pop-up
    (``assets/js/plant-access-alert.js``) reads the same pending queue for the immediate nudge.

    One notification per request row, so a three-plant ask is three decisions in the list rather
    than one lumped message, and ``dedupe_key`` keeps a retry from doubling any of them.
    """
    reviewers = users_with_role(db, MANAGER_ROLES)
    if not reviewers:
        return
    who = requester.display_name or "A site engineer"
    for request in requests:
        transfer = (request.request_kind or "add") == "transfer"
        if transfer:
            title = f"{who} has moved to {request.to_site_code}"
            message = (
                f"Confirming grants access at {request.to_site_code} and withdraws access at "
                f"every plant they hold today, starting with {request.from_site_code}."
            )
        else:
            title = f"{who} needs access to {request.to_site_code}"
            message = (
                f"Confirming adds {request.to_site_code}. Access at "
                f"{request.from_site_code} is kept."
            )
        if request.note:
            message += f" They wrote: \u201c{request.note}\u201d"
        notify_users(
            db,
            reviewers,
            event_type="plant_access_requested",
            title=title,
            message=message,
            target_type="relocation_request",
            target_id=str(request.id),
            dedupe_key=f"plant_access_requested:{request.id}",
        )


def _decision_note(
    request: PlantRelocationRequest,
    requester_name: str | None,
    is_transfer: bool,
    changes: dict[str, list[dict]],
    left_behind: list[str] | None = None,
) -> str:
    """What the confirmation actually did, in the words a reviewer can act on.

    The old note said only that access was granted and the name had been added, which was true
    but not useful: it never said whether the mobile number and reporting manager came across, so
    whoever keeps the register had to go and look. This states it.
    """
    who = f'"{requester_name}"' if requester_name else "The requester"
    moved = next((row for row in changes.get("moved", [])
                  if row["site_code"] == request.to_site_code), None)
    added = next((row for row in changes.get("added", [])
                  if row["site_code"] == request.to_site_code), None)

    if is_transfer:
        # Name every plant given up, not just the one the request was raised from: a move
        # withdraws all of them, and a reviewer must be able to read back exactly what went.
        given_up = left_behind or [request.from_site_code]
        head = (f"Transferred from {request.from_site_code} to {request.to_site_code}. "
                f"Access at {', '.join(given_up)} has been withdrawn.")
    else:
        head = f"Access added at {request.to_site_code}. Access at {request.from_site_code} is unchanged."

    if moved:
        entry = moved.get("entry") or {}
        carried = [label for label, key in (("mobile number", "mobile_no"),
                                           ("reporting manager", "reporting_manager"))
                   if str(entry.get(key) or "").strip()]
        detail = (" " + " and ".join(carried).capitalize() + " carried over."
                  if carried else
                  " The register entry moved across; it holds no mobile number or reporting "
                  "manager to carry.")
        return f"{head} {who}'s register entry moved from {moved.get('from_site_code')}.{detail}"
    if added:
        entry = added.get("entry") or {}
        if str(entry.get("mobile_no") or "").strip() or str(entry.get("reporting_manager") or "").strip():
            return (f"{head} {who} has been added to {request.to_site_code}'s register, with the "
                    "mobile number and reporting manager taken from their existing entry.")
        return (f"{head} No existing register entry found -- {who} was added with name only; "
                "fill in the mobile number and reporting manager.")
    return f"{head} {who} was already listed in {request.to_site_code}'s register."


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
        is_transfer = (request.request_kind or "add") == "transfer"
        source = find_plant_by_code(db, request.from_site_code) if is_transfer else None
        if is_transfer and source is None:
            raise HTTPException(404, f"No plant with site code {request.from_site_code}")

        # Re-checked HERE, not only at creation: the engineer's access may have changed while the
        # request sat in the queue, and withdrawing access to a plant they no longer hold -- or
        # worse, that someone has since moved them off deliberately -- is not what the reviewer
        # thinks they are approving.
        if is_transfer and not db.get(UserPlantAssignment, (requester.id, source.id)):
            raise HTTPException(
                409,
                f"{requester_name or 'This person'} is no longer assigned to "
                f"{request.from_site_code}, so there is nothing to transfer from. Their access "
                "changed after this request was raised -- reject it and ask for a new one.",
            )

        # Read BEFORE the destination is granted, so the plant being moved to is never in the
        # set of plants being given up -- an engineer who already held it would otherwise lose it
        # and get it back in the same breath.
        held_before = set(db.scalars(
            select(UserPlantAssignment.plant_id).where(UserPlantAssignment.user_id == requester.id)
        ))
        if not db.get(UserPlantAssignment, (requester.id, destination.id)):
            db.add(UserPlantAssignment(
                user_id=requester.id, plant_id=destination.id, assignment_role=requester.role
            ))
        left_behind: list[str] = []
        if is_transfer:
            # The half an "add" never does: a move gives up EVERY plant they were on, not only
            # the one they named. Someone who has moved has left all of their old sites -- being
            # left holding two of three after a transfer is how people kept access to plants they
            # no longer visit. `from_site_code` still names where they moved FROM, and is still
            # re-checked above, but it no longer limits what the move withdraws.
            for plant_id in held_before:
                if plant_id == destination.id:
                    continue
                leaving = db.get(UserPlantAssignment, (requester.id, plant_id))
                if leaving is not None:
                    db.delete(leaving)
                    gone = db.get(Plant, plant_id)
                    if gone is not None:
                        left_behind.append(gone.site_code)
        left_behind.sort()
        db.flush()

        # One reconciler for both kinds, so the mobile number, shift, reporting manager and
        # account link travel with the engineer instead of the destination getting a name-only
        # row for someone to fill in by hand.
        changes = {"added": [], "moved": [], "removed": []}
        if requester_name and requester.role == "Site Engineer":
            service = PlantService(db)
            changes = service.sync_engineer_register(
                requester.id, requester_name,
                target_plant_ids=set(db.scalars(
                    select(UserPlantAssignment.plant_id)
                    .where(UserPlantAssignment.user_id == requester.id)
                )),
                reason="relocation_confirm",
            )
        decision_note = _decision_note(request, requester_name, is_transfer, changes, left_behind)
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