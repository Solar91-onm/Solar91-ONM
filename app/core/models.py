from __future__ import annotations

import uuid
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import Boolean, CheckConstraint, Date, DateTime, Float, ForeignKey, Index, Integer, JSON, Numeric, SmallInteger, String, Text, UniqueConstraint, func, text
from sqlalchemy.orm import Mapped, mapped_column, validates

from app.core.database import Base
from app.plants.codes import normalize_site_code


def uuid_pk() -> Mapped[uuid.UUID]:
    return mapped_column(primary_key=True, default=uuid.uuid4)


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class User(Base, TimestampMixin):
    __tablename__ = "users"
    id: Mapped[uuid.UUID] = uuid_pk()
    auth_provider: Mapped[str] = mapped_column(String(80), nullable=False)
    external_subject: Mapped[str] = mapped_column(String(255), nullable=False)
    email: Mapped[str | None] = mapped_column(String(320))
    display_name: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(String(80), default="Viewer")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    metadata_json: Mapped[dict[str, Any]] = mapped_column("metadata", JSON, default=dict)
    __table_args__ = (UniqueConstraint("auth_provider", "external_subject"),)



class Plant(Base, TimestampMixin):
    __tablename__ = "plants"
    id: Mapped[uuid.UUID] = uuid_pk()
    site_code: Mapped[str] = mapped_column(String(80), unique=True, nullable=False)
    plant_name: Mapped[str] = mapped_column(String(255), nullable=False)
    project_company: Mapped[str | None] = mapped_column(String(255))
    district: Mapped[str | None] = mapped_column(String(120))
    discom: Mapped[str | None] = mapped_column(String(120))
    address: Mapped[str | None] = mapped_column(Text)
    location: Mapped[str | None] = mapped_column(String(255))
    latitude: Mapped[float | None] = mapped_column(Numeric(10, 7))
    longitude: Mapped[float | None] = mapped_column(Numeric(10, 7))
    dc_capacity_kw: Mapped[float | None] = mapped_column(Numeric(14, 3))
    ac_capacity_kw: Mapped[float | None] = mapped_column(Numeric(14, 3))
    commissioned_on: Mapped[date | None] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(60), default="active")
    assigned_engineer: Mapped[str | None] = mapped_column(String(255))
    supervisor: Mapped[str | None] = mapped_column(String(160), nullable=True)
    supervisor_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    source: Mapped[str] = mapped_column(String(60), default="database")
    # Which SolarSmart site this plant's daily generation comes from, or NULL for "not mapped".
    # Nothing links a Solar91 plant to a SolarSmart site in either system, so this is review-and-
    # apply data, not a derived value: scripts/propose_generation_mapping.py prints a proposal and
    # a person applies it. Deliberately a typed column rather than a key in custom_fields, which
    # the plant editor and the import API write freely (app/imports/schemas.py) — an accidental
    # edit there would show one plant's generation under another plant's name. The partial unique
    # index in migration 066 also stops two plants claiming the same site.
    solarsmart_site_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    # Free-form plant JSON. ``security_contacts`` inside it is the Site Engineer & Security
    # register: ``{"site_engineers": [{name, mobile_no, shift, reporting_manager, user_id?}],
    # "guards": [{name, mobile_no, shift}]}``. ``user_id`` is the OPTIONAL link from a register
    # entry to the Site Engineer account it describes (migration 073); an entry without one is a
    # valid free-text row for someone with no login. Guards are never linked -- they hold no
    # account -- and a ``user_id`` on a guard is rejected. Shape is enforced by the one validator
    # in app/plants/custom_fields.py; who may READ it is enforced by visible_custom_fields.
    custom_fields: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    legacy_payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    __table_args__ = (
        Index(
            "ix_plants_supervisor_user_id",
            "supervisor_user_id",
            postgresql_where=text("supervisor_user_id IS NOT NULL"),
        ),
        Index(
            "ux_plants_solarsmart_site_id",
            "solarsmart_site_id",
            unique=True,
            postgresql_where=text("solarsmart_site_id IS NOT NULL"),
            sqlite_where=text("solarsmart_site_id IS NOT NULL"),
        ),
    )

    @validates("site_code")
    def _canonicalize_site_code(self, _key: str, value: str) -> str:
        code = normalize_site_code(value)
        if not code:
            raise ValueError("site_code must contain at least one letter or digit")
        return code



class SitePhoto(Base):
    """Private field evidence, independent of whether it is linked to a work record."""
    __tablename__ = "site_photos"
    id: Mapped[uuid.UUID] = uuid_pk()
    plant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("plants.id", ondelete="CASCADE"), nullable=False, index=True)
    uploaded_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    uploader_name: Mapped[str] = mapped_column(String(255), nullable=False)
    category: Mapped[str] = mapped_column(String(40), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    tags: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    link_type: Mapped[str | None] = mapped_column(String(30))
    link_id: Mapped[str | None] = mapped_column(String(120))
    storage_path: Mapped[str] = mapped_column(Text, nullable=False)
    thumbnail_path: Mapped[str | None] = mapped_column(Text)
    file_name: Mapped[str] = mapped_column(String(255), nullable=False)
    content_type: Mapped[str] = mapped_column(String(80), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    thumbnail_size_bytes: Mapped[int | None] = mapped_column(Integer)
    width: Mapped[int | None] = mapped_column(Integer)
    height: Mapped[int | None] = mapped_column(Integer)
    phase: Mapped[str | None] = mapped_column(String(10))
    slot: Mapped[int | None] = mapped_column(SmallInteger)
    # Keyed to a specific PM checklist item. Populated when link_type="pm" and the photo
    # was taken from the per-checkpoint control rather than from Photo Intelligence directly.
    checklist_item_id: Mapped[str | None] = mapped_column(String(80))
    original_purged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Browser-generated id of one submission (and the photo's position in it): a retried or double-tapped
    # upload returns the photos already saved instead of storing them twice. Migration 031.
    submission_id: Mapped[uuid.UUID | None] = mapped_column()
    submission_index: Mapped[int | None] = mapped_column(Integer)
    # set in Python as well, so a new row has its time without a read-back query (and gallery cursors are exact)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), server_default=func.now(), nullable=False)
    __table_args__ = (
        Index("ix_site_photos_plant_created", "plant_id", "created_at"),
        Index("ix_site_photos_link_created", "link_type", "link_id", "created_at"),
        Index("ux_site_photos_submission", "uploaded_by", "submission_id", "submission_index", unique=True),
        Index("ux_site_photos_washing_slot", "link_type", "link_id", "phase", "slot", unique=True,
              postgresql_where=text("link_type = 'washing' AND phase IS NOT NULL"),
              sqlite_where=text("link_type = 'washing' AND phase IS NOT NULL")),
        Index("ux_site_photos_washing_draft_slot", "link_type", "link_id", "phase", "slot", unique=True,
              postgresql_where=text("link_type = 'washing_draft' AND phase IS NOT NULL"),
              sqlite_where=text("link_type = 'washing_draft' AND phase IS NOT NULL")),
        Index("ux_site_photos_pm_checkpoint_slot", "link_type", "link_id", "checklist_item_id", "phase", "slot",
              unique=True,
              postgresql_where=text("link_type = 'pm' AND checklist_item_id IS NOT NULL AND phase IS NOT NULL AND slot IS NOT NULL"),
              sqlite_where=text("link_type = 'pm' AND checklist_item_id IS NOT NULL AND phase IS NOT NULL AND slot IS NOT NULL")),
        Index("ix_site_photos_retention", "created_at",
              postgresql_where=text("original_purged_at IS NULL AND thumbnail_path IS NOT NULL"),
              sqlite_where=text("original_purged_at IS NULL AND thumbnail_path IS NOT NULL")),
    )

class UserPlantAssignment(Base):
    __tablename__ = "user_plant_assignments"
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    plant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("plants.id", ondelete="CASCADE"), primary_key=True)
    assignment_role: Mapped[str | None] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    __table_args__ = (Index("ix_user_plant_assignments_plant", "plant_id"),)  # database/migrations/036


class PlantRelocationRequest(Base, TimestampMixin):
    """A Site Engineer's self-reported plant access request, of one of two kinds.

    They name the plant they are currently on and where they want to be; an O&M Head or Assignee
    reviews it from the Site Engineer and Security page.

    ``request_kind = 'add'`` -- *"I need access to another plant too."* The original behaviour and
    still the default, so every row written before migration 073 keeps its meaning. Up to
    ``MAX_PLANTS_PER_ACCESS_REQUEST`` destinations may be named at once; each becomes its own
    independently reviewable row. Confirming ADDS a ``user_plant_assignments`` row for the TO
    plant and leaves the FROM plant's access alone -- the FROM plant is context here, not a plant
    being given up.

    ``request_kind = 'transfer'`` -- *"I've moved to a new plant."* Exactly ONE destination; more
    than one is refused at the schema level, because a person cannot be in two places at once.
    Confirming adds access at the TO plant and REMOVES access at **every** plant the requester
    currently holds, not only ``from_site_code``: somebody who has moved has left all of their
    old sites, and being left holding two of three after a transfer is how people kept access to
    plants they no longer visit. ``from_site_code`` records where they moved FROM and is still
    re-checked at confirm time -- the requester must hold it then, because their access may have
    changed while the request sat in the queue -- but it does not limit what the move withdraws.
    The engineer's register entry is carried across whole: mobile number, shift, reporting
    manager and account link together.

    Either kind reconciles the register through ``PlantService.sync_engineer_register``, so the
    register and ``user_plant_assignments`` cannot come out of a confirmation disagreeing.
    """

    __tablename__ = "plant_relocation_requests"
    id: Mapped[uuid.UUID] = uuid_pk()
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    from_site_code: Mapped[str] = mapped_column(String(80), nullable=False)
    to_site_code: Mapped[str] = mapped_column(String(80), nullable=False)
    # 'add' (default, the pre-073 meaning) or 'transfer'. See this class's docstring.
    request_kind: Mapped[str] = mapped_column(
        String(20), default="add", server_default=text("'add'"), nullable=False
    )
    note: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default="pending", nullable=False)
    decided_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decision_note: Mapped[str | None] = mapped_column(Text)
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'confirmed', 'rejected')",
            name="ck_plant_relocation_requests_status",
        ),
        CheckConstraint(
            "request_kind IN ('add', 'transfer')",
            name="ck_plant_relocation_requests_kind",
        ),
        Index("ix_plant_relocation_requests_status_created", "status", "created_at"),
    )





