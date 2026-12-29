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


def test_boq_wording_finds_the_catalogue_item(client, db):
    """Real BOQs describe cables by construction and abbreviate everything else."""
    seed_requirement_catalogue(db)
    plant = _plant(db, "RQ08")
    rows = [
        ("1 Core 4 Sqmm Cu 1.8kV , UV protected XLPO Solar Grade Cable", "IS-1554 Part-1", 9000, "Mtrs",
         "DC Cable", None),
        ("3C 300 sq.mm AL, ARM XLPE Cable 1.9/3.3kV (Inv to ACCB)", "Cable shall be stranded", 850, "Meter",
         "AC HT Cable", "3C x 300 sqmm AL Armoured XLPE, 1.9/3.3 kV"),
        ("4C 10 sq.mm AL, ARM XLPE Cable 1.1kV LT Cable (Street Light)", None, 1041, "Meter",
         "AC LT Cable", "4C x 10 sqmm AL Armoured XLPE, 1.1 kV"),
        ("1C 2.5 sq.mm Cu flex (Cable for M to M Earthing)", None, 962, "Meter",
         "Earthing Cable", "1C x 2.5 sqmm Cu Flex (Module to Module)"),
        ("Cable Lugs - 300 Sqmm", "Bi-Metalic RING Type", 30, "Nos", "Cable Lug - Bimetallic Ring", None),
        ("Cable Lugs - 150 Sqmm(connetion hole dia- 25mm)", "AL RING Type", 10, "Nos",
         "Cable Lug - AL Ring", "150 sqmm, 25 mm hole"),
        ("4 Sqmm Lugs Cu Ring Type(Nos.)AT CT PT End", "Lugs pin type", 16, "Nos.",
         "Cable Lug - Cu Ring", "4 sqmm (CT PT end)"),
        ("L-JOINT 25mm", "UV Protected", 218, "No's", "Conduit Fitting", "L-Joint 25 mm"),
        ("Cable Tray (DC Side)", "PU Coted - 300x50x1.2 mm", 15, "Mtrs", "Cable Tray", "DC Side, PU Coated 300x50x1.2 mm"),
        ("Chain Link Fancing", "GI Chain Link fencing - 2 Meter Height 50x50 mesh, 3 mm wire", 70, "Mtrs",
         "Switchyard Fencing", "GI Chain Link, 2 m height, 50x50 mesh, 3 mm wire"),
        ("Earthing", "GI Electrode Rod with Chemical Bag-3Mtr Long,80 MM", 12, "Nos.",
         "Earthing Electrode", "GI with Chemical Bag, 3 m, 80 mm dia"),
        ("Auxilary Transformer", "25KVA ,11KV/0.415,% Z=5,ONAN DYn11, aluminium wound", 1, "Nos.",
         "Auxiliary Transformer", None),
        ("Pin Insulator(11KV)", "Pin Insulator for 11KV,5KN", 30, "Nos.", "Pin Insulator", "11 kV, 5 kN, with GI Pin"),
    ]
    for name, specs, quantity, unit, *_ in rows:
        _bom(db, plant, name, quantity, unit=unit, specs=specs)
    login_user(client, db, role="O&M Head")
    body = client.get(f"/api/requirements/plants/{plant.id}/items").json()
    for name, _, quantity, _, equipment, specification in rows:
        item = str(_item(db, equipment, specification).id)
        assert body["items"].get(item, {}).get("quantity") == quantity, name
    assert body["unusedBomLines"] == 0


