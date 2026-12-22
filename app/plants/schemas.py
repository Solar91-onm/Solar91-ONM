from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

# One shared validator, imported rather than copied: this module and app/imports/schemas.py used
# to hold byte-identical duplicates that had to be edited in lockstep. Re-exported here because
# both module paths are the established import sites for it.
from app.plants.custom_fields import validate_custom_fields

__all__ = [
    "PlantBase", "PlantCreate", "PlantOut", "PlantUpdate", "SecurityContactMove",
    "SecurityContactMoveOut", "SecurityContactsUpdate", "validate_custom_fields",
]


class PlantBase(BaseModel):
    site_code: str = Field(min_length=1, max_length=80)
    plant_name: str = Field(min_length=1, max_length=255)
    project_company: str | None = None
    district: str | None = None
    discom: str | None = None
    address: str | None = Field(default=None, max_length=1000)
    location: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    dc_capacity_kw: float | None = None
    ac_capacity_kw: float | None = None
    commissioned_on: date | None = None
    status: str = "active"
    assigned_engineer: str | None = None
    supervisor: str | None = Field(default=None, max_length=160)
    custom_fields: dict[str, Any] = Field(default_factory=dict)

    @field_validator("site_code", mode="before")
    @classmethod
    def canonical_site_code(cls, value):
        from app.plants.codes import normalize_site_code

        return normalize_site_code(value)

    @field_validator("latitude")
    @classmethod
    def lat_range(cls, value):
        if value is not None and not -90 <= value <= 90:
            raise ValueError("latitude must be between -90 and 90")
        return value

    @field_validator("longitude")
    @classmethod
    def lon_range(cls, value):
        if value is not None and not -180 <= value <= 180:
            raise ValueError("longitude must be between -180 and 180")
        return value

    @field_validator("custom_fields")
    @classmethod
    def valid_custom_fields(cls, value):
        return validate_custom_fields(value)


class PlantCreate(PlantBase):
    address: str = Field(min_length=1, max_length=1000)

    @field_validator("address", mode="before")
    @classmethod
    def nonblank_address(cls, value):
        if isinstance(value, str):
            value = value.strip()
        if not value:
            raise ValueError("address is required")
        return value


class PlantUpdate(BaseModel):
    plant_name: str | None = None
    project_company: str | None = None
    district: str | None = None
    discom: str | None = None
    address: str | None = Field(default=None, max_length=1000)
    location: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    dc_capacity_kw: float | None = None
    ac_capacity_kw: float | None = None
    commissioned_on: date | None = None
    status: str | None = None
    assigned_engineer: str | None = None
    supervisor: str | None = Field(default=None, max_length=160)
    custom_fields: dict[str, Any] | None = None

    @field_validator("custom_fields")
    @classmethod
    def valid_custom_fields(cls, value):
        return validate_custom_fields(value)


class PlantOut(PlantBase):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    source: str
    created_at: datetime
    updated_at: datetime


class SecurityContactMove(BaseModel):
    """Move one site engineer or guard from the plant they are listed on to another plant.

    `index` is the person's position in the SOURCE plant's
    ``custom_fields.security_contacts.site_engineers`` / ``.guards`` array, which is the order the
    register renders. The person keeps their name, mobile number and shift; only which plant they
    are listed under changes.
    """

    from_site_code: str = Field(min_length=1, max_length=80)
    to_site_code: str = Field(min_length=1, max_length=80)
    kind: Literal["engineer", "guard"]
    index: int = Field(ge=0)


class SecurityContactMoveOut(BaseModel):
    """Both plants as they now stand, so the register can update the two rows without a reload.

    ``access_moved`` says which of the two kinds of move just happened: ``True`` when the person
    was linked to a Site Engineer account and their login access moved with the register entry,
    ``False`` when this was a free-text row (or a guard) and only the register changed. The
    confirmation text names the difference so the operator knows which one they did.
    """

    kind: Literal["engineer", "guard"]
    person: dict[str, Any]
    access_moved: bool = False
    from_plant: PlantOut
    to_plant: PlantOut


class SecurityContactsUpdate(BaseModel):
    """A single plant's security register (site engineers and guards).

    This is the payload for the security-contacts-only write: the O&M Head and Assignees edit the
    register from the Site Engineer & Security page without needing ``plants.manage`` (which would
    let them rewrite every plant field). The lists are validated with the SAME rules as the full
    ``custom_fields`` write, so names, 10-digit mobiles and day/night shifts stay consistent.
    """

    site_engineers: list[Any] = Field(default_factory=list)
    guards: list[Any] = Field(default_factory=list)

    @model_validator(mode="after")
    def _clean(self) -> "SecurityContactsUpdate":
        cleaned = validate_custom_fields({
            "security_contacts": {"site_engineers": self.site_engineers, "guards": self.guards}
        })
        contacts = (cleaned or {}).get("security_contacts") or {}
        self.site_engineers = contacts.get("site_engineers", [])
        self.guards = contacts.get("guards", [])
        return self

    def as_contacts(self) -> dict[str, Any]:
        return {"site_engineers": self.site_engineers, "guards": self.guards}