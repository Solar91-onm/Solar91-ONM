from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.models import AuditLog, Plant, PlantResponsibility, User, UserPlantAssignment, WashingConfig
from app.core.security import require_csrf, require_permission

router = APIRouter(prefix="/api/users", tags=["Users"])
ALLOWED_ROLES = {"O&M Head", "Assignee", "Administration", "Supervisor", "Site Engineer", "Viewer"}


class RoleUpdate(BaseModel):
    role: str


class AccessUpdate(BaseModel):
    """Atomic role, plant and (where applicable) per-plant washing assignment."""
    role: str
    plant_ids: list[UUID] = Field(default_factory=list, max_length=500)
    washing_plant_ids: list[UUID] = Field(default_factory=list, max_length=500)
    pm_plant_ids: list[UUID] = Field(default_factory=list, max_length=500)
    health_plant_ids: list[UUID] = Field(default_factory=list, max_length=500)
    is_active: bool | None = None


class ActiveUpdate(BaseModel):
    is_active: bool


class PlantAssignmentsUpdate(BaseModel):
    plant_ids: list[UUID] = Field(default_factory=list, max_length=500)
    assignment_role: str | None = None


class PlantTeamUpdate(BaseModel):
    supervisor_user_id: UUID | None = None
    site_engineer_ids: list[UUID] = Field(default_factory=list, max_length=100)


def out(u: User):
    return {
        "id": str(u.id),
        "name": u.display_name,
        "email": u.email,
        "role": u.role,
        "active": u.is_active,
        "provider": u.auth_provider,
        "invited": (u.external_subject or "").startswith("invite:"),
    }


PORTFOLIO_ROLES = {"O&M Head", "Administration"}
RESPONSIBILITY_AREAS = ("pm", "health")


def _set_responsibility(db: Session, area: str, user_id: UUID, plant_ids: list[UUID]) -> None:
    """Make ``user_id`` the one responsible Assignee for ``area`` on exactly ``plant_ids``.

    One Assignee per plant per area: choosing a plant takes it over from whoever held it, and
    plants the person no longer has are released. The touched rows are locked for the update.
    """
    rows = list(db.scalars(
        select(PlantResponsibility)
        .where(
            PlantResponsibility.area == area,
            or_(PlantResponsibility.assigned_user_id == user_id, PlantResponsibility.plant_id.in_(plant_ids)),
        )
        .with_for_update()
    ))
    by_plant = {row.plant_id: row for row in rows}
    wanted = set(plant_ids)
    for row in rows:
        if row.assigned_user_id == user_id and row.plant_id not in wanted:
            db.delete(row)
    for plant_id in plant_ids:
        row = by_plant.get(plant_id)
        if row is not None:
            row.assigned_user_id = user_id
        else:
            db.add(PlantResponsibility(plant_id=plant_id, area=area, assigned_user_id=user_id))


def _active_head_count(db: Session, exclude_id: UUID | None = None) -> int:
    stmt = select(func.count()).select_from(User).where(User.role == "O&M Head", User.is_active.is_(True))
    if exclude_id:
        stmt = stmt.where(User.id != exclude_id)
    return int(db.scalar(stmt) or 0)


def _validate_access(role: str, plant_ids: list[UUID]) -> None:
    if role not in ALLOWED_ROLES:
        raise HTTPException(422, "Unsupported role")
    if role == "Site Engineer" and len(plant_ids) != 1:
        raise HTTPException(422, "A Site Engineer must be assigned to exactly one plant")
    if role == "Supervisor" and plant_ids:
        raise HTTPException(422, "Assign Supervisor plants through Plant team assignments")


def _supervisor_plant_ids(db: Session, user_id: UUID) -> list[UUID]:
    return list(db.scalars(
        select(Plant.id).where(Plant.supervisor_user_id == user_id).order_by(Plant.site_code)
    ))


def _clear_supervisor_assignments(db: Session, user_id: UUID) -> list[UUID]:
    rows = list(db.scalars(
        select(Plant).where(Plant.supervisor_user_id == user_id)
        .order_by(Plant.id).with_for_update()
    ))
    for plant in rows:
        plant.supervisor_user_id = None
    return [plant.id for plant in rows]


