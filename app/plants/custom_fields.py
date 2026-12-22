"""The ONE validator for ``plants.custom_fields``, shared by the plant API and the import API.

Two byte-identical copies of this function used to live in ``app/plants/schemas.py`` and
``app/imports/schemas.py``. They had to be edited in lockstep and nothing enforced that, so a
rule added to one could silently be missing from the other -- and the import API is the wider
door of the two. One module, imported by both, removes that whole class of drift.

It is a PURE function: it never touches the database. Several call sites depend on that
(``PlantBase``/``PlantUpdate`` field validators run with no session in scope), so existence
checks -- is this a real account, is it a Site Engineer, is it already listed on this plant --
belong in the router/service layer, not here. All this does is shape and type checking.
"""
from __future__ import annotations

from typing import Any
from uuid import UUID


def _validated_user_id(value: Any, label: str, index: int) -> str | None:
    """A register entry's optional link to a portal account.

    ``None`` means "store no link": the caller drops the key entirely rather than writing an
    explicit null, so an entry that never had one keeps exactly the four keys it always had.
    """
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise ValueError(f"{label} {index} account link must be text")
    try:
        return str(UUID(value.strip()))
    except (ValueError, AttributeError, TypeError) as exc:
        raise ValueError(f"{label} {index} account link must be a valid account id") from exc


def validate_custom_fields(value: dict[str, Any] | None) -> dict[str, Any] | None:
    if value is None:
        return None
    fields = dict(value)
    if "security_guard" in fields and fields["security_guard"] is not None:
        guard = fields["security_guard"]
        if not isinstance(guard, dict):
            raise ValueError("security_guard must be an object")
        guard = dict(guard)
        name = guard.get("guard_name", "")
        mobile = guard.get("mobile_no", "")
        if not isinstance(name, str) or not isinstance(mobile, str):
            raise ValueError("Guard name and mobile number must be text")
        name = name.strip()
        mobile = mobile.strip()
        if len(name) > 160:
            raise ValueError("Guard name must be 160 characters or fewer")
        if mobile and (len(mobile) != 10 or not mobile.isascii() or not mobile.isdigit()):
            raise ValueError("Guard mobile number must contain exactly 10 digits")
        guard["guard_name"] = name
        guard["mobile_no"] = mobile
        fields["security_guard"] = guard

    if "security_contacts" in fields and fields["security_contacts"] is not None:
        contacts = fields["security_contacts"]
        if not isinstance(contacts, dict):
            raise ValueError("security_contacts must be an object")
        contacts = dict(contacts)
        for group, label in (("site_engineers", "Site engineer"), ("guards", "Guard")):
            people = contacts.get(group, [])
            if not isinstance(people, list):
                raise ValueError(f"{group} must be a list")
            validated = []
            linked_user_ids: set[str] = set()
            for index, person in enumerate(people, start=1):
                if not isinstance(person, dict):
                    raise ValueError(f"{label} {index} must be an object")
                person = dict(person)
                name = person.get("name", "")
                mobile = person.get("mobile_no", "")
                shift = person.get("shift", "day")
                if not isinstance(name, str) or not isinstance(mobile, str) or not isinstance(shift, str):
                    raise ValueError(f"{label} {index} fields must be text")
                name = name.strip()
                mobile = mobile.strip()
                shift = shift.strip().lower()
                if not name and not mobile:
                    continue
                if not name:
                    raise ValueError(f"{label} {index} name is required")
                if len(name) > 160:
                    raise ValueError(f"{label} {index} name must be 160 characters or fewer")
                if mobile and (len(mobile) != 10 or not mobile.isascii() or not mobile.isdigit()):
                    raise ValueError(f"{label} {index} mobile number must contain exactly 10 digits")
                if shift not in {"day", "night"}:
                    raise ValueError(f"{label} {index} shift must be day or night")
                person["name"] = name
                person["mobile_no"] = mobile
                person["shift"] = shift
                if group == "site_engineers":
                    # Who this engineer reports to -- optional free text, shown as its own column
                    # next to "Site Engineer" on the register. Guards have no such field.
                    reporting_manager = person.get("reporting_manager", "")
                    if not isinstance(reporting_manager, str):
                        raise ValueError(f"{label} {index} reporting manager must be text")
                    reporting_manager = reporting_manager.strip()
                    if len(reporting_manager) > 160:
                        raise ValueError(
                            f"{label} {index} reporting manager must be 160 characters or fewer"
                        )
                    person["reporting_manager"] = reporting_manager
                    # The optional link to the portal account this entry is for. Absent means a
                    # free-text entry -- someone with no login -- which is still a valid row:
                    # the register holds more engineers than the portal holds accounts.
                    user_id = _validated_user_id(person.get("user_id"), label, index)
                    if user_id is None:
                        # Written back as an ABSENT key, never an explicit null, so an entry that
                        # never carried a link keeps exactly the keys it has always had.
                        person.pop("user_id", None)
                    else:
                        if user_id in linked_user_ids:
                            raise ValueError(
                                "One account cannot be listed twice as a Site Engineer on the "
                                "same plant"
                            )
                        linked_user_ids.add(user_id)
                        person["user_id"] = user_id
                elif "user_id" in person:
                    # Guards have no portal account, so there is nothing to link them to. Silently
                    # dropping the key would hide a caller writing to the wrong list.
                    raise ValueError(f"{label} {index} cannot be linked to an account")
                validated.append(person)
            contacts[group] = validated
        fields["security_contacts"] = contacts
    return fields
