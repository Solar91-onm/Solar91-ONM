from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

ISSUE_SEVERITIES = {"Critical", "Medium", "Low"}
# Issues have three levels, shown in the register as the "Type" column. Until 2026-12-28 there were
# two: "Low" was an alias for Medium, so rows stored as Low were read, filtered and counted as
# Medium. Low is now a level of its own, which means a stored "Low" row stops reading as Medium --
# that is the intended effect of the change and nothing needs rewriting for it.
#
# "High" is still an alias for Critical and deliberately stays one. It was never offered in the UI,
# only imported from older files, and folding it up keeps an urgent ticket urgent.
_SEVERITY_ALIASES = {"critical": "Critical", "high": "Critical", "medium": "Medium", "low": "Low"}
SEVERITY_STORED_AS = {"Critical": ("Critical", "High"), "Medium": ("Medium",), "Low": ("Low",)}
# Most urgent first. The register's default order floats Critical to the top, and the Type column
# sorts by this rank rather than alphabetically (which would read Critical, Low, Medium).
SEVERITY_RANK = ("Critical", "Medium", "Low")


def normalize_issue_severity(value: Any) -> Any:
    if isinstance(value, str):
        return _SEVERITY_ALIASES.get(value.strip().casefold(), value)
    return value


def validate_issue_severity(value: Any) -> Any:
    normalized = normalize_issue_severity(value)
    if normalized not in ISSUE_SEVERITIES:
        raise ValueError("severity must be Critical, Medium or Low")
    return normalized


class IssueCreate(BaseModel):
    ticket_no: str | None = Field(default=None, min_length=1, max_length=80)
    plant_id: UUID | None = None
    vertical: str | None = None
    subcategory: str | None = None
    # The equipment the fault was found on. Optional: a ticket can still be raised without them.
    serial_no: str | None = Field(default=None, max_length=120)
    supplier_maker: str | None = Field(default=None, max_length=160)
    unit_count: int | None = Field(default=None, ge=1, le=100000)
    # Was the equipment still running? False = breakdown, True = running, None = not asked.
    # Only False counts towards the Inverter and String Health "not running" figures.
    equipment_running: bool | None = None
    description: str = Field(min_length=1)
    severity: str = "Medium"
    assigned_to: UUID | None = None
    occurred_at: datetime | None = None
    etc_at: datetime | None = None
    impact: str | None = None
    photo_count: int = 0

    @field_validator("severity", mode="before")
    @classmethod
    def normalize_severity(cls, value: Any) -> Any:
        return validate_issue_severity(value)

    @model_validator(mode="after")
    def require_breakdown_details(self) -> "IssueCreate":
        equipment = (self.vertical or "").strip().casefold()
        if equipment in {"inverter", "string"} and self.equipment_running is False:
            if not (self.serial_no or "").strip():
                raise ValueError(f"Choose or enter at least one {equipment} for a Breakdown")
            if not self.description.strip():
                raise ValueError("Add a remark for the Breakdown")
        return self


class IssueUpdate(BaseModel):
    assignment_mode: Literal["auto", "retain", "manual"] | None = None
    assigned_to: UUID | None = None
    vertical: str | None = Field(default=None, max_length=120)
    subcategory: str | None = Field(default=None, max_length=160)
    serial_no: str | None = Field(default=None, max_length=120)
    supplier_maker: str | None = Field(default=None, max_length=160)
    unit_count: int | None = Field(default=None, ge=1, le=100000)
    equipment_running: bool | None = None
    description: str | None = Field(default=None, max_length=4000)
    severity: str | None = None
    occurred_at: datetime | None = None
    etc_at: datetime | None = None
    impact: str | None = None
    change_reason: str | None = Field(default=None, max_length=500)

    @field_validator("severity", mode="before")
    @classmethod
    def normalize_severity(cls, value: Any) -> Any:
        return None if value is None else validate_issue_severity(value)


class IssueDeleteRequest(BaseModel):
    reason: str = Field(min_length=8, max_length=500)
    confirm_ticket: str = Field(min_length=1, max_length=80)


class IssueDeletionRequestCreate(BaseModel):
    reason: str = Field(min_length=8, max_length=500)
    confirm_ticket: str = Field(min_length=1, max_length=80)


class IssueDeletionReview(BaseModel):
    approved: bool
    reason: str = Field(default="", max_length=500)

    @model_validator(mode="after")
    def require_rejection_reason(self) -> "IssueDeletionReview":
        if not self.approved and len(self.reason.strip()) < 3:
            raise ValueError("Add a reason before rejecting this deletion request")
        return self


class IssueRestoreRequest(BaseModel):
    reason: str = Field(min_length=8, max_length=500)


class IssueExportSelection(BaseModel):
    issue_ids: list[UUID] = Field(max_length=20_000)


class AssignmentRequest(BaseModel):
    assignee_text: str | None = None          # display name; used only when assigned_to is not sent
    assigned_to: UUID | None = None           # the Assignee's user id (preferred)
    vendor: dict[str, Any] | None = None
    note: str | None = None


class BulkAssignRequest(BaseModel):
    """Assign many tickets to one Assignee in a single transaction (O&M Head)."""
    issue_ids: list[UUID] = Field(min_length=1, max_length=500)
    assigned_to: UUID
    reassign: bool = False                    # also move tickets that already have a different assignee
    note: str | None = Field(default=None, max_length=1000)