@router.get("")
def list_users(
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(require_permission("users.manage"))],
):
    """All users with their plant scope, for the Team & Access screen."""
    rows = db.execute(
        select(UserPlantAssignment.user_id, Plant.id, Plant.site_code, Plant.plant_name)
        .join(Plant, Plant.id == UserPlantAssignment.plant_id)
        .order_by(Plant.site_code)
    ).all()
    by_user: dict[UUID, list[dict]] = {}
    for uid, pid, code, name in rows:
        by_user.setdefault(uid, []).append({"plant_id": str(pid), "site_code": code, "plant_name": name})
    supervisor_rows = db.execute(
        select(Plant.supervisor_user_id, Plant.id, Plant.site_code, Plant.plant_name)
        .where(Plant.supervisor_user_id.is_not(None))
        .order_by(Plant.site_code)
    ).all()
    supervisor_plants: dict[UUID, list[dict]] = {}
    for uid, pid, code, name in supervisor_rows:
        if uid is not None:
            supervisor_plants.setdefault(uid, []).append(
                {"plant_id": str(pid), "site_code": code, "plant_name": name}
            )
    washing_rows = db.execute(
        select(WashingConfig.assigned_user_id, WashingConfig.plant_id)
        .join(Plant, Plant.id == WashingConfig.plant_id)
        .where(WashingConfig.assigned_user_id.is_not(None))
        .order_by(Plant.site_code)
    ).all()
    washing_by_user: dict[UUID, list[str]] = {}
    for uid, plant_id in washing_rows:
        if uid is not None:
            washing_by_user.setdefault(uid, []).append(str(plant_id))
    responsibility_by_user: dict[UUID, dict[str, list[str]]] = {}
    for uid, plant_id, area in db.execute(
        select(PlantResponsibility.assigned_user_id, PlantResponsibility.plant_id, PlantResponsibility.area)
        .join(Plant, Plant.id == PlantResponsibility.plant_id)
        .where(PlantResponsibility.assigned_user_id.is_not(None))
        .order_by(Plant.site_code)
    ).all():
        responsibility_by_user.setdefault(uid, {}).setdefault(area, []).append(str(plant_id))
    result = []
    for u in db.scalars(select(User).order_by(User.display_name)):
        item = out(u)
        # Assignees have portfolio-wide visibility, so they keep no per-plant access rows. But
        # Washing/PM/Health responsibility is an Assignee-only assignment, so it is reported as held.
        item["plants"] = (
            supervisor_plants.get(u.id, []) if u.role == "Supervisor"
            else [] if u.role == "Assignee" else by_user.get(u.id, [])
        )
        item["washing_plant_ids"] = washing_by_user.get(u.id, [])
        item["pm_plant_ids"] = responsibility_by_user.get(u.id, {}).get("pm", [])
        item["health_plant_ids"] = responsibility_by_user.get(u.id, {}).get("health", [])
        item["created_at"] = u.created_at.isoformat() if getattr(u, "created_at", None) else None
        item["is_self"] = u.id == user.id
        result.append(item)
    return result


@router.get("/plant-teams")
def list_plant_teams(
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(require_permission("plants.assign"))],
):
    plants = list(db.scalars(select(Plant).order_by(Plant.site_code)))
    supervisors = list(db.execute(
        select(User.id, User.display_name)
        .where(User.role == "Supervisor", User.is_active.is_(True))
        .order_by(User.display_name)
    ))
    engineers = list(db.execute(
        select(User.id, User.display_name)
        .where(User.role == "Site Engineer", User.is_active.is_(True))
        .order_by(User.display_name)
    ))
    engineer_assignments = list(db.execute(
        select(UserPlantAssignment.plant_id, User.id, User.display_name, Plant.site_code, User.is_active)
        .join(User, User.id == UserPlantAssignment.user_id)
        .join(Plant, Plant.id == UserPlantAssignment.plant_id)
        .where(User.role == "Site Engineer")
        .order_by(User.display_name)
    ))
    engineers_by_plant: dict[UUID, list[dict[str, str]]] = {}
    engineer_plant_by_user: dict[UUID, str] = {}
    for plant_id, user_id, name, site_code, is_active in engineer_assignments:
        engineers_by_plant.setdefault(plant_id, []).append(
            {"id": str(user_id), "name": name, "active": is_active}
        )
        engineer_plant_by_user[user_id] = site_code
    active_supervisor_ids = {str(user_id) for user_id, _ in supervisors}
    return {
        "plants": [
            {
                "id": str(plant.id),
                "site_code": plant.site_code,
                "plant_name": plant.plant_name,
                "status": plant.status,
                "supervisor_user_id": (
                    str(plant.supervisor_user_id)
                    if plant.supervisor_user_id and str(plant.supervisor_user_id) in active_supervisor_ids
                    else None
                ),
                "site_engineers": engineers_by_plant.get(plant.id, []),
            }
            for plant in plants
        ],
        "supervisors": [{"id": str(user_id), "name": name} for user_id, name in supervisors],
        "site_engineers": [
            {
                "id": str(user_id),
                "name": name,
                "plant_code": engineer_plant_by_user.get(user_id),
            }
            for user_id, name in engineers
        ],
    }


