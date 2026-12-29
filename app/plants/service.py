from __future__ import annotations

import re
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.models import Plant, User, UserPlantAssignment
from app.plants.codes import find_plant_by_code, normalize_site_code
from app.plants.repository import PlantRepository
from app.plants.schemas import PlantCreate, PlantUpdate, SecurityContactMove

SECURITY_GROUPS = {"engineer": "site_engineers", "guard": "guards"}

# Why a register sync ran, for the audit entry and the message the UI shows. Not a status and not
# stored on the plant -- it only describes which workflow asked for the reconciliation.
SYNC_REASONS = (
    "access_edit",        # Settings -> Edit role changed this person's plants
    "plant_team_edit",    # Settings -> Plant & engineer assignments changed this plant's team
    "relocation_confirm", # a plant access request was confirmed
    "role_change",        # the person is no longer a Site Engineer
    "deactivated",        # the person's login was disabled
    "account_removed",    # the account itself was deleted from the portal
    "transfer",           # a manual Transfer / move of a linked engineer
)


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


def site_engineer_rows(fields: Any) -> list[dict[str, Any]]:
    """One plant's ``custom_fields.security_contacts.site_engineers``, or an empty list.

    Tolerant on purpose: ``custom_fields`` is free-form JSON that predates the register, so a
    plant may hold no ``security_contacts`` key, a null one, or a non-list under this key.
    """
    if not isinstance(fields, dict):
        return []
    contacts = fields.get("security_contacts")
    if not isinstance(contacts, dict):
        return []
    people = contacts.get("site_engineers")
    return list(people) if isinstance(people, list) else []


def entry_user_id(entry: Any) -> str | None:
    """The account a register entry is linked to, as a canonical string, or ``None``."""
    if not isinstance(entry, dict):
        return None
    value = entry.get("user_id")
    if not value:
        return None
    try:
        return str(UUID(str(value).strip()))
    except (ValueError, AttributeError, TypeError):
        # A link that is not a usable id is treated as no link rather than raising: this runs on
        # stored data, and refusing to read a plant would take the register down for everyone.
        return None


def find_engineer_entry(fields: Any, user_id: UUID | str | None, display_name: str | None) -> int | None:
    """Where this engineer sits in one plant's register, or ``None``.

    **Matching order is always the account link first, then the name.** A row that already
    carries a ``user_id`` is never matched by name -- the link is the stronger statement of who
    the row is, and name-matching past it is exactly how one person's mobile number ends up
    carried to another person's plant. Two engineers whose names normalize alike (the register
    holds ~90 hand-typed rows) are told apart only by the link.
    """
    people = site_engineer_rows(fields)
    wanted = str(user_id).strip() if user_id else ""
    if wanted:
        try:
            wanted = str(UUID(wanted))
        except ValueError:
            wanted = ""
    if wanted:
        for index, person in enumerate(people):
            if entry_user_id(person) == wanted:
                return index
    needle = normalized_person_name(display_name)
    if not needle:
        return None
    for index, person in enumerate(people):
        if not isinstance(person, dict):
            continue
        if entry_user_id(person) is not None:
            continue  # linked to SOME account; if it were this one, the pass above found it
        if normalized_person_name(person.get("name")) == needle:
            return index
    return None


