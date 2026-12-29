"""Inventory Management: scope, maker-checker, and stock arithmetic.

The rules these tests exist to hold down, all of them server-side:

* A pending transaction changes no balance. Only an approval moves stock, and it moves it in the
  same database transaction that records the approval.
* Nobody approves their own transaction, and a Site Engineer approves nothing at all -- not via
  the UI, and not by posting to the route directly.
* The Central Warehouse is out of a Site Engineer's reach entirely, as is any plant they are not
  assigned to. Both 404 rather than 403, so the API never confirms what it is hiding.
* Balances never go negative, and a rejected or queried transaction leaves stock exactly as it was.
* Damaged returns are recorded without ever joining usable stock.
* Every applied movement writes a ledger row carrying the balance either side of it.
"""
from __future__ import annotations

import uuid
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.core.models import (InventoryCatalogue, InventoryItem, InventoryLocation,
                             InventoryMovement, InventoryTransaction, MaterialRequest,
                             Plant, UserPlantAssignment)
from tests.conftest import login_user

BASE = "/api/inventory"


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------
def _plant(db, code, name=None):
    row = Plant(site_code=code, plant_name=name or f"Plant {code}", status="active")
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _location(db, plant=None, name="Central Warehouse"):
    row = InventoryLocation(kind="Plant" if plant else "Warehouse",
                            plant_id=plant.id if plant else None,
                            name=plant.plant_name if plant else name)
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _item(db, name="DC Fuse 1000V", part="FU-1000", unit="pcs", category="Protection Equipment"):
    row = InventoryCatalogue(item_code=f"ITM-{part}", item_name=name, part_number=part,
                             category=category, unit=unit, specification="1000V 16A gPV")
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _stock(db, location, catalogue, quantity="10", minimum=None, reserved="0"):
    row = InventoryItem(legacy_id=f"INV-{location.id.hex[:8]}-{catalogue.item_code}",
                        location_id=location.id, plant_id=location.plant_id,
                        catalogue_id=catalogue.id, item_name=catalogue.item_name,
                        unit=catalogue.unit, quantity=Decimal(quantity),
                        reserved_quantity=Decimal(reserved), damaged_quantity=Decimal("0"),
                        minimum_quantity=None if minimum is None else Decimal(minimum),
                        payload={})
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _assign(db, user, plant):
    db.add(UserPlantAssignment(user_id=user.id, plant_id=plant.id))
    db.commit()


def _submit(client, location, catalogue, **kw):
    body = {"operation": "Stock Receipt", "location_id": str(location.id),
            "catalogue_id": str(catalogue.id), "quantity": "5", "reason": "Delivery received"}
    body.update(kw)
    return client.post(f"{BASE}/transactions", json=body)


def _qty(db, item_id):
    db.expire_all()
    return Decimal(str(db.get(InventoryItem, item_id).quantity))


# ---------------------------------------------------------------------------
# Scope
# ---------------------------------------------------------------------------
def test_site_engineer_sees_only_their_plant_and_never_the_central_warehouse(client, db):
    engineer = login_user(client, db, role="Site Engineer", email="inv-se1@example.com")
    mine, theirs = _plant(db, "INV01"), _plant(db, "INV02")
    _assign(db, engineer, mine)
    _location(db, mine); _location(db, theirs); _location(db)   # plus the warehouse

    names = [loc["name"] for loc in client.get(f"{BASE}/locations").json()]
    assert names == ["Plant INV01"]
    assert "Central Warehouse" not in names


def test_portfolio_roles_see_every_plant_and_the_warehouse(client, db):
    login_user(client, db, role="O&M Head", email="inv-head1@example.com")
    _location(db, _plant(db, "INV03")); _location(db, _plant(db, "INV04")); _location(db)

    body = client.get(f"{BASE}/locations").json()
    assert {loc["kind"] for loc in body} == {"Plant", "Warehouse"}
    assert len(body) == 3


@pytest.mark.parametrize("target", ["warehouse", "other_plant"])
def test_a_site_engineer_cannot_reach_stock_outside_their_scope_even_by_direct_request(
        client, db, target):
    """Not a UI filter: the route itself refuses, and 404s rather than confirming existence."""
    engineer = login_user(client, db, role="Site Engineer", email=f"inv-se2{target}@example.com")
    mine = _plant(db, f"INV05{target[:3]}")
    _assign(db, engineer, mine)
    _location(db, mine)
    blocked = _location(db) if target == "warehouse" else _location(db, _plant(db, f"INV06{target[:3]}"))
    catalogue = _item(db, part=f"FU-{target[:4]}")

    assert client.get(f"{BASE}/stock", params={"location_id": str(blocked.id)}).status_code == 404
    assert _submit(client, blocked, catalogue).status_code == 404