def test_boq_lines_for_other_sizes_ratings_or_materials_are_not_taken_for_catalogue_items(client, db):
    seed_requirement_catalogue(db)
    plant = _plant(db, "RQ09")
    for name, specs, unit in [
        ("3C 185 sq.mm AL, ARM XLPE Cable 33kV HT Cable", "mentions 11kV elsewhere", "Meter"),  # 33 kV, not 11
        ("2C 4 sq.mm AL, Flex Cable 1.1kV LT Cable", "stranded Aluminum conductor", "Meter"),   # Al, not Cu
        ("L-JOINT 32mm", "to connect 32 mm HDPE to 25 mm flexible", "No's"),                   # 32 mm
        ("Cable Lugs - 240/300 Sqmm", "AL RING Type", "Nos"),                                   # which one?
        ("Solar PV module (Wp)", "540/545/550", "Nos."),                                        # which one?
        ("33kv VCB Box Type", "33 kv VCB,1250Amp, 11kV CT", "Nos"),                             # 33 kV panel
        ("Auxilary Transformer", "25KVA ,33KV/0.415, DYn11, aluminium wound", "Nos."),          # 33 kV side
        ("M8X30mm-(Columkn to earthing )", "HDG nut bolt set with two plan washer", "Nos."),    # not M-to-M
        ("Rebar 12mm Iron bar-Length - 3853 mm", "12 Fe-500", "Mtrs"),                          # not 4200 mm
        ("String Inverter (295kW, DC SPD, AC SPD, RS485)", "Sungrow-SG320HX", "Nos."),          # not an SPD
        ("Metering for 11 KV 0.2S Class, CT ratio250/5-5A", "Metering 11 KV 0.2s Class", "Nos"),  # 250/5, not 200/5
    ]:
        _bom(db, plant, name, 5, unit=unit, specs=specs)
    login_user(client, db, role="O&M Head")
    body = client.get(f"/api/requirements/plants/{plant.id}/items").json()
    named = {str(i.id): (i.equipment, i.specification) for i in quantities.catalogue(db)}
    assert {named[i] for i in body["items"]} == set(), {named[i] for i in body["items"]}
    assert body["unusedBomLines"] == 11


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


# ── Site Engineer changes wait for approval (migration 075) ─────────────────────────────────

def _propose(client, plant, item, quantity, make=None, note="Counted on site"):
    return client.post(f"/api/requirements/plants/{plant.id}/items/{item.id}/changes",
                       json={"quantity": quantity, "make": make, "note": note})


def _enter(client, plant, item, quantity, make=None):
    """A Site Engineer's first entry for an item: saved at once, no approval (migration 077)."""
    response = _propose(client, plant, item, quantity, make, note=None)
    assert response.status_code == 201, response.text
    assert response.json().get("saved") is True, response.text
    return response.json()


def _history(client, **params):
    return client.get("/api/requirements/quantity-history", params=params)


def _figure(client, plant, item):
    return client.get(f"/api/requirements/plants/{plant.id}/items").json()["items"].get(str(item.id))


def test_only_om_heads_and_assignees_approve_changes():
    from app.core.security import ROLE_PERMISSIONS
    holders = {role for role, perms in ROLE_PERMISSIONS.items() if "requirements.approve" in perms}
    assert holders == {"O&M Head", "Assignee"}, holders


def test_a_site_engineer_change_waits_until_an_assignee_approves_it(client, db):
    seed_requirement_catalogue(db)
    plant = _plant(db, "RQ60")
    _bom(db, plant, "Solar PV Module 545 Wp", 1840, maker="Renew")
    item = _item(db, "Solar PV Module", "545 Wp")
    _become(_engineer(db, plant, "rq60-se@example.com"))

    # Their first entry stands on its own: nothing had been entered, so there is nothing to approve.
    _enter(client, plant, item, 1838, "Renew")
    assert _figure(client, plant, item) == {"quantity": 1838, "make": "Renew", "source": "manual", "version": 1}

    # Changing that entered number is what waits.
    proposed = _propose(client, plant, item, 1836, "Renew", note="4 modules broken and removed")
    assert proposed.status_code == 201, proposed.text
    change = proposed.json()["change"]
    assert change["status"] == "Pending" and change["quantity"] == 1836
    assert change["previous"] == {"quantity": 1838, "make": "Renew", "source": "manual"}
    # Nothing has changed yet: the plant still shows the entered figure, with the change beside it.
    page = client.get(f"/api/requirements/plants/{plant.id}/items").json()
    assert page["items"][str(item.id)]["quantity"] == 1838
    assert page["changes"][str(item.id)]["quantity"] == 1836
    assert page["changes"][str(item.id)]["isMine"] is True
    # A Site Engineer cannot approve, not even someone else's change.
    assert client.patch(f"/api/requirements/changes/{change['id']}/review",
                        json={"decision": "approve"}).status_code == 403

    login_user(client, db, role="Assignee", email="rq60-assignee@example.com")
    waiting = client.get("/api/requirements/changes").json()
    assert waiting["total"] == 1 and waiting["changes"][0]["requestedBy"] == "Req Engineer"
    approved = client.patch(f"/api/requirements/changes/{change['id']}/review", json={"decision": "approve"})
    assert approved.status_code == 200, approved.text
    assert approved.json()["change"]["status"] == "Approved"
    assert _figure(client, plant, item) == {"quantity": 1836, "make": "Renew", "source": "manual", "version": 2}
    # A second answer finds it already dealt with.
    again = client.patch(f"/api/requirements/changes/{change['id']}/review", json={"decision": "reject", "note": "x"})
    assert again.status_code == 409
    assert client.get("/api/requirements/changes").json()["total"] == 0


