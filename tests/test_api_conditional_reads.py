"""Conditional reads on the Dashboard: a 304 must be cheap, private, and impossible across scopes.

The leak this guards against is a 304 (or a cached 200) that skips a plant-scope check, so the
cross-scope cases come first. A 304 carries no body, so the danger is not the 304 itself but a
validator that two different readers could both match, together with a response a shared cache is
allowed to keep. Both are tested here.
"""
from __future__ import annotations

import json

from datetime import date, timedelta

import pytest
from sqlalchemy import text

from app.core.models import Issue, OMTask, Plant, UserPlantAssignment, WashingConfig, WashingTable
import tests.conftest as conftest
from tests.conftest import login_user

OVERVIEW = "/api/portal/overview"


def _seed(db):
    first = Plant(site_code="CND001", plant_name="Conditional One")
    second = Plant(site_code="CND002", plant_name="Conditional Two")
    db.add_all([first, second])
    db.commit()
    for plant, tag in ((first, "ONE"), (second, "TWO")):
        db.add(Issue(ticket_no=f"ISS-CND-{tag}", plant_id=plant.id, description=f"Fault at {tag}",
                     severity="Medium", status="Open", vertical="Inverter"))
        db.add(OMTask(work_order_no=f"WO-CND-{tag}", plant_id=plant.id, task_name=f"Inspect {tag}",
                      task_type="Inverter", status="Scheduled", due_on=date.today() + timedelta(days=2)))
        db.add(WashingConfig(plant_id=plant.id, team=[], frequency_days=14))
        db.add(WashingTable(plant_id=plant.id, legacy_id=f"WC-{tag}", table_code=f"TC-{tag}", inverter_no=1))
    db.commit()
    return first, second


def _dated(db, when: str, *, site_code: str | None = None, others_of: str | None = None) -> None:
    """Set ``plants.updated_at`` directly, by site code.

    Matched on ``site_code``, never on ``id``: the primary key is not stored as the plain
    ``str(uuid)`` text these tests would compare against, so an id-keyed UPDATE quietly matches
    no row and the test passes for the wrong reason.
    """
    if site_code is not None:
        db.execute(text("UPDATE plants SET updated_at = :when WHERE site_code = :code"),
                   {"when": when, "code": site_code})
    else:
        db.execute(text("UPDATE plants SET updated_at = :when WHERE site_code <> :code"),
                   {"when": when, "code": others_of})
    db.commit()


def _validator(response) -> str:
    assert response.status_code == 200, response.text[:300]
    tag = response.headers.get("ETag")
    assert tag, "a conditional read must issue an ETag"
    return tag


# --------------------------------------------------------------------- the cross-scope cases

def test_two_readers_of_the_same_url_never_share_a_validator(client, db):
    """A Site Engineer and an O&M Head read the same path and must get different validators."""
    first, second = _seed(db)
    login_user(client, db, role="O&M Head", name="Head", email="head-cnd@example.com")
    head_tag = _validator(client.get(OVERVIEW))

    engineer = login_user(client, db, role="Site Engineer", name="Field", email="field-cnd@example.com")
    db.add(UserPlantAssignment(user_id=engineer.id, plant_id=first.id))
    db.commit()
    engineer_tag = _validator(client.get(OVERVIEW))

    assert head_tag != engineer_tag


def test_one_scopes_validator_never_satisfies_another_scopes_read(client, db):
    """The leak case: replaying a wider reader's validator must not short-circuit a narrower read."""
    first, second = _seed(db)
    login_user(client, db, role="O&M Head", name="Head", email="head-cnd2@example.com")
    head_tag = _validator(client.get(OVERVIEW))

    engineer = login_user(client, db, role="Site Engineer", name="Field", email="field-cnd2@example.com")
    db.add(UserPlantAssignment(user_id=engineer.id, plant_id=first.id))
    db.commit()

    replayed = client.get(OVERVIEW, headers={"If-None-Match": head_tag})
    assert replayed.status_code == 200, "a validator from another scope must not produce a 304"
    assert "CND002" not in replayed.text and "Conditional Two" not in replayed.text


def test_a_validator_is_not_honoured_without_authentication(client, db):
    """No session, no 304 -- the dependency must refuse before any validator is looked at."""
    _seed(db)
    login_user(client, db, role="O&M Head", name="Head", email="head-cnd3@example.com")
    tag = _validator(client.get(OVERVIEW))

    conftest._CURRENT_USER = None
    try:
        refused = client.get(OVERVIEW, headers={"If-None-Match": tag})
    finally:
        conftest._CURRENT_USER = None
    assert refused.status_code == 401
    assert refused.status_code != 304