class Issue(Base):
    __tablename__ = "issues"
    id: Mapped[uuid.UUID] = uuid_pk()
    ticket_no: Mapped[str] = mapped_column(String(80), unique=True, nullable=False)
    plant_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("plants.id", ondelete="SET NULL"))
    # Work category the issue is raised against (see security.WORK_CATEGORIES).
    vertical: Mapped[str | None] = mapped_column(String(120))
    subcategory: Mapped[str | None] = mapped_column(String(160))
    # What the fault was found on: the physical item's serial number, who made or supplied it,
    # and how many units the fault covers. All optional; the ticket is still raised without them.
    serial_no: Mapped[str | None] = mapped_column(String(120))
    supplier_maker: Mapped[str | None] = mapped_column(String(160))
    unit_count: Mapped[int | None] = mapped_column(Integer)
    # Was the equipment still running when the ticket was raised? (migration 045)
    #   False -> breakdown: its `unit_count` units are down, and ONLY these tickets count
    #            towards the Inverter and String Health "not running" figures.
    #   True  -> a fault on equipment that is still running; it contributes zero units down.
    #   None  -> not asked (every ticket raised before the question existed). Also zero.
    equipment_running: Mapped[bool | None] = mapped_column(Boolean)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    severity: Mapped[str] = mapped_column(String(40), nullable=False)
    status: Mapped[str] = mapped_column(String(60), default="Open")
    occurred_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    etc_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    fixed_on: Mapped[date | None] = mapped_column(Date)
    closed_on: Mapped[date | None] = mapped_column(Date)
    assignee_text: Mapped[str | None] = mapped_column(String(255))
    assigned_to: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    impact: Mapped[str | None] = mapped_column(Text)
    photo_count: Mapped[int] = mapped_column(Integer, default=0)
    vendor: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    closure: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    source_task: Mapped[str | None] = mapped_column(String(100))
    reopened_from: Mapped[str | None] = mapped_column(String(100))
    reopen_count: Mapped[int] = mapped_column(Integer, default=0)
    legacy_payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deleted_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    deletion_reason: Mapped[str | None] = mapped_column(Text)

    @property
    def evidence(self) -> list[dict[str, Any]]:
        return [
            {key:value for key,value in entry.items() if key!="storage_path"}
            for entry in (self.legacy_payload or {}).get("evidence", [])
            if isinstance(entry,dict)
        ]

    @property
    def units(self) -> list[dict[str, Any]]:
        return [entry for entry in (self.legacy_payload or {}).get("units", []) if isinstance(entry, dict)]


class RequirementTicket(Base, TimestampMixin):
    __tablename__ = "requirement_tickets"
    id: Mapped[uuid.UUID] = uuid_pk()
    ticket_no: Mapped[str] = mapped_column(String(40), unique=True, nullable=False)
    plant_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("plants.id", ondelete="SET NULL"))
    site_code: Mapped[str] = mapped_column(String(80), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    demand_count: Mapped[int] = mapped_column(Integer, nullable=False)
    priority: Mapped[str] = mapped_column(String(20), default="Medium", nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="Open", nullable=False)
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    completed_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Taken off the portal by an O&M Head (migration 078). The row is kept so a removal by mistake
    # is recoverable; every read of the register filters on deleted_at being NULL.
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deleted_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    __table_args__ = (
        CheckConstraint("priority IN ('Critical', 'Medium', 'Low')", name="ck_requirement_tickets_priority"),
        CheckConstraint("status IN ('Open', 'Completed')", name="ck_requirement_tickets_status"),
        CheckConstraint("demand_count >= 1", name="ck_requirement_tickets_demand_count"),
        Index("ix_requirement_tickets_status_created", "status", "created_at"),
        Index("ix_requirement_tickets_plant_status", "plant_id", "status"),
    )


class IssueHistory(Base):
    __tablename__ = "issue_history"
    id: Mapped[uuid.UUID] = uuid_pk()
    issue_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("issues.id", ondelete="CASCADE"), nullable=False)
    action: Mapped[str] = mapped_column(String(120), nullable=False)
    status_from: Mapped[str | None] = mapped_column(String(60))
    status_to: Mapped[str | None] = mapped_column(String(60))
    note: Mapped[str | None] = mapped_column(Text)
    metadata_json: Mapped[dict[str, Any]] = mapped_column("metadata", JSON, default=dict)
    actor_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    actor_name: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    work_date: Mapped[date | None] = mapped_column(Date)
    day_status: Mapped[str | None] = mapped_column(String(80))
    next_step: Mapped[str | None] = mapped_column(Text)
    next_expected_on: Mapped[date | None] = mapped_column(Date)
    review_state: Mapped[str | None] = mapped_column(String(20))
    reviewed_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    reviewed_by_name: Mapped[str | None] = mapped_column(String(255))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    review_note: Mapped[str | None] = mapped_column(Text)
    review_on_behalf_of: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))

    __table_args__ = (
        Index("ix_issue_history_issue_work_date", "issue_id", "work_date"),
        Index("ix_issue_history_issue_review_state", "issue_id", "review_state"),
    )


class IssueStep(Base):
    __tablename__ = "issue_steps"
    id: Mapped[uuid.UUID] = uuid_pk()
    issue_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("issues.id", ondelete="CASCADE"), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    done: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    done_on: Mapped[date | None] = mapped_column(Date)
    done_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    done_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    done_by_name: Mapped[str | None] = mapped_column(String(255))
    remark: Mapped[str | None] = mapped_column(Text)
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    __table_args__ = (Index("ix_issue_steps_issue_position", "issue_id", "position"),)


class IssueETCChange(Base):
    __tablename__ = "issue_etc_changes"
    id: Mapped[uuid.UUID] = uuid_pk()
    issue_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("issues.id", ondelete="CASCADE"), nullable=False)
    old_etc: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    new_etc: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    changed_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    changed_by_name: Mapped[str] = mapped_column(String(255), nullable=False)
    changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    __table_args__ = (Index("ix_issue_etc_changes_issue_changed_at", "issue_id", "changed_at"),)


