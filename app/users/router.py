from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.orm import Session

from app.core.database import Base, get_db
from app.core.models import (AuditLog, Plant, PlantRelocationRequest, PlantResponsibility, User,
                             UserPlantAssignment, WashingConfig)
from app.core.security import (can_view_security_contacts, get_current_user, require_csrf,
                              require_permission)
from app.plants.service import PlantService, entry_user_id, site_engineer_rows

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
    if role == "Site Engineer" and not plant_ids:
        raise HTTPException(422, "A Site Engineer must be assigned to at least one plant")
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
        .order_by(User.display_name, Plant.site_code)
    ))
    engineers_by_plant: dict[UUID, list[dict[str, str]]] = {}
    engineer_plants_by_user: dict[UUID, list[str]] = {}
    for plant_id, user_id, name, site_code, is_active in engineer_assignments:
        engineers_by_plant.setdefault(plant_id, []).append(
            {"id": str(user_id), "name": name, "active": is_active}
        )
        engineer_plants_by_user.setdefault(user_id, []).append(site_code)
    active_supervisor_ids = {str(user_id) for user_id, _ in supervisors}

    # The register rows themselves, so the panel can show each engineer's mobile number beside
    # their chip, mark which rows carry an account link, and count the ones that do not. Read
    # from the same JSON the register page writes -- there is no second copy of it.
    #
    # Mobile numbers are role-gated the same way the register is (``can_view_security_contacts``).
    # Every role that can reach this endpoint happens to be allowed them today, but the check is
    # made here rather than assumed, so a future role with ``plants.assign`` cannot acquire the
    # numbers by accident.
    show_contact_details = can_view_security_contacts(user)
    register_by_plant: dict[UUID, list[dict]] = {}
    register_by_user: dict[str, dict] = {}
    unlinked_register_rows = 0
    for plant in plants:
        rows = []
        for index, person in enumerate(site_engineer_rows(plant.custom_fields)):
            if not isinstance(person, dict):
                continue
            linked = entry_user_id(person)
            if linked is None:
                unlinked_register_rows += 1
            entry = {
                "index": index,
                "name": str(person.get("name") or ""),
                "mobile_no": str(person.get("mobile_no") or "") if show_contact_details else "",
                "shift": person.get("shift") or "day",
                "reporting_manager": str(person.get("reporting_manager") or ""),
                "user_id": linked,
            }
            rows.append(entry)
            if linked and linked not in register_by_user:
                register_by_user[linked] = dict(entry, site_code=plant.site_code)
        register_by_plant[plant.id] = rows

    pending_requests = int(db.scalar(
        select(func.count()).select_from(PlantRelocationRequest)
        .where(PlantRelocationRequest.status == "pending")
    ) or 0)

    engineer_accounts = list(db.scalars(
        select(User).where(User.role == "Site Engineer").order_by(User.display_name)
    ))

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
                "register": register_by_plant.get(plant.id, []),
            }
            for plant in plants
        ],
        "supervisors": [{"id": str(user_id), "name": name} for user_id, name in supervisors],
        "site_engineers": [
            {
                "id": str(user_id),
                "name": name,
                "plant_code": (engineer_plants_by_user.get(user_id) or [None])[0],
                "plant_codes": engineer_plants_by_user.get(user_id, []),
            }
            for user_id, name in engineers
        ],
        # Every Site Engineer ACCOUNT, active or not, with what the register says about them.
        # The "By engineer" view and the coverage strip are about accounts, not about who happens
        # to be assigned somewhere, so a disabled account and an account with no plants both have
        # to be visible here.
        "engineer_accounts": [
            {
                "id": str(row.id),
                "name": row.display_name,
                "email": row.email or "",
                "active": row.is_active,
                "invited": (row.external_subject or "").startswith("invite:"),
                "plant_codes": engineer_plants_by_user.get(row.id, []),
                "plant_count": len(engineer_plants_by_user.get(row.id, [])),
                "register": register_by_user.get(str(row.id)),
            }
            for row in engineer_accounts
        ],
        "coverage": {
            "plants_without_engineer": sum(
                1 for plant in plants if not engineers_by_plant.get(plant.id)
            ),
            "engineers_without_plant": sum(
                1 for row in engineer_accounts
                if row.is_active and not engineer_plants_by_user.get(row.id)
            ),
            "unlinked_register_rows": unlinked_register_rows,
            "pending_requests": pending_requests,
        },
    }