def test_a_site_engineer_fills_in_an_item_that_has_no_number_at_all(client, db):
    """The usual case at a plant: nothing entered, the engineer counts it, and it is saved.

    Migration 077. Making them wait for approval to fill in a blank is what stopped the blanks
    being filled in; there is nothing to overwrite, so there is nothing to second-guess.
    """
    seed_requirement_catalogue(db)
    plant = _plant(db, "RQ68")
    item = _item(db, "Solar PV Module", "545 Wp")
    _become(_engineer(db, plant, "rq68-se@example.com"))
    assert _figure(client, plant, item) is None

    saved = _enter(client, plant, item, 240, "Renew")
    # Recorded there and then, and the answer is the plant's own numbers, not a waiting change.
    assert saved["items"][str(item.id)] == {"quantity": 240, "make": "Renew", "source": "manual", "version": 1}
    assert saved["changes"] == {}
    assert _figure(client, plant, item) == {"quantity": 240, "make": "Renew", "source": "manual", "version": 1}

    login_user(client, db, role="O&M Head", email="rq68-head@example.com")
    assert client.get("/api/requirements/changes").json()["total"] == 0
    assert client.get("/api/requirements/overview").json()["pendingChanges"] == 0


def test_a_first_entry_over_a_bom_figure_is_still_a_first_entry(client, db):
    """A number read from the BOM is not an entry: nobody typed it, so there is nothing to protect.

    The authority is whether a number has been *entered* for that item, not whether the cell looks
    empty on screen.
    """
    seed_requirement_catalogue(db)
    plant = _plant(db, "RQ69")
    _bom(db, plant, "Solar PV Module 545 Wp", 1840, maker="Renew")
    item = _item(db, "Solar PV Module", "545 Wp")
    _become(_engineer(db, plant, "rq69-se@example.com"))
    assert _figure(client, plant, item)["source"] == "bom"

    _enter(client, plant, item, 1836, "Renew")
    assert _figure(client, plant, item) == {"quantity": 1836, "make": "Renew", "source": "manual", "version": 1}
    # The second one is a change, BOM or no BOM.
    assert _propose(client, plant, item, 1830, "Renew").json()["change"]["status"] == "Pending"


def test_a_rejected_change_needs_a_reason_and_changes_nothing(client, db):
    seed_requirement_catalogue(db)
    plant = _plant(db, "RQ61")
    item = _item(db, "MC4 Connector")
    _become(_engineer(db, plant, "rq61-se@example.com"))
    _enter(client, plant, item, 400, "Elmax")
    change = _propose(client, plant, item, 450, "Elmax").json()["change"]
    login_user(client, db, role="O&M Head", email="rq61-head@example.com")
    url = f"/api/requirements/changes/{change['id']}/review"
    assert client.patch(url, json={"decision": "reject"}).status_code == 422
    rejected = client.patch(url, json={"decision": "reject", "note": "Count again with the store keeper"})
    assert rejected.status_code == 200
    assert rejected.json()["change"]["reviewNote"] == "Count again with the store keeper"
    # The entered number is untouched: a rejection changes nothing, it does not undo.
    assert _figure(client, plant, item) == {"quantity": 400, "make": "Elmax", "source": "manual", "version": 1}


def test_one_change_per_item_waits_and_the_proposer_can_withdraw_it(client, db):
    seed_requirement_catalogue(db)
    plant = _plant(db, "RQ62")
    item = _item(db, "MC4 Connector")
    engineer = _engineer(db, plant, "rq62-se@example.com")
    _become(engineer)
    _enter(client, plant, item, 10, "Elmax")
    first = _propose(client, plant, item, 12, "Elmax").json()["change"]
    assert _propose(client, plant, item, 14, "Elmax").status_code == 409
    assert _propose(client, plant, item, 2.5, "Elmax").status_code == 422          # counted in Nos
    withdrawn = client.patch(f"/api/requirements/changes/{first['id']}/withdraw")
    assert withdrawn.status_code == 200 and withdrawn.json()["change"]["status"] == "Withdrawn"
    assert _propose(client, plant, item, 14, "Elmax").status_code == 201