class LegacyRecordMixin(TimestampMixin):
    legacy_id: Mapped[str] = mapped_column(String(120), unique=True, nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class Handover(Base, TimestampMixin):
    __tablename__ = "handovers"
    id: Mapped[uuid.UUID] = uuid_pk()
    legacy_id: Mapped[str] = mapped_column(String(120), unique=True, nullable=False)
    handover_no: Mapped[str | None] = mapped_column(String(120), unique=True)
    plant_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("plants.id", ondelete="SET NULL"))
    project_name: Mapped[str] = mapped_column(String(255), nullable=False)
    location: Mapped[str | None] = mapped_column(String(255))
    project_type: Mapped[str | None] = mapped_column(String(120))
    capacity_mw: Mapped[float | None] = mapped_column(Numeric(14,3))
    dc_capacity: Mapped[str | None] = mapped_column(String(120))
    gps: Mapped[str | None] = mapped_column(String(255))
    asset_layout: Mapped[str | None] = mapped_column(Text)
    commissioned_text: Mapped[str | None] = mapped_column(String(120))
    epc: Mapped[str | None] = mapped_column(String(255))
    client: Mapped[str | None] = mapped_column(String(255))
    status: Mapped[str] = mapped_column(String(80), nullable=False)
    approval: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    certificate: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    log: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    legacy_payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class HandoverItem(Base):
    __tablename__ = "handover_items"
    id: Mapped[uuid.UUID] = uuid_pk()
    handover_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("handovers.id", ondelete="CASCADE"), nullable=False)
    legacy_id: Mapped[str] = mapped_column(String(120), nullable=False)
    category: Mapped[str | None] = mapped_column(String(120))
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    mandatory: Mapped[bool] = mapped_column(Boolean, default=False)
    assignee_text: Mapped[str | None] = mapped_column(String(255))
    due_on: Mapped[date | None] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(80), nullable=False)
    evidence: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    instructions: Mapped[str | None] = mapped_column(Text)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    __table_args__ = (UniqueConstraint("handover_id", "legacy_id"),)


class OMTask(Base, TimestampMixin):
    __tablename__ = "om_tasks"
    id: Mapped[uuid.UUID] = uuid_pk()
    work_order_no: Mapped[str] = mapped_column(String(120), unique=True, nullable=False)
    plant_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("plants.id", ondelete="SET NULL"))
    task_name: Mapped[str] = mapped_column(String(255), nullable=False)
    task_type: Mapped[str | None] = mapped_column(String(180))
    frequency: Mapped[str | None] = mapped_column(String(80))
    due_on: Mapped[date | None] = mapped_column(Date)
    assignee_text: Mapped[str | None] = mapped_column(String(255))
    assignee_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True)
    status: Mapped[str] = mapped_column(String(80), nullable=False)
    sop: Mapped[str | None] = mapped_column(Text)
    safety: Mapped[str | None] = mapped_column(Text)
    tools: Mapped[str | None] = mapped_column(Text)
    duration: Mapped[str | None] = mapped_column(String(120))
    completion: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    actual_completed_on: Mapped[date | None] = mapped_column(Date)
    delay_days: Mapped[int | None] = mapped_column(Integer)
    problem_found: Mapped[bool] = mapped_column(Boolean, default=False)
    recurrence_parent_no: Mapped[str | None] = mapped_column(String(120))
    linked_issue: Mapped[str | None] = mapped_column(String(120))
    problem: Mapped[str | None] = mapped_column(String(255))
    problem_source: Mapped[str | None] = mapped_column(String(120))
    evidence: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    log: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    legacy_payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    # Unit-level PM scheduling (migration 016). All nullable: tasks created before it keep working unchanged.
    unit_no: Mapped[int | None] = mapped_column(Integer)            # 1..N within the work category at this plant
    total_units: Mapped[int | None] = mapped_column(Integer)        # units in this PM cycle
    cycle_id: Mapped[str | None] = mapped_column(String(60), index=True)   # groups the units of one cycle ("ab12cd34", next period "ab12cd34.1")
    cycle_day: Mapped[int | None] = mapped_column(Integer)          # day-in-cycle the unit is planned for
    planned_due_on: Mapped[date | None] = mapped_column(Date)       # original plan; due_on moves when a missed unit is rolled
    missed_days: Mapped[int] = mapped_column(Integer, default=0)    # days overdue when last rolled (kept for reporting)
    rolled_count: Mapped[int] = mapped_column(Integer, default=0)   # how many times the unit was rolled forward
    quantity: Mapped[int | None] = mapped_column(Integer)
    start_on: Mapped[date | None] = mapped_column(Date)             # planned start of work (migration 027); due_on is the deadline


class PMFollowUp(Base):
    __tablename__ = "pm_followups"
    id: Mapped[uuid.UUID] = uuid_pk()
    task_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("om_tasks.id", ondelete="CASCADE"), nullable=False)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    by_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    by_name: Mapped[str] = mapped_column(String(255), nullable=False)
    how: Mapped[str] = mapped_column(String(40), nullable=False)
    spoke_to: Mapped[str | None] = mapped_column(String(255))
    outcome: Mapped[str] = mapped_column(String(80), nullable=False)
    promised_on: Mapped[date | None] = mapped_column(Date)
    next_follow_up_on: Mapped[date | None] = mapped_column(Date)
    note: Mapped[str | None] = mapped_column(Text)
    __table_args__ = (Index("ix_pm_followups_task_at", "task_id", "at"),)


class PMDueChange(Base):
    __tablename__ = "pm_due_changes"
    id: Mapped[uuid.UUID] = uuid_pk()
    task_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("om_tasks.id", ondelete="CASCADE"), nullable=False)
    old_due: Mapped[date | None] = mapped_column(Date)
    new_due: Mapped[date] = mapped_column(Date, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    by_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    by_name: Mapped[str] = mapped_column(String(255), nullable=False)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    __table_args__ = (Index("ix_pm_due_changes_task_at", "task_id", "at"),)


class PMAlertLog(Base):
    __tablename__ = "pm_alert_log"
    id: Mapped[uuid.UUID] = uuid_pk()
    task_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("om_tasks.id", ondelete="CASCADE"), nullable=False)
    level: Mapped[str] = mapped_column(String(80), nullable=False)
    due_on: Mapped[date | None] = mapped_column(Date)
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    recipients_text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    dedupe_key: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    __table_args__ = (Index("ix_pm_alert_log_task_sent", "task_id", "sent_at"),)


class NotificationPreference(Base, TimestampMixin):
    __tablename__ = "notification_preferences"
    id: Mapped[uuid.UUID] = uuid_pk()
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    module: Mapped[str] = mapped_column(String(40), nullable=False)
    plant_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("plants.id", ondelete="CASCADE"))
    preferences: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    __table_args__ = (
        Index(
            "uq_notification_preferences_global", "user_id", "module", unique=True,
            postgresql_where=text("plant_id IS NULL"), sqlite_where=text("plant_id IS NULL"),
        ),
        Index(
            "uq_notification_preferences_plant", "user_id", "module", "plant_id", unique=True,
            postgresql_where=text("plant_id IS NOT NULL"), sqlite_where=text("plant_id IS NOT NULL"),
        ),
    )


class PlantResponsibility(Base):
    """The Assignee responsible for a plant's Preventive Maintenance ('pm') or Health ('health').

    One Assignee per plant per area, like ``WashingConfig.assigned_user_id`` for Module Cleaning.
    database/migrations/039.
    """
    __tablename__ = "plant_responsibilities"
    plant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("plants.id", ondelete="CASCADE"), primary_key=True)
    area: Mapped[str] = mapped_column(String(20), primary_key=True)
    assigned_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    __table_args__ = (Index("ix_plant_responsibilities_user", "assigned_user_id", "area"),)


