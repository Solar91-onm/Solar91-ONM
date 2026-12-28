"""Requirements page backend: the workbook catalogue, plant quantities, scope, and raising."""
from __future__ import annotations

import uuid
from collections import Counter
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.core.models import (BomItem, MaterialRequest, MaterialRequestDetail, Plant,
                             PMUnitConfig, RequirementCatalogueItem, RequirementTicket, User,
                             UserPlantAssignment)
from app.requirements import quantities
from tests.conftest import login_user
from tests.requirement_catalogue_seed import catalogue_rows, seed_requirement_catalogue


@pytest.fixture(autouse=True)
def _fresh_cache():
    quantities.clear_cache()
    yield
    quantities.clear_cache()


def _plant(db, code):
    plant = Plant(site_code=code, plant_name=f"Plant {code}", status="active")
    db.add(plant)
    db.commit()
    return plant


def _item(db, equipment, specification=None):
    stmt = select(RequirementCatalogueItem).where(RequirementCatalogueItem.equipment == equipment)
    if specification:
        stmt = stmt.where(RequirementCatalogueItem.specification == specification)
    return db.scalars(stmt).one()


def _bom(db, plant, name, quantity, unit="Nos", specs=None, maker=None):
    db.add(BomItem(plant_id=plant.id, item_name=name, quantity=quantity, unit=unit,
                   specs=specs, maker=maker))
    db.commit()


def _engineer(db, plant, email="req-se@example.com"):
    user = User(auth_provider="test", external_subject=email, email=email,
                display_name="Req Engineer", role="Site Engineer", is_active=True)
    db.add(user)
    db.flush()
    db.add(UserPlantAssignment(user_id=user.id, plant_id=plant.id, assignment_role="Site Engineer"))
    db.commit()
    return user


def _become(user):
    from tests import conftest
    conftest._CURRENT_USER = user


def _raise(client, plant, *lines, remark="Needed for the PM cycle", submission=None):
    return client.post("/api/requirements/requests", json={
        "submission_id": str(submission or uuid.uuid4()), "plant_id": str(plant.id),
        "remark": remark, "items": [{"item_id": str(i.id), "quantity": q, "make": m}
                                    for i, q, m in lines]})


# ── The catalogue is the workbook, both sheets ──────────────────────────────────────────────

def test_the_catalogue_holds_every_workbook_row_in_its_hierarchy():
    rows = catalogue_rows()
    assert len(rows) == 181                                   # 179 shared + 2 RMS SPD rows
    assert len({r["item_code"] for r in rows}) == 181
    assert len({(r["category"], r["equipment"], r["specification"]) for r in rows}) == 181
    assert list(dict.fromkeys(r["category"] for r in rows)) == [
        "PV & Monitoring", "Structure & Civil", "Cables", "Conduit & Fittings",
        "Lugs, Glands & Joints", "Panels & Transformers", "Earthing & Protection",
        "Miscellaneous", "Water Pipeline & Plumbing", "11 kV Four Pole & Line", "MMS 14x2 Parts"]
    assert len({(r["category"], r["equipment"]) for r in rows}) == 86
    assert [r["sort_order"] for r in rows] == list(range(1, 182))
    # Each specification is its own row: the module has six, not one.
    modules = [r for r in rows if r["equipment"] == "Solar PV Module"]
    assert [r["specification"] for r in modules] == ["545 Wp", "550 Wp", "580 Wp", "585 Wp", "590 Wp", "600 Wp"]
    assert all(r["makes"] == ["Renew", "Premier", "Saatvik"] for r in modules)
    inverter = next(r for r in rows if r["equipment"] == "String Inverter")
    assert inverter["makes"] == ["Sungrow", "Wattpower"]