@router.put("/plant-teams/{plant_id}", dependencies=[Depends(require_csrf)])
def update_plant_team(
    plant_id: UUID,
    data: PlantTeamUpdate,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(require_permission("plants.assign"))],
):
    wanted_engineers = list(dict.fromkeys(data.site_engineer_ids))
    if len(wanted_engineers) != len(data.site_engineer_ids):
        raise HTTPException(422, "A Site Engineer may only be selected once")

    locked_user_ids = set(wanted_engineers)
    if data.supervisor_user_id is not None:
        locked_user_ids.add(data.supervisor_user_id)
    people = list(db.scalars(
        select(User).where(User.id.in_(locked_user_ids))
        .order_by(User.id).with_for_update()
    )) if locked_user_ids else []
    people_by_id = {person.id: person for person in people}
    if data.supervisor_user_id is not None:
        supervisor = people_by_id.get(data.supervisor_user_id)
        if supervisor is None or not supervisor.is_active or supervisor.role != "Supervisor":
            raise HTTPException(422, "Choose an active Supervisor account")
    existing_here = set(db.scalars(
        select(UserPlantAssignment.user_id).where(
            UserPlantAssignment.plant_id == plant_id,
            UserPlantAssignment.user_id.in_(wanted_engineers),
        )
    )) if wanted_engineers else set()
    invalid_engineers = [
        str(engineer_id) for engineer_id in wanted_engineers
        if engineer_id not in people_by_id
        or people_by_id[engineer_id].role != "Site Engineer"
        or (not people_by_id[engineer_id].is_active and engineer_id not in existing_here)
    ]
    if invalid_engineers:
        raise HTTPException(
            422,
            detail={"message": "Choose active Site Engineer accounts", "user_ids": invalid_engineers},
        )

    assignments = list(db.scalars(
        select(UserPlantAssignment)
        .where(UserPlantAssignment.user_id.in_(wanted_engineers))
        .order_by(UserPlantAssignment.user_id, UserPlantAssignment.plant_id)
        .with_for_update()
    )) if wanted_engineers else []
    assignments_by_engineer: dict[UUID, list[UserPlantAssignment]] = {}
    for assignment in assignments:
        assignments_by_engineer.setdefault(assignment.user_id, []).append(assignment)
    duplicate_scope = [
        str(engineer_id) for engineer_id, rows in assignments_by_engineer.items()
        if len(rows) > 1
    ]
    if duplicate_scope:
        raise HTTPException(
            409,
            detail={
                "message": "A Site Engineer has more than one plant assignment; correct the existing assignment first.",
                "user_ids": duplicate_scope,
            },
        )

    affected_plant_ids = {plant_id}
    affected_plant_ids.update(
        assignment.plant_id
        for rows in assignments_by_engineer.values()
        for assignment in rows
    )
    locked_plants = list(db.scalars(
        select(Plant).where(Plant.id.in_(affected_plant_ids))
        .order_by(Plant.id).with_for_update()
    ))
    plants_by_id = {plant.id: plant for plant in locked_plants}
    plant = plants_by_id.get(plant_id)
    if plant is None:
        raise HTTPException(404, "Plant not found")

    current_rows = list(db.scalars(
        select(UserPlantAssignment)
        .join(User, User.id == UserPlantAssignment.user_id)
        .where(UserPlantAssignment.plant_id == plant_id, User.role == "Site Engineer")
        .order_by(UserPlantAssignment.user_id)
        .with_for_update()
    ))
    before_engineer_ids = [row.user_id for row in current_rows]
    before_supervisor_id = plant.supervisor_user_id
    moved_engineers = []

    for row in current_rows:
        if row.user_id not in wanted_engineers:
            db.delete(row)

    for engineer_id in wanted_engineers:
        old_rows = assignments_by_engineer.get(engineer_id, [])
        if old_rows and old_rows[0].plant_id != plant_id:
            source = plants_by_id.get(old_rows[0].plant_id)
            moved_engineers.append({
                "user_id": str(engineer_id),
                "from_plant_id": str(old_rows[0].plant_id),
                "from_site_code": source.site_code if source else None,
            })
            db.delete(old_rows[0])
            db.add(UserPlantAssignment(
                user_id=engineer_id, plant_id=plant_id, assignment_role="Site Engineer"
            ))
        elif old_rows:
            old_rows[0].assignment_role = "Site Engineer"
        else:
            db.add(UserPlantAssignment(
                user_id=engineer_id, plant_id=plant_id, assignment_role="Site Engineer"
            ))

    plant.supervisor_user_id = data.supervisor_user_id
    after_engineer_ids = set(wanted_engineers)
    if (
        before_supervisor_id != data.supervisor_user_id
        or set(before_engineer_ids) != after_engineer_ids
        or moved_engineers
    ):
        db.add(AuditLog(
            user_id=user.id,
            actor_name=user.display_name,
            action="Changed plant team assignments",
            module="Users",
            entity_type="plant",
            entity_id=str(plant.id),
            before_state={
                "supervisor_user_id": str(before_supervisor_id) if before_supervisor_id else None,
                "site_engineer_ids": [str(engineer_id) for engineer_id in before_engineer_ids],
            },
            after_state={
                "supervisor_user_id": str(data.supervisor_user_id) if data.supervisor_user_id else None,
                "site_engineer_ids": [str(engineer_id) for engineer_id in wanted_engineers],
            },
            metadata_json={"moved_engineers": moved_engineers},
        ))
    db.commit()
    return {
        "plant_id": str(plant.id),
        "supervisor_user_id": str(plant.supervisor_user_id) if plant.supervisor_user_id else None,
        "site_engineer_ids": [str(engineer_id) for engineer_id in wanted_engineers],
        "moved_engineers": moved_engineers,
    }