class WashingConfig(Base):
    __tablename__ = "washing_config"
    plant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("plants.id", ondelete="CASCADE"), primary_key=True)
    team: Mapped[list[str]] = mapped_column(JSON, default=list)
    frequency_days: Mapped[int] = mapped_column(Integer, default=14)
    assigned_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    compliance_threshold_percent: Mapped[int] = mapped_column(Integer, nullable=False, default=85)
    fast_window_days: Mapped[int] = mapped_column(Integer, nullable=False, default=7)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    notes: Mapped[str | None] = mapped_column(String(500))
    cycle_overrides: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    # Tables a plant washes in one cycle (3 cycles a month). Only a target for the compliance ratio, never a limit.
    tables_per_cycle: Mapped[int | None] = mapped_column(Integer)
    # The plant's FIRST table number (migration 079). 1 on every plant set up by table count; a plant whose
    # tables are numbered 301-506 on site is set up as a range and stores 301 here with tables_per_cycle 206.
    table_start_number: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    # A numbering change made while the current month already holds reports is held until the 1st of the next
    # month, so that month's records keep the numbers they were recorded under. NULL when nothing is waiting.
    next_table_start_number: Mapped[int | None] = mapped_column(Integer)
    next_tables_per_cycle: Mapped[int | None] = mapped_column(Integer)
    next_range_from_month: Mapped[str | None] = mapped_column(String(7))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class WashingTable(Base, TimestampMixin):
    __tablename__ = "washing_tables"
    id: Mapped[uuid.UUID] = uuid_pk()
    legacy_id: Mapped[str] = mapped_column(String(120), unique=True, nullable=False)
    plant_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("plants.id", ondelete="CASCADE"))
    inverter_no: Mapped[int | None] = mapped_column(Integer)
    secondary_inverter_no: Mapped[int | None] = mapped_column(Integer)
    table_code: Mapped[str | None] = mapped_column(String(120))
    next_due_on: Mapped[date | None] = mapped_column(Date)
    rescheduled_to: Mapped[date | None] = mapped_column(Date)
    legacy_payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class WashingHistory(Base):
    __tablename__ = "washing_history"
    id: Mapped[uuid.UUID] = uuid_pk()
    washing_table_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("washing_tables.id", ondelete="CASCADE"), nullable=False)
    event_type: Mapped[str] = mapped_column(String(80), nullable=False)
    event_date: Mapped[date | None] = mapped_column(Date)
    actor: Mapped[str | None] = mapped_column(String(255))
    reason: Mapped[str | None] = mapped_column(String(255))
    notes: Mapped[str | None] = mapped_column(Text)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class WashingDailyReport(Base):
    __tablename__ = "washing_daily_reports"
    __table_args__ = (
        Index("ix_washing_daily_reports_plant_month_cycle", "plant_id", "cycle_month", "cycle_no"),
        Index("ix_washing_daily_reports_plant_date", "plant_id", "report_date"),
    )
    id: Mapped[uuid.UUID] = uuid_pk()
    plant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("plants.id", ondelete="CASCADE"), nullable=False)
    cycle_month: Mapped[str] = mapped_column(String(7), nullable=False)
    cycle_no: Mapped[int] = mapped_column(Integer, nullable=False)
    report_date: Mapped[date] = mapped_column(Date, nullable=False)
    job_status: Mapped[str] = mapped_column(String(40), nullable=False)
    tables_cleaned: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cleaned_table_codes: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    remarks: Mapped[str | None] = mapped_column(Text)
    exception_reason: Mapped[str | None] = mapped_column(String(80))
    evidence: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    reported_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    reported_by: Mapped[str] = mapped_column(String(255), nullable=False)
    review_status: Mapped[str] = mapped_column(String(40), nullable=False, default="Pending")
    reviewed_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    reviewed_by: Mapped[str | None] = mapped_column(String(255))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    review_note: Mapped[str | None] = mapped_column(Text)
    cycle_completed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # Re-cleaning recorded while a cycle is still running (migration 048). It cannot be derived
    # from counts, so it is stored: such an entry never advances a cycle and never reaches
    # compliance. "Extra" after Cycle 3 is full stays derived, as it always was.
    is_extra: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class InventoryItem(Base, TimestampMixin):
    __tablename__ = "inventory_items"
    id: Mapped[uuid.UUID] = uuid_pk()
    legacy_id: Mapped[str] = mapped_column(String(120), unique=True, nullable=False)
    plant_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("plants.id", ondelete="SET NULL"))
    item_name: Mapped[str | None] = mapped_column(String(255))
    sku: Mapped[str | None] = mapped_column(String(120))
    quantity: Mapped[float | None] = mapped_column(Numeric(14,3))
    minimum_quantity: Mapped[float | None] = mapped_column(Numeric(14,3))
    unit: Mapped[str | None] = mapped_column(String(60))
    location: Mapped[str | None] = mapped_column(String(255))
    status: Mapped[str | None] = mapped_column(String(80))
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    # --- Inventory Management (migration 071) -----------------------------------------
    # This row is the stock balance for one catalogue item at one location. The legacy
    # columns above stay exactly as they were, so the issue-consumption path in
    # app/issues/service.py and the photo/service readers keep working untouched.
    catalogue_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("inventory_catalogue.id", ondelete="RESTRICT"))
    location_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("inventory_locations.id", ondelete="RESTRICT"))
    # Committed to an approved transfer that has not been dispatched yet: on hand, but no
    # longer available to promise to anyone else.
    reserved_quantity: Mapped[Decimal] = mapped_column(Numeric(14, 3), nullable=False, default=0)
    # Returned damaged or unusable. Recorded, never part of usable stock.
    damaged_quantity: Mapped[Decimal] = mapped_column(Numeric(14, 3), nullable=False, default=0)
    __table_args__ = (
        CheckConstraint("quantity IS NULL OR quantity >= 0",
                        name="ck_inventory_items_quantity_non_negative"),
        CheckConstraint("reserved_quantity >= 0 AND reserved_quantity <= coalesce(quantity, 0)",
                        name="ck_inventory_items_reserved_within_quantity"),
        CheckConstraint("damaged_quantity >= 0", name="ck_inventory_items_damaged_non_negative"),
        UniqueConstraint("location_id", "catalogue_id", name="uq_inventory_items_location_item"),
        Index("ix_inventory_items_location", "location_id"),
    )


class InventoryMovement(Base):
    __tablename__ = "inventory_movements"
    id: Mapped[uuid.UUID] = uuid_pk()
    legacy_id: Mapped[str] = mapped_column(String(120), unique=True, nullable=False)
    inventory_item_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("inventory_items.id", ondelete="SET NULL"))
    plant_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("plants.id", ondelete="SET NULL"))
    movement_type: Mapped[str | None] = mapped_column(String(80))
    quantity: Mapped[float | None] = mapped_column(Numeric(14,3))
    movement_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    actor: Mapped[str | None] = mapped_column(String(255))
    notes: Mapped[str | None] = mapped_column(Text)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # --- Inventory Management (migration 071) -----------------------------------------
    # The immutable audit ledger. Rows are appended and never updated or deleted; a
    # correction is a new row pointing back at what it reverses.
    catalogue_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("inventory_catalogue.id", ondelete="RESTRICT"))
    location_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("inventory_locations.id", ondelete="RESTRICT"))
    destination_location_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("inventory_locations.id", ondelete="RESTRICT"))
    previous_balance: Mapped[Decimal | None] = mapped_column(Numeric(14, 3))
    new_balance: Mapped[Decimal | None] = mapped_column(Numeric(14, 3))
    transaction_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("inventory_transactions.id", ondelete="SET NULL"))
    request_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("material_requests.id", ondelete="SET NULL"))
    approved_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    approved_name: Mapped[str | None] = mapped_column(String(255))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reason: Mapped[str | None] = mapped_column(Text)
    reverses_movement_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("inventory_movements.id", ondelete="SET NULL"))
    __table_args__ = (
        Index("ix_inventory_movements_location_created", "location_id", "created_at"),
        Index("ix_inventory_movements_catalogue_created", "catalogue_id", "created_at"),
        Index("ix_inventory_movements_transaction", "transaction_id"),
        # Deliberately NOT unique per (transaction, location, movement_type): a partial
        # transfer writes one "Transfer Dispatch" row per dispatch, by design (spec 9).
        # Replaying an approval is prevented by the status gate in service.assert_can_approve,
        # which refuses any transaction that is no longer pending -- so the ledger needs no
        # second, weaker guard that would also forbid legitimate partial movements.
    )