def test_the_accb_acdb_rows_use_the_box_names_and_the_rms_spds_are_kept():
    rows = {r["item_code"]: r for r in catalogue_rows()}
    assert (rows["ITM-59"]["equipment"], rows["ITM-59"]["makes"]) == ("ACCB Box", ["ABB"])
    assert [rows[c]["equipment"] for c in ("ITM-60", "ITM-61")] == ["ACDB Box", "ACDB Box"]
    assert rows["ITM-60"]["specification"] == "ACDB-1 (near Transformer), 415V, SPD Type II"
    spd = [r for r in catalogue_rows() if r["equipment"] == "SPD"]
    assert [(r["item_code"], r["specification"], r["makes"], r["unit"]) for r in spd] == [
        ("SPD-RMS-DC", "RMS communication SPD 8v DC", [], None),
        ("SPD-RMS-AC", "RMS earthing SPD 320 v AC", [], None)]
    assert all(r["category"] == "Panels & Transformers" for r in spd)


def test_the_catalogue_endpoint_returns_the_hierarchy_without_unit_code_or_remark_columns(client, db):
    seed_requirement_catalogue(db)
    login_user(client, db, role="O&M Head")
    items = client.get("/api/requirements/catalogue").json()["items"]
    assert len(items) == 181
    assert set(items[0]) == {"id", "category", "equipment", "specification", "makes", "unit", "wholeOnly"}
    assert items[0]["specification"] == "545 Wp"


# ── Quantities come from the plant's own records, never invented ────────────────────────────

def test_each_specification_gets_its_own_quantity_from_the_bom_and_plants_are_never_combined(client, db):
    seed_requirement_catalogue(db)
    one, two = _plant(db, "RQ01"), _plant(db, "RQ02")
    _bom(db, one, "Solar PV Module 545 Wp", 1200, maker="Renew")
    _bom(db, one, "Solar PV Module", 800, specs="550 Wp", maker="Premier")
    _bom(db, one, "DC Cable", "5368.5", unit="Mtrs", specs="1C x 4 sqmm Cu, 1.8 kV, XLPO Solar Grade")
    _bom(db, two, "PV module 545Wp", 50)
    login_user(client, db, role="O&M Head")
    first = client.get(f"/api/requirements/plants/{one.id}/items").json()["items"]
    p545, p550 = _item(db, "Solar PV Module", "545 Wp"), _item(db, "Solar PV Module", "550 Wp")
    assert first[str(p545.id)] == {"quantity": 1200, "make": "Renew", "source": "bom", "version": 0}
    assert first[str(p550.id)]["quantity"] == 800
    assert first[str(_item(db, "DC Cable").id)]["quantity"] == 5368.5
    # No figure for a specification nobody recorded, rather than a zero or a share of another.
    assert str(_item(db, "Solar PV Module", "580 Wp").id) not in first
    second = client.get(f"/api/requirements/plants/{two.id}/items").json()["items"]
    assert second[str(p545.id)]["quantity"] == 50


def test_an_unclear_bom_line_gives_no_quantity_instead_of_a_wrong_one(client, db):
    seed_requirement_catalogue(db)
    plant = _plant(db, "RQ03")
    _bom(db, plant, "Solar PV Modules", "5368.23", unit="kWp")      # capacity, not a count
    _bom(db, plant, "Cable Lug - Cu Ring", 40)                       # five sizes: which one?
    _bom(db, plant, "Earthing Strip", 30, unit="Mtr")                # two sizes, none given
    _bom(db, plant, "Water Pump Motor 5 HP", 1)                      # neither 3 HP nor 0.5 HP
    login_user(client, db, role="O&M Head")
    body = client.get(f"/api/requirements/plants/{plant.id}/items").json()
    assert body["items"] == {}
    assert body["unusedBomLines"] == 4