# ---------------------------------------------------------------------------
# Maker-checker
# ---------------------------------------------------------------------------
def test_a_pending_transaction_changes_no_stock(client, db):
    engineer = login_user(client, db, role="Site Engineer", email="inv-se3@example.com")
    plant = _plant(db, "INV07")
    _assign(db, engineer, plant)
    location = _location(db, plant)
    catalogue = _item(db, part="FU-007")
    stock = _stock(db, location, catalogue, quantity="10")

    created = _submit(client, location, catalogue, quantity="5")
    assert created.status_code == 201
    assert created.json()["status"] == "Pending Approval"
    assert _qty(db, stock.id) == Decimal("10.000")       # untouched


def test_a_site_engineer_cannot_approve_anything_even_by_posting_to_the_route(client, db):
    engineer = login_user(client, db, role="Site Engineer", email="inv-se4@example.com")
    plant = _plant(db, "INV08")
    _assign(db, engineer, plant)
    location = _location(db, plant)
    catalogue = _item(db, part="FU-008")
    stock = _stock(db, location, catalogue, quantity="10")
    txn_id = _submit(client, location, catalogue, quantity="5").json()["id"]

    # Still signed in as the Site Engineer: the role has no inventory.approve permission at all.
    refused = client.patch(f"{BASE}/transactions/{txn_id}/review", json={"action": "approve"})
    assert refused.status_code == 403
    assert "inventory.approve" in refused.json()["detail"]
    assert _qty(db, stock.id) == Decimal("10.000")


def test_an_approver_cannot_approve_their_own_transaction(client, db):
    head = login_user(client, db, role="O&M Head", email="inv-head2@example.com")
    location = _location(db, _plant(db, "INV09"))
    catalogue = _item(db, part="FU-009")
    stock = _stock(db, location, catalogue, quantity="10")
    txn_id = _submit(client, location, catalogue, quantity="5").json()["id"]

    refused = client.patch(f"{BASE}/transactions/{txn_id}/review", json={"action": "approve"})
    assert refused.status_code == 403
    assert "cannot approve a transaction you submitted" in refused.json()["detail"]
    assert _qty(db, stock.id) == Decimal("10.000")
    assert head.id is not None


def test_one_authorised_approval_is_enough_and_a_second_is_refused(client, db):
    """Approval by either an O&M Head or an Assignee is sufficient; never both, never twice."""
    engineer = login_user(client, db, role="Site Engineer", email="inv-se5@example.com")
    plant = _plant(db, "INV10")
    _assign(db, engineer, plant)
    location = _location(db, plant)
    catalogue = _item(db, part="FU-010")
    stock = _stock(db, location, catalogue, quantity="10")
    txn_id = _submit(client, location, catalogue, quantity="5").json()["id"]

    login_user(client, db, role="Assignee", email="inv-assignee1@example.com")
    first = client.patch(f"{BASE}/transactions/{txn_id}/review", json={"action": "approve"})
    assert first.status_code == 200
    assert first.json()["status"] == "Completed"
    assert _qty(db, stock.id) == Decimal("15.000")

    # A replayed approval must not post the movement a second time.
    login_user(client, db, role="O&M Head", email="inv-head3@example.com")
    second = client.patch(f"{BASE}/transactions/{txn_id}/review", json={"action": "approve"})
    assert second.status_code == 409
    assert _qty(db, stock.id) == Decimal("15.000")


@pytest.mark.parametrize("action,expected", [("reject", "Rejected"),
                                             ("need_info", "Need More Information")])
def test_a_rejected_or_queried_transaction_leaves_stock_exactly_as_it_was(
        client, db, action, expected):
    engineer = login_user(client, db, role="Site Engineer", email=f"inv-se6{action}@example.com")
    plant = _plant(db, f"INV11{action[:3]}")
    _assign(db, engineer, plant)
    location = _location(db, plant)
    catalogue = _item(db, part=f"FU-11{action[:3]}")
    stock = _stock(db, location, catalogue, quantity="10")
    txn_id = _submit(client, location, catalogue, quantity="5").json()["id"]

    login_user(client, db, role="O&M Head", email=f"inv-head4{action}@example.com")
    done = client.patch(f"{BASE}/transactions/{txn_id}/review",
                        json={"action": action, "note": "Supporting photograph missing"})
    assert done.status_code == 200
    assert done.json()["status"] == expected
    assert _qty(db, stock.id) == Decimal("10.000")