class Permit(Base, TimestampMixin):
    __tablename__ = "permits"
    id: Mapped[uuid.UUID] = uuid_pk()
    permit_no: Mapped[str] = mapped_column(String(120), unique=True, nullable=False)
    task_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("om_tasks.id", ondelete="SET NULL"))
    plant_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("plants.id", ondelete="SET NULL"))
    permit_type: Mapped[str | None] = mapped_column(String(120))
    hazard: Mapped[str | None] = mapped_column(Text)
    loto: Mapped[bool | None] = mapped_column(Boolean)
    valid_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    valid_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str | None] = mapped_column(String(80))
    requested_by: Mapped[str | None] = mapped_column(String(255))
    approver: Mapped[str | None] = mapped_column(String(255))
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class Incident(Base, TimestampMixin):
    __tablename__ = "incidents"
    id: Mapped[uuid.UUID] = uuid_pk()
    incident_no: Mapped[str] = mapped_column(String(120), unique=True, nullable=False)
    plant_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("plants.id", ondelete="SET NULL"))
    category: Mapped[str | None] = mapped_column(String(120))
    severity: Mapped[str | None] = mapped_column(String(80))
    status: Mapped[str | None] = mapped_column(String(80))
    occurred_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    description: Mapped[str | None] = mapped_column(Text)
    reported_by: Mapped[str | None] = mapped_column(String(255))
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class Document(Base, TimestampMixin):
    __tablename__ = "documents"
    id: Mapped[uuid.UUID] = uuid_pk()
    legacy_id: Mapped[str] = mapped_column(String(120), unique=True, nullable=False)
    plant_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("plants.id", ondelete="SET NULL"))
    title: Mapped[str | None] = mapped_column(String(255))
    document_type: Mapped[str | None] = mapped_column(String(120))
    owner: Mapped[str | None] = mapped_column(String(255))
    expires_on: Mapped[date | None] = mapped_column(Date)
    status: Mapped[str | None] = mapped_column(String(80))
    storage_path: Mapped[str | None] = mapped_column(Text)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class Vendor(Base, TimestampMixin):
    __tablename__ = "vendors"
    id: Mapped[uuid.UUID] = uuid_pk()
    legacy_id: Mapped[str] = mapped_column(String(120), unique=True, nullable=False)
    vendor_name: Mapped[str] = mapped_column(String(255), nullable=False)
    contact: Mapped[str | None] = mapped_column(String(255))
    email: Mapped[str | None] = mapped_column(String(320))
    status: Mapped[str | None] = mapped_column(String(80))
    categories: Mapped[list[Any]] = mapped_column(JSON, default=list)
    metrics: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class ServiceRequest(Base, TimestampMixin):
    __tablename__ = "service_requests"
    id: Mapped[uuid.UUID] = uuid_pk()
    request_no: Mapped[str] = mapped_column(String(120), unique=True, nullable=False)
    plant_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("plants.id", ondelete="SET NULL"))
    project: Mapped[str | None] = mapped_column(String(255))
    category: Mapped[str | None] = mapped_column(String(120))
    priority: Mapped[str | None] = mapped_column(String(80))
    provider: Mapped[str | None] = mapped_column(String(255))
    owner: Mapped[str | None] = mapped_column(String(255))
    estimate: Mapped[float | None] = mapped_column(Numeric(14,2))
    progress: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str | None] = mapped_column(String(80))
    target_on: Mapped[date | None] = mapped_column(Date)
    history: Mapped[list[dict[str,Any]]] = mapped_column(JSON, default=list)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class NotificationRule(Base, TimestampMixin):
    __tablename__ = "notification_rules"
    id: Mapped[uuid.UUID] = uuid_pk()
    legacy_id: Mapped[str] = mapped_column(String(120), unique=True, nullable=False)
    event_name: Mapped[str] = mapped_column(String(255), nullable=False)
    channel: Mapped[str | None] = mapped_column(String(255))
    recipients: Mapped[str | None] = mapped_column(Text)
    tiers: Mapped[str | None] = mapped_column(Text)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class SLAContract(Base, TimestampMixin):
    __tablename__ = "sla_contracts"
    id: Mapped[uuid.UUID] = uuid_pk()
    legacy_id: Mapped[str] = mapped_column(String(120), unique=True, nullable=False)
    plant_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("plants.id", ondelete="SET NULL"))
    name: Mapped[str | None] = mapped_column(String(255))
    severity: Mapped[str | None] = mapped_column(String(80))
    target_hours: Mapped[float | None] = mapped_column(Numeric(12,2))
    status: Mapped[str | None] = mapped_column(String(80))
    breach: Mapped[bool] = mapped_column(Boolean, default=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class OfflineQueueItem(Base, TimestampMixin):
    __tablename__ = "offline_queue"
    id: Mapped[uuid.UUID] = uuid_pk()
    legacy_id: Mapped[str] = mapped_column(String(120), unique=True, nullable=False)
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    operation: Mapped[str | None] = mapped_column(String(120))
    entity_type: Mapped[str | None] = mapped_column(String(120))
    entity_id: Mapped[str | None] = mapped_column(String(120))
    status: Mapped[str | None] = mapped_column(String(80))
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class Notification(Base):
    __tablename__ = "notifications"
    id: Mapped[uuid.UUID] = uuid_pk()
    legacy_id: Mapped[str | None] = mapped_column(String(120), unique=True)
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    event_type: Mapped[str | None] = mapped_column(String(120))
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    message: Mapped[str | None] = mapped_column(Text)
    target_type: Mapped[str | None] = mapped_column(String(80))
    target_id: Mapped[str | None] = mapped_column(String(120))
    dedupe_key: Mapped[str | None] = mapped_column(String(255))
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AuditLog(Base):
    __tablename__ = "audit_logs"
    id: Mapped[uuid.UUID] = uuid_pk()
    legacy_id: Mapped[str | None] = mapped_column(String(120))
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    actor_name: Mapped[str | None] = mapped_column(String(255))
    action: Mapped[str] = mapped_column(String(255), nullable=False)
    module: Mapped[str | None] = mapped_column(String(120))
    entity_type: Mapped[str | None] = mapped_column(String(120))
    entity_id: Mapped[str | None] = mapped_column(String(120))
    before_state: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    after_state: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    metadata_json: Mapped[dict[str, Any]] = mapped_column("metadata", JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ScadaTelemetry(Base):
    __tablename__ = "scada_telemetry"
    id: Mapped[uuid.UUID] = uuid_pk()
    plant_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("plants.id", ondelete="CASCADE"))
    site_ref: Mapped[str | None] = mapped_column(String(120))
    source: Mapped[str | None] = mapped_column(String(120))
    generation: Mapped[float | None] = mapped_column(Float)
    availability: Mapped[float | None] = mapped_column(Float)
    performance_ratio: Mapped[float | None] = mapped_column(Float)
    alarms: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str | None] = mapped_column(String(80))
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    raw_payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AppSetting(Base):
    __tablename__ = "app_settings"
    setting_key: Mapped[str] = mapped_column(String(120), primary_key=True)
    setting_value: Mapped[Any] = mapped_column(JSON, nullable=False)
    updated_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class InviteRateLimitBucket(Base):
    __tablename__ = "invite_rate_limit_buckets"
    bucket_key: Mapped[str] = mapped_column(String(128), primary_key=True)
    events: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class InviteImportReceipt(Base, TimestampMixin):
    __tablename__ = "invite_import_receipts"
    id: Mapped[uuid.UUID] = uuid_pk()
    actor_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    payload_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    response_json: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    __table_args__ = (
        UniqueConstraint("actor_id", "payload_hash", name="uq_invite_import_receipts_actor_payload"),
        Index("ix_invite_import_receipts_created", "created_at"),
    )


class StateRevision(Base):
    __tablename__ = "state_revisions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    revision: Mapped[int] = mapped_column(Integer, default=0)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class StateCollectionRevision(Base):
    __tablename__ = "state_collection_revisions"
    collection: Mapped[str] = mapped_column(String(80), primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class WorkCategory(Base, TimestampMixin):
    """The work-category taxonomy: what an issue is raised against and what PM maintains.

    This replaces the hard-coded list that used to live in ``app/core/security.py``
    and the per-asset register that was removed with it. It ships EMPTY and is filled
    either in Supabase directly or from the portal, by an O&M Head or an Assignee.

    * ``name``          — the category, e.g. "Inverter". Unique, case-insensitively.
    * ``sub_problems``  — the faults that can be reported for it, as a list of strings.
                          The Raise Issue form offers these as the ticket's subcategory.
    * ``default_units`` — how many of these a plant typically has. Only a default for the
                          per-plant unit configuration (``pm_unit_config``), never a limit.
    * ``code``          — your own identifier for the category, if you use one.
    * ``issue_group``   — the reporting grouping the CEO's register is read by: Generation Loss,
                          Future Generation Loss, Communication Issue, Irrigation Issue or Non
                          Generation Related Issue. This is NOT the escalation taxonomy in
                          ``app/issues/priority.py``; the two deliberately disagree (Modules
                          cleaning escalates as LOW_EQUIPMENT but reports as Generation Loss,
                          CCTV escalates as MANUAL_EQUIPMENT but reports as Communication Issue).
                          Changing one must never be done by editing the other: priority.py sets
                          SLA deadlines on every open issue. NULL = not grouped, which is a normal
                          state; the register still shows the issue under "All categories".
    """
    __tablename__ = "work_categories"
    id: Mapped[uuid.UUID] = uuid_pk()
    name: Mapped[str] = mapped_column(String(120), nullable=False, unique=True)
    code: Mapped[str | None] = mapped_column(String(60))
    sub_problems: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    # Preventive maintenance: the parts this equipment is made of and the work each
    # part needs. One entry per part: {"part": "Cooling fan", "tasks": ["Clean fan", ...]}.
    # Faults (sub_problems) are what gets reported; parts are what gets maintained.
    # Migration 036.
    pm_parts: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    default_units: Mapped[int | None] = mapped_column(Integer)
    area: Mapped[str | None] = mapped_column(String(60))      # "Plant side" / "GSS side", for the PM cycle
    # Reporting grouping only; see the class docstring. Migration 067.
    issue_group: Mapped[str | None] = mapped_column(String(60))
    notes: Mapped[str | None] = mapped_column(Text)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=100)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class PMTemplate(Base, TimestampMixin):
    """Reusable Preventive Maintenance job for one work category (e.g. Inverter - monthly fan clean).

    `checks` is a list of readings to record: [{"name","unit","min","max"}].
    Tasks are generated from a template for chosen plants (one per unit).

    ``equipment_type`` keeps its column name for schema compatibility; it holds a
    work category from ``security.WORK_CATEGORIES``, not a row in an asset register.
    """
    __tablename__ = "pm_templates"
    id: Mapped[uuid.UUID] = uuid_pk()
    equipment_type: Mapped[str] = mapped_column(String(120), nullable=False)
    task_name: Mapped[str] = mapped_column(String(255), nullable=False)
    steps: Mapped[str | None] = mapped_column(Text)
    frequency: Mapped[str] = mapped_column(String(80), nullable=False, default="Monthly")
    safety: Mapped[str | None] = mapped_column(String(80))
    est_hours: Mapped[float | None] = mapped_column(Numeric(6, 2))
    tools: Mapped[str | None] = mapped_column(Text)
    checks: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    units_per_day: Mapped[int | None] = mapped_column(Integer)      # optional default daily capacity (plant configuration wins)
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    __table_args__ = (UniqueConstraint("equipment_type", "task_name"),)