def test_nobody_approves_their_own_change_and_other_plants_are_hidden(client, db):
    seed_requirement_catalogue(db)
    mine, other = _plant(db, "RQ63"), _plant(db, "RQ64")
    item = _item(db, "MC4 Connector")
    _become(_engineer(db, mine, "rq63-se@example.com"))
    assert _propose(client, other, item, 5, "Elmax").status_code == 404
    _enter(client, mine, item, 7, "Elmax")
    head = login_user(client, db, role="O&M Head", email="rq63-head@example.com")
    own = _propose(client, mine, item, 9, "Elmax").json()["change"]
    assert client.patch(f"/api/requirements/changes/{own['id']}/review",
                        json={"decision": "approve"}).status_code == 403
    # Administration manages requirements but does not approve changes.
    login_user(client, db, role="Administration", email="rq63-admin@example.com")
    assert client.patch(f"/api/requirements/changes/{own['id']}/review",
                        json={"decision": "approve"}).status_code == 403
    assert head.role == "O&M Head"


def test_waiting_changes_count_in_the_pending_figure_and_the_sidebar(client, db):
    seed_requirement_catalogue(db)
    plant = _plant(db, "RQ65")
    item = _item(db, "MC4 Connector")
    _become(_engineer(db, plant, "rq65-se@example.com"))
    _enter(client, plant, item, 9, "Elmax")
    _propose(client, plant, item, 11, "Elmax")
    login_user(client, db, role="Assignee", email="rq65-assignee@example.com")
    body = client.get("/api/requirements/overview").json()
    assert body["pendingChanges"] == 1 and body["pending"] == 1
    sidebar = client.get("/api/notifications/sidebar").json()["overview"]["requirements_open"]
    assert sidebar == body["pending"]
    detail = client.get("/api/requirements/plants?detail=1").json()["plants"][0]
    assert list(detail["changes"].values())[0]["quantity"] == 11
    # The entry that was saved at once never waited, so it is counted nowhere here.
    assert body["pendingChanges"] == 1


def test_without_migration_075_the_page_loads_and_a_proposal_fails_plainly(client, db):
    from app.core.models import RequirementQuantityChange
    seed_requirement_catalogue(db)
    plant = _plant(db, "RQ66")
    item = _item(db, "MC4 Connector")
    RequirementQuantityChange.__table__.drop(db.get_bind())
    # Saving a number does not depend on that table. The history row cannot be written and is
    # dropped; the number itself, which is the point of the save, still goes in (migration 077).
    login_user(client, db, role="O&M Head", email="rq66-setup@example.com")
    saved = client.put(f"/api/requirements/plants/{plant.id}/items/{item.id}",
                       json={"quantity": 5, "make": "Elmax", "version": 0})
    assert saved.status_code == 200, saved.text
    assert _figure(client, plant, item)["quantity"] == 5

    _become(_engineer(db, plant, "rq66-se@example.com"))
    response = _propose(client, plant, item, 9, "Elmax")
    assert response.status_code == 503 and "075" in response.json()["detail"]
    assert client.get("/api/requirements/changes").status_code == 503
    login_user(client, db, role="O&M Head", email="rq66-head@example.com")
    body = client.get("/api/requirements/overview").json()
    assert body["pendingChanges"] == 0
    assert client.get("/api/requirements/plants?detail=1").status_code == 200
    assert client.get("/api/notifications/sidebar").status_code == 200


def test_the_change_migration_is_additive_with_row_level_security():
    from pathlib import Path
    sql = (Path(__file__).resolve().parents[1] / "database" / "migrations" /
           "075_requirement_quantity_changes.sql").read_text(encoding="utf-8").lower()
    for word in ("drop ", "delete ", "truncate ", "alter column", "update "):
        assert word not in sql.replace("on delete", "").replace("on update", ""), word
    assert sql.count("create table if not exists") == 1
    assert "create unique index if not exists uq_requirement_quantity_changes_pending" in sql
    assert "where status = 'pending'" in sql
    assert "enable row level security" in sql


# ── Telling the approvers, and the history of every entry (migration 077) ───────────────────

def _assignee(db, plant, email, name="Plant Assignee"):
    user = User(auth_provider="test", external_subject=email, email=email, display_name=name,
                role="Assignee", is_active=True)
    db.add(user)
    db.flush()
    db.add(UserPlantAssignment(user_id=user.id, plant_id=plant.id, assignment_role="Assignee"))
    db.commit()
    return user