def test_rejecting_without_a_reason_is_refused(client, db):
    login_user(client, db, role="Site Engineer", email="inv-se7@example.com")
    engineer = db.query(type(login_user.__self__)) if False else None   # keep linters quiet
    plant = _plant(db, "INV12")
    _assign(db, db.query(__import__("app.core.models", fromlist=["User"]).User)
            .filter_by(email="inv-se7@example.com").one(), plant)
    location = _location(db, plant)
    catalogue = _item(db, part="FU-012")
    _stock(db, location, catalogue, quantity="10")
    txn_id = _submit(client, location, catalogue, quantity="5").json()["id"]

    login_user(client, db, role="O&M Head", email="inv-head5@example.com")
    refused = client.patch(f"{BASE}/transactions/{txn_id}/review", json={"action": "reject"})
    assert refused.status_code == 422
    assert engineer is None


# ---------------------------------------------------------------------------
# Stock arithmetic
# ---------------------------------------------------------------------------
def _approved(client, db, location, catalogue, **kw):
    """Submit as an Assignee and approve as an O&M Head, so maker-checker is satisfied."""
    login_user(client, db, role="Assignee", email=f"inv-maker-{kw.get('tag','x')}@example.com")
    txn_id = _submit(client, location, catalogue, **{k: v for k, v in kw.items() if k != "tag"}).json()["id"]
    login_user(client, db, role="O&M Head", email=f"inv-checker-{kw.get('tag','x')}@example.com")
    return client.patch(f"{BASE}/transactions/{txn_id}/review", json={"action": "approve"})


def test_consumption_deducts_and_a_receipt_adds(client, db):
    login_user(client, db, role="O&M Head", email="inv-setup1@example.com")
    location = _location(db, _plant(db, "INV13"))
    catalogue = _item(db, part="FU-013")
    stock = _stock(db, location, catalogue, quantity="10")

    _approved(client, db, location, catalogue, operation="Material Consumption",
              quantity="4", reason="Inverter fan replacement", tag="consume")
    assert _qty(db, stock.id) == Decimal("6.000")

    _approved(client, db, location, catalogue, operation="Stock Receipt",
              quantity="7", reason="Delivery", tag="receive")
    assert _qty(db, stock.id) == Decimal("13.000")


def test_stock_never_goes_negative(client, db):
    login_user(client, db, role="O&M Head", email="inv-setup2@example.com")
    location = _location(db, _plant(db, "INV14"))
    catalogue = _item(db, part="FU-014")
    stock = _stock(db, location, catalogue, quantity="3")

    refused = _approved(client, db, location, catalogue, operation="Stock Out",
                        quantity="5", reason="Issued to contractor", tag="oversell")
    assert refused.status_code == 409
    assert "Insufficient stock" in refused.json()["detail"]
    assert _qty(db, stock.id) == Decimal("3.000")


def test_a_damaged_return_is_recorded_but_never_joins_usable_stock(client, db):
    login_user(client, db, role="O&M Head", email="inv-setup3@example.com")
    location = _location(db, _plant(db, "INV15"))
    catalogue = _item(db, part="FU-015")
    stock = _stock(db, location, catalogue, quantity="10")

    _approved(client, db, location, catalogue, operation="Material Return", quantity="2",
              condition="Damaged", reason="Returned burnt", tag="damaged")
    db.expire_all()
    row = db.get(InventoryItem, stock.id)
    assert Decimal(str(row.quantity)) == Decimal("10.000")          # usable, unchanged
    assert Decimal(str(row.damaged_quantity)) == Decimal("2.000")   # recorded separately

    _approved(client, db, location, catalogue, operation="Material Return", quantity="3",
              condition="Usable", reason="Unused, good condition", tag="usable")
    assert _qty(db, stock.id) == Decimal("13.000")