class ProgressRequest(BaseModel):
    note: str = Field(min_length=1, max_length=4000)
    parts: str | None = None
    hours: float | None = Field(default=None, ge=0)
    inventory_item_id: str | None = None
    quantity: float | None = Field(default=None, gt=0)
    work_date: date | None = None
    day_status: str = Field(default="Worked", max_length=80)
    next_step: str | None = Field(default=None, max_length=1000)
    next_expected_on: date | None = None
    step_ids_done: list[UUID] = Field(default_factory=list, max_length=100)

    @field_validator("day_status")
    @classmethod
    def validate_day_status(cls, value: str) -> str:
        allowed = {
            "Worked", "Waiting for parts", "Waiting for vendor",
            "Waiting for shutdown or access", "Weather or site condition", "No work today",
        }
        if value not in allowed:
            raise ValueError("Choose a valid daily work status")
        return value


class ResolveRequest(BaseModel):
    note: str | None = None
    # The resolution is optional: a ticket can be resolved with no root cause, corrective
    # action or fix photos. What is sent is still stored and capped.
    root_cause: str = Field(default="", max_length=4000)
    corrective_action: str = Field(default="", max_length=4000)
    evidence_ids: list[str] = Field(default_factory=list, max_length=10)
    fixed_on: date | None = None
    remark: str | None = Field(default=None, max_length=4000)


class IssueStepCreate(BaseModel):
    title: str = Field(min_length=1, max_length=255)
    position: int | None = Field(default=None, ge=0, le=1000)


class IssueStepUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=255)
    position: int | None = Field(default=None, ge=0, le=1000)
    done: bool | None = None
    done_on: date | None = None
    remark: str | None = Field(default=None, max_length=1000)


class IssueETCUpdate(BaseModel):
    new_etc: datetime
    reason: str = Field(min_length=1, max_length=4000)


class IssueDatesUpdate(BaseModel):
    """Change an issue's start date (occurred_at) and/or deadline (etc_at). O&M Head or the assigned Assignee only."""
    occurred_at: datetime | None = None
    etc_at: datetime | None = None
    reason: str = Field(min_length=3, max_length=4000)


class IssueDeadlinesUpdate(BaseModel):
    """Default deadline (hours after a ticket is raised) for new Critical and Medium tickets. O&M Head only."""
    critical_hours: int = Field(ge=1, le=24 * 90)
    medium_hours: int = Field(ge=1, le=24 * 90)
    # Optional: a client that predates Low being its own level leaves Low's deadline alone
    # rather than resetting it.
    low_hours: int | None = Field(default=None, ge=1, le=24 * 90)
    apply_to_open: bool = False   # also move open tickets that still carry the old default
    dry_run: bool = False         # report what would change; save nothing


ISSUE_MESSAGE_INTENTS = {"update", "work_done", "question", "blocked", "confirm"}


class IssueCommentReview(BaseModel):
    """An acknowledgement of a reported update, optionally carrying the next step."""

    next_step: str | None = Field(default=None, max_length=2000)


class IssueCommentCreate(BaseModel):
    message: str = Field(default="", max_length=4000)
    evidence_ids: list[str] = Field(default_factory=list, max_length=10)
    intent: str = Field(default="update", max_length=20)

    @field_validator("intent", mode="before")
    @classmethod
    def validate_intent(cls, value: Any) -> Any:
        value = (value or "update").strip() if isinstance(value, str) or value is None else value
        if value not in ISSUE_MESSAGE_INTENTS:
            raise ValueError("intent must be update, work_done, question, blocked or confirm")
        return value


class IssueStatusRequest(BaseModel):
    status: str
    note: str | None = None


class StepBackRequest(BaseModel):
    """Move a ticket back one workflow stage; the reason is kept in the ticket history."""
    reason: str = Field(min_length=3, max_length=1000)


class ReopenRequest(BaseModel):
    reason: str | None = None


class CloseRequest(BaseModel):
    note: str | None = None
    closure: dict[str, Any] = Field(default_factory=dict)
    direct: bool = False                      # Legacy O&M Head-only close without the resolution step
    remark: str | None = Field(default=None, max_length=2000)
    resolved: bool | None = None

    @model_validator(mode="after")
    def require_close_flow_remark(self) -> "CloseRequest":
        if self.resolved is not None and not (self.remark or "").strip():
            raise ValueError("Add a remark before closing this issue")
        return self


class IssueOut(BaseModel):
    model_config=ConfigDict(from_attributes=True)
    id: UUID
    ticket_no: str
    plant_id: UUID | None
    vertical: str | None
    subcategory: str | None
    serial_no: str | None = None
    supplier_maker: str | None = None
    unit_count: int | None = None
    equipment_running: bool | None = None
    description: str
    severity: str
    status: str
    occurred_at: datetime | None
    created_at: datetime
    updated_at: datetime
    etc_at: datetime | None
    fixed_on: date | None = None
    closed_on: date | None = None
    assignee_text: str | None
    assigned_to: UUID | None
    impact: str | None
    photo_count: int
    vendor: dict[str, Any] | None
    closure: dict[str, Any] | None
    source_task: str | None
    reopened_from: str | None
    reopen_count: int
    deleted_at: datetime | None = None
    deletion_reason: str | None = None
    equipment_rank: int | None = None
    action_count: int | None = None
    latest_action: dict[str, Any] | None = None
    action_search: str | None = None

    @field_validator("severity", mode="before")
    @classmethod
    def normalize_legacy_severity(cls, value: Any) -> Any:
        return normalize_issue_severity(value)

    evidence: list[dict[str, Any]] = Field(default_factory=list)