class PMScopeConfig(Base, TimestampMixin):
    """Single row: the O&M Head's edit of the Maintenance Scope Library (which category sits in which section / is hidden)."""
    __tablename__ = "pm_scope_config"
    id: Mapped[uuid.UUID] = uuid_pk()
    config: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    updated_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class PMUnitConfig(Base, TimestampMixin):
    """Per plant + work category: how many units exist and how many can be maintained per day."""
    __tablename__ = "pm_unit_config"
    id: Mapped[uuid.UUID] = uuid_pk()
    plant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("plants.id", ondelete="CASCADE"), nullable=False, index=True)
    equipment_type: Mapped[str] = mapped_column(String(120), nullable=False)
    total_units: Mapped[int] = mapped_column(Integer, nullable=False)
    units_per_day: Mapped[int] = mapped_column(Integer, nullable=False)
    # Migration 044. Who made the unit and the nameplate rating of ONE unit, in kW.
    # Both optional: a configuration saved before 044 has neither recorded.
    maker: Mapped[str | None] = mapped_column(String(120))
    capacity_kw: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    updated_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    __table_args__ = (UniqueConstraint("plant_id", "equipment_type"),)


class PMCyclePlan(Base, TimestampMixin):
    """One plant's monthly PM cycle, loaded from the tracker the team works from. Migration 049.

    `phases` is an ordered list of {phase, area, categories, start_day, days, step_days}; a phase's
    categories are done as one visit, and `days` is null on the Inverter phase, whose length follows
    pm_unit_config. A plant with NO row here is paused: no new PM cycles are generated for it, which
    is deliberate -- only plants with a tracker are planned."""
    __tablename__ = "pm_cycle_plans"
    id: Mapped[uuid.UUID] = uuid_pk()
    plant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("plants.id", ondelete="CASCADE"), nullable=False, unique=True, index=True)
    phases: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    notes: Mapped[str | None] = mapped_column(Text)
    updated_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))

# The Asset & Warranty page was removed from the portal. Its table, `asset_warranty`
# (migration 034), is deliberately left in the database with its rows intact; no model
# maps it any more, so nothing in the application reads or writes it.

class MovableAsset(Base, TimestampMixin):
    """Units of one named part held at one plant (Movable Assets page). Migration 037."""
    __tablename__ = "movable_assets"
    id: Mapped[uuid.UUID] = uuid_pk()
    plant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("plants.id", ondelete="CASCADE"), nullable=False, index=True)
    part: Mapped[str] = mapped_column(String(160), nullable=False)
    units: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    updated_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    __table_args__ = (UniqueConstraint("plant_id", "part"),)


class MovableAssetEdit(Base, TimestampMixin):
    """Site Engineer changes awaiting approval before movable-asset counts are applied."""
    __tablename__ = "movable_asset_edits"
    id: Mapped[uuid.UUID] = uuid_pk()
    plant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("plants.id", ondelete="CASCADE"), nullable=False)
    submitted_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    submitted_name: Mapped[str] = mapped_column(String(255), nullable=False)
    changes: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="Pending")
    reviewed_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    reviewed_name: Mapped[str | None] = mapped_column(String(255))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    review_note: Mapped[str | None] = mapped_column(Text)
    __table_args__ = (
        Index("ux_movable_asset_edits_one_pending", "plant_id", unique=True,
              postgresql_where=text("status = 'Pending'"), sqlite_where=text("status = 'Pending'")),
        Index("ix_movable_asset_edits_plant_created", "plant_id", "created_at"),
    )


class BomItem(Base, TimestampMixin):
    """One line of a plant's Bill of Materials / BOQ (BOM page). Migrations 038 and 040.

    What part is installed or held at the plant, who made or supplied it, how many and in which
    unit, a short description (specs), and its paperwork references. ``test_report`` (T.R.),
    ``warranty_cert`` (W.C.) and ``invoice`` are free-text references, not files. ``row_version``
    is bumped on every save so two people editing the same line cannot silently overwrite each
    other.

    A real BOQ arrives grouped: ``section`` is the group heading ("PV Section", "PROTECTION"),
    ``section_order`` that section's place in the sheet (the same value on every row of the
    section, so the page never falls back to alphabetical order) and ``sort_order`` the line
    order inside the section. The sheet's own S.No. repeats across sub-variant lines, so it
    cannot order them; ``sort_order`` can. ``quantity`` is NUMERIC(14,3) because BOQ lines carry
    fractions (5368.23 kWp, 7180.8 Mtrs). ``maker`` and ``supplier`` are separate parties
    (migration 041 renamed the old single ``maker_supplier`` column to ``maker``).
    """
    __tablename__ = "bom_items"
    id: Mapped[uuid.UUID] = uuid_pk()
    plant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("plants.id", ondelete="CASCADE"), nullable=False, index=True)
    item_name: Mapped[str] = mapped_column(Text, nullable=False)
    maker: Mapped[str | None] = mapped_column(String(160))
    supplier: Mapped[str | None] = mapped_column(String(160))
    quantity: Mapped[Decimal | None] = mapped_column(Numeric(14, 3))
    unit: Mapped[str | None] = mapped_column(String(24))          # Nos. / Mtrs / kWp / KG / Set
    section: Mapped[str | None] = mapped_column(String(160))      # BOQ group heading
    section_order: Mapped[int | None] = mapped_column(Integer)    # order of the section within the plant
    sort_order: Mapped[int | None] = mapped_column(Integer)       # BOQ line order within the section
    specs: Mapped[str | None] = mapped_column(Text)
    test_report: Mapped[str | None] = mapped_column(String(200))
    warranty_cert: Mapped[str | None] = mapped_column(String(200))
    serial_no: Mapped[str | None] = mapped_column(String(120))
    invoice: Mapped[str | None] = mapped_column(String(200))
    invoice_url: Mapped[str | None] = mapped_column(Text)      # http(s) link to the invoice; the Invoice cell opens it
    row_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    updated_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    __table_args__ = (Index("ix_bom_items_plant_section_order", "plant_id", "section_order", "sort_order"),)


class EquipmentResponsibility(Base, TimestampMixin):
    """Who answers for one equipment category across the whole portfolio.

    Plant access and equipment responsibility are deliberately separate: a row here routes
    work and notifications for that equipment on every plant, and grants no plant-level
    administrative permission of its own. ``user_plant_assignments`` still decides which
    plants a Site Engineer or Assignee may open.

    * ``equipment_key``  — the canonical category key (``app/equipment/service.py``), so the
      PM module's "4 Pole + ACDB + Aux. TX" and an issue's "VCB Panel" resolve to the same
      responsibility instead of creating a second category.
    * ``position``       — ``primary`` (the person work is assigned to) or ``backup``.
    * ``active``         — responsibility can be paused without losing the history of it.

    One active primary per category is enforced by a partial unique index
    (database/migrations/055). Changes are written to ``audit_logs`` by the API.
    """
    __tablename__ = "equipment_responsibilities"
    id: Mapped[uuid.UUID] = uuid_pk()
    equipment_key: Mapped[str] = mapped_column(String(60), nullable=False)
    equipment_label: Mapped[str] = mapped_column(String(160), nullable=False)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    position: Mapped[str] = mapped_column(String(10), nullable=False, default="primary")
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    note: Mapped[str | None] = mapped_column(Text)
    updated_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    __table_args__ = (
        UniqueConstraint("equipment_key", "user_id", name="uq_equipment_responsibility_user"),
        Index("ix_equipment_responsibility_user", "user_id", "active"),
        Index("ix_equipment_responsibility_key", "equipment_key", "active", "position"),
        # One active primary per equipment category.
        Index(
            "uq_equipment_responsibility_primary", "equipment_key", unique=True,
            postgresql_where=text("active AND position = 'primary'"),
            sqlite_where=text("active AND position = 'primary'"),
        ),
    )