def test_a_stock_adjustment_reconciles_to_the_counted_figure_and_logs_the_discrepancy(client, db):
    login_user(client, db, role="O&M Head", email="inv-setup4@example.com")
    location = _location(db, _plant(db, "INV16"))
    catalogue = _item(db, part="FU-016")
    stock = _stock(db, location, catalogue, quantity="10")

    _approved(client, db, location, catalogue, operation="Stock Adjustment", quantity="2",
              counted_quantity="8", reason="Physical verification", tag="adjust")
    assert _qty(db, stock.id) == Decimal("8.000")

    movement = db.query(InventoryMovement).filter(
        InventoryMovement.movement_type == "Stock Adjustment").one()
    assert Decimal(str(movement.previous_balance)) == Decimal("10.000")
    assert Decimal(str(movement.new_balance)) == Decimal("8.000")
    assert Decimal(str(movement.quantity)) == Decimal("-2.000")


def test_every_applied_movement_records_the_balance_either_side_and_who_approved_it(client, db):
    login_user(client, db, role="O&M Head", email="inv-setup5@example.com")
    location = _location(db, _plant(db, "INV17"))
    catalogue = _item(db, part="FU-017")
    _stock(db, location, catalogue, quantity="10")

    _approved(client, db, location, catalogue, operation="Stock Receipt", quantity="5",
              reason="Delivery", tag="ledger")

    movement = db.query(InventoryMovement).filter(
        InventoryMovement.movement_type == "Stock Receipt").one()
    assert Decimal(str(movement.previous_balance)) == Decimal("10.000")
    assert Decimal(str(movement.new_balance)) == Decimal("15.000")
    assert movement.approved_name == "Test User"
    assert movement.transaction_id is not None


# ---------------------------------------------------------------------------
# Transfers
# ---------------------------------------------------------------------------
def test_a_transfer_reserves_then_moves_only_on_confirmed_dispatch_and_receipt(client, db):
    login_user(client, db, role="O&M Head", email="inv-setup6@example.com")
    source = _location(db)                                   # Central Warehouse
    destination = _location(db, _plant(db, "INV18"))
    catalogue = _item(db, part="FU-018")
    src_stock = _stock(db, source, catalogue, quantity="10")

    approved = _approved(client, db, source, catalogue, operation="Stock Transfer", quantity="4",
                         destination_location_id=str(destination.id),
                         reason="Replenish plant store", tag="transfer")
    assert approved.status_code == 200
    assert approved.json()["status"] == "Approved"
    db.expire_all()
    # Approval only reserves: the stock has not left the warehouse yet.
    assert Decimal(str(db.get(InventoryItem, src_stock.id).quantity)) == Decimal("10.000")
    assert Decimal(str(db.get(InventoryItem, src_stock.id).reserved_quantity)) == Decimal("4.000")

    txn_id = approved.json()["id"]
    client.post(f"{BASE}/transactions/{txn_id}/dispatch", json={"quantity": "4"})
    db.expire_all()
    assert Decimal(str(db.get(InventoryItem, src_stock.id).quantity)) == Decimal("6.000")
    assert Decimal(str(db.get(InventoryItem, src_stock.id).reserved_quantity)) == Decimal("0.000")
    # Not yet at the destination: stock is never in two places at once.
    assert db.query(InventoryItem).filter(
        InventoryItem.location_id == destination.id).one_or_none() is None

    received = client.post(f"{BASE}/transactions/{txn_id}/receive", json={"quantity": "4"})
    assert received.json()["status"] == "Completed"
    db.expire_all()
    arrived = db.query(InventoryItem).filter(InventoryItem.location_id == destination.id).one()
    assert Decimal(str(arrived.quantity)) == Decimal("4.000")


def test_a_transfer_supports_partial_dispatch_and_partial_receipt(client, db):
    login_user(client, db, role="O&M Head", email="inv-setup7@example.com")
    source = _location(db)
    destination = _location(db, _plant(db, "INV19"))
    catalogue = _item(db, part="FU-019")
    _stock(db, source, catalogue, quantity="10")

    txn_id = _approved(client, db, source, catalogue, operation="Stock Transfer", quantity="6",
                       destination_location_id=str(destination.id),
                       reason="Split delivery", tag="partial").json()["id"]

    client.post(f"{BASE}/transactions/{txn_id}/dispatch", json={"quantity": "4"})
    part = client.post(f"{BASE}/transactions/{txn_id}/receive", json={"quantity": "4"})
    assert part.json()["status"] == "Dispatched"          # not complete: 2 still outstanding

    # Receipt can never exceed what has actually been dispatched.
    over = client.post(f"{BASE}/transactions/{txn_id}/receive", json={"quantity": "2"})
    assert over.status_code == 422

    client.post(f"{BASE}/transactions/{txn_id}/dispatch", json={"quantity": "2"})
    done = client.post(f"{BASE}/transactions/{txn_id}/receive", json={"quantity": "2"})
    assert done.json()["status"] == "Completed"
    db.expire_all()
    arrived = db.query(InventoryItem).filter(InventoryItem.location_id == destination.id).one()
    assert Decimal(str(arrived.quantity)) == Decimal("6.000")