def test_a_rating_written_into_the_name_still_finds_single_specification_equipment(client, db):
    seed_requirement_catalogue(db)
    one, two = _plant(db, "RQ06"), _plant(db, "RQ07")
    _bom(db, one, "DC Cable 4 sqmm", "7180.5", unit="Mtr", maker="Polycab")
    _bom(db, two, "DC Cable 6 sqmm", 900, unit="Mtr")   # not the catalogue's 4 sqmm cable
    login_user(client, db, role="O&M Head")
    cable = str(_item(db, "DC Cable").id)
    first = client.get(f"/api/requirements/plants/{one.id}/items").json()
    assert first["items"][cable]["quantity"] == 7180.5
    second = client.get(f"/api/requirements/plants/{two.id}/items").json()
    assert cable not in second["items"] and second["unusedBomLines"] == 1


def test_the_most_specific_specification_wins(client, db):
    seed_requirement_catalogue(db)
    plant = _plant(db, "RQ04")
    _bom(db, plant, "Cable Lug - Cu Pin 4 sqmm (ABT Meter)", 12)
    _bom(db, plant, "Cable Lug - Cu Pin 4 sqmm", 30)
    login_user(client, db, role="O&M Head")
    items = client.get(f"/api/requirements/plants/{plant.id}/items").json()["items"]
    assert items[str(_item(db, "Cable Lug - Cu Pin", "4 sqmm (ABT Meter)").id)]["quantity"] == 12
    assert items[str(_item(db, "Cable Lug - Cu Pin", "4 sqmm").id)]["quantity"] == 30


def test_pm_unit_counts_fill_single_specification_equipment(client, db):
    seed_requirement_catalogue(db)
    plant = _plant(db, "RQ05")
    db.add(PMUnitConfig(plant_id=plant.id, equipment_type="Inverter", total_units=12,
                        units_per_day=2, maker="Sungrow"))
    db.commit()
    login_user(client, db, role="O&M Head")
    items = client.get(f"/api/requirements/plants/{plant.id}/items").json()["items"]
    assert items[str(_item(db, "String Inverter").id)] == {
        "quantity": 12, "make": "Sungrow", "source": "pm", "version": 0}


def test_a_manager_records_a_quantity_with_a_version_guard_and_can_clear_it(client, db):
    seed_requirement_catalogue(db)
    plant = _plant(db, "RQ06")
    _bom(db, plant, "Solar PV Module 545 Wp", 1200)
    item = _item(db, "Solar PV Module", "545 Wp")
    login_user(client, db, role="Assignee")
    url = f"/api/requirements/plants/{plant.id}/items/{item.id}"
    saved = client.put(url, json={"quantity": 1180, "make": "Saatvik", "version": 0})
    assert saved.status_code == 200, saved.text
    assert saved.json()["items"][str(item.id)] == {"quantity": 1180, "make": "Saatvik",
                                                    "source": "manual", "version": 1}
    stale = client.put(url, json={"quantity": 5, "version": 0})
    assert stale.status_code == 409
    assert client.put(url, json={"quantity": 2.5, "version": 1}).status_code == 422   # counted in Nos
    cleared = client.put(url, json={"quantity": None, "version": 1}).json()["items"][str(item.id)]
    assert cleared["source"] == "bom" and cleared["quantity"] == 1200


def test_a_site_engineer_cannot_set_quantities(client, db):
    seed_requirement_catalogue(db)
    plant = _plant(db, "RQ07")
    _become(_engineer(db, plant))
    item = _item(db, "MC4 Connector")
    response = client.put(f"/api/requirements/plants/{plant.id}/items/{item.id}",
                          json={"quantity": 4, "version": 0})
    assert response.status_code == 403


# ── Scope ───────────────────────────────────────────────────────────────────────────────────

def test_a_site_engineer_sees_and_raises_for_their_own_plant_only(client, db):
    seed_requirement_catalogue(db)
    mine, other = _plant(db, "RQ10"), _plant(db, "RQ11")
    _become(_engineer(db, mine))
    plants = client.get("/api/requirements/plants").json()
    assert [p["siteCode"] for p in plants["plants"]] == ["RQ10"] and plants["total"] == 1
    assert client.get(f"/api/requirements/plants/{other.id}/items").status_code == 404
    assert client.get("/api/requirements/overview").json()["plants"] == 1
    item = _item(db, "MC4 Connector")
    assert _raise(client, other, (item, 2, "Elmax")).status_code == 404
    assert _raise(client, mine, (item, 2, "Elmax")).status_code == 201