class PlantDailyGeneration(Base):
    """One SolarSmart daily generation report (DGR), per plant per IST calendar date.

    The Generation tile and ``GET /api/portal/generation`` read only this table. The SolarSmart
    API identifies sites one at a time, so a portfolio read against it would be one HTTP round
    trip per plant on every page load; ``app/generation/sync.py`` fills this table once a day
    instead and the portal never calls out.

    * ``report_date``    — the DGR's own ``date`` field: a calendar date in Asia/Kolkata. Named
      ``report_date`` rather than ``date`` so the column does not shadow the SQL type.
    * ``generation_kwh`` — ``data.summary.total_generation.generation``: the site's total daily
      inverter generation in kWh (see ``app/generation/calc.GENERATION_UNIT``). A real
      zero-generation day is stored as 0; a day with no report is simply absent, which the tile
      renders as an em-dash rather than a zero.
    * ``cuf_gen``        — ``data.summary.day_summary.cuf_gen``: generation capacity utilisation
      as a percentage. Nullable: the API may return it as null.
    * ``solarsmart_site_id`` — the site the row came from, kept beside the plant so a re-mapped
      plant's older rows stay traceable to where they were read.
    * ``fetched_at``     — when the sync last read this day. A DGR can be corrected after the
      fact (the API returns ``override`` and ``logs`` per report), so the daily job re-reads a
      short trailing window and the unique index below turns the repeat into an update.

    Unique on ``(plant_id, report_date)``: a re-sync updates the day instead of duplicating it.
    """
    __tablename__ = "plant_daily_generation"
    id: Mapped[uuid.UUID] = uuid_pk()
    plant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("plants.id", ondelete="CASCADE"), nullable=False
    )
    report_date: Mapped[date] = mapped_column(Date, nullable=False)
    generation_kwh: Mapped[Decimal | None] = mapped_column(Numeric(14, 3))
    cuf_gen: Mapped[Decimal | None] = mapped_column(Numeric(8, 4))
    solarsmart_site_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    dgr_id: Mapped[str | None] = mapped_column(String(64))
    fetched_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    __table_args__ = (
        UniqueConstraint("plant_id", "report_date", name="uq_plant_daily_generation_day"),
        # The tile always reads a date window across the plants in scope.
        Index("ix_plant_daily_generation_date", "report_date"),
    )

# ===========================================================================
# Inventory Management (migration 071)
# ===========================================================================
# These EXTEND the inventory tables migration 001 created and that are already
# in production use. `InventoryItem` is the stock balance per location and
# `InventoryMovement` the audit ledger -- both defined above, with their new
# columns, so the issue-consumption path in app/issues/service.py keeps working
# against exactly the rows it always has.


class InventoryCatalogue(Base, TimestampMixin):
    """The one shared spare-parts catalogue: item identity, held once.

    Stock balances are per location (``InventoryItem``); this table says what an
    item *is*. Plants and the Central Warehouse all point at the same row, so a
    part means the same thing everywhere and reporting can group by it.
    """
    __tablename__ = "inventory_catalogue"
    id: Mapped[uuid.UUID] = uuid_pk()
    item_code: Mapped[str] = mapped_column(String(80), unique=True, nullable=False)
    item_name: Mapped[str] = mapped_column(String(255), nullable=False)
    part_number: Mapped[str | None] = mapped_column(String(120))
    category: Mapped[str] = mapped_column(String(80), nullable=False)
    brand: Mapped[str | None] = mapped_column(String(160))
    specification: Mapped[str | None] = mapped_column(Text)
    model: Mapped[str | None] = mapped_column(String(160))
    equipment_compatibility: Mapped[str | None] = mapped_column(String(255))
    unit: Mapped[str] = mapped_column(String(40), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    __table_args__ = (
        Index("ix_inventory_catalogue_category", "category", "item_name"),
    )


class InventoryLocation(Base, TimestampMixin):
    """Where stock sits: exactly one Central Warehouse, plus one store per plant.

    Warehouse stock and plant stock are never mixed -- they are different rows in
    ``inventory_items`` pointing at different locations. ``plant_id`` is NULL for
    the warehouse and required for a plant store (enforced by a CHECK in the
    migration), which is also what keeps plant scoping honest: a Site Engineer's
    scope is a set of plant ids, and the warehouse is in nobody's.
    """
    __tablename__ = "inventory_locations"
    id: Mapped[uuid.UUID] = uuid_pk()
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    plant_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("plants.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    __table_args__ = (
        CheckConstraint("kind IN ('Warehouse', 'Plant')", name="ck_inventory_locations_kind"),
        CheckConstraint(
            "(kind = 'Plant' AND plant_id IS NOT NULL) OR (kind = 'Warehouse' AND plant_id IS NULL)",
            name="ck_inventory_locations_plant_link",
        ),
    )


class MaterialRequest(Base, TimestampMixin):
    """A request for a catalogue item at a plant (the Requirements page).

    Separate from ``RequirementTicket`` (migration 047), which is untouched: this
    is the itemised material workflow, that is the free-text register. Submitting
    or approving one of these never moves stock -- only a confirmed
    ``InventoryTransaction`` does.
    """
    __tablename__ = "material_requests"
    id: Mapped[uuid.UUID] = uuid_pk()
    request_no: Mapped[str] = mapped_column(String(40), unique=True, nullable=False)
    plant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("plants.id", ondelete="CASCADE"), nullable=False)
    catalogue_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("inventory_catalogue.id", ondelete="RESTRICT"), nullable=False)
    specification: Mapped[str | None] = mapped_column(Text)
    quantity: Mapped[Decimal] = mapped_column(Numeric(14, 3), nullable=False)
    unit: Mapped[str] = mapped_column(String(40), nullable=False)
    fulfilled_quantity: Mapped[Decimal] = mapped_column(Numeric(14, 3), nullable=False, default=0)
    remarks: Mapped[str] = mapped_column(Text, nullable=False)
    priority: Mapped[str] = mapped_column(String(20), nullable=False, default="Normal")
    status: Mapped[str] = mapped_column(String(30), nullable=False, default="Submitted")
    issue_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("issues.id", ondelete="SET NULL"))
    om_task_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("om_tasks.id", ondelete="SET NULL"))
    requested_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    requested_name: Mapped[str] = mapped_column(String(255), nullable=False)
    approver_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    approver_name: Mapped[str | None] = mapped_column(String(255))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    review_note: Mapped[str | None] = mapped_column(Text)
    __table_args__ = (
        CheckConstraint("quantity > 0", name="ck_material_requests_quantity"),
        CheckConstraint(
            "fulfilled_quantity >= 0 AND fulfilled_quantity <= quantity",
            name="ck_material_requests_fulfilled",
        ),
        CheckConstraint(
            "priority IN ('Normal', 'Urgent', 'Critical')", name="ck_material_requests_priority"),
        CheckConstraint(
            "status IN ('Draft', 'Submitted', 'Under Review', 'Need More Information', 'Approved',"
            " 'Rejected', 'Awaiting Stock', 'Partially Fulfilled', 'Issued', 'Completed', 'Cancelled')",
            name="ck_material_requests_status",
        ),
        # Maker-checker: the requester is never the approver.
        CheckConstraint(
            "approver_id IS NULL OR requested_by_id IS NULL OR approver_id <> requested_by_id",
            name="ck_material_requests_separation",
        ),
        Index("ix_material_requests_plant_status", "plant_id", "status"),
        Index("ix_material_requests_status_created", "status"),
    )