# Who may read the Site Engineer account list for the register's "Link to account" picker and the
# assignment picker. Deliberately NOT `plants.assign`: that permission belongs to the O&M Head and
# Administration, while the register is edited by the O&M Head and Assignees (see
# SECURITY_MOVE_ROLES in app/plants/router.py). The union of both sets is what needs the list.
ENGINEER_DIRECTORY_ROLES = {"O&M Head", "Assignee", "Administration"}


@router.get("/site-engineers")
def list_site_engineer_accounts(
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_current_user)],
):
    """Every Site Engineer account with how many plants it already covers.

    Feeds two searchable pickers: "Link to account" on the register, and "+ Assign engineer" in
    Settings. The plant count is there so an O&M Head can see who is already stretched across
    five sites before handing them a sixth -- a 90-row dropdown of bare names cannot show that.

    Names, e-mail addresses and plant codes only. No mobile numbers: those live on the register,
    which is redacted by role, and this endpoint is read by roles that may not see them.
    """
    if user.role not in ENGINEER_DIRECTORY_ROLES:
        raise HTTPException(403, "Only the O&M Head, an Assignee or Administration can read the "
                                 "Site Engineer account list")
    assignments = db.execute(
        select(UserPlantAssignment.user_id, Plant.site_code)
        .join(Plant, Plant.id == UserPlantAssignment.plant_id)
        .order_by(Plant.site_code)
    ).all()
    codes_by_user: dict[UUID, list[str]] = {}
    for engineer_id, site_code in assignments:
        codes_by_user.setdefault(engineer_id, []).append(site_code)
    return [
        {
            "id": str(row.id),
            "name": row.display_name,
            "email": row.email or "",
            "active": row.is_active,
            "invited": (row.external_subject or "").startswith("invite:"),
            "plant_codes": codes_by_user.get(row.id, []),
            "plant_count": len(codes_by_user.get(row.id, [])),
        }
        for row in db.scalars(
            select(User).where(User.role == "Site Engineer").order_by(User.display_name)
        )
    ]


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

    plant = db.scalar(select(Plant).where(Plant.id == plant_id).with_for_update())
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
    current_engineer_ids = set(before_engineer_ids)

    for row in current_rows:
        if row.user_id not in wanted_engineers:
            db.delete(row)

    for engineer_id in wanted_engineers:
        if engineer_id not in current_engineer_ids:
            db.add(UserPlantAssignment(
                user_id=engineer_id, plant_id=plant_id, assignment_role="Site Engineer"
            ))

    plant.supervisor_user_id = data.supervisor_user_id
    after_engineer_ids = set(wanted_engineers)

    # Every engineer this call leaves on, adds to, or removes from THIS plant has their register
    # entries reconciled against their whole post-change plant set. Until now this endpoint wrote
    # the assignment rows and never touched the register at all -- the widest of the three gaps,
    # and the reason the O&M team maintained the register by hand. The assignment rows above are
    # flushed first so sync_engineer_register reads the post-change access, and this all stays
    # inside the SINGLE existing transaction with the audit log below: no second commit.
    #
    # This is the UNION, not the symmetric difference. Reconciling only the engineers whose access
    # changed looks like the economical choice and is wrong: the "Fix register" control re-saves a
    # plant's team UNCHANGED precisely because access and the register disagree, so the set that
    # changed is empty and the sync it exists to trigger never ran. An engineer who already agrees
    # costs one no-op pass -- steps 1-4 of the reconciler all find nothing to do.
    touched_engineer_ids = set(before_engineer_ids) | after_engineer_ids
    register_changes: dict[str, dict] = {}
    if touched_engineer_ids:
        db.flush()
        service = PlantService(db)
        for engineer_id in sorted(touched_engineer_ids, key=str):
            engineer = people_by_id.get(engineer_id) or db.get(User, engineer_id)
            if engineer is None or not engineer.display_name:
                continue
            if engineer.role != "Site Engineer":
                continue
            target_plant_ids = set(db.scalars(
                select(UserPlantAssignment.plant_id)
                .where(UserPlantAssignment.user_id == engineer_id)
            ))
            changes = service.sync_engineer_register(
                engineer_id, engineer.display_name,
                target_plant_ids=target_plant_ids, reason="plant_team_edit",
            )
            if changes["added"] or changes["moved"] or changes["removed"]:
                register_changes[str(engineer_id)] = {
                    "name": engineer.display_name,
                    "summary": service.register_entry_summary(changes),
                    **changes,
                }

    if (
        before_supervisor_id != data.supervisor_user_id
        or set(before_engineer_ids) != after_engineer_ids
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
            metadata_json={"register_changes": register_changes},
        ))
    db.commit()
    return {
        "plant_id": str(plant.id),
        "supervisor_user_id": str(plant.supervisor_user_id) if plant.supervisor_user_id else None,
        "site_engineer_ids": [str(engineer_id) for engineer_id in wanted_engineers],
        "register_changes": list(register_changes.values()),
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

    before_plant_ids = list(db.scalars(
        select(UserPlantAssignment.plant_id).where(UserPlantAssignment.user_id == user_id)))
    before_ids = [str(x) for x in before_plant_ids]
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
    # ── Keep the register in step with this access edit ──────────────────────────────────────
    #
    # This used to run ONLY when the role stayed Site Engineer -> Site Engineer, which left three
    # of the four ways this endpoint can change the register unhandled. All four are covered now:
    #
    #   * plants added or removed, role still Site Engineer -> list them at exactly those plants
    #   * role changed TO Site Engineer                     -> list them at their assigned plants
    #   * role changed AWAY from Site Engineer              -> remove every register entry
    #   * is_active flipped to false                        -> remove every register entry
    #
    # The last two are leavers: the entries removed are kept VERBATIM in this request's audit
    # entry (before_state.register_entries_removed), so POST /api/users/{id}/register-entries/
    # restore can put them back if the disable was a mistake. No separate commit -- this is the
    # same transaction as the assignment rewrite and the audit log.
    register_changes: dict[str, list[dict]] = {"added": [], "moved": [], "removed": []}
    was_engineer = before["role"] == "Site Engineer"
    is_engineer = data.role == "Site Engineer" and new_active
    if target.display_name and (was_engineer or is_engineer):
        register_target_ids = set(unique_ids) if is_engineer else set()
        if is_engineer or was_engineer:
            register_changes = PlantService(db).sync_engineer_register(
                target.id, target.display_name,
                target_plant_ids=register_target_ids,
                reason=(
                    "access_edit" if is_engineer and was_engineer
                    else "access_edit" if is_engineer
                    else "deactivated" if not new_active
                    else "role_change"
                ),
            )
    before["register_entries_removed"] = register_changes["removed"]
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
        before_state=before, after_state=after,
        metadata_json={"target_email": target.email, "register_changes": register_changes},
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
    # What the register did, so Settings can say "Removed Ajay Singh from the register at ALN01,
    # ALN02, ALN03." with an Undo, instead of a silent change nobody can see or reverse.
    item["register_changes"] = register_changes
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
    # A disabled Site Engineer is a leaver: they stop being the person to ring for a plant the
    # moment their login goes, so their register entries come off every plant. The entries are
    # kept verbatim in before_state so the restore endpoint can put them back; the account's
    # user_plant_assignments rows are deliberately NOT deleted, so re-enabling restores access
    # exactly as it was and the register can be restored to match.
    register_changes: dict[str, list[dict]] = {"added": [], "moved": [], "removed": []}
    if target.role == "Site Engineer" and not data.is_active and target.display_name:
        register_changes = PlantService(db).sync_engineer_register(
            target.id, target.display_name, target_plant_ids=set(), reason="deactivated",
        )
    db.add(AuditLog(
        user_id=user.id, actor_name=user.display_name,
        action="Activated user" if data.is_active else "Deactivated user",
        module="Users", entity_type="user", entity_id=str(target.id),
        before_state={"active": before, "supervisor_plant_ids": [str(pid) for pid in _supervisor_plant_ids(db, target.id)] + [str(pid) for pid in cleared_supervisor_plants], "register_entries_removed": register_changes["removed"]},
        after_state={"active": data.is_active, "supervisor_plant_ids": [str(pid) for pid in _supervisor_plant_ids(db, target.id)]},
        metadata_json={"target_email": target.email, "register_changes": register_changes},
    ))
    db.commit()
    db.refresh(target)
    result = out(target)
    result["register_changes"] = register_changes
    return result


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
    if data.role == "Site Engineer" and not assignment_ids:
        raise HTTPException(422, "A Site Engineer role requires at least one plant assignment")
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
    # A role changed away from Site Engineer, or onto it, moves the register with it -- the same
    # four cases update_access covers, because this endpoint can change the same fact.
    register_changes: dict[str, list[dict]] = {"added": [], "moved": [], "removed": []}
    if row.display_name and (before == "Site Engineer" or data.role == "Site Engineer"):
        db.flush()
        register_changes = PlantService(db).sync_engineer_register(
            row.id, row.display_name,
            target_plant_ids=(
                set(db.scalars(select(UserPlantAssignment.plant_id)
                               .where(UserPlantAssignment.user_id == row.id)))
                if data.role == "Site Engineer" and row.is_active else set()
            ),
            reason="role_change",
        )
    db.add(AuditLog(
        user_id=user.id, actor_name=user.display_name, action="Changed user role",
        module="Users", entity_type="user", entity_id=str(row.id),
        before_state={"role": before, "supervisor_plant_ids": before_supervisor_ids,
                      "register_entries_removed": register_changes["removed"]},
        after_state={
            "role": row.role,
            "supervisor_plant_ids": (
                before_supervisor_ids if row.role == "Supervisor" else []
            ),
        },
        metadata_json={"target_email": row.email, "register_changes": register_changes},
    ))
    db.commit()
    db.refresh(row)
    result = out(row)
    result["register_changes"] = register_changes
    return result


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
    if target_user.role == "Site Engineer" and not unique_ids:
        raise HTTPException(422, "A Site Engineer must be assigned to at least one plant")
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


# ── Leavers: undoing a register removal ─────────────────────────────────────────────────────

REGISTER_REMOVAL_ACTIONS = ("Changed user access", "Deactivated user", "Changed user role")


@router.post("/{user_id}/register-entries/restore", dependencies=[Depends(require_csrf)])
def restore_register_entries(
    user_id: UUID,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(require_permission("users.manage"))],
):
    """Put back the register entries the most recent disable / role change took off.

    Disabling a Site Engineer, or moving them off the role, removes them from every plant's
    register at once. That is right far more often than not, but it is also the one change here
    that is tedious to undo by hand -- three plants means three edits, with the mobile number and
    reporting manager retyped from memory. So the removal writes the entries VERBATIM into its
    audit row's ``before_state.register_entries_removed``, and this reads the most recent one
    back.

    It refuses rather than guesses when the state has moved on, because a stale restore would
    write a person onto a plant they are no longer at:

    * no removal recorded for this account;
    * a plant in the record no longer exists;
    * the account is already listed at that plant (restoring would duplicate them);
    * another register change has happened for this account since the removal.

    Entries are restored exactly as they were stored, ``user_id`` included, merged into each
    plant's ``custom_fields`` so nothing else on the plant is touched. One transaction, one
    commit, plus an audit row of its own.
    """
    target = db.get(User, user_id)
    if not target:
        raise HTTPException(404, "User not found")

    recent = list(db.scalars(
        select(AuditLog)
        .where(
            AuditLog.entity_type == "user",
            AuditLog.entity_id == str(user_id),
            AuditLog.action.in_(REGISTER_REMOVAL_ACTIONS),
        )
        .order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
        .limit(20)
    ))
    removal = next(
        (row for row in recent if (row.before_state or {}).get("register_entries_removed")), None
    )
    if removal is None:
        raise HTTPException(
            404,
            "No register removal to undo for this account. Nothing was changed.",
        )

    records = removal.before_state["register_entries_removed"]
    plant_ids = []
    for record in records:
        try:
            plant_ids.append(UUID(str(record.get("plant_id"))))
        except (ValueError, TypeError) as exc:
            raise HTTPException(409, "That removal record is unreadable; restore it by hand.") from exc
    plants = {
        plant.id: plant
        for plant in db.scalars(
            select(Plant).where(Plant.id.in_(plant_ids)).order_by(Plant.id).with_for_update()
        )
    }
    missing = [str(pid) for pid in plant_ids if pid not in plants]
    if missing:
        raise HTTPException(
            409,
            detail={
                "message": "A plant in that removal no longer exists, so it cannot be restored. "
                           "Nothing was changed.",
                "plant_ids": missing,
            },
        )

    from app.plants.service import site_engineer_rows

    # Check everything BEFORE writing anything, so a refusal leaves the register untouched rather
    # than half restored.
    #
    # The staleness test is "is this account listed ANYWHERE now?", not "has a later audit row
    # appeared?". A removal takes the account off every plant, so any current listing means
    # something has happened since and the record no longer describes the register. Deciding that
    # from audit timestamps would be wrong: audit rows carry a database-side ``now()``, which on
    # SQLite has one-second resolution, so several changes in one test -- or one busy second in
    # production -- are indistinguishable by time.
    service = PlantService(db)
    listed_now = service._engineer_register_locations(user_id, target.display_name)
    if listed_now:
        recorded_plant_ids = set(plant_ids)
        clash = sorted(
            (db.get(Plant, plant_id).site_code for plant_id in listed_now),
            key=str,
        )
        if recorded_plant_ids & set(listed_now):
            raise HTTPException(
                409,
                f"{target.display_name or 'This person'} is already listed on "
                f"{', '.join(clash)}'s register, so restoring would list them twice. "
                "Nothing was changed.",
            )
        raise HTTPException(
            409,
            f"{target.display_name or 'This person'} has been listed at {', '.join(clash)} since "
            "that removal, so the register has changed since that removal and restoring would "
            "overwrite the newer state. Add the entries from the register instead.",
        )

    restored = []
    for record in records:
        plant = plants[UUID(str(record["plant_id"]))]
        people = [dict(person) if isinstance(person, dict) else person
                  for person in site_engineer_rows(plant.custom_fields)]
        people.append(dict(record["entry"]))
        # The one merge-safe writer: every other custom_fields key on the plant survives.
        service._write_site_engineers(plant, people)
        db.add(plant)
        restored.append({"plant_id": str(plant.id), "site_code": plant.site_code})

    db.add(AuditLog(
        user_id=user.id, actor_name=user.display_name,
        action="Restored register entries", module="Users",
        entity_type="user", entity_id=str(target.id),
        before_state={"restored_from_audit_id": str(removal.id)},
        after_state={"register_entries_restored": restored},
        metadata_json={"target_email": target.email},
    ))
    db.commit()
    return {
        "restored": restored,
        "site_codes": [row["site_code"] for row in restored],
        "message": (
            f"{target.display_name or 'They'} are back on the register at "
            + ", ".join(row["site_code"] for row in restored) + "."
        ),
    }


