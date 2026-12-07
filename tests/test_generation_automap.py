"""Automatic plant -> SolarSmart site mapping.

The shapes here are the live portfolio's: SolarSmart names a site "Abhaneri- ABH_01" while
``plants.site_code`` holds ``ABH01``, most site coordinates are the unset ``[0, 0]``, and
several real sites share one point. The site code is therefore the only signal that places a
plant, and these tests pin both halves of that: it must map the obvious ones, and it must
refuse anything it cannot tell apart.
"""
from __future__ import annotations

from uuid import uuid4

from app.core.models import Plant
from app.generation.automap import automap_plants


class StubClient:
    def __init__(self, sites):
        self._sites = sites

    def get_sites(self):
        return list(self._sites)


def _site(name, *, coordinates=None):
    return {"id": str(uuid4()), "name": name, "coordinates": coordinates}


def test_site_code_maps_plants_whose_coordinates_are_useless(db):
    """Four plants, no coordinates on either side, all placed by their code."""
    plants = [
        Plant(site_code="RAM01", plant_name="Ramnagar"),
        Plant(site_code="RRP01", plant_name="Ramnagar Rampura"),
        Plant(site_code="ALN01", plant_name="Alaniyawas 01"),
        Plant(site_code="ALN02", plant_name="Alaniyawas 02"),
    ]
    db.add_all(plants)
    db.commit()

    sites = [
        _site("Ramnagar- RAM_01", coordinates=[0, 0]),
        _site("Ramnagar Rampura- RRP_01", coordinates=[0, 0]),
        _site("Alaniyawas 01- ALN_01", coordinates=[26.51136, 74.31328]),
        _site("Alaniyawas 02- ALN_02", coordinates=[26.51136, 74.31328]),
    ]
    summary = automap_plants(db, StubClient(sites))

    assert summary["mapped"] == 4
    assert summary["byCode"] == 4
    by_name = {site["name"]: site["id"] for site in sites}
    for plant, expected in zip(plants, [
        "Ramnagar- RAM_01", "Ramnagar Rampura- RRP_01",
        "Alaniyawas 01- ALN_01", "Alaniyawas 02- ALN_02",
    ]):
        db.refresh(plant)
        # RAM01 must not be dragged onto "Ramnagar Rampura", which starts with the same word.
        assert str(plant.solarsmart_site_id) == by_name[expected]


def test_null_island_coordinates_never_match(db):
    """``[0, 0]`` is the unset default: a plant must not be mapped by sitting near it."""
    plant = Plant(site_code="NUL01", plant_name="Nowhere", latitude=0.0, longitude=0.0)
    db.add(plant)
    db.commit()

    summary = automap_plants(db, StubClient([_site("Unrelated Site", coordinates=[0, 0])]))

    assert summary["mapped"] == 0
    db.refresh(plant)
    assert plant.solarsmart_site_id is None


def test_one_site_claimed_by_two_plants_maps_neither(db):
    """A site whose name carries both codes is ambiguous, and ambiguity writes nothing."""
    first = Plant(site_code="TWN01", plant_name="Twin One")
    second = Plant(site_code="TWN02", plant_name="Twin Two")
    db.add_all([first, second])
    db.commit()

    summary = automap_plants(db, StubClient([_site("Twin TWN_01 and TWN_02")]))

    assert summary["mapped"] == 0
    assert sorted(summary["ambiguous"]) == ["TWN01", "TWN02"]
    db.refresh(first)
    db.refresh(second)
    assert first.solarsmart_site_id is None
    assert second.solarsmart_site_id is None


def test_a_site_already_mapped_is_not_handed_to_a_second_plant(db):
    taken_id = uuid4()
    mapped = Plant(site_code="ABH01", plant_name="Abhaneri", solarsmart_site_id=taken_id)
    other = Plant(site_code="ABH02", plant_name="Abhaneri Two")
    db.add_all([mapped, other])
    db.commit()

    site = {"id": str(taken_id), "name": "Abhaneri- ABH_01 ABH_02", "coordinates": None}
    summary = automap_plants(db, StubClient([site]))

    assert summary["mapped"] == 0
    db.refresh(mapped)
    db.refresh(other)
    assert mapped.solarsmart_site_id == taken_id
    assert other.solarsmart_site_id is None


def test_coordinates_still_place_a_plant_the_code_cannot(db):
    plant = Plant(site_code="GEO01", plant_name="Geo", latitude=26.0775, longitude=70.7134)
    db.add(plant)
    db.commit()

    site = _site("A Site Named Differently", coordinates=[26.0775, 70.7134])
    summary = automap_plants(db, StubClient([site]))

    assert summary["mapped"] == 1
    assert summary["byCoordinates"] == 1
    db.refresh(plant)
    assert str(plant.solarsmart_site_id) == site["id"]


def test_the_recorded_site_code_alias_is_honoured(db):
    """Khorandi is ``KHO_01`` at SolarSmart and ``KH001`` here — letter O against digit zero.

    ``app.plants.codes`` already records that pair, so the matcher must go through the same
    canonicaliser rather than compare the two strings and leave the plant blank for ever.
    """
    plant = Plant(site_code="KHO01", plant_name="Khorandi")
    db.add(plant)
    db.commit()
    assert plant.site_code == "KH001"  # the model canonicalises on write

    site = _site("Khorandi- KHO_01", coordinates=[0, 0])
    summary = automap_plants(db, StubClient([site]))

    assert summary["mapped"] == 1
    db.refresh(plant)
    assert str(plant.solarsmart_site_id) == site["id"]