@router.put("/{user_id}/access", dependencies=[Depends(require_csrf)])
def update_access(
    user_id: UUID,
    data: AccessUpdate,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(require_permission("users.manage"))],
):
    """Set a person's role and role-appropriate scope in ONE transaction."""
    target = db.get(User, user_id)
    if not target:
        raise HTTPException(404, "User not found")
    unique_ids = list(dict.fromkeys(data.plant_ids))
    if data.role == "Assignee" and data.plant_ids:
        raise HTTPException(422, "Assignees have portfolio-wide plant access; plant assignments are not applicable")
    fields_set = data.model_fields_set
    washing_ids = list(dict.fromkeys(data.washing_plant_ids)) if "washing_plant_ids" in fields_set else None
    pm_ids = list(dict.fromkeys(data.pm_plant_ids)) if "pm_plant_ids" in fields_set else None
    health_ids = list(dict.fromkeys(data.health_plant_ids)) if "health_plant_ids" in fields_set else None
    if washing_ids and data.role != "Assignee":
        raise HTTPException(422, "Washing scope can only be assigned to an Assignee")
    if (pm_ids or health_ids) and data.role != "Assignee":
        raise HTTPException(422, "Preventive Maintenance and Health scope can only be assigned to an Assignee")
    if data.role == "Assignee":
        unique_ids = []
    _validate_access(data.role, unique_ids)
    # Portfolio roles see every plant; keeping per-plant rows for them would only confuse.
    if data.role in PORTFOLIO_ROLES:
        unique_ids = []
    all_requested_ids = list(dict.fromkeys(
        unique_ids + (washing_ids or []) + (pm_ids or []) + (health_ids or [])
    ))
    if all_requested_ids:
        valid = set(db.scalars(select(Plant.id).where(Plant.id.in_(all_requested_ids))))
        missing = [str(x) for x in all_requested_ids if x not in valid]
        if missing:
            raise HTTPException(422, detail={"message": "Unknown plant assignment", "plant_ids": missing})

    new_active = target.is_active if data.is_active is None else data.is_active
    if (washing_ids or pm_ids or health_ids) and not new_active:
        raise HTTPException(422, "Module Cleaning, Preventive Maintenance and Health scope can only be assigned to an active Assignee")
    # Lock-out protection: the portal must always keep at least one active O&M Head.
    losing_head = target.role == "O&M Head" and (data.role != "O&M Head" or not new_active)
    if losing_head and _active_head_count(db, exclude_id=target.id) == 0:
        raise HTTPException(409, "At least one active O&M Head is required. Promote another person first.")
    if target.id == user.id and (data.role != "O&M Head" or not new_active):
        raise HTTPException(409, "You cannot remove your own O&M Head access. Ask another O&M Head.")

    before_ids = [str(x) for x in db.scalars(
        select(UserPlantAssignment.plant_id).where(UserPlantAssignment.user_id == user_id))]
    before_supervisor_ids = [str(x) for x in _supervisor_plant_ids(db, target.id)]
    washing_configs = list(db.scalars(
        select(WashingConfig)
        .where(
            (WashingConfig.assigned_user_id == target.id)
            | WashingConfig.plant_id.in_(washing_ids or [])
        )
        .with_for_update()
    ))
    config_by_plant = {config.plant_id: config for config in washing_configs}
    unconfigured = [str(plant_id) for plant_id in (washing_ids or []) if plant_id not in config_by_plant]
    if unconfigured:
        raise HTTPException(
            422,
            detail={
                "message": "Set up Washing for each selected plant before assigning its Washing responsibility.",
                "plant_ids": unconfigured,
            },
        )
    before_washing_ids = [
        str(config.plant_id) for config in washing_configs
        if config.assigned_user_id == target.id
    ]
    before_responsibilities = {
        area: [str(x) for x in db.scalars(
            select(PlantResponsibility.plant_id).where(
                PlantResponsibility.area == area, PlantResponsibility.assigned_user_id == target.id))]
        for area in RESPONSIBILITY_AREAS
    }
    before = {
        "role": target.role,
        "active": target.is_active,
        "plant_ids": before_ids,
        "supervisor_plant_ids": before_supervisor_ids,
        "washing_plant_ids": before_washing_ids,
        "pm_plant_ids": before_responsibilities["pm"],
        "health_plant_ids": before_responsibilities["health"],
    }
    target.role = data.role
    target.is_active = new_active
    if data.role != "Supervisor" or not new_active:
        _clear_supervisor_assignments(db, target.id)
    db.execute(delete(UserPlantAssignment).where(UserPlantAssignment.user_id == user_id))
    for pid in unique_ids:
        db.add(UserPlantAssignment(user_id=user_id, plant_id=pid, assignment_role=data.role))
    if washing_ids is not None:
        selected_washing_ids = set(washing_ids)
        for config in washing_configs:
            if config.assigned_user_id == target.id and config.plant_id not in selected_washing_ids:
                config.assigned_user_id = None
        for plant_id in washing_ids:
            config_by_plant[plant_id].assigned_user_id = target.id
    if pm_ids is not None:
        _set_responsibility(db, "pm", target.id, pm_ids)
    if health_ids is not None:
        _set_responsibility(db, "health", target.id, health_ids)
    after = {
        "role": target.role,
        "active": target.is_active,
        "plant_ids": [str(x) for x in unique_ids],
        "supervisor_plant_ids": (
            before_supervisor_ids
            if target.role == "Supervisor" and target.is_active
            else []
        ),
        "washing_plant_ids": [str(x) for x in washing_ids] if washing_ids is not None else before_washing_ids,
        "pm_plant_ids": [str(x) for x in pm_ids] if pm_ids is not None else before_responsibilities["pm"],
        "health_plant_ids": [str(x) for x in health_ids] if health_ids is not None else before_responsibilities["health"],
    }
    db.add(AuditLog(
        user_id=user.id, actor_name=user.display_name, action="Changed user access",
        module="Users", entity_type="user", entity_id=str(target.id),
        before_state=before, after_state=after, metadata_json={"target_email": target.email},
    ))
    if before["role"] != after["role"]:
        from app.notifications.service import create_notification
        create_notification(
            db, user_id=target.id, event_type="role_changed",
            title=f"Your Solar91 access is now: {target.role}",
            message="An O&M Head updated your role. Reload the portal to see your new modules.",
            target_type="user", target_id=str(target.id),
        )
    db.commit()
    db.refresh(target)
    item = out(target)
    item["plant_ids"] = after["plant_ids"]
    return item