# ── Removing an account outright ─────────────────────────────────────────────────────────────

# Every table that records WHO did something keeps the account id on an ``ON DELETE SET NULL``
# column, so deleting a user would silently blank the authorship on their work rather than fail.
# That is why removal is only offered for an account with nothing recorded against it -- the
# accidentally created login this exists for. The set is read from the mapped metadata instead
# of being typed out, so a new table with a ``created_by`` is covered the day it is added and
# can never be forgotten here.
#
# The CASCADE columns are deliberately NOT traces: user_plant_assignments, notifications,
# notification_preferences, equipment_responsibilities, offline_queue and invite_import_receipts
# belong to the account itself and are meant to go with it. The one exception is
# plant_relocation_requests.user_id, which cascades but holds a request someone raised about a
# plant, so it is counted as work below.
TRACE_LABELS: dict[str, str] = {
    "audit_logs": "audit history entries",
    "plants": "plant records created",
    "site_photos": "photos uploaded",
    "plant_relocation_requests": "plant relocation requests",
    "issues": "site issues",
    "issue_history": "site issue updates",
    "issue_steps": "site issue steps",
    "issue_etc_changes": "site issue date changes",
    "requirement_tickets": "requirement tickets",
    "handovers": "handovers",
    "om_tasks": "scheduled maintenance tasks",
    "pm_followups": "preventive maintenance follow-ups",
    "pm_due_changes": "preventive maintenance date changes",
    "plant_responsibilities": "plant responsibilities",
    "washing_config": "module cleaning assignments",
    "washing_daily_reports": "module cleaning day reports",
    "inventory_movements": "stock movements approved",
    "inventory_transactions": "stock operations",
    "inventory_catalogue": "catalogue items created",
    "material_requests": "material requests",
    "app_settings": "portal settings changed",
    "work_categories": "work categories created",
    "pm_templates": "preventive maintenance templates",
    "pm_scope_config": "preventive maintenance scope settings",
    "pm_unit_config": "preventive maintenance unit settings",
    "pm_cycle_plans": "preventive maintenance cycle plans",
    "movable_assets": "movable assets",
    "movable_asset_edits": "movable asset edits",
    "bom_items": "BOM lines",
    "plant_requirement_quantities": "plant item quantities",
    "requirement_quantity_changes": "item quantity history",
}