def test_requests_from_another_plant_are_not_listed_or_counted(client, db):
    seed_requirement_catalogue(db)
    mine, other = _plant(db, "RQ12"), _plant(db, "RQ13")
    login_user(client, db, role="O&M Head")
    item = _item(db, "MC4 Connector")
    assert _raise(client, other, (item, 3, "Elmax")).status_code == 201
    _become(_engineer(db, mine))
    assert client.get("/api/requirements/requests").json()["total"] == 0
    assert client.get("/api/requirements/overview").json()["pending"] == 0


def test_supervisors_read_but_cannot_raise(client, db):
    seed_requirement_catalogue(db)
    plant = _plant(db, "RQ14")
    supervisor = login_user(client, db, role="Supervisor")
    plant.supervisor_user_id = supervisor.id
    db.commit()
    assert client.get("/api/requirements/plants").json()["total"] == 1
    assert _raise(client, plant, (_item(db, "MC4 Connector"), 1, "Elmax")).status_code == 403


# ── Raising ─────────────────────────────────────────────────────────────────────────────────

def test_raising_creates_a_material_request_that_the_existing_approval_flow_reviews(client, db):
    seed_requirement_catalogue(db)
    plant = _plant(db, "RQ20")
    engineer = _engineer(db, plant)
    _become(engineer)
    p545 = _item(db, "Solar PV Module", "545 Wp")
    raised = _raise(client, plant, (p545, 24, "Premier"), remark="Broken in hailstorm")
    assert raised.status_code == 201, raised.text
    [request] = raised.json()["requests"]
    assert (request["equipment"], request["specification"], request["make"], request["quantity"],
            request["status"], request["statusGroup"], request["remark"]) == (
        "Solar PV Module", "545 Wp", "Premier", 24, "Submitted", "pending", "Broken in hailstorm")
    assert request["isMine"] is True
    # The engineer cannot approve their own request.
    assert client.patch(f"/api/inventory/requests/{request['id']}/review",
                        json={"action": "approve"}).status_code == 403
    login_user(client, db, role="O&M Head", email="approver@example.com")
    reviewed = client.patch(f"/api/inventory/requests/{request['id']}/review", json={"action": "approve"})
    assert reviewed.status_code == 200, reviewed.text
    listed = client.get("/api/requirements/requests?status_group=in_progress").json()
    # Approved with no stock at the plant: it waits for stock, which is in progress.
    assert [r["requestNo"] for r in listed["requests"]] == [request["requestNo"]]
    assert listed["requests"][0]["status"] == "Awaiting Stock"
    assert listed["requests"][0]["reviewedBy"]


def test_a_repeated_submission_returns_the_first_one_instead_of_a_duplicate(client, db):
    seed_requirement_catalogue(db)
    plant = _plant(db, "RQ21")
    login_user(client, db, role="Assignee")
    item, submission = _item(db, "MC4 Connector"), uuid.uuid4()
    first = _raise(client, plant, (item, 10, "Elmax"), submission=submission)
    again = _raise(client, plant, (item, 10, "Elmax"), submission=submission)
    assert (first.status_code, again.status_code) == (201, 200)
    assert again.json()["duplicate"] is True
    assert again.json()["requests"][0]["id"] == first.json()["requests"][0]["id"]
    assert db.scalar(select(MaterialRequest.id).where(MaterialRequest.plant_id == plant.id).limit(2)) is not None
    assert len(db.scalars(select(MaterialRequest)).all()) == 1