class PMResponsibilityUpdate(BaseModel):
    plant_ids: list[UUID] = Field(max_length=500)


@router.put("/{user_id}/pm-responsibility", dependencies=[Depends(require_csrf)])
def update_pm_responsibility(
    user_id: UUID,
    data: PMResponsibilityUpdate,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(require_permission("users.manage"))],
):
    """Assign whole-plant PM responsibility without changing login role or other scopes."""
    target = db.scalar(select(User).where(User.id == user_id).with_for_update())
    if target is None:
        raise HTTPException(404, "User not found")
    if target.role != "Assignee" or not target.is_active:
        raise HTTPException(422, "PM responsibility requires an active Assignee")
    wanted = list(dict.fromkeys(data.plant_ids))
    before_ids = list(db.scalars(select(PlantResponsibility.plant_id).where(
        PlantResponsibility.area == "pm", PlantResponsibility.assigned_user_id == user_id)))
    # Lock actual plant rows, including plants with no responsibility row yet.
    # This serializes competing first assignments without relying on a unique-key error.
    locked = list(db.scalars(select(Plant).where(Plant.id.in_(set(wanted) | set(before_ids)))
        .order_by(Plant.id).with_for_update()))
    valid = {p.id for p in locked if (p.status or "").casefold() != "inactive"}
    if set(wanted) - valid:
        raise HTTPException(422, "PM responsibility includes an unknown or inactive plant")
    previous = {str(r.plant_id): str(r.assigned_user_id) if r.assigned_user_id else None
        for r in db.scalars(select(PlantResponsibility).where(PlantResponsibility.area == "pm",
            PlantResponsibility.plant_id.in_(set(wanted) | set(before_ids))))}
    _set_responsibility(db, "pm", user_id, wanted)
    after = {str(pid): str(user_id) if pid in wanted else (None if previous.get(str(pid)) == str(user_id) else previous.get(str(pid)))
             for pid in set(wanted) | set(before_ids)}
    db.add(AuditLog(user_id=user.id, actor_name=user.display_name,
        action="Changed plant PM responsibility", module="Users", entity_type="user", entity_id=str(user_id),
        before_state={"owners": previous}, after_state={"owners": after}))
    db.commit()
    return {"pm_plant_ids": [str(pid) for pid in wanted]}