def test_a_validator_for_one_date_range_does_not_satisfy_another(client, db):
    _seed(db)
    login_user(client, db, role="O&M Head", name="Head", email="head-cnd4@example.com")
    today = date.today()
    narrow = f"/api/portal/overview/range?start_date={today}&end_date={today}"
    wide = f"/api/portal/overview/range?start_date={today - timedelta(days=20)}&end_date={today}"

    narrow_tag = _validator(client.get(narrow))
    assert client.get(narrow, headers={"If-None-Match": narrow_tag}).status_code == 304
    assert client.get(wide, headers={"If-None-Match": narrow_tag}).status_code == 200


# --------------------------------------------------------------------- the plain behaviour

def test_an_unchanged_read_is_answered_304_with_no_body(client, db):
    _seed(db)
    login_user(client, db, role="O&M Head", name="Head", email="head-cnd5@example.com")
    tag = _validator(client.get(OVERVIEW))

    again = client.get(OVERVIEW, headers={"If-None-Match": tag})
    assert again.status_code == 304
    assert again.content == b""
    assert again.headers.get("ETag") == tag


def test_a_write_ends_the_304(client, db):
    first, _ = _seed(db)
    login_user(client, db, role="O&M Head", name="Head", email="head-cnd6@example.com")
    tag = _validator(client.get(OVERVIEW))
    assert client.get(OVERVIEW, headers={"If-None-Match": tag}).status_code == 304

    db.add(Issue(ticket_no="ISS-CND-NEW", plant_id=first.id, description="New fault",
                 severity="High", status="Open", vertical="Inverter"))
    db.commit()

    after = client.get(OVERVIEW, headers={"If-None-Match": tag})
    assert after.status_code == 200, "a write must end the 304"
    assert after.headers.get("ETag") != tag


def test_deleting_a_plant_ends_the_304_on_both_dashboard_reads(client, db):
    """The one change a timestamp cannot show.

    ``overview_version`` is rebuilt from the plants that still exist, so MAX(plants.updated_at)
    over the survivors does not move when a plant is removed unless that plant happened to be
    the most recently touched one -- and a plant carrying no issue, task or washing record moves
    none of the other counts either.

    ``/api/portal/overview`` survived that by accident: its fingerprint is built from the actual
    plant ids, which do change. ``/api/portal/overview/range`` -- the read the Dashboard's
    headline count, DC/AC capacity and plant rows actually come from -- fingerprints
    ``user_scoped_plant_ids``, which is simply ``None`` for a portfolio role, so nothing about
    the deletion reached its validator and it answered 304 with the old count indefinitely.
    The scope size is part of the token itself now, so both reads see it.
    """
    _seed(db)
    spare = Plant(site_code="CND003", plant_name="Conditional Three")  # no issues, no tasks
    db.add(spare)
    db.commit()
    # The spare must NOT be the most recently touched plant, or MAX(plants.updated_at) would
    # drop when it goes and the token would change for that reason instead of this one. Set
    # explicitly rather than by sleeping: SQLite's clock ticks once a second, so timing this by
    # hand is exactly how the hole hides.
    _dated(db, "2026-01-01 00:00:00+00:00", site_code="CND003")
    _dated(db, "2026-06-01 00:00:00+00:00", others_of="CND003")
    login_user(client, db, role="O&M Head", name="Head", email="head-cnd-del@example.com")

    ranged = "/api/portal/overview/range?period=month"
    before = client.get(OVERVIEW)
    tag = _validator(before)
    range_tag = _validator(client.get(ranged))
    assert len(before.json()["rows"]) == 3
    assert client.get(OVERVIEW, headers={"If-None-Match": tag}).status_code == 304
    assert client.get(ranged, headers={"If-None-Match": range_tag}).status_code == 304

    db.delete(db.get(Plant, spare.id))
    db.commit()

    after = client.get(OVERVIEW, headers={"If-None-Match": tag})
    assert after.status_code == 200, "a deleted plant must end the 304"
    assert after.headers.get("ETag") != tag
    assert len(after.json()["rows"]) == 2
    assert after.json()["totals"]["totalPlants"] == 2

    after_range = client.get(ranged, headers={"If-None-Match": range_tag})
    assert after_range.status_code == 200, "the Dashboard's own read must end the 304 too"
    assert after_range.json()["totals"]["totalPlants"] == 2
    assert len(after_range.json()["rows"]) == 2