def test_several_sub_parts_of_one_equipment_are_raised_together(client, db):
    seed_requirement_catalogue(db)
    plant = _plant(db, "RQ22")
    login_user(client, db, role="O&M Head")
    tray_ac = _item(db, "Cable Tray", "AC Side, PU Coated 100x50x1.2 mm")
    tray_dc = _item(db, "Cable Tray", "DC Side, PU Coated 300x50x1.2 mm")
    raised = _raise(client, plant, (tray_ac, 12.5, "Standard Make"), (tray_dc, 6, "Standard Make"))
    assert raised.status_code == 201, raised.text
    assert sorted(r["specification"][:7] for r in raised.json()["requests"]) == ["AC Side", "DC Side"]
    numbers = [r["requestNo"] for r in raised.json()["requests"]]
    assert len(set(numbers)) == 2
    # Different equipment in one submission is refused, and nothing is saved.
    mixed = _raise(client, plant, (tray_ac, 1, "Standard Make"), (_item(db, "MC4 Connector"), 1, "Elmax"))
    assert mixed.status_code == 422
    assert len(db.scalars(select(MaterialRequest)).all()) == 2


@pytest.mark.parametrize("make,quantity,status", [
    ("Tata", 2, 422),            # not a make offered for the item
    (None, 2, 422),              # makes are offered, so one must be chosen
    ("Renew", 0, 422),           # nothing requested
    ("Renew", 2.5, 422),         # half a module
    ("renew", 2, 201),           # case does not matter
])
def test_make_and_quantity_are_validated(client, db, make, quantity, status):
    seed_requirement_catalogue(db)
    plant = _plant(db, "RQ23")
    login_user(client, db, role="O&M Head")
    response = _raise(client, plant, (_item(db, "Solar PV Module", "545 Wp"), quantity, make))
    assert response.status_code == status, response.text
    if status == 201:
        assert response.json()["requests"][0]["make"] == "Renew"


def test_an_item_with_no_listed_make_needs_none_and_the_installed_make_is_accepted(client, db):
    seed_requirement_catalogue(db)
    plant = _plant(db, "RQ24")
    _bom(db, plant, "Solar PV Module 545 Wp", 100, maker="Waaree")
    login_user(client, db, role="O&M Head")
    assert _raise(client, plant, (_item(db, "Boundary Wall"), 3, None)).status_code == 201
    installed = _raise(client, plant, (_item(db, "Solar PV Module", "545 Wp"), 2, "Waaree"))
    assert installed.status_code == 201, installed.text


def test_overview_counts_are_real_and_the_pending_figure_matches_the_sidebar(client, db):
    seed_requirement_catalogue(db)
    one, two = _plant(db, "RQ30"), _plant(db, "RQ31")
    _bom(db, one, "MC4 Connector", 40)
    db.add(RequirementTicket(ticket_no="OLD-1", plant_id=one.id, site_code=one.site_code,
                             description="Gloves", demand_count=1, priority="Medium", status="Open"))
    db.commit()
    login_user(client, db, role="O&M Head")
    _raise(client, one, (_item(db, "MC4 Connector"), 2, "Elmax"))
    _raise(client, two, (_item(db, "Boundary Wall"), 2, None))
    body = client.get("/api/requirements/overview").json()
    assert (body["plants"], body["equipment"], body["subParts"]) == (2, 86, 181)
    assert body["pending"] == 3 and body["olderTickets"] == 1
    assert body["requests"]["pending"] == 2
    assert body["coverage"] == {"plantsWithQuantities": 1, "plantsWithout": 1,
                                "recorded": 1, "possible": 362}
    assert body["openByCategory"] == {"PV & Monitoring": 1, "Structure & Civil": 1}
    sidebar = client.get("/api/notifications/sidebar").json()["overview"]["requirements_open"]
    assert sidebar == body["pending"]