def test_a_transfer_cannot_reserve_stock_that_is_already_reserved(client, db):
    login_user(client, db, role="O&M Head", email="inv-setup8@example.com")
    source = _location(db)
    destination = _location(db, _plant(db, "INV20"))
    catalogue = _item(db, part="FU-020")
    _stock(db, source, catalogue, quantity="5", reserved="4")

    refused = _approved(client, db, source, catalogue, operation="Stock Transfer", quantity="3",
                        destination_location_id=str(destination.id),
                        reason="Second claim on the same stock", tag="double")
    assert refused.status_code == 409
    assert "Insufficient unreserved stock" in refused.json()["detail"]


def test_consumption_cannot_use_stock_reserved_for_a_transfer(client, db):
    login_user(client, db, role="O&M Head", email="inv-setup-reserved@example.com")
    location = _location(db, _plant(db, "INV_RESERVED"))
    catalogue = _item(db, part="FU-RESERVED")
    stock = _stock(db, location, catalogue, quantity="10", reserved="4")

    refused = _approved(client, db, location, catalogue, operation="Material Consumption",
                        quantity="7", reason="Would oversell reserved stock", tag="reserved")
    assert refused.status_code == 409
    assert "Insufficient stock" in refused.json()["detail"]
    assert _qty(db, stock.id) == Decimal("10.000")


# ---------------------------------------------------------------------------
# Register, catalogue and requests
# ---------------------------------------------------------------------------
def test_stock_status_is_in_low_or_out_against_the_minimum_level(client, db):
    login_user(client, db, role="O&M Head", email="inv-setup9@example.com")
    location = _location(db, _plant(db, "INV21"))
    healthy = _item(db, name="Healthy", part="H-1")
    low = _item(db, name="Low", part="L-1")
    out = _item(db, name="Out", part="O-1")
    _stock(db, location, healthy, quantity="10", minimum="3")
    _stock(db, location, low, quantity="3", minimum="3")        # at the threshold counts as low
    _stock(db, location, out, quantity="0", minimum="3")

    body = client.get(f"{BASE}/stock", params={"location_id": str(location.id)}).json()
    states = {row["item_name"]: row["stock_status"] for row in body["items"]}
    assert states == {"Healthy": "In Stock", "Low": "Low Stock", "Out": "Out of Stock"}
    assert body["summary"] == {"total_items": 3, "total_available": "13.000",
                               "low_stock": 1, "out_of_stock": 1}


def test_warehouse_and_plant_rows_are_reported_with_their_own_location_never_merged(client, db):
    login_user(client, db, role="O&M Head", email="inv-setup10@example.com")
    plant_store = _location(db, _plant(db, "INV22"))
    store = _location(db)
    catalogue = _item(db, part="FU-022")
    _stock(db, plant_store, catalogue, quantity="4")
    _stock(db, store, catalogue, quantity="6")

    rows = client.get(f"{BASE}/stock").json()["items"]
    by_location = {r["location_kind"]: r["available_quantity"] for r in rows}
    assert by_location == {"Plant": "4.000", "Warehouse": "6.000"}


def test_a_duplicate_catalogue_entry_is_refused(client, db):
    login_user(client, db, role="O&M Head", email="inv-setup11@example.com")
    first = client.post(f"{BASE}/catalogue", json={
        "item_name": "DC Fuse 1000V", "category": "Protection Equipment",
        "unit": "pcs", "part_number": "FU-1000"})
    assert first.status_code == 201

    # Same item, differently spaced and cased: still the same item.
    again = client.post(f"{BASE}/catalogue", json={
        "item_name": "  dc   fuse 1000v ", "category": "Electrical",
        "unit": "nos", "part_number": "fu-1000"})
    assert again.status_code == 409
    assert "already in the catalogue" in again.json()["detail"]