def test_the_dashboard_count_follows_the_plants_list_after_a_deletion(client, db):
    """The two must never disagree: the Plants list is read fresh every time, so a stale
    Dashboard shows a plant count the rest of the portal has already stopped using."""
    _seed(db)
    spare = Plant(site_code="CND004", plant_name="Conditional Four")
    db.add(spare)
    db.commit()
    _dated(db, "2026-01-01 00:00:00+00:00", site_code="CND004")
    _dated(db, "2026-06-01 00:00:00+00:00", others_of="CND004")
    login_user(client, db, role="O&M Head", name="Head", email="head-cnd-agree@example.com")

    ranged = "/api/portal/overview/range?period=month"
    tag = _validator(client.get(ranged))
    db.delete(db.get(Plant, spare.id))
    db.commit()

    after = client.get(ranged, headers={"If-None-Match": tag})
    assert after.status_code == 200
    listed = client.get("/api/portal/plants").json()["plants"]
    assert after.json()["totals"]["totalPlants"] == len(listed)


def test_a_conditional_read_is_private_and_revalidated(client, db):
    _seed(db)
    login_user(client, db, role="O&M Head", name="Head", email="head-cnd7@example.com")
    response = client.get(OVERVIEW)
    policy = response.headers.get("Cache-Control", "")
    assert "private" in policy, policy
    assert "no-cache" in policy, policy
    assert "public" not in policy, policy
    assert "Accept-Encoding" in (response.headers.get("Vary") or "")


def test_a_wildcard_validator_is_not_honoured(client, db):
    """`If-None-Match: *` matches on existence alone; it must still return the body."""
    _seed(db)
    login_user(client, db, role="O&M Head", name="Head", email="head-cnd8@example.com")
    assert client.get(OVERVIEW, headers={"If-None-Match": "*"}).status_code == 200


@pytest.mark.parametrize("path", [
    "/api/portal/daily-report",
])
def test_routes_that_must_not_be_conditional_stay_no_store(client, db, path):
    """Exports, photos and the daily report keep `no-store`: no validator, no revalidation."""
    _seed(db)
    login_user(client, db, role="O&M Head", name="Head", email="head-cnd9@example.com")
    response = client.get(path)
    if response.status_code == 200:
        assert "no-store" in response.headers.get("Cache-Control", "")
        assert response.headers.get("ETag") is None


def test_adding_a_plant_ends_the_304_on_both_dashboard_reads(client, db):
    """The other direction, and the one that bit in production: new plants were added and the
    Dashboard went on showing the old count.

    A fresh plant does carry a fresh ``updated_at``, so MAX moves -- on a database whose clock
    is fine-grained. SQLite's CURRENT_TIMESTAMP ticks once a second, so a plant added in the
    same second as the last read moved nothing at all, and the token is meant to survive a
    coarse clock: that is why every other source here is counted as well as timestamped.
    """
    _seed(db)
    login_user(client, db, role="O&M Head", name="Head", email="head-cnd-add@example.com")
    ranged = "/api/portal/overview/range?period=month"
    tag = _validator(client.get(ranged))
    overview_tag = _validator(client.get(OVERVIEW))

    # No sleep: added within the same clock tick as the read above, deliberately.
    db.add(Plant(site_code="CND005", plant_name="Conditional Five"))
    db.commit()

    after = client.get(ranged, headers={"If-None-Match": tag})
    assert after.status_code == 200, "a new plant must end the 304"
    assert after.json()["totals"]["totalPlants"] == 3
    assert client.get(OVERVIEW, headers={"If-None-Match": overview_tag}).status_code == 200
    listed = client.get("/api/portal/plants").json()["plants"]
    assert after.json()["totals"]["totalPlants"] == len(listed)


def test_swapping_one_plant_for_another_ends_the_304(client, db):
    """Same count, different plants: the size alone cannot see this, so the validator carries
    the plant identities too."""
    _seed(db)
    spare = Plant(site_code="CND006", plant_name="Conditional Six")
    db.add(spare)
    db.commit()
    _dated(db, "2026-01-01 00:00:00+00:00", site_code="CND006")
    _dated(db, "2026-06-01 00:00:00+00:00", others_of="CND006")
    login_user(client, db, role="O&M Head", name="Head", email="head-cnd-swap@example.com")
    ranged = "/api/portal/overview/range?period=month"
    tag = _validator(client.get(ranged))

    db.delete(db.get(Plant, spare.id))
    db.add(Plant(site_code="CND007", plant_name="Conditional Seven"))
    db.commit()
    _dated(db, "2026-02-01 00:00:00+00:00", site_code="CND007")

    after = client.get(ranged, headers={"If-None-Match": tag})
    assert after.status_code == 200, "one plant swapped for another must end the 304"
    blob = json.dumps(after.json()["rows"])
    assert "CND007" in blob and "CND006" not in blob