def test_the_plant_list_pages_searches_and_filters(client, db):
    seed_requirement_catalogue(db)
    plants = [_plant(db, f"PG{n:02d}") for n in range(12)]
    _bom(db, plants[3], "MC4 Connector", 40)
    login_user(client, db, role="O&M Head")
    first = client.get("/api/requirements/plants?limit=5").json()
    assert first["total"] == 12 and [p["siteCode"] for p in first["plants"]] == [f"PG{n:02d}" for n in range(5)]
    assert client.get("/api/requirements/plants?q=pg1").json()["total"] == 2
    recorded = client.get("/api/requirements/plants?coverage=recorded").json()
    assert [p["siteCode"] for p in recorded["plants"]] == ["PG03"] and recorded["plants"][0]["recorded"] == 1
    assert client.get("/api/requirements/plants?coverage=missing").json()["total"] == 11
    _raise(client, plants[5], (_item(db, "MC4 Connector"), 2, "Elmax"))
    pending = client.get("/api/requirements/plants?status_group=pending").json()
    assert [p["siteCode"] for p in pending["plants"]] == ["PG05"]
    assert pending["plants"][0]["statusItems"] == [str(_item(db, "MC4 Connector").id)]


def test_the_matrix_page_carries_each_plants_own_items_in_one_request(client, db):
    seed_requirement_catalogue(db)
    one, two = _plant(db, "MX01"), _plant(db, "MX02")
    _bom(db, one, "Solar PV Module 545 Wp", 1200, maker="Renew")
    _bom(db, two, "Solar PV Module 545 Wp", 300)
    login_user(client, db, role="O&M Head")
    connector = _item(db, "MC4 Connector")
    _raise(client, two, (connector, 4, "Elmax"))
    body = client.get("/api/requirements/plants?detail=1&limit=50").json()
    rows = {p["siteCode"]: p for p in body["plants"]}
    module = str(_item(db, "Solar PV Module", "545 Wp").id)
    assert rows["MX01"]["items"][module]["quantity"] == 1200
    assert rows["MX02"]["items"][module]["quantity"] == 300
    assert rows["MX02"]["requests"] == {str(connector.id): {"pending": 1}} and rows["MX01"]["requests"] == {}
    # The same answer as opening the plant on its own.
    single = client.get(f"/api/requirements/plants/{two.id}/items").json()
    assert {k: single[k] for k in ("items", "requests", "unusedBomLines")} == \
        {k: rows["MX02"][k] for k in ("items", "requests", "unusedBomLines")}
    # Without the flag the list stays as light as before.
    assert "items" not in client.get("/api/requirements/plants").json()["plants"][0]
    # A Site Engineer's matrix page holds their own plant only.
    _become(_engineer(db, one))
    mine = client.get("/api/requirements/plants?detail=1").json()
    assert [p["siteCode"] for p in mine["plants"]] == ["MX01"]


def test_request_numbers_never_repeat_after_a_plant_is_deleted(client, db):
    seed_requirement_catalogue(db)
    keep, drop = _plant(db, "RQ40"), _plant(db, "RQ41")
    login_user(client, db, role="O&M Head")
    item = _item(db, "Boundary Wall")
    _raise(client, drop, (item, 1, None))
    second = _raise(client, keep, (item, 1, None)).json()["requests"][0]["requestNo"]
    db.delete(db.get(Plant, drop.id))
    db.commit()
    third = _raise(client, keep, (item, 1, None))
    assert third.status_code == 201, third.text
    assert third.json()["requests"][0]["requestNo"] != second


def test_the_migration_is_additive_and_reruns_safely():
    sql = (catalogue_rows.__globals__["MIGRATION"]).read_text(encoding="utf-8").lower()
    for word in ("drop ", "delete ", "truncate ", "alter column", "update "):
        assert word not in sql.replace("on delete", "").replace("on update", ""), word
    assert sql.count("create table if not exists") == 3
    assert "on conflict do nothing" in sql
    assert sql.count("enable row level security") == 3