def _entry_has_details(entry: Any) -> bool:
    """Does this entry carry anything worth carrying to a new plant?"""
    if not isinstance(entry, dict):
        return False
    return bool(str(entry.get("mobile_no") or "").strip()
                or str(entry.get("reporting_manager") or "").strip())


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

        **A manual move of a LINKED engineer moves their login access too.** The whole entry
        travels, ``user_id`` included, and in the same transaction the engineer's
        ``user_plant_assignments`` row for the source plant is replaced by one for the
        destination. Leaving the login behind is what let the two records diverge in the first
        place, and a register that says one thing while the account says another is worse than
        either answer alone.

        **A manual move of an UNLINKED (free-text) person touches only the register**, because
        there is no account to move -- about ninety engineers are on the register and some have no
        login at all. Guards are never linked and never hold access, so a guard move is always
        register-only.

        The caller is told which of the two happened (``access_moved`` in the returned summary) so
        the confirmation can say so; see app/plants/router.py.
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

        source.custom_fields = source_fields
        destination.custom_fields = destination_fields
        self.db.add(source)
        self.db.add(destination)

        # The login half of the move, for a linked engineer only (see this method's docstring).
        access_moved = False
        linked_user_id = entry_user_id(person) if data.kind == "engineer" else None
        if linked_user_id:
            account = self.db.get(User, UUID(linked_user_id))
            if account is not None and account.role == "Site Engineer":
                existing = self.db.get(UserPlantAssignment, (account.id, source.id))
                if existing is not None:
                    self.db.delete(existing)
                if self.db.get(UserPlantAssignment, (account.id, destination.id)) is None:
                    self.db.add(UserPlantAssignment(
                        user_id=account.id, plant_id=destination.id, assignment_role="Site Engineer",
                    ))
                access_moved = True

        # Both rows, then ONE commit: a failure on either plant leaves both as they were.
        try:
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise
        self.db.refresh(source)
        self.db.refresh(destination)
        return source, destination, person, access_moved


    # ── The register reconciler ──────────────────────────────────────────────────────────
    #
    # ONE canonical path from "which plants does this Site Engineer's login cover" to "which
    # plants list them on the Site Engineer & Security register". Every workflow that can change
    # a Site Engineer's plants routes through here, so the two records cannot drift:
    #
    #   * Settings -> Edit role            (app/users/router.py: update_access)
    #   * Settings -> Plant & engineer     (app/users/router.py: update_plant_team)
    #   * Register -> Pending requests     (app/relocation/router.py: confirm_relocation_request)
    #   * Disable / role change / delete   (leavers; see users/router.py)
    #
    # It REPLACED `sync_site_engineer_register_on_reassignment`, which paired removed and added
    # plants positionally (`zip(removed_plant_ids, added_plant_ids)`). Neither list had a defined
    # order -- the removed ids came back from an unordered SELECT -- so when more than one plant
    # changed at once, which destination received the entry holding the mobile number and
    # reporting manager was arbitrary, and the register could end up with the details on the
    # wrong plant. Reconciling against the whole target set has no pairing to get wrong.

    def _engineer_register_locations(
        self, user_id: UUID | None, display_name: str | None,
    ) -> dict[UUID, int]:
        """Every plant that lists this engineer, as ``{plant_id: index in site_engineers}``.

        One query over ``(id, custom_fields)``. The register is per-plant JSON with no index on
        who is in it, so "where is this person listed" cannot be a WHERE clause; this reads the
        column for every plant and matches in Python. That is bounded by the plant count (44
        today), not by anything that grows with issues, photos or work records, and it is the
        read a removal from EVERY plant needs anyway. Rows are not locked here -- the caller
        locks the ones it is about to write.
        """
        found: dict[UUID, int] = {}
        for plant_id, fields in self.db.execute(select(Plant.id, Plant.custom_fields)).all():
            index = find_engineer_entry(fields, user_id, display_name)
            if index is not None:
                found[plant_id] = index
        return found

    @staticmethod
    def _write_site_engineers(plant: Plant, people: list[dict[str, Any]]) -> None:
        """Store one plant's engineer list, MERGED: every other custom_fields key survives.

        A whole-object overwrite here would let a sync drop `design_link`, `liasoning` or the
        guards -- so the dicts are rebuilt layer by layer instead, the same guarantee
        ``set_security_contacts`` makes for the editor's own write.
        """
        fields = dict(plant.custom_fields or {})
        contacts = dict(fields.get("security_contacts") or {})
        contacts["site_engineers"] = people
        contacts.setdefault("guards", [])
        fields["security_contacts"] = contacts
        plant.custom_fields = fields

    def sync_engineer_register(
        self,
        user_id: UUID,
        display_name: str,
        *,
        target_plant_ids: set[UUID],
        reason: str,
    ) -> dict[str, list[dict[str, Any]]]:
        """Make the register agree with this Site Engineer's login access.

        ``target_plant_ids`` is where the engineer should be listed AFTER the change -- the whole
        set, not a delta. An empty set means "remove them everywhere", which is what a disabled
        login, a role changed away from Site Engineer, or a deleted account means.

        What it does, per plant:

        * **gained** -- if an entry is being given up at a plant they are losing, the WHOLE entry
          moves across (mobile number, shift, reporting manager and account link together).
          Otherwise a new entry is created, carrying the mobile number and reporting manager from
          this engineer's most detailed existing entry anywhere on the register, and falling back
          to blanks only when they genuinely have none.
        * **lost** -- the entry is removed from that plant.
        * **kept** -- untouched, including whatever someone typed into it.

        Every affected plant row is locked with ``with_for_update()`` ordered by ``Plant.id`` (one
        lock order, so two of these running at once cannot deadlock), and all of it happens in the
        caller's transaction: **this does not commit.** ``update_access`` and ``update_plant_team``
        write the assignment rows, this sync and their audit entry as one unit, and committing
        here would break that atomicity.

        Returns ``{"added": [...], "moved": [...], "removed": [...]}`` -- each a list of
        ``{"plant_id", "site_code", "entry"}`` (``moved`` also carries ``"from_site_code"``) -- so
        the caller can write an audit entry, build the message the operator reads, and, for a
        leaver, keep the removed entries verbatim for an undo.
        """
        if reason not in SYNC_REASONS:
            raise ValueError(f"Unknown register sync reason: {reason}")
        changes: dict[str, list[dict[str, Any]]] = {"added": [], "moved": [], "removed": []}
        clean_name = " ".join(str(display_name or "").split())[:160]
        wanted = {plant_id for plant_id in (target_plant_ids or set()) if plant_id}
        # The session runs with autoflush=False, and the SELECT below uses populate_existing, which
        # refreshes each row from the database and so DISCARDS an unflushed change. Without this
        # flush, syncing two engineers in one request (update_plant_team does exactly that) threw
        # away the first engineer's entry. Flushing only writes to the open transaction; the caller
        # still owns the commit.
        self.db.flush()
        located = self._engineer_register_locations(user_id, clean_name)
        affected = set(located) | wanted
        if not affected:
            return changes

        locked = {
            plant.id: plant
            for plant in self.db.scalars(
                select(Plant)
                .where(Plant.id.in_(affected))
                .order_by(Plant.id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        }
        # A target plant that no longer exists is dropped rather than failing the whole sync:
        # the caller has already validated its own plant ids, and a plant deleted underneath us
        # is not a reason to refuse to tidy the other plants.
        wanted = {plant_id for plant_id in wanted if plant_id in locked}

        # Work through plants in SITE CODE order, not id order. A plant id is a random UUID, so
        # ordering by it decides arbitrarily which of two newly covered plants receives the entry
        # carrying the engineer's mobile number -- the same change applied to the same plants would
        # land differently depending on values nobody chose. Site code is stable, meaningful and
        # what the operator sees. The lock SELECT above keeps ordering by Plant.id: that is the
        # single lock order two concurrent syncs rely on, and it is independent of this.
        def in_site_code_order(plant_ids):
            return sorted(plant_ids, key=lambda pid: (locked[pid].site_code or "", str(pid)))

        # Re-derive positions from the LOCKED rows: the unlocked scan above may be a moment stale.
        positions = {
            plant_id: index
            for plant_id, plant in locked.items()
            if (index := find_engineer_entry(plant.custom_fields, user_id, clean_name)) is not None
        }

        # 1. Give up the plants they no longer cover, keeping the entries to carry across.
        carried: list[dict[str, Any]] = []
        for plant_id in in_site_code_order(set(positions) - wanted):
            plant = locked[plant_id]
            people = [dict(person) if isinstance(person, dict) else person
                      for person in site_engineer_rows(plant.custom_fields)]
            entry = people.pop(positions[plant_id])
            self._write_site_engineers(plant, people)
            self.db.add(plant)
            record = {"plant_id": str(plant_id), "site_code": plant.site_code, "entry": dict(entry)}
            changes["removed"].append(record)
            carried.append(record)

        # 2. The details to seed a brand-new entry with: the richest entry this engineer has
        #    anywhere, so a new plant does not start blank when the portal already knows their
        #    number. Entries being given up come first -- those are a move, not a guess.
        template: dict[str, Any] = {}
        for candidate in ([record["entry"] for record in carried]
                          + [site_engineer_rows(locked[pid].custom_fields)[positions[pid]]
                             for pid in in_site_code_order(set(positions) & wanted)]):
            if _entry_has_details(candidate):
                template = candidate
                break

        # 3. Take up the plants they now cover.
        for plant_id in in_site_code_order(wanted - set(positions)):
            plant = locked[plant_id]
            people = [dict(person) if isinstance(person, dict) else person
                      for person in site_engineer_rows(plant.custom_fields)]
            if carried:
                source = carried.pop(0)
                entry = dict(source["entry"])
                moved_from = source["site_code"]
            else:
                entry = {
                    "mobile_no": str(template.get("mobile_no") or ""),
                    "shift": template.get("shift") if template.get("shift") in {"day", "night"} else "day",
                    "reporting_manager": str(template.get("reporting_manager") or ""),
                }
                moved_from = None
            entry["name"] = clean_name
            entry["user_id"] = str(user_id)
            people.append(entry)
            self._write_site_engineers(plant, people)
            self.db.add(plant)
            record = {"plant_id": str(plant_id), "site_code": plant.site_code, "entry": dict(entry)}
            if moved_from:
                record["from_site_code"] = moved_from
                changes["moved"].append(record)
                # A carried entry is a move, not a removal plus an addition: report it once.
                changes["removed"] = [
                    row for row in changes["removed"] if row["site_code"] != moved_from
                ]
            else:
                changes["added"].append(record)

        # 4. Adopt the plants they already cover but are not yet linked on, so the next sync
        #    matches on the link instead of falling back to the name.
        for plant_id in in_site_code_order(set(positions) & wanted):
            plant = locked[plant_id]
            people = [dict(person) if isinstance(person, dict) else person
                      for person in site_engineer_rows(plant.custom_fields)]
            index = positions[plant_id]
            entry = people[index]
            if isinstance(entry, dict) and entry_user_id(entry) is None:
                entry["user_id"] = str(user_id)
                people[index] = entry
                self._write_site_engineers(plant, people)
                self.db.add(plant)

        return changes

    def register_entry_summary(self, changes: dict[str, list[dict[str, Any]]]) -> str:
        """One sentence for the operator, from what ``sync_engineer_register`` reported."""
        parts = []
        if changes.get("moved"):
            parts.extend(
                f"moved from {row.get('from_site_code')} to {row['site_code']}"
                for row in changes["moved"]
            )
        if changes.get("added"):
            parts.append("added at " + ", ".join(row["site_code"] for row in changes["added"]))
        if changes.get("removed"):
            parts.append("removed from " + ", ".join(row["site_code"] for row in changes["removed"]))
        return "Register entry " + "; ".join(parts) + "." if parts else ""
