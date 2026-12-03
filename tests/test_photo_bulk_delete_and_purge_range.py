"""Photo storage: clearing a chosen date range from the portal instead of from Supabase.

Two different actions, and the difference is the whole point:

* ``POST /api/photos/retention/purge`` frees space. The full-size original goes; the thumbnail
  and the ``SitePhoto`` row stay, so the photo still appears in its record.
* ``POST /api/photos/bulk-delete`` removes the photograph entirely — both Storage objects and
  the row — so it disappears from the records it was attached to.

Both default to measuring, not deleting. Both are traceable to a person in ``audit_log``.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select

from app.core.models import AuditLog, Issue, IssueHistory, Plant, SitePhoto, WashingDailyReport
from app.photos.retention import BULK_DELETE_MAX_PHOTOS, MIN_PURGE_DAYS, bulk_delete_photos
from tests.conftest import login_user

PURGE = "/api/photos/retention/purge"
BULK = "/api/photos/bulk-delete"


@pytest.fixture(autouse=True)
def _fake_storage(monkeypatch):
    """Stand in for the private bucket; record what the code asked Storage to remove."""
    removed: list[str] = []

    class FakeStorage:
        def remove_strict(self, paths):
            removed.extend(paths)

    monkeypatch.setattr("app.photos.retention.SupabaseStorage", lambda *a, **k: FakeStorage())
    monkeypatch.setattr("app.photos.retention.adjust_bucket_usage",
                        lambda *a, **k: adjusted.append(a[1] if len(a) > 1 else None))
    return removed


adjusted: list = []


@pytest.fixture(autouse=True)
def _reset_adjusted():
    adjusted.clear()
    yield
    adjusted.clear()


def _plant(db, code="BULK1", name="Bulk Plant"):
    plant = Plant(site_code=code, plant_name=name)
    db.add(plant)
    db.commit()
    db.refresh(plant)
    return plant


def _photo(db, plant, *, on: date, name: str, link_type=None, link_id=None,
           category="pm", size=1_000_000, thumb=50_000):
    """A photo captured at midday on a given calendar date."""
    row = SitePhoto(
        plant_id=plant.id, uploader_name="Field Person", category=category,
        file_name=f"{name}.jpg", content_type="image/webp",
        storage_path=f"site-photos/{plant.id}/{name}.webp",
        thumbnail_path=f"site-photos/{plant.id}/{name}-thumb.webp",
        size_bytes=size, thumbnail_size_bytes=thumb,
        link_type=link_type, link_id=link_id,
        created_at=datetime(on.year, on.month, on.day, 12, 0, tzinfo=timezone.utc),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _issue(db, plant, ticket="ISS-BULK-1"):
    issue = Issue(ticket_no=ticket, plant_id=plant.id, description="Inverter stopped",
                  severity="Major", status="Open")
    db.add(issue)
    db.commit()
    db.refresh(issue)
    return issue


# A range comfortably in the past, so the purge's "never today's uploads" floor is not in play.
DEC_1, DEC_15 = date(2025, 12, 1), date(2025, 12, 15)


# ── the dry run is the default ────────────────────────────────────────────────


def test_bulk_delete_measures_and_deletes_nothing_when_dry_run_is_omitted(client, db):
    """A call that forgets dry_run must report, not destroy. This is the headline guarantee."""
    login_user(client, db, role="O&M Head", email="bulk-head@example.com")
    plant = _plant(db)
    _photo(db, plant, on=DEC_1, name="a")
    _photo(db, plant, on=DEC_15, name="b")

    response = client.post(BULK, json={"from_date": DEC_1.isoformat(), "to_date": DEC_15.isoformat()})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["dry_run"] is True
    assert body["photos"] == 2
    # Both objects of both photos are measured: original plus thumbnail.
    assert body["bytes"] == 2 * (1_000_000 + 50_000)
    assert body["truncated"] is False
    assert body["by_plant"][0]["site_code"] == "BULK1" and body["by_plant"][0]["photos"] == 2
    assert body["by_link_type"] == {"unlinked": {"photos": 2, "bytes": 2 * 1_050_000}}

    # Nothing was removed, and nothing was audited as a deletion.
    assert db.scalar(select(func.count(SitePhoto.id))) == 2
    assert db.scalar(select(func.count(AuditLog.id)).where(
        AuditLog.action.like("Bulk deleted%"))) == 0


def test_purge_dry_run_reports_the_range_without_touching_originals(client, db):
    login_user(client, db, role="O&M Head", email="purge-head@example.com")
    plant = _plant(db)
    _photo(db, plant, on=DEC_1, name="a")

    body = client.post(PURGE, json={"from_date": DEC_1.isoformat(), "to_date": DEC_15.isoformat(),
                                    "dry_run": True}).json()
    assert body["dry_run"] is True and body["photos"] == 1
    # A ranged result reports the range, never a meaningless age.
    assert body["from_date"] == DEC_1.isoformat() and body["to_date"] == DEC_15.isoformat()
    assert "retention_days" not in body
    assert db.scalar(select(SitePhoto.original_purged_at)) is None


# ── a range deletes only that range ───────────────────────────────────────────


def test_bulk_delete_removes_only_the_photos_inside_the_inclusive_range(client, db):
    login_user(client, db, role="O&M Head", email="bulk-range@example.com")
    plant = _plant(db)
    before = _photo(db, plant, on=date(2025, 11, 30), name="before")
    first = _photo(db, plant, on=DEC_1, name="first")
    last = _photo(db, plant, on=DEC_15, name="last")
    after = _photo(db, plant, on=date(2025, 12, 16), name="after")

    body = client.post(BULK, json={"from_date": DEC_1.isoformat(), "to_date": DEC_15.isoformat(),
                                   "dry_run": False}).json()
    assert body["dry_run"] is False and body["photos"] == 2

    remaining = set(db.scalars(select(SitePhoto.id)))
    # Both boundary dates are inside the range; the days either side are untouched.
    assert remaining == {before.id, after.id}
    assert first.id not in remaining and last.id not in remaining


def test_purge_range_clears_only_that_range_and_keeps_thumbnails_and_rows(client, db):
    login_user(client, db, role="O&M Head", email="purge-range@example.com")
    plant = _plant(db)
    inside = _photo(db, plant, on=DEC_1, name="inside")
    outside = _photo(db, plant, on=date(2025, 12, 20), name="outside")

    body = client.post(PURGE, json={"from_date": DEC_1.isoformat(), "to_date": DEC_15.isoformat(),
                                    "dry_run": False}).json()
    assert body["photos"] == 1

    db.expire_all()
    # The point of a purge: the record survives, only full resolution is gone.
    assert db.scalar(select(func.count(SitePhoto.id))) == 2
    assert db.get(SitePhoto, inside.id).original_purged_at is not None
    assert db.get(SitePhoto, inside.id).thumbnail_path is not None
    assert db.get(SitePhoto, outside.id).original_purged_at is None


def test_older_than_days_still_works_exactly_as_before(client, db):
    """Scheduled retention depends on this path; the new range must not have disturbed it."""
    login_user(client, db, role="O&M Head", email="purge-age@example.com")
    plant = _plant(db)
    old = _photo(db, plant, on=date.today() - timedelta(days=60), name="old")
    recent = _photo(db, plant, on=date.today() - timedelta(days=2), name="recent")

    body = client.post(PURGE, json={"older_than_days": 30, "dry_run": False}).json()
    assert body["photos"] == 1
    assert body["retention_days"] == 30 and "from_date" not in body

    db.expire_all()
    assert db.get(SitePhoto, old.id).original_purged_at is not None
    assert db.get(SitePhoto, recent.id).original_purged_at is None


def test_a_range_and_an_age_together_are_refused_with_guidance(client, db):
    login_user(client, db, role="O&M Head", email="purge-both@example.com")
    _plant(db)

    response = client.post(PURGE, json={"older_than_days": 30, "from_date": DEC_1.isoformat(),
                                        "to_date": DEC_15.isoformat()})
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert "either a date range or an age" in detail
    assert "older_than_days" in detail


def test_a_purge_range_may_not_reach_todays_uploads(client, db):
    """An original uploaded this morning must still be downloadable at full size."""
    login_user(client, db, role="O&M Head", email="purge-today@example.com")
    _plant(db)

    today = date.today()
    response = client.post(PURGE, json={"from_date": (today - timedelta(days=3)).isoformat(),
                                        "to_date": today.isoformat()})
    assert response.status_code == 422
    assert f"last {MIN_PURGE_DAYS} day" in response.json()["detail"]


def test_a_reversed_range_is_refused(client, db):
    login_user(client, db, role="O&M Head", email="bulk-reversed@example.com")
    _plant(db)

    response = client.post(BULK, json={"from_date": DEC_15.isoformat(), "to_date": DEC_1.isoformat()})
    assert response.status_code == 422
    assert "must not be after" in response.json()["detail"]


# ── record bookkeeping must not be left stale ─────────────────────────────────


def test_deleting_an_issue_photo_updates_the_issues_photo_count(client, db):
    """issues.photo_count lives outside site_photos, so the bulk path must recount it."""
    login_user(client, db, role="O&M Head", email="bulk-issue@example.com")
    plant = _plant(db)
    issue = _issue(db, plant)
    kept = _photo(db, plant, on=date(2025, 12, 20), name="kept",
                  link_type="issue", link_id=issue.ticket_no, category="issue")
    _photo(db, plant, on=DEC_1, name="gone-1", link_type="issue",
           link_id=issue.ticket_no, category="issue")
    _photo(db, plant, on=DEC_15, name="gone-2", link_type="issue",
           link_id=issue.ticket_no, category="issue")
    issue.photo_count = 3
    db.commit()

    body = client.post(BULK, json={"from_date": DEC_1.isoformat(), "to_date": DEC_15.isoformat(),
                                   "link_type": "issue", "dry_run": False}).json()
    assert body["photos"] == 2

    db.expire_all()
    # One linked photo is left, and the stored count says so.
    assert db.get(Issue, issue.id).photo_count == 1
    assert body["issue_photo_counts"] == {issue.ticket_no: 1}
    assert set(db.scalars(select(SitePhoto.id))) == {kept.id}
    # The issue's own action log records that evidence was removed.
    notes = list(db.scalars(select(IssueHistory.action).where(IssueHistory.issue_id == issue.id)))
    assert notes.count("issue.photo_removed") == 2


def test_deleting_a_washing_photo_drops_it_from_the_reports_evidence(client, db):
    login_user(client, db, role="O&M Head", email="bulk-washing@example.com")
    plant = _plant(db)
    report = WashingDailyReport(plant_id=plant.id, report_date=DEC_1, cycle_month="2025-12",
                                cycle_no=1, job_status="Completed", reported_by="Field Person")
    db.add(report)
    db.commit()
    db.refresh(report)
    photo = _photo(db, plant, on=DEC_1, name="wash", link_type="washing",
                   link_id=str(report.id), category="washing")
    other = {"photo_id": "11111111-1111-1111-1111-111111111111", "label": "kept"}
    report.evidence = [{"photo_id": str(photo.id), "label": "gone"}, other]
    db.commit()

    body = client.post(BULK, json={"from_date": DEC_1.isoformat(), "to_date": DEC_15.isoformat(),
                                   "link_type": "washing", "dry_run": False}).json()
    assert body["photos"] == 1

    db.expire_all()
    # The deleted photo's evidence entry is gone; the report's other evidence is untouched.
    assert db.get(WashingDailyReport, report.id).evidence == [other]


def test_issue_and_washing_photos_are_left_alone_unless_their_type_is_named(client, db):
    """"Clear December" must not quietly desynchronise an operational record."""
    login_user(client, db, role="O&M Head", email="bulk-protected@example.com")
    plant = _plant(db)
    issue = _issue(db, plant, ticket="ISS-BULK-SAFE")
    issue_photo = _photo(db, plant, on=DEC_1, name="issue", link_type="issue",
                         link_id=issue.ticket_no, category="issue")
    washing_photo = _photo(db, plant, on=DEC_1, name="wash", link_type="washing",
                           link_id=str(plant.id), category="washing")
    pm_photo = _photo(db, plant, on=DEC_1, name="pm", link_type="pm", link_id="WO-1")
    unlinked = _photo(db, plant, on=DEC_1, name="loose")

    measured = client.post(BULK, json={"from_date": DEC_1.isoformat(),
                                       "to_date": DEC_15.isoformat()}).json()
    # Only PM and unlinked evidence is in scope by default.
    assert measured["photos"] == 2
    assert set(measured["by_link_type"]) == {"pm", "unlinked"}

    client.post(BULK, json={"from_date": DEC_1.isoformat(), "to_date": DEC_15.isoformat(),
                            "dry_run": False})
    remaining = set(db.scalars(select(SitePhoto.id)))
    assert remaining == {issue_photo.id, washing_photo.id}
    assert pm_photo.id not in remaining and unlinked.id not in remaining


def test_the_unlinked_record_type_selects_only_photos_with_no_record(client, db):
    login_user(client, db, role="O&M Head", email="bulk-unlinked@example.com")
    plant = _plant(db)
    pm_photo = _photo(db, plant, on=DEC_1, name="pm", link_type="pm", link_id="WO-1")
    loose = _photo(db, plant, on=DEC_1, name="loose")

    body = client.post(BULK, json={"from_date": DEC_1.isoformat(), "to_date": DEC_15.isoformat(),
                                   "link_type": "unlinked", "dry_run": False}).json()
    assert body["photos"] == 1
    assert set(db.scalars(select(SitePhoto.id))) == {pm_photo.id}
    assert loose.id not in set(db.scalars(select(SitePhoto.id)))


# ── every deletion is traceable, and storage is kept honest ───────────────────


def test_every_bulk_deletion_writes_an_audit_entry_naming_the_person(client, db):
    head = login_user(client, db, role="O&M Head", email="bulk-audit@example.com")
    plant = _plant(db)
    _photo(db, plant, on=DEC_1, name="a")
    _photo(db, plant, on=DEC_15, name="b")

    client.post(BULK, json={"from_date": DEC_1.isoformat(), "to_date": DEC_15.isoformat(),
                            "dry_run": False})

    entries = list(db.scalars(select(AuditLog).where(AuditLog.action.like("Bulk deleted%"))))
    assert len(entries) == 2
    for entry in entries:
        assert entry.user_id == head.id and entry.actor_name == head.display_name
        assert entry.entity_type == "site_photo"
        assert entry.metadata_json["reason"] == "Bulk deleted from Photo storage"
        # The range that authorised the deletion is part of the record.
        assert entry.metadata_json["range_from"] == DEC_1.isoformat()
        assert entry.metadata_json["range_to"] == DEC_15.isoformat()


def test_bulk_delete_removes_both_storage_objects_and_corrects_the_bucket_total(client, db, _fake_storage):
    login_user(client, db, role="O&M Head", email="bulk-storage@example.com")
    plant = _plant(db)
    photo = _photo(db, plant, on=DEC_1, name="a")

    client.post(BULK, json={"from_date": DEC_1.isoformat(), "to_date": DEC_15.isoformat(),
                            "dry_run": False})

    # The original and the thumbnail both go — a purge would have left the thumbnail.
    assert set(_fake_storage) == {photo.storage_path, photo.thumbnail_path}
    # The cached bucket figure is reduced by what was reclaimed, so the usage number cannot drift.
    assert adjusted == [-(1_000_000 + 50_000)]


def test_an_already_purged_original_only_reclaims_its_thumbnail(client, db, _fake_storage):
    """The original is already gone, so its bytes must not be counted twice."""
    login_user(client, db, role="O&M Head", email="bulk-purged@example.com")
    plant = _plant(db)
    photo = _photo(db, plant, on=DEC_1, name="a")
    photo.original_purged_at = datetime.now(timezone.utc)
    db.commit()

    body = client.post(BULK, json={"from_date": DEC_1.isoformat(), "to_date": DEC_15.isoformat(),
                                   "dry_run": False}).json()
    assert body["bytes"] == 50_000
    assert _fake_storage == [photo.thumbnail_path]


# ── the cap ───────────────────────────────────────────────────────────────────


def test_one_call_is_capped_and_says_another_is_needed(client, db):
    login_user(client, db, role="O&M Head", email="bulk-cap@example.com")
    plant = _plant(db)
    for index in range(3):
        _photo(db, plant, on=DEC_1, name=f"p{index}")

    first = bulk_delete_photos(db, from_date=DEC_1, to_date=DEC_15, dry_run=False, max_photos=2)
    assert first["photos"] == 2 and first["truncated"] is True

    second = bulk_delete_photos(db, from_date=DEC_1, to_date=DEC_15, dry_run=False, max_photos=2)
    assert second["photos"] == 1 and second["truncated"] is False
    assert db.scalar(select(func.count(SitePhoto.id))) == 0


def test_a_caller_cannot_raise_the_cap_above_the_ceiling(client, db):
    _plant(db)
    result = bulk_delete_photos(db, from_date=DEC_1, to_date=DEC_15,
                                max_photos=BULK_DELETE_MAX_PHOTOS * 10)
    assert result["photos"] == 0 and result["truncated"] is False


# ── who may do this ───────────────────────────────────────────────────────────


@pytest.mark.parametrize("role", ["O&M Head", "Administration", "Assignee"])
def test_photo_storage_is_open_to_the_three_responsible_roles(client, db, role):
    login_user(client, db, role=role, email=f"ok-{role.replace(' ', '')}@example.com")
    _plant(db)

    for url in (PURGE, BULK):
        response = client.post(url, json={"from_date": DEC_1.isoformat(),
                                          "to_date": DEC_15.isoformat()})
        assert response.status_code == 200, f"{role} {url}: {response.text}"
    assert client.get("/api/photos/storage-usage").status_code == 200


@pytest.mark.parametrize("role", ["Site Engineer", "Supervisor", "Viewer"])
def test_a_site_engineer_or_supervisor_cannot_clear_photo_storage(client, db, role):
    login_user(client, db, role=role, email=f"no-{role.replace(' ', '')}@example.com")
    plant = _plant(db)
    _photo(db, plant, on=DEC_1, name="a")

    for url in (PURGE, BULK):
        response = client.post(url, json={"from_date": DEC_1.isoformat(),
                                          "to_date": DEC_15.isoformat(), "dry_run": False})
        assert response.status_code == 403, f"{role} reached {url}"
    assert client.get("/api/photos/storage-usage").status_code == 403
    # And nothing was deleted by the refused calls.
    assert db.scalar(select(func.count(SitePhoto.id))) == 1


def test_an_inactive_o_and_m_head_is_refused(client, db):
    user = login_user(client, db, role="O&M Head", email="bulk-inactive@example.com")
    user.is_active = False
    db.commit()
    _plant(db)

    assert client.post(BULK, json={"from_date": DEC_1.isoformat(),
                                   "to_date": DEC_15.isoformat()}).status_code == 403