@router.patch("/{user_id}/active", dependencies=[Depends(require_csrf)])
def set_active(
    user_id: UUID,
    data: ActiveUpdate,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(require_permission("users.manage"))],
):
    target = db.get(User, user_id)
    if not target:
        raise HTTPException(404, "User not found")
    if not data.is_active:
        if target.id == user.id:
            raise HTTPException(409, "You cannot deactivate your own account")
        if target.role == "O&M Head" and _active_head_count(db, exclude_id=target.id) == 0:
            raise HTTPException(409, "At least one active O&M Head is required")
    before = target.is_active
    target.is_active = data.is_active
    cleared_supervisor_plants = (
        _clear_supervisor_assignments(db, target.id)
        if target.role == "Supervisor" and not data.is_active
        else []
    )
    db.add(AuditLog(
        user_id=user.id, actor_name=user.display_name,
        action="Activated user" if data.is_active else "Deactivated user",
        module="Users", entity_type="user", entity_id=str(target.id),
        before_state={"active": before, "supervisor_plant_ids": [str(pid) for pid in _supervisor_plant_ids(db, target.id)] + [str(pid) for pid in cleared_supervisor_plants]},
        after_state={"active": data.is_active, "supervisor_plant_ids": [str(pid) for pid in _supervisor_plant_ids(db, target.id)]},
        metadata_json={"target_email": target.email},
    ))
    db.commit()
    db.refresh(target)
    return out(target)


