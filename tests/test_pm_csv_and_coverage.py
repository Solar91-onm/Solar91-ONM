"""Regression tests for the plant/unit-aware PM redesign and native CSV uploads."""
from app.core.models import OMTask, PMUnitConfig, Plant
from tests.conftest import login_user


def plant(db, code="PM-A", name="Plant A"):
    value = Plant(site_code=code, plant_name=name)
    db.add(value)
    db.commit()
    db.refresh(value)
    return value


def csv_bytes(row, bom=False):
    payload = "Equipment type,Plant(s),Task - what to do,Frequency,No. of units,Units per day,Start date\r\n" + row
    return (("\ufeff" if bom else "") + payload).encode("utf-8")


def test_csv_dry_run_then_commit_with_unit_quantities(client, db):
    login_user(client, db, role="O&M Head")
    plant(db)
    payload = csv_bytes('Inverter,PM-A,"Inspect, clean and test",Monthly,3,2,2026-11-02\r\n', bom=True)
    pre = client.post("/api/pm-plan/import?dry_run=true", files={"file": ("plan.csv", payload, "text/csv")})
    assert pre.status_code == 200, pre.text
    assert pre.json()["tasks"] == 3
    assert db.query(OMTask).count() == 0
    done = client.post("/api/pm-plan/import?dry_run=false", files={"file": ("plan.csv", payload, "text/csv")})
    assert done.status_code == 200, done.text
    assert done.json()["tasks"] == 3
    assert sorted(t.unit_no for t in db.query(OMTask).all()) == [1, 2, 3]


def test_csv_validation_never_partially_creates_tasks(client, db):
    login_user(client, db, role="O&M Head")
    plant(db)
    payload = csv_bytes('Inverter,PM-A,Clean,Monthly,2,1,2026-11-01\nUnknown,PM-A,Test,Monthly,2,1,2026-11-01\n')
    r = client.post("/api/pm-plan/import?dry_run=false", files={"file": ("plan.csv", payload)})
    assert r.status_code == 422
    assert db.query(OMTask).count() == 0


def test_csv_utf8_and_required_headers(client, db):
    login_user(client, db, role="O&M Head")
    assert client.post("/api/pm-plan/import", files={"file": ("x.csv", b"Name,Date\nX,2026-11-01")}).status_code == 422
    assert client.post("/api/pm-plan/import", files={"file": ("x.csv", b"\xff\xff")}).status_code == 422


def test_pm_unit_inventory_is_scoped_for_site_engineer(client, db):
    """A Site Engineer reads the saved unit counts for their own plant, and only that plant.

    Their dashboard shows the inverter and string counts for the plant they are assigned to, so
    the read is open to them; editing stays with the O&M team. The scope is what matters here:
    the response must never carry another plant's configuration.
    """
    from uuid import UUID

    from app.core.models import UserPlantAssignment

    mine = plant(db, code="PM-MINE", name="My Plant")
    theirs = plant(db, code="PM-THEIRS", name="Someone Else's Plant")
    db.add(PMUnitConfig(plant_id=mine.id, equipment_type="Inverter", total_units=6, units_per_day=2))
    db.add(PMUnitConfig(plant_id=theirs.id, equipment_type="Inverter", total_units=9, units_per_day=3))
    db.commit()

    engineer = login_user(client, db, role="Site Engineer")
    db.add(UserPlantAssignment(user_id=engineer.id, plant_id=UUID(str(mine.id))))
    db.commit()

    response = client.get("/api/pm-plan/unit-config")
    assert response.status_code == 200, response.text
    plant_ids = {row["plant_id"] for row in response.json()["configs"]}
    assert plant_ids == {str(mine.id)}, "a Site Engineer must only see their own plant"
    assert str(theirs.id) not in plant_ids

    # Reading is all they may do: the configuration itself is still the O&M team's.
    assert client.put("/api/pm-plan/unit-config", json={
        "plant": "My Plant", "equipment_type": "Inverter",
        "total_units": 99, "units_per_day": 1,
    }).status_code == 403


def test_pm_inventory_lists_unit_config_without_scheduled_tasks(client, db):
    """A configured category appears in unit-config even before any PM job exists for it."""
    login_user(client, db, role="O&M Head")
    p = plant(db)
    db.add(PMUnitConfig(plant_id=p.id, equipment_type="Transformer", total_units=7, units_per_day=2))
    db.commit()
    r = client.get("/api/pm-plan/unit-config")
    assert r.status_code == 200, r.text
    configs = r.json()["configs"]
    row = next(c for c in configs if c["equipment_type"] == "Transformer")
    assert (row["plant_id"], row["total_units"], row["units_per_day"]) == (str(p.id), 7, 2)
    assert db.query(OMTask).count() == 0
