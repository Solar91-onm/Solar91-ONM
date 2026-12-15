from __future__ import annotations

import re

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.models import Plant, User
from app.plants.codes import find_plant_by_code, normalize_site_code
from app.plants.repository import PlantRepository
from app.plants.schemas import PlantCreate, PlantUpdate, SecurityContactMove

SECURITY_GROUPS = {"engineer": "site_engineers", "guard": "guards"}


def _invalidate_washing_overview_cache() -> None:
    from app.scheduled.washing_cycles import invalidate_overview_cache

    invalidate_overview_cache()


def normalized_person_name(value: str | None) -> str:
    """A hand-typed person's name reduced to what two spellings of it have in common.

    The register is typed in by hand across every site, so one engineer turns up as
    "Pranjal Dave", "pranjal  dave", "Pranjal Dave " and "Pranjal R. Dave" -- letter case, runs
    of spaces, the non-breaking spaces that arrive with a paste from Excel, and the dots and
    commas around an initial are all noise, and are removed here.

    Initials and middle names themselves are not noise: "Pranjal Dave" and "Pranjal R Dave" stay
    different names. Matching past that would risk carrying the wrong person's entry to another
    plant, which is worse than reporting no match and letting someone look.
    """
    cleaned = str(value or "").replace(" ", " ")
    cleaned = re.sub(r"[.,]+", " ", cleaned)
    return " ".join(cleaned.split()).casefold()


def listed_site_engineer_names(plant: Plant) -> list[str]:
    """The Site Engineer names a plant's register holds, in the order they are stored."""
    contacts = (plant.custom_fields or {}).get("security_contacts") or {}
    return [
        str(entry.get("name") or "").strip()
        for entry in (contacts.get("site_engineers") or [])
        if isinstance(entry, dict) and str(entry.get("name") or "").strip()
    ]


