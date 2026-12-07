from __future__ import annotations

from datetime import date
from uuid import uuid4

import httpx

from app.core.models import Plant
from app.generation.client import SolarSmartClient
from scripts import apply_generation_mapping


def test_mapping_applies_only_unmapped_high_confidence_plants(db, monkeypatch, capsys):
    high_site_id = uuid4()
    existing_site_id = uuid4()
    low_site_id = uuid4()
    high = Plant(
        site_code="MAP-HIGH",
        plant_name="High Facility",
        latitude=12.0,
        longitude=77.0,
    )
    existing = Plant(
        site_code="MAP-EXISTING",
        plant_name="Existing Facility",
        solarsmart_site_id=existing_site_id,
    )
    # Corroborating evidence only — capacity, commissioning date, a similar name and the same
    # company — and no site code anywhere in the site name. It must stay a review item.
    low = Plant(
        site_code="ZZ-9",
        plant_name="Alpha Facility",
        dc_capacity_kw=1000,
        commissioned_on=date(2020, 1, 1),
        project_company="Example Solar",
    )
    db.add_all([high, existing, low])
    db.commit()

    sites = [
        {
            "id": str(high_site_id),
            "name": "Unrelated High Site",
            "coordinates": [12.0, 77.0],
        },
        {
            "id": str(existing_site_id),
            "name": "Existing Site",
            "coordinates": [12.0, 77.0],
        },
        {
            "id": str(low_site_id),
            "name": "Alpha Facility",
            "capacity": 1.0,
            "company_name": "Example Solar",
            "commissioned_on": "1577836800",
        },
    ]

    def transport(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/custom/sites"
        return httpx.Response(
            200,
            json={"success": True, "data": {"sites": sites}},
        )

    transport_clients: list[httpx.Client] = []

    def client_factory():
        transport_client = httpx.Client(transport=httpx.MockTransport(transport))
        transport_clients.append(transport_client)
        return SolarSmartClient(
            base_url="https://solarsmart.test",
            api_key="test-key",
            client=transport_client,
        )

    class Settings:
        generation_configured = True

    class OpenSession:
        def __enter__(self):
            return db

        def __exit__(self, *_exc):
            return False

    monkeypatch.setattr(apply_generation_mapping, "get_settings", lambda: Settings())
    monkeypatch.setattr(apply_generation_mapping, "SessionLocal", OpenSession)
    monkeypatch.setattr(apply_generation_mapping, "SolarSmartClient", client_factory)

    try:
        assert apply_generation_mapping.main(["--apply"]) == 0
    finally:
        for transport_client in transport_clients:
            transport_client.close()

    db.refresh(high)
    db.refresh(existing)
    db.refresh(low)
    assert high.solarsmart_site_id == high_site_id
    assert existing.solarsmart_site_id == existing_site_id
    assert low.solarsmart_site_id is None
    output = capsys.readouterr().out
    assert "[REVIEW] ZZ9" in output
    assert "(low (check this one by hand)" in output
    assert "Wrote 1 mapping(s)." in output