def test_a_site_engineer_cannot_edit_the_shared_catalogue(client, db):
    login_user(client, db, role="Site Engineer", email="inv-se8@example.com")
    refused = client.post(f"{BASE}/catalogue", json={
        "item_name": "Unapproved part", "category": "Other", "unit": "pcs"})
    assert refused.status_code == 403


def test_raising_a_request_moves_no_stock_and_the_requester_cannot_review_it(client, db):
    engineer = login_user(client, db, role="Site Engineer", email="inv-se9@example.com")
    plant = _plant(db, "INV23")
    _assign(db, engineer, plant)
    location = _location(db, plant)
    catalogue = _item(db, part="FU-023")
    stock = _stock(db, location, catalogue, quantity="10")

    raised = client.post(f"{BASE}/requests", json={
        "plant_id": str(plant.id), "catalogue_id": str(catalogue.id),
        "quantity": "3", "remarks": "Replacement of damaged inverter fan"})
    assert raised.status_code == 201
    body = raised.json()
    assert body["request_no"].startswith("REQ-")
    assert body["status"] == "Submitted"
    assert body["unit"] == catalogue.unit                 # taken from the catalogue, not typed
    assert body["specification"] == catalogue.specification
    assert _qty(db, stock.id) == Decimal("10.000")        # approving a request moves nothing

    # The Site Engineer has no approve permission at all.
    assert client.patch(f"{BASE}/requests/{body['id']}/review",
                        json={"action": "approve"}).status_code == 403


def test_an_approved_request_waits_for_stock_when_the_plant_does_not_have_it(client, db):
    engineer = login_user(client, db, role="Site Engineer", email="inv-se10@example.com")
    plant = _plant(db, "INV24")
    _assign(db, engineer, plant)
    location = _location(db, plant)
    catalogue = _item(db, part="FU-024")
    _stock(db, location, catalogue, quantity="1")
    request_id = client.post(f"{BASE}/requests", json={
        "plant_id": str(plant.id), "catalogue_id": str(catalogue.id),
        "quantity": "5", "remarks": "DC cable maintenance"}).json()["id"]

    login_user(client, db, role="O&M Head", email="inv-head6@example.com")
    reviewed = client.patch(f"{BASE}/requests/{request_id}/review", json={"action": "approve"})
    assert reviewed.json()["status"] == "Awaiting Stock"

    db.expire_all()
    assert db.get(MaterialRequest, __import__("uuid").UUID(request_id)).approver_name == "Test User"


def test_a_site_engineer_cannot_raise_a_request_against_another_plant(client, db):
    engineer = login_user(client, db, role="Site Engineer", email="inv-se11@example.com")
    mine, theirs = _plant(db, "INV25"), _plant(db, "INV26")
    _assign(db, engineer, mine)
    catalogue = _item(db, part="FU-025")

    refused = client.post(f"{BASE}/requests", json={
        "plant_id": str(theirs.id), "catalogue_id": str(catalogue.id),
        "quantity": "1", "remarks": "Not my plant"})
    assert refused.status_code == 404


def test_the_approvals_dashboard_counts_pending_work_per_operation(client, db):
    engineer = login_user(client, db, role="Site Engineer", email="inv-se12@example.com")
    plant = _plant(db, "INV27")
    _assign(db, engineer, plant)
    location = _location(db, plant)
    catalogue = _item(db, part="FU-027")
    _stock(db, location, catalogue, quantity="20")
    _submit(client, location, catalogue, operation="Stock Receipt", quantity="1", reason="a")
    _submit(client, location, catalogue, operation="Stock Receipt", quantity="2", reason="b")
    _submit(client, location, catalogue, operation="Stock Out", quantity="3", reason="c")

    login_user(client, db, role="O&M Head", email="inv-head7@example.com")
    body = client.get(f"{BASE}/transactions", params={"pending_only": True}).json()
    assert body["pending"]["Stock Receipt"] == 2
    assert body["pending"]["Stock Out"] == 1
    assert body["pending"]["Stock Adjustment"] == 0
    assert body["total"] == 3