def _notices(db, user, event=None):
    from app.core.models import Notification
    stmt = select(Notification).where(Notification.user_id == user.id)
    if event:
        stmt = stmt.where(Notification.event_type == event)
    return list(db.scalars(stmt.order_by(Notification.created_at)))


def test_a_change_tells_the_people_who_can_decide_it(client, db):
    """The approvers are told a number is waiting. The person who asked is not told about it."""
    seed_requirement_catalogue(db)
    plant, elsewhere = _plant(db, "RQ70"), _plant(db, "RQ71")
    item = _item(db, "Solar PV Module", "545 Wp")
    head = login_user(client, db, role="O&M Head", email="rq70-head@example.com")
    ours = _assignee(db, plant, "rq70-assignee@example.com")
    theirs = _assignee(db, elsewhere, "rq70-other-assignee@example.com", name="Other Assignee")
    engineer = _engineer(db, plant, "rq70-se@example.com")
    _become(engineer)

    _enter(client, plant, item, 1840, "Renew")
    # A first entry needs nobody's approval, so it alerts nobody.
    assert _notices(db, head) == [] and _notices(db, ours) == []

    change = _propose(client, plant, item, 1836, "Renew", note="4 broken").json()["change"]
    told = _notices(db, head, "requirement_quantity_change_proposed")
    assert len(told) == 1
    assert told[0].target_id == change["id"]
    assert "RQ70" in told[0].message and "1,836" in told[0].message and "Req Engineer" in told[0].message
    assert "approval" in told[0].title.lower()
    # The plant's own Assignee is told; one responsible for a different plant is not.
    assert len(_notices(db, ours, "requirement_quantity_change_proposed")) == 1
    assert _notices(db, theirs) == []
    assert _notices(db, engineer) == []


def test_whoever_asked_is_told_what_was_decided(client, db):
    seed_requirement_catalogue(db)
    plant = _plant(db, "RQ72")
    item = _item(db, "MC4 Connector")
    engineer = _engineer(db, plant, "rq72-se@example.com")
    _become(engineer)
    _enter(client, plant, item, 400, "Elmax")
    approve = _propose(client, plant, item, 450, "Elmax").json()["change"]

    approver = login_user(client, db, role="Assignee", email="rq72-assignee@example.com")
    client.patch(f"/api/requirements/changes/{approve['id']}/review", json={"decision": "approve"})
    said = _notices(db, engineer, "requirement_quantity_change_approved")
    assert len(said) == 1 and "450" in said[0].message

    _become(engineer)
    reject = _propose(client, plant, item, 500, "Elmax").json()["change"]
    _become(approver)
    client.patch(f"/api/requirements/changes/{reject['id']}/review",
                 json={"decision": "reject", "note": "Count it again"})
    refused = _notices(db, engineer, "requirement_quantity_change_rejected")
    assert len(refused) == 1 and "Count it again" in refused[0].message


def test_the_history_holds_every_entry_and_what_became_of_it(client, db):
    seed_requirement_catalogue(db)
    plant = _plant(db, "RQ73")
    item = _item(db, "MC4 Connector")
    engineer = _engineer(db, plant, "rq73-se@example.com")
    _become(engineer)
    _enter(client, plant, item, 400, "Elmax")
    change = _propose(client, plant, item, 450, "Elmax", note="counted again").json()["change"]

    approver = login_user(client, db, role="Assignee", email="rq73-assignee@example.com")
    client.patch(f"/api/requirements/changes/{change['id']}/review",
                 json={"decision": "approve", "note": "Matches the store book"})

    body = _history(client).json()
    assert body["total"] == 2
    # Both were written in the same second, so pick each one out rather than trusting the tie order.
    by_status = {e["status"]: e for e in body["entries"]}
    newest, first = by_status["Approved"], by_status["Saved"]
    assert newest["quantity"] == 450
    assert newest["enteredBy"] == "Req Engineer" and newest["decidedBy"] == approver.display_name
    assert newest["decisionNote"] == "Matches the store book"
    assert newest["note"] == "counted again"
    assert newest["previous"] == {"quantity": 400, "make": "Elmax", "source": "manual"}
    assert newest["siteCode"] == "RQ73" and newest["specification"] == item.specification
    # The first entry is there too, as what it was: saved, by the engineer, decided by nobody.
    assert first["quantity"] == 400
    assert first["enteredBy"] == "Req Engineer" and first["decidedBy"] is None
    # Whoever has decided anything, for the filter.
    assert body["approvers"] == [{"id": str(approver.id), "name": approver.display_name}]