class InventoryTransaction(Base, TimestampMixin):
    """A stock-changing operation, held pending until an authorised approver acts.

    A row here is an *intent*. It never changes a balance on its own: the balance
    moves when the transaction is approved (and, for a transfer, when dispatch and
    receipt are confirmed), at which point an ``InventoryMovement`` records the
    before/after figures. That is what keeps "pending transactions must not change
    official stock" true by construction rather than by convention.
    """
    __tablename__ = "inventory_transactions"
    id: Mapped[uuid.UUID] = uuid_pk()
    txn_no: Mapped[str] = mapped_column(String(40), unique=True, nullable=False)
    operation: Mapped[str] = mapped_column(String(40), nullable=False)
    catalogue_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("inventory_catalogue.id", ondelete="RESTRICT"), nullable=False)
    location_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("inventory_locations.id", ondelete="RESTRICT"), nullable=False)
    destination_location_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("inventory_locations.id", ondelete="RESTRICT"))
    quantity: Mapped[Decimal] = mapped_column(Numeric(14, 3), nullable=False)
    counted_quantity: Mapped[Decimal | None] = mapped_column(Numeric(14, 3))
    condition: Mapped[str | None] = mapped_column(String(20))
    # Which make moved (migration 076). One catalogue row covers every make of a sub-part, so the
    # brand belongs to the movement, not to the item.
    make: Mapped[str | None] = mapped_column(String(160))
    source: Mapped[str | None] = mapped_column(String(255))
    recipient: Mapped[str | None] = mapped_column(String(255))
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    remarks: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(30), nullable=False, default="Pending Approval")
    request_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("material_requests.id", ondelete="SET NULL"))
    issue_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("issues.id", ondelete="SET NULL"))
    om_task_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("om_tasks.id", ondelete="SET NULL"))
    dispatched_quantity: Mapped[Decimal] = mapped_column(Numeric(14, 3), nullable=False, default=0)
    received_quantity: Mapped[Decimal] = mapped_column(Numeric(14, 3), nullable=False, default=0)
    submitted_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    submitted_name: Mapped[str] = mapped_column(String(255), nullable=False)
    reviewed_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    reviewed_name: Mapped[str | None] = mapped_column(String(255))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    review_note: Mapped[str | None] = mapped_column(Text)
    dispatched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    received_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (
        CheckConstraint(
            "operation IN ('Stock Receipt', 'Material Consumption', 'Stock Out',"
            " 'Material Return', 'Stock Adjustment', 'Stock Transfer')",
            name="ck_inventory_transactions_operation",
        ),
        CheckConstraint(
            "status IN ('Pending Approval', 'Need More Information', 'Approved', 'Rejected',"
            " 'Dispatched', 'Completed', 'Cancelled')",
            name="ck_inventory_transactions_status",
        ),
        CheckConstraint("quantity > 0", name="ck_inventory_transactions_quantity"),
        CheckConstraint(
            "condition IS NULL OR condition IN ('Usable', 'Damaged', 'Unusable')",
            name="ck_inventory_transactions_condition",
        ),
        CheckConstraint(
            "(operation = 'Stock Transfer' AND destination_location_id IS NOT NULL"
            " AND destination_location_id <> location_id)"
            " OR (operation <> 'Stock Transfer' AND destination_location_id IS NULL)",
            name="ck_inventory_transactions_destination",
        ),
        CheckConstraint(
            "(operation = 'Stock Adjustment' AND counted_quantity IS NOT NULL AND counted_quantity >= 0)"
            " OR (operation <> 'Stock Adjustment' AND counted_quantity IS NULL)",
            name="ck_inventory_transactions_counted",
        ),
        CheckConstraint(
            "dispatched_quantity >= 0 AND dispatched_quantity <= quantity"
            " AND received_quantity >= 0 AND received_quantity <= dispatched_quantity",
            name="ck_inventory_transactions_partials",
        ),
        # Maker-checker: nobody approves their own transaction.
        CheckConstraint(
            "reviewed_by_id IS NULL OR submitted_by_id IS NULL OR reviewed_by_id <> submitted_by_id",
            name="ck_inventory_transactions_separation",
        ),
        CheckConstraint(
            "status NOT IN ('Approved', 'Rejected', 'Dispatched', 'Completed')"
            " OR reviewed_at IS NOT NULL",
            name="ck_inventory_transactions_review_recorded",
        ),
        Index("ix_inventory_transactions_location_status", "location_id", "status"),
        Index("ix_inventory_transactions_catalogue", "catalogue_id"),
    )


class RequirementCatalogueItem(Base, TimestampMixin):
    """One sub part / specification a plant can require (the Requirements page). Migration 074.

    Category > equipment > specification, from Portal_Equipment_Wise_List.xlsx. ``makes`` holds the
    makes offered for it, already split. ``unit`` is what a quantity counts, and is NULL where the
    workbook gives none.
    """
    __tablename__ = "requirement_catalogue"
    id: Mapped[uuid.UUID] = uuid_pk()
    item_code: Mapped[str] = mapped_column(String(40), unique=True, nullable=False)
    category: Mapped[str] = mapped_column(String(80), nullable=False)
    category_order: Mapped[int] = mapped_column(Integer, nullable=False)
    equipment: Mapped[str] = mapped_column(String(160), nullable=False)
    equipment_order: Mapped[int] = mapped_column(Integer, nullable=False)
    specification: Mapped[str] = mapped_column(Text, nullable=False)
    makes: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    unit: Mapped[str | None] = mapped_column(String(24))
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    inventory_catalogue_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("inventory_catalogue.id", ondelete="SET NULL"), unique=True)
    __table_args__ = (UniqueConstraint("category", "equipment", "specification",
                                       name="uq_requirement_catalogue_item"),)


class PlantRequirementQuantity(Base, TimestampMixin):
    """A plant's own number of items for one catalogue row, entered by a manager. Migration 074.

    Wins over the figure read from the plant's BOM. ``row_version`` stops two people editing the
    same figure from silently overwriting each other.
    """
    __tablename__ = "plant_requirement_quantities"
    plant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("plants.id", ondelete="CASCADE"), primary_key=True)
    item_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("requirement_catalogue.id", ondelete="CASCADE"), primary_key=True)
    quantity: Mapped[Decimal] = mapped_column(Numeric(14, 3), nullable=False)
    make: Mapped[str | None] = mapped_column(String(160))
    row_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    updated_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    __table_args__ = (CheckConstraint("quantity >= 0", name="ck_plant_requirement_quantities_quantity"),)


class MaterialRequestDetail(Base):
    """The catalogue row and make a ``MaterialRequest`` was raised for. Migration 074."""
    __tablename__ = "material_request_details"
    request_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("material_requests.id", ondelete="CASCADE"), primary_key=True)
    item_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("requirement_catalogue.id", ondelete="RESTRICT"), nullable=False)
    make: Mapped[str | None] = mapped_column(String(160))
    submission_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    __table_args__ = (
        UniqueConstraint("submission_id", "item_id", name="uq_material_request_details_submission"),
        Index("ix_material_request_details_item", "item_id"),
    )


class RequirementQuantityChange(Base, TimestampMixin):
    """Every entry made to a plant's number of items, and what became of it. Migrations 075, 077.

    A Site Engineer's *first* entry for an item is saved at once -- there is nothing yet to
    overwrite -- and recorded here with status ``Saved``. A later change to a number somebody has
    already entered does not reach ``plant_requirement_quantities`` until an O&M Head or Assignee
    approves it: it waits here as ``Pending``. A manager's own save is applied at once and is
    likewise recorded as ``Saved``, so this table is the whole history rather than only the part
    that needed a second pair of eyes.

    The figure shown at the time of the entry is kept beside it, so a reviewer sees what would
    change and the row stays a record of who asked for what. At most one change per plant item
    waits at a time; ``Saved`` rows are never ``Pending`` and so never take that slot.
    """
    __tablename__ = "requirement_quantity_changes"
    id: Mapped[uuid.UUID] = uuid_pk()
    plant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("plants.id", ondelete="CASCADE"), nullable=False)
    item_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("requirement_catalogue.id", ondelete="CASCADE"), nullable=False)
    # NULL where the entry cleared the number back to the plant's BOM/PM figure (migration 077).
    quantity: Mapped[Decimal | None] = mapped_column(Numeric(14, 3))
    make: Mapped[str | None] = mapped_column(String(160))
    note: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="Pending")
    previous_quantity: Mapped[Decimal | None] = mapped_column(Numeric(14, 3))
    previous_make: Mapped[str | None] = mapped_column(String(160))
    previous_source: Mapped[str | None] = mapped_column(String(16))
    requested_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    reviewed_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    review_note: Mapped[str | None] = mapped_column(Text)
    __table_args__ = (
        CheckConstraint("quantity >= 0", name="ck_requirement_quantity_changes_quantity"),
        CheckConstraint("status IN ('Pending', 'Approved', 'Rejected', 'Withdrawn', 'Saved')",
                        name="ck_requirement_quantity_changes_status"),
        # One waiting change per plant item: a second proposal is refused until it is reviewed.
        Index("uq_requirement_quantity_changes_pending", "plant_id", "item_id", unique=True,
              postgresql_where=text("status = 'Pending'"), sqlite_where=text("status = 'Pending'")),
        Index("ix_requirement_quantity_changes_status", "status", "created_at"),
    )