def test_an_approver_sees_the_balance_before_and_after_before_deciding(client, db):
    engineer = login_user(client, db, role="Site Engineer", email="inv-se13@example.com")
    plant = _plant(db, "INV28")
    _assign(db, engineer, plant)
    location = _location(db, plant)
    catalogue = _item(db, part="FU-028")
    _stock(db, location, catalogue, quantity="10")
    txn_id = _submit(client, location, catalogue, operation="Material Consumption",
                     quantity="4", reason="Fan replacement").json()["id"]

    login_user(client, db, role="O&M Head", email="inv-head8@example.com")
    detail = client.get(f"{BASE}/transactions/{txn_id}").json()
    assert detail["current_balance"] == "10.000"
    assert detail["expected_balance"] == "6.000"
    assert detail["reason"] == "Fan replacement"


def test_the_movement_ledger_has_no_delete_or_update_route(client, db):
    """Corrections are reversals; history is never edited away."""
    from app.inventory.router import router
    paths = {(r.path, tuple(sorted(r.methods))) for r in router.routes}
    assert not any("movements" in path and method in ("DELETE", "PUT", "PATCH")
                   for path, methods in paths for method in methods)


def test_a_viewer_role_has_no_inventory_access_at_all(client, db):
    login_user(client, db, role="Viewer", email="inv-viewer@example.com")
    assert client.get(f"{BASE}/locations").status_code == 403
    assert client.get(f"{BASE}/stock").status_code == 403


def test_inventory_migration_seeds_plant_locations_from_the_existing_plant_name_column():
    from pathlib import Path

    migration = Path(__file__).parents[1] / "database" / "migrations" / "071_inventory_management.sql"
    sql = migration.read_text(encoding="utf-8")
    assert "SELECT 'Plant', p.id, p.plant_name" in sql
    assert "SELECT 'Plant', p.id, p.name" not in sql


def test_a_supervisor_can_read_inventory_but_cannot_submit_or_approve(client, db):
    login_user(client, db, role="Supervisor", email="inv-sup@example.com")
    assert client.get(f"{BASE}/stock").status_code == 200
    assert client.post(f"{BASE}/transactions", json={
        "operation": "Stock Receipt", "location_id": str(__import__("uuid").uuid4()),
        "catalogue_id": str(__import__("uuid").uuid4()), "quantity": "1",
        "reason": "x"}).status_code == 403


# ---------------------------------------------------------------------------
# Picking an item the way the rest of the portal names one
# ---------------------------------------------------------------------------
# A stock operation is raised against the equipment catalogue (migration 074) -- category,
# item, sub part, make -- not against a second, half-empty item list. These tests hold down
# the two halves of that: the list a location offers, and what posting a sub part records.
def _seeded_catalogue(db):
    from tests.requirement_catalogue_seed import seed_requirement_catalogue
    from app.requirements import quantities
    quantities.clear_cache()
    items = seed_requirement_catalogue(db)
    return items


def test_the_pick_list_is_the_equipment_catalogue_with_this_locations_figures(client, db):
    login_user(client, db, role="O&M Head", email="inv-pick1@example.com")
    items = _seeded_catalogue(db)
    plant = _plant(db, "INVPK1")
    location = _location(db, plant)
    # One sub part already has stock here; it is the only one an out-operation could name.
    stocked = items[0]
    shared = _item(db, name=f"{stocked.equipment} - {stocked.specification}",
                   part=f"PK-{stocked.item_code}", unit=stocked.unit or "Nos",
                   category=stocked.category)
    stocked.inventory_catalogue_id = shared.id
    db.commit()
    _stock(db, location, shared, quantity="7")

    body = client.get(f"{BASE}/catalogue/for-location",
                      params={"location_id": str(location.id)}).json()

    assert body["locationName"] == plant.plant_name
    assert len(body["items"]) == len(items)
    rows = {row["id"]: row for row in body["items"]}
    assert rows[str(stocked.id)]["available"] == "7"
    assert rows[str(stocked.id)]["category"] == stocked.category
    assert rows[str(stocked.id)]["makes"] == list(stocked.makes or [])
    # Everything else is offered too, at zero, so a receipt can name a sub part never held here.
    assert [r["available"] for r in body["items"]].count("0") == len(items) - 1


