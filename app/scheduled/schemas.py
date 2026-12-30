from __future__ import annotations

from datetime import date
from pydantic import BaseModel, Field, field_validator, model_validator
from typing import Literal
from uuid import UUID

from app.pmplan.cycle import in_pm


ALLOWED_ASSETS = {
    "Inverter", "Module", "Transformer", "Aux. Transformer", "VCB Panel", "VCB-Kiosk",
    "ACCB Panel", "Switchyard - Plant side", "Switchyard", "Transmission line",
    "RMS", "WMS", "CCTV", "Boundary wall", "String", "Earthing", "LA", "Water pipe line",
    "Vegetation", "Modules cleaning", "ABT meters", "Street Light", "MMS", "BIKE", "Piling and Foundation", "Other",
    "MCCB", "OLTC(RTCC)", "4 Pole", "VCB - GSS side", "4 Pole - GSS side",
    "Miscellaneous", "ACDB","UPS", "Robot", "PV Area", 
}
ALLOWED_FREQUENCIES = {"Daily", "Weekly", "Monthly", "Quarterly", "Half-yearly", "Annual"}


#: Why a Module Cleaning day was "Not done". The portal offers exactly these, in this order
#: (``NOT_DONE_REASONS`` in ``assets/js/operations-calendar.js``), and
#: ``washing_daily_reports.exception_reason`` is ``varchar(80)``, so every value must fit in 80
#: characters. One alias for the three requests that accept a reason: they were three separate
#: Literals and had to be edited together.
#:
#: **Nothing is ever removed from this list.** The column also holds free text written before a
#: reason was offered here, and dropping a value would make an existing record fail validation
#: the next time it is edited.
#:
#: Being on this list does not excuse a zero-table day from the compliance score: that is the
#: separate, O&M-Head-managed ``washing_excused_reasons`` setting
#: (``DEFAULT_EXCUSED_REASONS`` in ``app/scheduled/washing_cycles.py``).
WashingExceptionReason = Literal[
    "Rain",
    "Water shortage",
    "Water pipeline connection pending",
    "Water flexible pipe unavailable",
    "High water tanker rates",
    "MOP unavailable",
    "Water tank fitting pending",
    "Machine breakdown",
    "Access restriction",
    "Safety stand-down",
    "Cycle Gap",
    "Other",
]


class ProblemTaskCreate(BaseModel):
    plant_id: str
    asset: str
    problem: str | None = Field(default=None, max_length=255)
    task_name: str = Field(min_length=2, max_length=255)
    frequency: str
    due_on: date
    assignee: str | None = Field(default=None, max_length=255)
    sop: str | None = None
    safety: str | None = None
    tools: str | None = None
    duration: str | None = Field(default=None, max_length=120)

    @field_validator("asset")
    @classmethod
    def asset_allowed(cls, value: str) -> str:
        if value not in ALLOWED_ASSETS:
            raise ValueError("Unsupported maintenance category")
        if not in_pm(value):
            raise ValueError(f"{value} is no longer part of Preventive Maintenance")
        return value

    @field_validator("frequency")
    @classmethod
    def frequency_allowed(cls, value: str) -> str:
        if value not in ALLOWED_FREQUENCIES:
            raise ValueError("Unsupported recurrence frequency")
        return value


class TaskCompletion(BaseModel):
    completed_on: date
    readings: str | None = None
    remarks: str | None = None
    anomaly: bool = False
    checklist: list[str] = Field(default_factory=list)


class TaskReassign(BaseModel):
    assignee: str = Field(min_length=1, max_length=255)
    assignee_user_id: str | None = None


class TaskIssueLink(BaseModel):
    ticket_no: str = Field(min_length=1, max_length=80)