class PlantService:
    def __init__(self, db: Session): self.db=db; self.repo=PlantRepository(db)

    def create(self, data: PlantCreate, user: User):
        values = data.model_dump()
        values["site_code"] = normalize_site_code(values["site_code"])
        if find_plant_by_code(self.db, values["site_code"]):
            raise HTTPException(409, "A plant with this site code already exists")
        row = Plant(**values, source="api", created_by=user.id, legacy_payload={})
        try:
            created = self.repo.add(row)
        except IntegrityError as exc:
            self.db.rollback(); raise HTTPException(409, "A plant with this site code already exists") from exc
        _invalidate_washing_overview_cache()
        return created

    def update(self, plant_id, data: PlantUpdate):
        row=self.repo.by_id(plant_id)
        if not row: raise HTTPException(404,"Plant not found")
        for k,v in data.model_dump(exclude_unset=True).items(): setattr(row,k,v)
        updated = self.repo.save(row)
        _invalidate_washing_overview_cache()
        return updated

    def delete(self, plant_id):
        row=self.repo.by_id(plant_id)
        if not row: raise HTTPException(404,"Plant not found")
        self.repo.delete(row)
        _invalidate_washing_overview_cache()

    def set_security_contacts(self, plant_id, contacts: dict):
        """Replace only one plant's ``custom_fields.security_contacts``, leaving every other key.

        Merged server-side (not a whole-``custom_fields`` overwrite) so a stale client cannot drop
        design links, liasoning, or anything else. The legacy single-guard key is retired here to
        match the editor, which stores the register under ``security_contacts`` only.
        """
        row=self.repo.by_id(plant_id)
        if not row: raise HTTPException(404,"Plant not found")
        fields=dict(row.custom_fields or {})
        fields["security_contacts"]=contacts
        fields.pop("security_guard", None)
        row.custom_fields=fields
        return self.repo.save(row)

    def move_security_contact(self, data: SecurityContactMove):
        """Move one site engineer or guard from one plant's register to another's, atomically.

        People move between plants constantly, and until now the only way to record that was to
        delete the person from one plant and retype them on the other — two writes, either of which
        could be the one that fails, which loses or duplicates a person.

        This is ONE transaction over both plants: the person is popped from the source array and
        appended to the destination array, and a single commit stores both. If either write fails,
        neither is kept, so a person is never lost. `custom_fields` is merged rather than replaced,
        so every other key on both plants (design links, liasoning, anything else) survives.
        """
        group = SECURITY_GROUPS[data.kind]
        label = "site engineer" if data.kind == "engineer" else "guard"
        source = find_plant_by_code(self.db, data.from_site_code)
        if not source:
            raise HTTPException(404, f"No plant with site code {data.from_site_code}")
        destination = find_plant_by_code(self.db, data.to_site_code)
        if not destination:
            raise HTTPException(404, f"No plant with site code {data.to_site_code}")
        if source.id == destination.id:
            raise HTTPException(400, "Choose a different plant to move this person to")

        locked = self.db.scalars(
            select(Plant)
            .where(Plant.id.in_((source.id, destination.id)))
            .order_by(Plant.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        by_id = {plant.id: plant for plant in locked}
        source = by_id[source.id]
        destination = by_id[destination.id]

        source_fields = dict(source.custom_fields or {})
        source_contacts = dict(source_fields.get("security_contacts") or {})
        people = list(source_contacts.get(group) or [])
        if data.index >= len(people):
            raise HTTPException(400, f"This plant has no {label} at position {data.index + 1}")
        if not isinstance(people[data.index], dict):
            raise HTTPException(400, f"That {label} entry cannot be moved")
        person = dict(people.pop(data.index))

        destination_fields = dict(destination.custom_fields or {})
        destination_contacts = dict(destination_fields.get("security_contacts") or {})
        arriving = list(destination_contacts.get(group) or [])
        arriving.append(person)

        source_contacts[group] = people
        source_fields["security_contacts"] = source_contacts
        destination_contacts[group] = arriving
        destination_fields["security_contacts"] = destination_contacts

        # Both rows, then ONE commit: a failure on either plant leaves both as they were.
        source.custom_fields = source_fields
        destination.custom_fields = destination_fields
        self.db.add(source)
        self.db.add(destination)
        try:
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise
        self.db.refresh(source)
        self.db.refresh(destination)
        return source, destination, person

    def _move_named_site_engineer(self, source: Plant, destination: Plant, name: str) -> dict | None:
        """Pop the named Site Engineer's register entry from source and append it to destination.

        In-memory only -- the caller commits. Returns the moved entry, or ``None`` if no such
        entry existed there (nothing to move).
        """
        needle = normalized_person_name(name)
        source_fields = dict(source.custom_fields or {})
        source_contacts = dict(source_fields.get("security_contacts") or {})
        people = list(source_contacts.get("site_engineers") or [])
        index = next(
            (i for i, person in enumerate(people)
             if isinstance(person, dict) and normalized_person_name(person.get("name")) == needle),
            None,
        )
        if index is None:
            return None

        person = dict(people.pop(index))
        destination_fields = dict(destination.custom_fields or {})
        destination_contacts = dict(destination_fields.get("security_contacts") or {})
        arriving = list(destination_contacts.get("site_engineers") or [])
        arriving.append(person)

        source_contacts["site_engineers"] = people
        source_fields["security_contacts"] = source_contacts
        destination_contacts["site_engineers"] = arriving
        destination_fields["security_contacts"] = destination_contacts

        source.custom_fields = source_fields
        destination.custom_fields = destination_fields
        self.db.add(source)
        self.db.add(destination)
        return person

    def move_site_engineer_by_name(self, from_site_code: str, to_site_code: str, name: str):
        """Carry one named site engineer's register entry from one plant to another, if present.

        Used to apply a confirmed relocation request: the register has no user-id link, only a
        free-text name, so this is a best-effort match (case/whitespace-insensitive, first match)
        rather than the precise index-based move the "Move" button uses. When nothing matches,
        nothing is written -- the caller decides how to report that rather than this raising, since
        a request can still be legitimately confirmed even when the register has no such entry yet
        (for instance, the engineer was never added to it by name in the first place).

        Returns ``(source, destination, person | None)``.
        """
        source = find_plant_by_code(self.db, from_site_code)
        if not source:
            raise HTTPException(404, f"No plant with site code {from_site_code}")
        destination = find_plant_by_code(self.db, to_site_code)
        if not destination:
            raise HTTPException(404, f"No plant with site code {to_site_code}")
        if source.id == destination.id:
            raise HTTPException(400, "The source and destination plants must be different")

        locked = self.db.scalars(
            select(Plant)
            .where(Plant.id.in_((source.id, destination.id)))
            .order_by(Plant.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        by_id = {plant.id: plant for plant in locked}
        source = by_id[source.id]
        destination = by_id[destination.id]

        person = self._move_named_site_engineer(source, destination, name)
        try:
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise
        self.db.refresh(source)
        self.db.refresh(destination)
        return source, destination, person

    def _add_site_engineer_entry(self, plant: Plant, name: str) -> dict | None:
        """Put a Site Engineer into a plant's register by name, if not already listed there.

        In-memory only -- the caller commits. Returns the entry added, or ``None`` when that name
        is already listed there.
        """
        clean = " ".join(str(name or "").split())
        if not clean:
            return None
        fields = dict(plant.custom_fields or {})
        contacts = dict(fields.get("security_contacts") or {})
        people = list(contacts.get("site_engineers") or [])
        needle = normalized_person_name(clean)
        if any(isinstance(person, dict) and normalized_person_name(person.get("name")) == needle
               for person in people):
            return None

        entry = {"name": clean[:160], "mobile_no": "", "shift": "day", "reporting_manager": ""}
        people.append(entry)
        contacts["site_engineers"] = people
        fields["security_contacts"] = contacts
        plant.custom_fields = fields
        self.db.add(plant)
        return entry

    def add_site_engineer_entry(self, plant: Plant, name: str) -> dict | None:
        """Put a Site Engineer into a plant's register by name, if not already listed there.

        Used when a confirmed relocation found no entry to carry over: the engineer is genuinely
        at the destination now, so the register should say so rather than stay silent until
        someone remembers to add them. Only the name is known from the account -- the mobile
        number, shift and reporting manager are left blank for whoever keeps the register.

        Returns the entry added, or ``None`` when that name is already listed there.
        """
        entry = self._add_site_engineer_entry(plant, name)
        if entry is None:
            return None
        try:
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise
        self.db.refresh(plant)
        return entry

    def sync_site_engineer_register_on_reassignment(
        self, engineer_name: str, removed_plant_ids: list, added_plant_ids: list,
    ) -> None:
        """Carry a Site Engineer's register entry along with a direct plant-access edit.

        Used by the admin "User Management -> Access" flow (``update_access``), which can change
        a Site Engineer's plant list without going through a relocation request. Mirrors what a
        confirmed relocation request already does (``move_site_engineer_by_name`` /
        ``add_site_engineer_entry``), but does **not** commit -- ``update_access`` is one
        transaction together with the plant-assignment rewrite and its audit log, and splitting
        that into several commits would break the atomicity it promises.

        Removed and added plant ids are paired in order (the common case is one plant for one
        plant). A removed plant left unpaired keeps its register entry untouched -- a person is
        never silently dropped just because more plants were removed than added. An added plant
        left unpaired gets a blank entry (name only), so a plant newly assigned to this engineer
        shows them in the register immediately, same as `add_site_engineer_entry`'s fallback.
        """
        removed_plant_ids = [pid for pid in removed_plant_ids if pid]
        added_plant_ids = [pid for pid in added_plant_ids if pid]
        if not removed_plant_ids and not added_plant_ids:
            return

        all_ids = list(dict.fromkeys([*removed_plant_ids, *added_plant_ids]))
        locked = self.db.scalars(
            select(Plant)
            .where(Plant.id.in_(all_ids))
            .order_by(Plant.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        by_id = {plant.id: plant for plant in locked}

        pairs = list(zip(removed_plant_ids, added_plant_ids))
        paired_added = {to_id for _, to_id in pairs}

        for from_id, to_id in pairs:
            source = by_id.get(from_id)
            destination = by_id.get(to_id)
            if source is None or destination is None:
                continue
            person = self._move_named_site_engineer(source, destination, engineer_name)
            if person is None:
                # Nothing listed at the removed plant to carry over, but the engineer is
                # genuinely at the new plant now, so list them there all the same.
                self._add_site_engineer_entry(destination, engineer_name)

        # More additions than removals: the leftover added plants have no source to pair with.
        for to_id in added_plant_ids:
            if to_id in paired_added:
                continue
            destination = by_id.get(to_id)
            if destination is not None:
                self._add_site_engineer_entry(destination, engineer_name)