def _trace_columns() -> dict[str, list]:
    """Per table, the columns that would be blanked -- or whose row speaks for the person."""
    found: dict[str, list] = {}
    for table in Base.metadata.sorted_tables:
        for column in table.columns:
            for fk in column.foreign_keys:
                if fk.column.table.name != "users":
                    continue
                keep = fk.ondelete == "SET NULL" or (
                    table.name == "plant_relocation_requests" and column.name == "user_id"
                )
                if keep:
                    found.setdefault(table.name, []).append(column)
    return found


def _owned_columns() -> list[object]:
    """Columns on rows that belong to the account and are meant to go with it."""
    return [
        column
        for table in Base.metadata.sorted_tables
        for column in table.columns
        for fk in column.foreign_keys
        if fk.column.table.name == "users" and fk.ondelete == "CASCADE"
    ]


def _removal_traces(db: Session, user_id: UUID) -> list[dict]:
    """What the portal still has in this account's name, biggest holding first.

    One ``count(*)`` per TABLE rather than per column, over an ``OR`` of that table's user
    columns, so an issue someone both raised and was assigned counts once and the number on
    screen is the number of records. Most of these columns carry no index of their own, so this
    is a short burst of small scans; it runs only when the dialog is opened or a delete is
    attempted, never on a listing.
    """
    counts: dict[str, int] = {}
    for table_name, columns in _trace_columns().items():
        total = int(db.scalar(
            select(func.count())
            .select_from(columns[0].table)
            .where(or_(*[column == user_id for column in columns]))
        ) or 0)
        if total:
            counts[table_name] = total
    return [
        {"table": name, "label": TRACE_LABELS.get(name, name.replace("_", " ")), "count": counts[name]}
        for name in sorted(counts, key=lambda n: (-counts[n], n))
    ]