def test_the_pick_list_shows_what_the_plant_is_recorded_as_holding(client, db):
    from app.core.models import PlantRequirementQuantity

    user = login_user(client, db, role="O&M Head", email="inv-pick2@example.com")
    items = _seeded_catalogue(db)
    plant = _plant(db, "INVPK2")
    location = _location(db, plant)
    item = items[0]
    db.add(PlantRequirementQuantity(plant_id=plant.id, item_id=item.id, quantity=24,
                                    make=(item.makes or ["Any"])[0], updated_by=user.id))
    db.commit()

    body = client.get(f"{BASE}/catalogue/for-location",
                      params={"location_id": str(location.id)}).json()
    row = next(r for r in body["items"] if r["id"] == str(item.id))
    assert row["atPlant"] == "24"
    assert row["plantMake"] == (item.makes or ["Any"])[0]
    # A sub part with no recorded number says so, rather than reading as a zero.
    assert any(r["atPlant"] is None for r in body["items"])


def test_a_site_engineer_can_only_ask_for_their_own_plants_pick_list(client, db):
    engineer = login_user(client, db, role="Site Engineer", email="inv-pick3@example.com")
    _seeded_catalogue(db)
    mine, theirs = _plant(db, "INVPK3"), _plant(db, "INVPK4")
    _assign(db, engineer, mine)
    ours, blocked, warehouse = _location(db, mine), _location(db, theirs), _location(db)

    assert client.get(f"{BASE}/catalogue/for-location",
                      params={"location_id": str(ours.id)}).status_code == 200
    for hidden in (blocked, warehouse):
        assert client.get(f"{BASE}/catalogue/for-location",
                          params={"location_id": str(hidden.id)}).status_code == 404


def test_a_sub_part_becomes_one_stock_item_and_the_make_is_recorded_on_the_movement(client, db):
    """The sub part's stock item is created on first use, so the same row is used next time."""
    items = _seeded_catalogue(db)
    item = items[0]
    make = (item.makes or ["Any"])[0]
    login_user(client, db, role="O&M Head", email="inv-pick4@example.com")
    plant = _plant(db, "INVPK5")
    location = _location(db, plant)

    login_user(client, db, role="Assignee", email="inv-pick4-maker@example.com")
    created = client.post(f"{BASE}/transactions", json={
        "operation": "Stock Receipt", "location_id": str(location.id),
        "requirement_item_id": str(item.id), "make": make,
        "quantity": "4", "reason": "Delivery received"})
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["make"] == make
    linked = body["catalogue_id"]

    db.expire_all()
    assert db.get(InventoryCatalogue, uuid.UUID(linked)).item_name == \
        f"{item.equipment} - {item.specification}"[:255]
    # The catalogue row now points at that stock item, so the next operation reuses it.
    assert str(db.get(type(item), item.id).inventory_catalogue_id) == linked

    login_user(client, db, role="O&M Head", email="inv-pick4-checker@example.com")
    approved = client.patch(f"{BASE}/transactions/{body['id']}/review", json={"action": "approve"})
    assert approved.status_code == 200
    db.expire_all()
    balances = db.scalars(select(InventoryItem).where(InventoryItem.location_id == location.id)).all()
    assert [Decimal(str(row.quantity)) for row in balances] == [Decimal("4")]
    assert [str(row.catalogue_id) for row in balances] == [linked]


def test_a_stock_operation_must_name_its_item_exactly_once(client, db):
    items = _seeded_catalogue(db)
    login_user(client, db, role="O&M Head", email="inv-pick5@example.com")
    location = _location(db, _plant(db, "INVPK6"))
    catalogue = _item(db, part="PK-BOTH")
    base = {"operation": "Stock Receipt", "location_id": str(location.id),
            "quantity": "1", "reason": "Delivery received"}

    assert client.post(f"{BASE}/transactions", json=base).status_code == 422
    both = dict(base, catalogue_id=str(catalogue.id), requirement_item_id=str(items[0].id))
    assert client.post(f"{BASE}/transactions", json=both).status_code == 422


def test_an_unknown_sub_part_is_refused_without_creating_a_stock_item(client, db):
    login_user(client, db, role="O&M Head", email="inv-pick6@example.com")
    location = _location(db, _plant(db, "INVPK7"))
    before = len(db.scalars(select(InventoryCatalogue)).all())
    refused = client.post(f"{BASE}/transactions", json={
        "operation": "Stock Receipt", "location_id": str(location.id),
        "requirement_item_id": str(uuid.uuid4()), "quantity": "1", "reason": "x"})
    assert refused.status_code == 404
    assert len(db.scalars(select(InventoryCatalogue)).all()) == before