def test_a_managers_own_save_is_in_the_history_too(client, db):
    """Saved at once, as it always was -- but recorded, so the history is the whole story."""
    seed_requirement_catalogue(db)
    plant = _plant(db, "RQ74")
    item = _item(db, "MC4 Connector")
    head = login_user(client, db, role="O&M Head", email="rq74-head@example.com")
    assert client.put(f"/api/requirements/plants/{plant.id}/items/{item.id}",
                      json={"quantity": 120, "make": "Elmax", "version": 0}).status_code == 200
    # And clearing it back to the BOM figure is recorded as cleared, not as a zero.
    assert client.put(f"/api/requirements/plants/{plant.id}/items/{item.id}",
                      json={"quantity": None, "make": None, "version": 1}).status_code == 200

    entries = _history(client).json()["entries"]
    assert [e["status"] for e in entries] == ["Saved", "Saved"]
    # Same second again, so go by the figures: one set it, the other cleared it.
    cleared = next(e for e in entries if e["quantity"] is None)
    assert cleared["previous"] == {"quantity": 120, "make": "Elmax", "source": "manual"}
    assert any(e["quantity"] == 120 for e in entries)
    assert all(e["enteredBy"] == head.display_name for e in entries)


def test_the_history_filters_by_plant_by_who_decided_it_and_by_status(client, db):
    seed_requirement_catalogue(db)
    one, two = _plant(db, "RQ75"), _plant(db, "RQ76")
    item = _item(db, "MC4 Connector")
    engineer = _engineer(db, one, "rq75-se@example.com")
    db.add(UserPlantAssignment(user_id=engineer.id, plant_id=two.id, assignment_role="Site Engineer"))
    db.commit()
    _become(engineer)
    _enter(client, one, item, 10, "Elmax")
    _enter(client, two, item, 20, "Elmax")
    waiting = _propose(client, one, item, 12, "Elmax").json()["change"]
    decided = _propose(client, two, item, 22, "Elmax").json()["change"]

    approver = login_user(client, db, role="Assignee", email="rq75-assignee@example.com")
    client.patch(f"/api/requirements/changes/{decided['id']}/review", json={"decision": "approve"})

    assert _history(client).json()["total"] == 4
    by_plant = _history(client, plant_id=str(one.id)).json()
    assert by_plant["total"] == 2 and {e["siteCode"] for e in by_plant["entries"]} == {"RQ75"}
    by_status = _history(client, status="Saved").json()
    assert by_status["total"] == 2 and {e["status"] for e in by_status["entries"]} == {"Saved"}
    # Filtering by the approver leaves out what nobody has decided yet.
    by_person = _history(client, decided_by=str(approver.id)).json()
    assert [e["id"] for e in by_person["entries"]] == [decided["id"]]
    assert waiting["id"] not in [e["id"] for e in by_person["entries"]]
    # Filters combine, and a plant outside scope is a 404 rather than an empty answer.
    both = _history(client, plant_id=str(two.id), status="Approved").json()
    assert [e["id"] for e in both["entries"]] == [decided["id"]]


def test_only_the_roles_that_manage_requirements_can_open_the_history(client, db):
    seed_requirement_catalogue(db)
    plant = _plant(db, "RQ77")
    _become(_engineer(db, plant, "rq77-se@example.com"))
    assert _history(client).status_code == 403
    login_user(client, db, role="Supervisor", email="rq77-sup@example.com")
    assert _history(client).status_code == 403
    for role in ("O&M Head", "Assignee", "Administration"):
        login_user(client, db, role=role, email=f"rq77-{role[:3].lower()}@example.com")
        assert _history(client).status_code == 200, role


def test_the_history_migration_is_additive_and_reruns_safely():
    from pathlib import Path
    sql = (Path(__file__).resolve().parents[1] / "database" / "migrations" /
           "077_requirement_quantity_history.sql").read_text(encoding="utf-8").lower()
    for word in ("drop table", "drop index", "delete ", "truncate ", "update "):
        assert word not in sql.replace("on delete", "").replace("on update", ""), word
    # It widens the status check and drops one NOT NULL; it alters nothing else.
    assert "alter column quantity drop not null" in sql
    assert sql.count("alter column") == 1
    assert "'saved'" in sql
    assert sql.count("create index if not exists") == 2
    # The one waiting change per plant item, from 075, is left exactly as it was.
    assert "uq_requirement_quantity_changes_pending" not in sql