def _register_plants(db: Session, user_id: UUID) -> list[dict]:
    """Plants whose Site Engineer register still lists this account."""
    rows = []
    for plant in db.scalars(select(Plant).order_by(Plant.site_code)):
        for entry in site_engineer_rows(plant.custom_fields):
            if entry_user_id(entry) == str(user_id):
                rows.append({"plant_id": str(plant.id), "site_code": plant.site_code})
                break
    return rows


def _removal_blocker(db: Session, target: User, actor: User) -> str:
    """Why this account may not be deleted at all, or "" when it may."""
    if target.id == actor.id:
        return "You cannot remove your own account."
    if target.role == "O&M Head" and _active_head_count(db, exclude_id=target.id) == 0:
        return "At least one active O&M Head is required, so this account cannot be removed."
    return ""


class RemovalConfirm(BaseModel):
    """The third gate: the operator retypes the account's own name and email to proceed."""
    confirm_name: str = Field(max_length=255)
    confirm_email: str = Field(max_length=240)
    understood: bool = False


def _same(typed: str, stored: str | None) -> bool:
    return typed.strip().casefold() == (stored or "").strip().casefold()


@router.get("/{user_id}/removal-check")
def removal_check(
    user_id: UUID,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(require_permission("users.purge"))],
):
    """Stage one and two of the removal: who this is, and what removing them would mean.

    Read-only, and deliberately separate from the delete itself so the operator is shown the
    real state of the account before they are asked to confirm anything about it.
    """
    target = db.get(User, user_id)
    if not target:
        raise HTTPException(404, "User not found")
    traces = _removal_traces(db, target.id)
    blocker = _removal_blocker(db, target, user)
    return {
        "user": out(target),
        "traces": traces,
        "register_plants": _register_plants(db, target.id),
        "blocked_reason": blocker or (
            "This account has recorded work in the portal, so it cannot be deleted. "
            "Disable the login instead -- that takes their access away and keeps the history."
            if traces else ""
        ),
        "can_remove": not blocker and not traces,
    }