class TaskScheduleEdit(BaseModel):
    """Edit an open Preventive Maintenance task's schedule (O&M Head)."""
    name: str | None = Field(default=None, min_length=1, max_length=255)
    frequency: str | None = None
    start_on: date | None = None
    due_on: date | None = None
    quantity: int | None = Field(default=None, ge=1, le=1000000)
    reason: str | None = Field(default=None, max_length=4000)
    assignee: str | None = Field(default=None, max_length=255)
    sop: str | None = None
    safety: str | None = None
    tools: str | None = None
    duration: str | None = Field(default=None, max_length=120)
    steps: list[str] | None = Field(default=None, max_length=80)
    apply_to_similar: bool = False

    @field_validator("steps")
    @classmethod
    def validate_steps(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        cleaned=[]
        seen=set()
        for item in value:
            step=item.strip()
            if not step or len(step)>160:
                raise ValueError("Each task step must contain 1-160 characters")
            normalized=step.casefold()
            if normalized in seen:
                raise ValueError("Task steps must be unique")
            seen.add(normalized)
            cleaned.append(step)
        return cleaned


class PMFollowUpCreate(BaseModel):
    how: Literal["Called", "Messaged", "Visited"]
    spoke_to: str | None = Field(default=None, max_length=255)
    outcome: Literal[
        "Will finish by the promised date",
        "Blocked: waiting for shutdown",
        "Blocked: waiting for parts",
        "Blocked: no access",
        "Could not reach anyone",
    ]
    promised_on: date | None = None
    next_follow_up_on: date | None = None
    note: str | None = Field(default=None, max_length=4000)


class TaskUnitPlanEdit(BaseModel):
    total_units: int = Field(ge=1, le=500)
    units_per_day: int = Field(ge=1, le=500)


class WashingPhotoPolicyRequest(BaseModel):
    required: bool


class WashingDailyPercentTargetRequest(BaseModel):
    # The share of the whole portfolio's tables that should be cleaned on a typical day. 50% would
    # mean clearing half the portfolio in a single day, which no plant's cycle calls for, so that
    # is kept as the ceiling rather than 100.
    percent: float = Field(gt=0, le=50)


MAX_TABLE_NUMBER = 5000   # the highest table number any washing request has ever accepted


class WashingSetupRequest(BaseModel):
    plant_id: UUID
    # Tables in ONE cycle. Unchanged: the target the compliance ratio is measured against.
    table_count: int = Field(ge=1, le=MAX_TABLE_NUMBER)
    # The plant's FIRST table number (migration 079). 1 means the familiar "tables 1 to N"; a plant
    # whose tables are numbered 301-506 on site sends table_start 301 with table_count 206.
    table_start: int = Field(default=1, ge=1, le=MAX_TABLE_NUMBER)
    assignee_user_id: UUID
    compliance_threshold_percent: int = Field(default=85, ge=1, le=100)
    fast_window_days: int = Field(default=7, ge=1, le=31)

    @model_validator(mode="after")
    def validate_range(self):
        last = self.table_start + self.table_count - 1
        if last > MAX_TABLE_NUMBER:
            raise ValueError(
                f"Tables {self.table_start}–{last} go past table {MAX_TABLE_NUMBER}, the highest "
                f"table number the portal records. Lower the first table number or the count."
            )
        return self


class WashingDailyReportRequest(BaseModel):
    plant_id: UUID
    tables_cleaned: int = Field(ge=0, le=5000)
    cleaned_table_codes: list[str] = Field(default_factory=list, max_length=5000)
    job_status: Literal["Done", "Not done"]
    exception_reason: WashingExceptionReason | None = None
    remarks: str | None = Field(default=None, max_length=4000)
    report_date: date | None = None
    # Mid-cycle re-cleaning (migration 048). It reuses this request, and so the existing review
    # workflow, rather than adding a second approval path: a Site Engineer's entry still waits for
    # confirmation and an O&M / Assignee entry is still saved confirmed as their own record.
    is_extra: bool = False

    @model_validator(mode="after")
    def validate_report(self):
        if self.is_extra and self.job_status != "Done":
            raise ValueError("Extra cleaning records work that was done")
        if self.job_status == "Not done" and self.exception_reason is None:
            raise ValueError("Choose an exception reason for work that was not done")
        if self.job_status == "Done" and self.exception_reason is not None:
            raise ValueError("An exception reason is only valid when the job was not done")
        if self.job_status == "Done" and self.cleaned_table_codes and len(set(self.cleaned_table_codes)) != self.tables_cleaned:
            raise ValueError("Select each cleaned table exactly once")
        if self.job_status == "Done" and self.tables_cleaned < 1:
            raise ValueError("Enter how many tables were cleaned")
        if self.job_status == "Not done" and (self.tables_cleaned or self.cleaned_table_codes):
            raise ValueError("A not-done exception cannot include cleaned tables")
        return self


def _check_table_numbers(numbers: list[int]) -> None:
    if any(number < 1 or number > 5000 for number in numbers):
        raise ValueError("Table numbers must be between 1 and 5000")
    if len(set(numbers)) != len(numbers):
        raise ValueError("A table can be listed only once in a day")


class WashingSheetEntry(BaseModel):
    """One day of a cycle sheet: cleaned tables, an optional inclusive table-number range, or an exception."""
    report_date: date
    tables_cleaned: int = Field(default=0, ge=0, le=5000)
    table_start: int | None = Field(default=None, ge=1, le=5000)
    table_end: int | None = Field(default=None, ge=1, le=5000)
    table_numbers: list[int] | None = Field(default=None, max_length=5000)
    job_status: Literal["Done", "Not done"]
    exception_reason: WashingExceptionReason | None = None
    remarks: str | None = Field(default=None, max_length=4000)
    # Explicit extra cleaning (migration 048). Between-cycle re-cleaning uses this flag through
    # the Extra Cleaning action; the sheet also uses it for work after Cycle 3 completes that day.
    is_extra: bool = False
    same_day_next_cycle: bool = False

    @model_validator(mode="after")
    def validate_entry(self):
        if self.is_extra and self.job_status != "Done":
            raise ValueError("Extra cleaning records work that was done")
        if self.same_day_next_cycle and (self.is_extra or self.job_status != "Done"):
            raise ValueError("A same-day next-cycle entry must record tables cleaned")
        if self.table_numbers is not None:
            if self.table_start is not None or self.table_end is not None:
                raise ValueError("Send either a table range or a list of table numbers, not both")
            _check_table_numbers(self.table_numbers)
            if self.job_status == "Done" and self.tables_cleaned != len(self.table_numbers):
                raise ValueError("Tables cleaned must match the listed table numbers")
            if self.job_status == "Not done" and self.table_numbers:
                raise ValueError("A not-done exception cannot include cleaned tables")
        if self.job_status == "Not done" and self.exception_reason is None:
            raise ValueError("Choose an exception reason for work that was not done")
        if self.job_status == "Done" and self.exception_reason is not None:
            raise ValueError("An exception reason is only valid when the job was not done")
        if self.job_status == "Done" and self.tables_cleaned < 1:
            raise ValueError("Enter how many tables were cleaned")
        if (self.table_start is None) != (self.table_end is None):
            raise ValueError("Enter both the first and last table numbers")
        if self.table_start is not None:
            if self.tables_cleaned != abs(self.table_end - self.table_start) + 1:
                raise ValueError("Tables cleaned must match the selected table-number range")
        if self.job_status == "Not done" and (self.tables_cleaned or self.table_start is not None):
            raise ValueError("A not-done exception cannot include cleaned tables")
        return self


class WashingSheetRequest(BaseModel):
    """Several days of one plant saved together (all or nothing)."""
    plant_id: UUID
    entries: list[WashingSheetEntry] = Field(min_length=1, max_length=62)


class WashingExcusedReasonsRequest(BaseModel):
    """The full list of reasons that excuse a 0-table day from the compliance score (replaces the current list)."""
    reasons: list[str] = Field(max_length=50)


class WashingExcusedReasonRequest(BaseModel):
    reason: str = Field(min_length=1, max_length=80)


class WashingReportReviewRequest(BaseModel):
    decision: Literal["Confirm", "Reject"]
    remarks: str | None = Field(default=None, max_length=4000)


class WashingBulkConfirmRequest(BaseModel):
    """Confirm several pending daily reports of one plant at once (all or nothing)."""
    plant_id: UUID
    report_ids: list[UUID] = Field(min_length=1, max_length=100)
    remarks: str | None = Field(default=None, max_length=4000)


class WashingReportUpdateRequest(BaseModel):
    """Edit a washing report. Omitted fields stay as they are."""
    report_date: date | None = None
    job_status: Literal["Done", "Not done"] | None = None
    tables_cleaned: int | None = Field(default=None, ge=0, le=5000)
    table_start: int | None = Field(default=None, ge=1, le=5000)
    table_end: int | None = Field(default=None, ge=1, le=5000)
    table_numbers: list[int] | None = Field(default=None, max_length=5000)
    exception_reason: WashingExceptionReason | None = None
    remarks: str | None = Field(default=None, max_length=4000)
    # Turn a marked "+ Extra cleaning" entry into an ordinary cleaning day, or back. Entries marked
    # extra never count towards compliance; cleaning done after the three cycles are complete is an
    # ordinary day. Work recorded as extra before the sheet accepted those days is converted with
    # this, rather than being left uncounted. O&M Head / washing Assignee only.
    is_extra: bool | None = None

    @model_validator(mode="after")
    def validate_range(self):
        if self.table_numbers is not None:
            if self.table_start is not None or self.table_end is not None:
                raise ValueError("Send either a table range or a list of table numbers, not both")
            _check_table_numbers(self.table_numbers)
            if self.tables_cleaned is not None and self.tables_cleaned != len(self.table_numbers):
                raise ValueError("Tables cleaned must match the listed table numbers")
            return self
        if (self.table_start is None) != (self.table_end is None):
            raise ValueError("Enter both the first and last table numbers")
        if self.table_start is not None:
            count = abs(self.table_end - self.table_start) + 1
            if self.tables_cleaned is not None and self.tables_cleaned != count:
                raise ValueError("Tables cleaned must match the selected table-number range")
        return self


class WashingCycleDates(BaseModel):
    cycle_no: int = Field(ge=1, le=3)
    start_date: date
    due_date: date


class WashingCycleScheduleRequest(BaseModel):
    """All three cycles of one month; with apply_to_future the same days repeat every month from this one."""
    month: str = Field(pattern=r"^\d{4}-(0[1-9]|1[0-2])$")
    cycles: list[WashingCycleDates] = Field(min_length=3, max_length=3)
    apply_to_future: bool = False


class WashingCycleDateRequest(BaseModel):
    """Move one cycle's start date or deadline. A null date resets it to the default (start 1st / 11th / 21st; deadline 10th / 20th / month-end)."""
    month: str = Field(pattern=r"^\d{4}-(0[1-9]|1[0-2])$")
    cycle_no: int = Field(ge=1, le=3)
    field: Literal["due", "start"] = "due"
    due_date: date | None = None
    start_date: date | None = None