@router.patch("/{user_id}/role", dependencies=[Depends(require_csrf)])
def update_role(
    user_id: UUID,
    data: RoleUpdate,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(require_permission("users.manage"))],
):
    if data.role not in ALLOWED_ROLES:
        raise HTTPException(422, "Unsupported role")
    row = db.get(User, user_id)
    if not row:
        raise HTTPException(404, "User not found")
    assignment_ids = list(db.scalars(
        select(UserPlantAssignment.plant_id).where(UserPlantAssignment.user_id == row.id)
    ))
    if data.role == "Site Engineer" and len(assignment_ids) != 1:
        raise HTTPException(422, "A Site Engineer role requires exactly one plant assignment")
    if row.role == "O&M Head" and data.role != "O&M Head" and _active_head_count(db, exclude_id=row.id) == 0:
        raise HTTPException(409, "At least one active O&M Head is required")
    if row.id == user.id and data.role != "O&M Head":
        raise HTTPException(409, "You cannot remove your own O&M Head access")
    before = row.role
    before_supervisor_ids = [str(pid) for pid in _supervisor_plant_ids(db, row.id)]
    row.role = data.role
    if before == "Supervisor" and data.role != "Supervisor":
        _clear_supervisor_assignments(db, row.id)
    if data.role == "Supervisor":
        db.execute(delete(UserPlantAssignment).where(UserPlantAssignment.user_id == row.id))
    if data.role != "Assignee":
        # Only an Assignee can hold Preventive Maintenance or Health responsibility for a plant.
        db.execute(delete(PlantResponsibility).where(PlantResponsibility.assigned_user_id == row.id))
    # Portfolio roles see every plant, so their per-plant rows are dropped.
    if data.role in PORTFOLIO_ROLES or data.role == "Assignee":
        db.execute(delete(UserPlantAssignment).where(UserPlantAssignment.user_id == row.id))
    db.add(AuditLog(
        user_id=user.id, actor_name=user.display_name, action="Changed user role",
        module="Users", entity_type="user", entity_id=str(row.id),
        before_state={"role": before, "supervisor_plant_ids": before_supervisor_ids},
        after_state={
            "role": row.role,
            "supervisor_plant_ids": (
                before_supervisor_ids if row.role == "Supervisor" else []
            ),
        },
        metadata_json={"target_email": row.email},
    ))
    db.commit()
    db.refresh(row)
    return out(row)


@router.get("/{user_id}/plants")
def get_plant_assignments(
    user_id: UUID,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(require_permission("users.manage"))],
):
    target = db.get(User, user_id)
    if not target:
        raise HTTPException(404, "User not found")
    if target.role == "Supervisor":
        rows = db.execute(
            select(Plant).where(Plant.supervisor_user_id == user_id).order_by(Plant.site_code)
        ).scalars()
        return [
            {
                "plant_id": str(plant.id),
                "site_code": plant.site_code,
                "plant_name": plant.plant_name,
                "assignment_role": "Supervisor",
            }
            for plant in rows
        ]
    if target.role != "Site Engineer":
        return []
    rows = db.execute(
        select(UserPlantAssignment, Plant)
        .join(Plant, Plant.id == UserPlantAssignment.plant_id)
        .where(UserPlantAssignment.user_id == user_id)
        .order_by(Plant.site_code)
    ).all()
    return [
        {
            "plant_id": str(a.plant_id),
            "site_code": p.site_code,
            "plant_name": p.plant_name,
            "assignment_role": a.assignment_role,
        }
        for a, p in rows
    ]


@router.put("/{user_id}/plants", dependencies=[Depends(require_csrf)])
def replace_plant_assignments(
    user_id: UUID,
    data: PlantAssignmentsUpdate,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(require_permission("users.manage"))],
):
    target_user = db.get(User, user_id)
    if not target_user:
        raise HTTPException(404, "User not found")
    unique_ids = list(dict.fromkeys(data.plant_ids))
    if target_user.role != "Site Engineer" and unique_ids:
        raise HTTPException(422, "Plant assignments are only applicable to Site Engineers")
    if target_user and target_user.role == "Site Engineer" and len(unique_ids) != 1:
        raise HTTPException(422, "Site Engineer must be assigned to exactly one plant")
    before_ids = list(db.scalars(
        select(UserPlantAssignment.plant_id).where(UserPlantAssignment.user_id == user_id)
    ))
    if unique_ids:
        valid = set(db.scalars(select(Plant.id).where(Plant.id.in_(unique_ids))))
        missing = [str(x) for x in unique_ids if x not in valid]
        if missing:
            raise HTTPException(422, detail={"message": "Unknown plant assignment", "plant_ids": missing})
    db.execute(delete(UserPlantAssignment).where(UserPlantAssignment.user_id == user_id))
    for plant_id in unique_ids:
        db.add(
            UserPlantAssignment(
                user_id=user_id,
                plant_id=plant_id,
                assignment_role=data.assignment_role,
            )
        )
    db.add(AuditLog(
        user_id=user.id, actor_name=user.display_name, action="Changed plant assignment",
        module="Users", entity_type="user", entity_id=str(user_id),
        before_state={"plant_ids": [str(x) for x in before_ids]},
        after_state={"plant_ids": [str(x) for x in unique_ids]},
        metadata_json={"assignment_role": data.assignment_role},
    ))
    db.commit()
    return {"ok": True, "assigned": len(unique_ids)}