@router.delete("/{user_id}", dependencies=[Depends(require_csrf)])
def remove_user(
    user_id: UUID,
    data: RemovalConfirm,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(require_permission("users.purge"))],
):
    """Delete an accidentally created account: the row itself, not a flag on it.

    Three gates, each checked here and not only in the page, because the page is only the part
    an operator can see:

    1. who may do it at all -- ``users.purge``, held by the O&M Head alone, and never on their
       own account or the last active head;
    2. whether this account may go -- nothing of theirs is recorded anywhere in the portal. An
       account that has filed, approved or edited anything is refused with the list of what it
       holds, because deleting it would blank that authorship instead of removing a mistake;
    3. that the operator means this account -- the name and email are retyped and matched, and
       the consequences acknowledged.

    What goes with the row is what the foreign keys say belongs to the account: its plant
    assignments, notifications, notification preferences, equipment responsibility rows, queued
    offline items and invite receipts. Those are deleted here explicitly rather than left to
    ``ON DELETE CASCADE``, so the outcome does not depend on how a given database is configured.
    Their listing on a plant's Site Engineer register goes too, in the same transaction, because
    that lives in the plant's JSON and no foreign key would reach it.

    The audit row is written by the O&M Head who did it and survives the delete, so the portal
    keeps a record that the account existed and was removed, with the name and email on it.
    """
    target = db.get(User, user_id)
    if not target:
        raise HTTPException(404, "User not found")

    blocker = _removal_blocker(db, target, user)
    if blocker:
        raise HTTPException(409, blocker)

    traces = _removal_traces(db, target.id)
    if traces:
        raise HTTPException(409, detail={
            "message": "This account has recorded work in the portal, so it cannot be deleted. "
                       "Disable the login instead -- that takes their access away and keeps the "
                       "history. Nothing was changed.",
            "traces": traces,
        })

    if not data.understood:
        raise HTTPException(422, "Confirm that you understand this cannot be undone.")
    if not _same(data.confirm_name, target.display_name) or not _same(data.confirm_email, target.email):
        raise HTTPException(
            422,
            "The name and email you typed do not match this account. Nothing was changed.",
        )

    # Every read first, then every write: the register is read before anything is deleted so
    # the audit row below can name the plants this account was listed at.
    register = _register_plants(db, target.id)

    # The account's own rows are cleared here rather than left to the database, so the result
    # is the same whatever the deployment's foreign keys are set to do.
    for column in _owned_columns():
        db.execute(delete(column.table).where(column == target.id))

    if register and target.display_name:
        PlantService(db).sync_engineer_register(
            target.id, target.display_name, target_plant_ids=set(), reason="account_removed",
        )

    removed = {
        "name": target.display_name, "email": target.email, "role": target.role,
        "active": target.is_active, "provider": target.auth_provider,
        "register_plants": [row["site_code"] for row in register],
    }
    db.add(AuditLog(
        user_id=user.id, actor_name=user.display_name, action="Removed user account",
        module="Users", entity_type="user", entity_id=str(target.id),
        before_state=removed, after_state={"deleted": True},
        metadata_json={"target_email": target.email, "target_name": target.display_name},
    ))
    db.flush()
    db.delete(target)
    db.commit()
    return {
        "removed": removed,
        "message": (target.display_name or target.email or "That account")
                   + " has been removed from the portal and the database.",
    }
