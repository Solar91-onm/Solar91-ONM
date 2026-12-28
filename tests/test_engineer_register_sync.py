"""``PlantService.sync_engineer_register``: the one path from login access to the register.

Solar91 keeps two records of which Site Engineer works at which plant -- ``user_plant_assignments``
(authoritative) and the free-text register in ``plants.custom_fields.security_contacts``. These
tests pin the reconciler that keeps the second following the first, including the two defects that
made the old one untrustworthy:

* **positional pairing** -- the previous ``sync_site_engineer_register_on_reassignment`` paired
  removed and added plants with ``zip()``. Neither list had a defined order (the removed ids came
  back from an unordered SELECT), so when more than one plant changed at once, WHICH destination
  received the entry carrying the mobile number was arbitrary. Reproduced below against that exact
  algorithm, then shown fixed.
* **name-only matching** -- two engineers whose hand-typed names normalize alike were
  indistinguishable, so syncing one could carry the other's entry away.
"""
from __future__ import annotations

from sqlalchemy import select

from app.core.models import Plant, User, UserPlantAssignment
from app.plants.service import PlantService, find_engineer_entry, normalized_person_name


def _plant(db, code, engineers=None):
    row = Plant(
        site_code=code,
        plant_name="Plant " + code,
        custom_fields={
            "design_link": "https://example.test/" + code,
            "security_contacts": {
                "site_engineers": list(engineers or []),
                "guards": [{"name": "Guard " + code, "mobile_no": "9000000000", "shift": "night"}],
            },
        },
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _engineer(db, name, email=None, active=True):
    row = User(auth_provider="supabase", external_subject="sync:" + (email or name),
               email=email or (name.replace(" ", ".").lower() + "@example.com"),
               display_name=name, role="Site Engineer", is_active=active)
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _assign(db, user, *plants):
    for plant in plants:
        if db.get(UserPlantAssignment, (user.id, plant.id)) is None:
            db.add(UserPlantAssignment(user_id=user.id, plant_id=plant.id,
                                       assignment_role="Site Engineer"))
    db.commit()


def _listed(db, plant):
    row = db.get(Plant, plant.id)
    db.refresh(row)
    return (row.custom_fields or {}).get("security_contacts", {}).get("site_engineers", [])


def _entry(db, plant, user):
    return next((person for person in _listed(db, plant)
                 if person.get("user_id") == str(user.id)), None)


# ── gaining, losing and swapping ────────────────────────────────────────────────────────────

def test_a_gained_plant_is_listed_and_the_entry_carries_the_account_link(client, db):
    plant = _plant(db, "SYN01")
    asha = _engineer(db, "Asha")
    changes = PlantService(db).sync_engineer_register(
        asha.id, asha.display_name, target_plant_ids={plant.id}, reason="access_edit")
    db.commit()

    assert [row["site_code"] for row in changes["added"]] == ["SYN01"]
    entry = _entry(db, plant, asha)
    assert entry is not None
    assert entry["name"] == "Asha"
    assert entry["mobile_no"] == ""          # they have no details anywhere yet
    assert entry["user_id"] == str(asha.id)


def test_a_lost_plant_loses_the_entry_and_nothing_else_on_the_plant(client, db):
    plant = _plant(db, "SYN02", [{"name": "Asha", "mobile_no": "9876543210", "shift": "day",
                                  "reporting_manager": "R. Mehta"}])
    asha = _engineer(db, "Asha")
    service = PlantService(db)
    service.sync_engineer_register(asha.id, asha.display_name,
                                   target_plant_ids={plant.id}, reason="access_edit")
    db.commit()

    changes = service.sync_engineer_register(asha.id, asha.display_name,
                                            target_plant_ids=set(), reason="deactivated")
    db.commit()

    assert [row["site_code"] for row in changes["removed"]] == ["SYN02"]
    assert _listed(db, plant) == []
    fields = db.get(Plant, plant.id).custom_fields
    # A sync writes ONLY site_engineers. Guards and every other custom_fields key survive.
    assert [g["name"] for g in fields["security_contacts"]["guards"]] == ["Guard SYN02"]
    assert fields["design_link"] == "https://example.test/SYN02"


def test_a_swap_carries_the_whole_entry_across(client, db):
    source = _plant(db, "SYN03", [{"name": "Asha", "mobile_no": "9876543210", "shift": "night",
                                   "reporting_manager": "R. Mehta"}])
    destination = _plant(db, "SYN04")
    asha = _engineer(db, "Asha")

    changes = PlantService(db).sync_engineer_register(
        asha.id, asha.display_name, target_plant_ids={destination.id}, reason="access_edit")
    db.commit()

    assert [row["site_code"] for row in changes["moved"]] == ["SYN04"]
    assert changes["moved"][0]["from_site_code"] == "SYN03"
    # A move is reported ONCE, as a move -- not as a removal plus an addition.
    assert changes["removed"] == []
    assert _listed(db, source) == []
    arrived = _entry(db, destination, asha)
    assert arrived["mobile_no"] == "9876543210"
    assert arrived["reporting_manager"] == "R. Mehta"
    assert arrived["shift"] == "night"


def test_a_brand_new_plant_is_seeded_from_the_engineers_existing_details(client, db):
    """They keep PLANT A and gain PLANT B. Nothing is given up, so there is no entry to move --
    but the portal already knows their mobile number, so the new row is not left blank."""
    kept = _plant(db, "SYN05", [{"name": "Asha", "mobile_no": "9876543210", "shift": "day",
                                 "reporting_manager": "R. Mehta"}])
    gained = _plant(db, "SYN06")
    asha = _engineer(db, "Asha")

    changes = PlantService(db).sync_engineer_register(
        asha.id, asha.display_name, target_plant_ids={kept.id, gained.id}, reason="access_edit")
    db.commit()

    assert [row["site_code"] for row in changes["added"]] == ["SYN06"]
    assert _entry(db, gained, asha)["mobile_no"] == "9876543210"
    assert _entry(db, gained, asha)["reporting_manager"] == "R. Mehta"
    # The kept plant keeps its row, now carrying the account link.
    assert _entry(db, kept, asha)["mobile_no"] == "9876543210"


def test_an_already_listed_unlinked_row_is_adopted_rather_than_duplicated(client, db):
    """The register was typed by hand long before accounts were linked to it. A row matching by
    name on a plant the engineer genuinely covers is THEIRS: it gains the link, it is not
    duplicated beside a fresh one."""
    plant = _plant(db, "SYN07", [{"name": "pranjal  r. DAVE ", "mobile_no": "9111111111",
                                  "shift": "day", "reporting_manager": "Boss"}])
    dave = _engineer(db, "Pranjal R Dave")

    PlantService(db).sync_engineer_register(
        dave.id, dave.display_name, target_plant_ids={plant.id}, reason="access_edit")
    db.commit()

    rows = _listed(db, plant)
    assert len(rows) == 1
    assert rows[0]["user_id"] == str(dave.id)
    # The name someone typed is kept EXACTLY as typed, trailing space and all: adopting a row
    # states who it is, it does not rewrite it. (The register editor's own save trims it; a sync
    # has no business silently editing text a person entered.)
    assert rows[0]["name"] == "pranjal  r. DAVE "
    assert rows[0]["mobile_no"] == "9111111111"


def test_deactivating_clears_every_plant(client, db):
    first = _plant(db, "SYN08", [{"name": "Asha", "mobile_no": "9876543210", "shift": "day",
                                  "reporting_manager": "R"}])
    second = _plant(db, "SYN09", [{"name": "Asha", "mobile_no": "9876543210", "shift": "day",
                                   "reporting_manager": "R"}])
    third = _plant(db, "SYN10", [{"name": "Someone Else", "mobile_no": "", "shift": "day",
                                  "reporting_manager": ""}])
    asha = _engineer(db, "Asha")

    changes = PlantService(db).sync_engineer_register(
        asha.id, asha.display_name, target_plant_ids=set(), reason="deactivated")
    db.commit()

    assert sorted(row["site_code"] for row in changes["removed"]) == ["SYN08", "SYN09"]
    assert _listed(db, first) == []
    assert _listed(db, second) == []
    # Someone else's row on a third plant is not touched.
    assert [p["name"] for p in _listed(db, third)] == ["Someone Else"]


def test_an_engineer_with_no_entry_anywhere_and_no_plants_is_a_no_op(client, db):
    _plant(db, "SYN11")
    asha = _engineer(db, "Asha")
    changes = PlantService(db).sync_engineer_register(
        asha.id, asha.display_name, target_plant_ids=set(), reason="role_change")
    assert changes == {"added": [], "moved": [], "removed": []}


# ── the two defects ─────────────────────────────────────────────────────────────────────────

def _old_pairing_sync(db, engineer_name, removed_plant_ids, added_plant_ids):
    """The REPLACED algorithm, reproduced so its defect can be demonstrated rather than asserted.

    This is ``sync_site_engineer_register_on_reassignment`` as it stood before this change: it
    paired removed and added plants positionally. Kept here, in the test file, because a defect
    nobody can reproduce is a defect nobody can be sure is fixed.
    """
    all_ids = list(dict.fromkeys([*removed_plant_ids, *added_plant_ids]))
    by_id = {p.id: p for p in db.scalars(select(Plant).where(Plant.id.in_(all_ids)))}
    needle = normalized_person_name(engineer_name)
    for from_id, to_id in zip(removed_plant_ids, added_plant_ids):
        source, destination = by_id.get(from_id), by_id.get(to_id)
        if source is None or destination is None:
            continue
        source_fields = dict(source.custom_fields or {})
        source_contacts = dict(source_fields.get("security_contacts") or {})
        people = list(source_contacts.get("site_engineers") or [])
        index = next((i for i, person in enumerate(people)
                      if isinstance(person, dict)
                      and normalized_person_name(person.get("name")) == needle), None)
        if index is None:
            continue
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
        db.add(source)
        db.add(destination)
    db.commit()


def test_the_old_positional_pairing_put_the_details_on_an_arbitrary_plant(client, db):
    """DEFECT REPRODUCTION. The same access edit, differing only in the order the removed plant
    ids came back from the database, sends the engineer's mobile number to a different plant."""
    detailed = {"name": "Asha", "mobile_no": "9876543210", "shift": "day",
                "reporting_manager": "R. Mehta"}
    blank = {"name": "Asha", "mobile_no": "", "shift": "night", "reporting_manager": ""}
    results = []
    for order, codes in enumerate((("A", "B"), ("B", "A"))):
        first = _plant(db, f"PAIR{order}1", [dict(detailed)])
        second = _plant(db, f"PAIR{order}2", [dict(blank)])
        third = _plant(db, f"PAIR{order}3")
        fourth = _plant(db, f"PAIR{order}4")
        removed = [first.id, second.id] if codes[0] == "A" else [second.id, first.id]
        _old_pairing_sync(db, "Asha", removed, [third.id, fourth.id])
        results.append((
            [p["mobile_no"] for p in _listed(db, third)],
            [p["mobile_no"] for p in _listed(db, fourth)],
        ))

    # Same intent, same data, opposite outcome: which plant got the mobile number depended only on
    # row order. THIS is the defect; the next test shows the replacement has no such dependency.
    assert results[0] != results[1]
    assert results[0] == (["9876543210"], [""])
    assert results[1] == ([""], ["9876543210"])


def test_the_reconciler_has_no_order_dependence_when_two_plants_change_at_once(client, db):
    """The fix: reconciling against the whole target set has no pairing to get wrong, so the
    outcome is the same whatever order the ids arrive in."""
    outcomes = []
    for order in range(2):
        detailed = _plant(db, f"FIX{order}1", [{"name": "Asha", "mobile_no": "9876543210",
                                                "shift": "day", "reporting_manager": "R. Mehta"}])
        blank = _plant(db, f"FIX{order}2", [{"name": "Asha", "mobile_no": "", "shift": "night",
                                            "reporting_manager": ""}])
        third = _plant(db, f"FIX{order}3")
        fourth = _plant(db, f"FIX{order}4")
        asha = _engineer(db, "Asha", email=f"asha-fix{order}@example.com")
        _assign(db, asha, detailed, blank)
        # Link both existing rows first, as the real flow does.
        service = PlantService(db)
        service.sync_engineer_register(asha.id, asha.display_name,
                                       target_plant_ids={detailed.id, blank.id},
                                       reason="access_edit")
        db.commit()
        targets = [third.id, fourth.id] if order == 0 else [fourth.id, third.id]
        service.sync_engineer_register(asha.id, asha.display_name,
                                       target_plant_ids=set(targets), reason="access_edit")
        db.commit()
        outcomes.append({
            "third": [(p["mobile_no"], p["shift"]) for p in _listed(db, third)],
            "fourth": [(p["mobile_no"], p["shift"]) for p in _listed(db, fourth)],
        })

    assert outcomes[0] == outcomes[1]
    # Both entries moved across; both plants hold exactly one row for this one person.
    assert len(outcomes[0]["third"]) == 1
    assert len(outcomes[0]["fourth"]) == 1
    assert sorted([outcomes[0]["third"][0][0], outcomes[0]["fourth"][0][0]]) == ["", "9876543210"]


def test_two_engineers_whose_names_normalize_alike_are_told_apart_by_the_link(client, db):
    """DEFECT the account link fixes: name-only matching could not distinguish two people typed
    the same way, so syncing one could carry the other's entry (and mobile number) away."""
    plant = _plant(db, "DUP01", [
        {"name": "A. Kumar", "mobile_no": "9111111111", "shift": "day", "reporting_manager": "One"},
        {"name": "A Kumar", "mobile_no": "9222222222", "shift": "night", "reporting_manager": "Two"},
    ])
    elsewhere = _plant(db, "DUP02")
    # Both normalize to "a kumar": by name alone these two rows are indistinguishable.
    assert normalized_person_name("A. Kumar") == normalized_person_name("A Kumar")

    first = _engineer(db, "A Kumar", email="a.kumar.one@example.com")
    service = PlantService(db)
    # Link the SECOND row to this account by hand, as the register's "Link to account" does.
    fields = dict(plant.custom_fields)
    contacts = dict(fields["security_contacts"])
    people = [dict(p) for p in contacts["site_engineers"]]
    people[1]["user_id"] = str(first.id)
    contacts["site_engineers"] = people
    fields["security_contacts"] = contacts
    plant.custom_fields = fields
    db.add(plant)
    db.commit()

    service.sync_engineer_register(first.id, first.display_name,
                                   target_plant_ids={elsewhere.id}, reason="access_edit")
    db.commit()

    # The LINKED row moved. The other person's row -- same normalized name, no link -- stayed put
    # with its own mobile number.
    remaining = _listed(db, plant)
    assert [(p["name"], p["mobile_no"]) for p in remaining] == [("A. Kumar", "9111111111")]
    assert [(p["name"], p["mobile_no"]) for p in _listed(db, elsewhere)] == [("A Kumar", "9222222222")]


def test_find_engineer_entry_never_name_matches_a_row_linked_to_someone_else(client, db):
    other = _engineer(db, "Other Person", email="other@example.com")
    fields = {"security_contacts": {"site_engineers": [
        {"name": "Asha", "mobile_no": "", "shift": "day", "user_id": str(other.id)},
    ]}}
    asha = _engineer(db, "Asha")
    # Same name, but that row belongs to a DIFFERENT account, so it is not a match.
    assert find_engineer_entry(fields, asha.id, "Asha") is None
    assert find_engineer_entry(fields, other.id, "Other Person") == 0


def test_an_unknown_sync_reason_is_refused(client, db):
    asha = _engineer(db, "Asha")
    try:
        PlantService(db).sync_engineer_register(asha.id, "Asha", target_plant_ids=set(),
                                                reason="whatever")
    except ValueError as exc:
        assert "reason" in str(exc)
    else:
        raise AssertionError("an unknown reason should be refused, not silently accepted")


def test_fix_register_repairs_a_plant_whose_access_and_register_already_disagree(client, db):
    """The reported defect: "access says IMS01, IMS02, the register lists IMS01" and the button did nothing.

    The engineer's access is already right -- it is the register that is behind, which is the whole
    reason the panel offers "Fix register". The control re-saves the plant's team unchanged, so the
    set of engineers whose access changed is empty. `update_plant_team` reconciled only that set, so
    the one call whose entire purpose was to repair the register skipped the repair.
    """
    from tests.conftest import login_user

    listed = _plant(db, "IMS01", [{"name": "Bhairuram Sharma", "mobile_no": "9876543210",
                                   "shift": "day", "reporting_manager": "Vikash Buhadiya"}])
    missing = _plant(db, "IMS02")           # access will say this plant; the register does not list it
    engineer = _engineer(db, "Bhairuram Sharma", email="bhairuram@example.com")
    _assign(db, engineer, listed, missing)

    assert [person["name"] for person in _listed(db, missing)] == [], "precondition: register is behind"

    login_user(client, db, role="O&M Head", name="Head", email="head-fixreg@example.com")
    # Exactly what the panel's "Fix register" sends: this plant's team, unchanged.
    response = client.put(f"/api/users/plant-teams/{missing.id}",
                          json={"site_engineer_ids": [str(engineer.id)], "supervisor_user_id": None})
    assert response.status_code == 200, response.text[:400]

    db.expire_all()
    repaired = _listed(db, missing)
    assert [person["name"] for person in repaired] == ["Bhairuram Sharma"], repaired
    # The details the portal already knew are carried across rather than left blank.
    assert repaired[0]["mobile_no"] == "9876543210"
    assert repaired[0]["reporting_manager"] == "Vikash Buhadiya"
    # The plant that was already correct is untouched, and the guards survive.
    assert [person["name"] for person in _listed(db, listed)] == ["Bhairuram Sharma"]
    db.refresh(listed)
    assert listed.custom_fields["security_contacts"]["guards"][0]["name"] == "Guard IMS01"
    assert listed.custom_fields["design_link"] == "https://example.test/IMS01"
    # The caller is told what it repaired, so the panel can say so.
    assert response.json().get("register_changes"), response.json()


def test_a_plant_team_save_that_changes_nothing_and_needs_nothing_writes_nothing(client, db):
    """The union must not turn every save into a write: an engineer already in step stays untouched."""
    from tests.conftest import login_user

    plant = _plant(db, "IMS03", [{"name": "Asha Rao", "mobile_no": "9000000001",
                                  "shift": "day", "reporting_manager": "R. Mehta"}])
    engineer = _engineer(db, "Asha Rao", email="asha-noop@example.com")
    _assign(db, engineer, plant)
    PlantService(db).sync_engineer_register(engineer.id, engineer.display_name,
                                            target_plant_ids={plant.id}, reason="access_edit")
    db.commit()
    before = _listed(db, plant)

    login_user(client, db, role="O&M Head", name="Head", email="head-noop@example.com")
    response = client.put(f"/api/users/plant-teams/{plant.id}",
                          json={"site_engineer_ids": [str(engineer.id)], "supervisor_user_id": None})
    assert response.status_code == 200, response.text[:400]
    db.expire_all()
    assert _listed(db, plant) == before
    assert not response.json().get("register_changes")
