"""Isolated database + fake private storage: real photo persistence, permissions and failure states."""
import io
import uuid
from datetime import date

import pytest
from fastapi import HTTPException
from PIL import Image

from app.core.models import InventoryItem, Issue, OMTask, Plant, SitePhoto, UserPlantAssignment, WashingConfig, WashingDailyReport
from app.storage import service as storage_mod
from app.photos.router import PM_CHECKPOINT_SLOTS, _resolve_link
from app.core.timeutil import business_today

# The PM checkpoint slot rule is one number in the application; these tests derive from it
# rather than restating it, so changing the rule cannot silently leave them behind.
PM_SLOTS = tuple(range(1, PM_CHECKPOINT_SLOTS + 1))
from tests.conftest import login_user


class StorageStub:
    objects = {}
    signed = []
    fail_after = 0
    base = 'https://storage.test'
    bucket = 'photos'
    def __init__(self): pass
    def upload(self, path, data, content_type):
        if self.fail_after and len(self.objects) >= self.fail_after:
            raise HTTPException(502, 'Storage unavailable')
        self.objects[path] = (data, content_type)
    def download(self, path):
        if path not in self.objects: raise HTTPException(404, 'Not found')
        return self.objects[path]
    def signed_url(self, path, expires_in):
        if path not in self.objects: raise HTTPException(404, 'Not found')
        self.signed.append((path, expires_in))
        return '%s/object/sign/%s/%s?token=signature-for-%s' % (self.base, self.bucket, path, path)
    def remove(self, paths):
        for path in paths: self.objects.pop(path, None)
    def remove_strict(self, paths):
        self.remove(paths)
    def usage_bytes(self):
        return sum(len(data) for data, _content_type in self.objects.values())


@pytest.fixture(autouse=True)
def fake_storage(monkeypatch):
    from app.storage.usage import clear_bucket_usage_cache
    StorageStub.objects = {}
    StorageStub.signed = []
    StorageStub.fail_after = 0
    monkeypatch.setattr('app.photos.router.SupabaseStorage', StorageStub)
    clear_bucket_usage_cache()


def plant(db, name):
    x=Plant(site_code=name.replace(' ', '').upper(), plant_name=name)
    db.add(x); db.commit(); db.refresh(x); return x


def photo_file(name='pump.jpg'):
    image=Image.new('RGB',(100,80),'#168d47');out=io.BytesIO();image.save(out,format='JPEG');out.seek(0);return ('files',(name,out,'image/jpeg'))


def submit(client, p, *, kind='', ref='', category='issue', count=1):
    return client.post('/api/photos', data={'plant_id':str(p.id),'category':category,'tags':'["inspection"]',
             'description':'INV-03 cabinet after service', 'link_type':kind, 'link_id':ref},
             files=[photo_file('image-%s.jpg'%i) for i in range(count)])


def test_saved_photo_search_refresh_image_and_issue_link(client, db):
    login_user(client, db)
    p=plant(db, 'Plant Alpha'); other=plant(db, 'Plant Beta')
    issue=Issue(ticket_no='ISS-42',plant_id=p.id,description='Inverter stopped',severity='Major',status='Open')
    db.add(issue);db.commit()
    created=submit(client,p,kind='issue',ref='ISS-42',count=2)
    assert created.status_code == 201, created.text
    assert created.json()['persisted'] is True
    assert len(created.json()['records']) == 2
    assert db.query(SitePhoto).count()==2
    result=client.get('/api/photos',params={'q':'INV-03','issue':'ISS-42','plant':p.plant_name})
    assert result.status_code==200,result.text
    assert result.json()['total']==2
    row=result.json()['items'][0]
    assert row['linkType']=='issue' and row['linkId']=='ISS-42'
    assert row['plant']=='Plant Alpha' and not row['previewUrl']
    assert client.get(f"/api/photos/{row['id']}").json()['id']==row['id']
    image=client.get(f"/api/photos/{row['id']}/image")
    assert image.status_code==200 and image.content[:4]==b'RIFF' and image.content[8:12]==b'WEBP'
    assert image.headers['content-type']=='image/webp'
    assert image.headers['cache-control']=='private, max-age=31536000, immutable'
    original=client.get(f"/api/photos/{row['id']}/image?size=original")
    assert original.status_code==200 and original.content[8:12]==b'WEBP' and original.headers['content-type']=='image/webp'
    assert len(StorageStub.objects)==4, 'both originals and separate thumbnails must exist'
    assert db.query(SitePhoto).first().thumbnail_path
    assert client.get(f"/api/photos/{row['id']}/image?size=bogus").status_code==422
    assert client.get('/api/photos',params={'link':'issue'}).json()['total']==2
    assert client.get('/api/photos',params={'link':'pm'}).json()['total']==0
    assert client.get('/api/photos', params={'plant':other.plant_name}).json()['total']==0


def test_issue_photo_batches_are_optional_but_require_two_when_started(client, db):
    login_user(client, db)
    p = plant(db, "Optional Issue Photos")
    issue = Issue(ticket_no="ISS-OPTIONAL", plant_id=p.id, description="Inverter noise",
                  severity="Low", status="Open")
    db.add(issue); db.commit()
    one = submit(client, p, kind="issue", ref=issue.ticket_no, count=1)
    assert one.status_code == 422
    assert db.query(SitePhoto).count() == 0 and not StorageStub.objects
    two = submit(client, p, kind="issue", ref=issue.ticket_no, count=2)
    assert two.status_code == 201, two.text
    assert two.json()["issue_photo_count"] == 2
    assert db.query(SitePhoto).count() == 2


def test_issue_edit_without_new_photos_preserves_existing_evidence(client, db):
    login_user(client, db)
    p = plant(db, "Issue Edit Evidence")
    created = client.post("/api/issues", json={
        "plant_id": str(p.id), "description": "Inverter fan noise",
        "severity": "Low", "vertical": "Inverter",
    })
    assert created.status_code == 201, created.text
    issue = created.json()
    assert issue["photo_count"] == 0
    uploaded = client.post("/api/photos", data={
        "plant_id": str(p.id), "category": "issue", "link_type": "issue",
        "link_id": issue["ticket_no"],
    }, files=[photo_file("one.jpg"), photo_file("two.jpg")])
    assert uploaded.status_code == 201, uploaded.text
    saved_ids = {row["id"] for row in uploaded.json()["records"]}
    one_new_photo = client.post("/api/photos", data={
        "plant_id": str(p.id), "category": "issue", "link_type": "issue",
        "link_id": issue["ticket_no"],
    }, files=[photo_file("three.jpg")])
    assert one_new_photo.status_code == 422
    added_batch = client.post("/api/photos", data={
        "plant_id": str(p.id), "category": "issue", "link_type": "issue",
        "link_id": issue["ticket_no"],
    }, files=[photo_file("three.jpg"), photo_file("four.jpg")])
    assert added_batch.status_code == 201, added_batch.text
    updated = client.patch(f"/api/issues/{issue['id']}", json={"description": "Fan noise checked"})
    assert updated.status_code == 200, updated.text
    assert updated.json()["photo_count"] == 4
    listed = client.get("/api/photos", params={
        "link": "issue", "link_id": issue["ticket_no"], "window": "all", "meta": "false",
    })
    assert saved_ids <= {row["id"] for row in listed.json()["items"]}
    assert len(listed.json()["items"]) == 4


def test_upload_submission_id_is_bound_to_its_issue_record(client, db):
    login_user(client, db)
    p = plant(db, "Submission Bound Plant")
    issues = [
        Issue(ticket_no=f"ISS-BOUND-{index}", plant_id=p.id, description="Evidence record",
              severity="Low", status="Open")
        for index in (1, 2)
    ]
    db.add_all(issues); db.commit()
    submission_id = str(uuid.uuid4())
    payload = {"plant_id": str(p.id), "category": "issue", "link_type": "issue",
               "link_id": issues[0].ticket_no, "submission_id": submission_id}
    def post():
        return client.post("/api/photos", data=payload,
                           files=[photo_file(f"evidence-{index}.jpg") for index in range(2)])
    created = post()
    assert created.status_code == 201, created.text
    duplicate = post()
    assert duplicate.status_code == 200 and duplicate.json()["duplicate"] is True
    payload["link_id"] = issues[1].ticket_no
    conflict = post()
    assert conflict.status_code == 409
    assert db.query(SitePhoto).count() == 2
    assert len(StorageStub.objects) == 4


def test_legacy_issue_evidence_requires_a_two_photo_batch(client, db, monkeypatch):
    login_user(client, db)
    monkeypatch.setattr("app.issues.router.SupabaseStorage", StorageStub)
    p = plant(db, "Legacy Issue Evidence")
    issue = Issue(ticket_no="ISS-LEGACY-EVIDENCE", plant_id=p.id, description="Cable damage",
                  severity="Major", status="Open")
    db.add(issue); db.commit()
    one = client.post(f"/api/issues/{issue.id}/evidence", files=[photo_file("one.jpg")])
    assert one.status_code == 422
    assert not StorageStub.objects
    two = client.post(f"/api/issues/{issue.id}/evidence",
                      files=[photo_file("one.jpg"), photo_file("two.jpg")])
    assert two.status_code == 200, two.text


def test_scope_for_site_engineer_read_and_write(client, db):
    engineer=login_user(client,db,role='Site Engineer')
    own=plant(db,'Mine');other=plant(db,'Others')
    db.add(UserPlantAssignment(user_id=engineer.id,plant_id=own.id));db.commit()
    assert [x['name'] for x in client.get('/api/photos/plants').json()]==['Mine']
    denied=submit(client,other)
    assert denied.status_code==403 and not StorageStub.objects
    good=submit(client,own,category='other')
    assert good.status_code==201,good.text
    assert client.get('/api/photos',params={'plant':other.plant_name}).json()['items']==[]
    assert client.get('/api/photos/links',params={'plant_id':other.id,'kind':'issue'}).status_code==403
    id=good.json()['records'][0]['id']
    assert client.get(f'/api/photos/{id}/image').status_code==200


def test_admin_can_read_not_create(client,db):
    login_user(client,db,role='Administration')
    p=plant(db,'Admin Plant')
    assert client.get('/api/photos/plants').status_code==200
    assert submit(client,p).status_code==403


def test_wrong_plant_link_and_invalid_type_rejected_before_upload(client,db):
    login_user(client,db)
    p=plant(db,'Plant A');q=plant(db,'Plant B')
    db.add(Issue(ticket_no='ISS-99',plant_id=q.id,description='Broken',severity='Major',status='Open'));db.commit()
    assert submit(client,p,kind='issue',ref='ISS-99').status_code==422
    assert submit(client,p,kind='pm',ref='NOT-REAL').status_code==422
    assert submit(client,p,kind='inventory',ref='NOT-REAL').status_code==422
    assert submit(client,p,kind='washing',ref='not-a-uuid').status_code==422
    assert submit(client,p,kind='unknown',ref='ID').status_code==422
    assert submit(client,p,kind='issue',ref='').status_code==422
    assert db.query(SitePhoto).count()==0
    assert not StorageStub.objects


def test_storage_failure_rolls_back_all_metadata_and_objects(client,db):
    login_user(client,db)
    p=plant(db,'Plant C')
    StorageStub.fail_after=1
    r=submit(client,p,count=3)
    assert r.status_code==502
    assert db.query(SitePhoto).count()==0
    assert not StorageStub.objects


def test_invalid_photo_content_is_rejected(client,db):
    login_user(client,db)
    p=plant(db,'Plant D')
    r=client.post('/api/photos',data={'plant_id':str(p.id),'category':'other'},files=[('files',('fake.jpg',io.BytesIO(b'notajpeg'*6),'image/jpeg'))])
    assert r.status_code==415 and not StorageStub.objects


def test_real_pm_link(client,db):
    login_user(client,db)
    p=plant(db,'Plant E')
    db.add(OMTask(work_order_no='PM-191',plant_id=p.id,task_name='Check inverter',status='Scheduled'))
    db.commit()
    assert client.get('/api/photos/links',params={'plant_id':p.id,'kind':'pm'}).status_code==200
    r=submit(client,p,kind='pm',ref='PM-191',category='pm')
    assert r.status_code==201,r.text
    assert r.json()['records'][0]['linkType']=='pm'


def test_washing_and_inventory_links_are_searchable_and_plant_checked(client,db):
    login_user(client,db)
    p=plant(db,'Linked Plant')
    washing=WashingDailyReport(plant_id=p.id, cycle_month='2026-10',cycle_no=1,report_date=date(2026,10,29),job_status='Completed',reported_by='Field Engineer')
    item=InventoryItem(legacy_id='INV-PART-24',plant_id=p.id,item_name='Fuse')
    db.add_all([washing,item]);db.commit();db.refresh(washing)
    for kind,ref,category in [('washing',str(washing.id),'washing'),('inventory','INV-PART-24','inventory')]:
        options=client.get('/api/photos/links',params={'plant_id':p.id,'kind':kind})
        assert options.status_code==200 and ref in [o['id'] for o in options.json()]
        response=submit(client,p,kind=kind,ref=ref,category=category)
        assert response.status_code==201,response.text
        row=response.json()['records'][0]
        assert row['linkType']==kind and row['linkId']==ref
        listing=client.get('/api/photos',params={'link':kind})
        assert listing.status_code==200 and listing.json()['total']==1
        assert listing.json()['items'][0]['linkId']==ref


def test_washing_record_photo_slot_lookup_returns_only_indexed_slots(client,db):
    login_user(client,db)
    p=plant(db,'Photo Slot Plant')
    report=WashingDailyReport(plant_id=p.id,cycle_month='2026-10',cycle_no=1,
        report_date=date(2026,10,29),job_status='Completed',reported_by='Field Engineer')
    db.add(report);db.flush()
    photos=[
        SitePhoto(plant_id=p.id,uploader_name='Test User',category='washing',link_type='washing',
            link_id=str(report.id),storage_path='before.webp',file_name='before.webp',
            content_type='image/webp',size_bytes=10,phase='before',slot=1),
        SitePhoto(plant_id=p.id,uploader_name='Test User',category='washing',link_type='washing',
            link_id=str(report.id),storage_path='after.webp',file_name='after.webp',
            content_type='image/webp',size_bytes=10,phase='after',slot=1),
        SitePhoto(plant_id=p.id,uploader_name='Test User',category='washing',link_type='washing',
            link_id=str(report.id),storage_path='legacy.webp',file_name='legacy.webp',
            content_type='image/webp',size_bytes=10),
    ]
    db.add_all(photos);db.commit()

    response=client.get('/api/photos',params={'link':'washing','link_id':str(report.id),
        'phase_slots':'true','window':'all','limit':4,'meta':'false'})
    assert response.status_code==200,response.text
    assert {item['phase'] for item in response.json()['items']}=={'before','after'}
    assert len(response.json()['items'])==2
    assert client.get('/api/photos',params={'phase_slots':'true'}).status_code==422


def test_washing_before_draft_persists_replaces_and_attaches_to_report(client, db):
    p = plant(db, "Before Draft Plant")
    engineer = login_user(
        client, db, role="Site Engineer", name="Field Engineer", email="before-draft@example.com"
    )
    db.add_all([
        UserPlantAssignment(user_id=engineer.id, plant_id=p.id, assignment_role="Site Engineer"),
        WashingConfig(plant_id=p.id, tables_per_cycle=4),
    ])
    db.commit()
    report_date = business_today()
    draft_ref = f"{p.id}|{report_date.isoformat()}"

    def upload(slot=1, phase="before", ref=draft_ref):
        return client.post("/api/photos", data={
            "plant_id": str(p.id), "category": "washing", "link_type": "washing_draft",
            "link_id": ref, "phase": phase, "slot": str(slot),
        }, files=[photo_file(f"before-{slot}.jpg")])

    first = upload()
    assert first.status_code == 201, first.text
    old_photo_id = first.json()["records"][0]["id"]
    assert first.json()["records"][0]["linkType"] == "washing_draft"
    listed = client.get("/api/photos", params={
        "link": "washing_draft", "link_id": draft_ref, "phase_slots": "true",
        "window": "all", "limit": 4, "meta": "false",
    })
    assert listed.status_code == 200 and len(listed.json()["items"]) == 1

    replaced = upload()
    assert replaced.status_code == 201, replaced.text
    photo_id = replaced.json()["records"][0]["id"]
    assert photo_id != old_photo_id
    assert db.get(SitePhoto, uuid.UUID(old_photo_id)) is None

    removable = upload(slot=2)
    assert removable.status_code == 201, removable.text
    removed_id = removable.json()["records"][0]["id"]
    removed = client.delete(f"/api/photos/{removed_id}")
    assert removed.status_code == 200, removed.text
    assert db.get(SitePhoto, uuid.UUID(removed_id)) is None

    invalid_entry = client.post("/api/scheduled/washing/daily-reports/sheet", json={
        "plant_id": str(p.id),
        "entries": [{
            "report_date": report_date.isoformat(), "job_status": "Done",
            "tables_cleaned": 1, "table_numbers": [9],
        }],
    })
    assert invalid_entry.status_code == 422
    db.expire_all()
    photo = db.get(SitePhoto, uuid.UUID(photo_id))
    assert photo.link_type == "washing_draft" and photo.link_id == draft_ref

    saved = client.post("/api/scheduled/washing/daily-reports/sheet", json={
        "plant_id": str(p.id),
        "entries": [{
            "report_date": report_date.isoformat(), "job_status": "Done",
            "tables_cleaned": 1, "table_numbers": [1],
        }],
    })
    assert saved.status_code == 200, saved.text
    report_id = saved.json()["reports"][0]["id"]
    db.expire_all()
    photo = db.get(SitePhoto, uuid.UUID(photo_id))
    report = db.get(WashingDailyReport, uuid.UUID(report_id))
    assert photo.link_type == "washing" and photo.link_id == report_id
    assert any(item["photo_id"] == photo_id and item["phase"] == "before" for item in report.evidence)
    attached = client.get("/api/photos", params={
        "link": "washing", "link_id": report_id, "phase_slots": "true",
        "window": "all", "limit": 4, "meta": "false",
    })
    assert attached.status_code == 200
    assert [item["id"] for item in attached.json()["items"]] == [photo_id]
    assert upload().status_code == 409


def test_washing_draft_after_photo_waits_for_its_before_photo(client, db):
    """A day with no entry yet takes both phases, in order: Before saves first, After only then."""
    login_user(client, db, role="O&M Head", email="draft-phase-order@example.com")
    p = plant(db, "Draft Order Plant")
    db.add(WashingConfig(plant_id=p.id, tables_per_cycle=4))
    db.commit()
    ref = f"{p.id}|{business_today().isoformat()}"

    def draft(phase, slot):
        return client.post("/api/photos", data={
            "plant_id": str(p.id), "category": "washing", "link_type": "washing_draft",
            "link_id": ref, "phase": phase, "slot": str(slot),
        }, files=[photo_file()])

    early = draft("after", 1)
    assert early.status_code == 409 and "Before photo 1" in early.text
    assert draft("before", 1).status_code == 201, "the Before photo saves on its own, before any entry exists"
    assert draft("after", 2).status_code == 409, "slot 2 has no Before photo of its own"
    second = draft("after", 1)
    assert second.status_code == 201, second.text
    saved = db.query(SitePhoto).filter(SitePhoto.link_type == "washing_draft").all()
    assert sorted((photo.phase, photo.slot) for photo in saved) == [("after", 1), ("before", 1)]
    before_id = next(photo.id for photo in saved if photo.phase == "before")
    paired = client.delete(f"/api/photos/{before_id}")
    assert paired.status_code == 409 and "After photo 1 first" in paired.text


def test_the_day_photos_saved_before_the_entry_exists_move_onto_it_with_their_own_times(client, db):
    """The flow an engineer actually walks: Before in the morning, After when the work is done,
    the day's entry recorded afterwards. Each photo is already saved when the entry is created."""
    login_user(client, db, role="O&M Head", email="day-flow@example.com")
    p = plant(db, "Day Flow Plant")
    db.add(WashingConfig(plant_id=p.id, tables_per_cycle=4))
    db.commit()
    report_date = business_today()
    draft_ref = f"{p.id}|{report_date.isoformat()}"

    def draft(phase, slot):
        return client.post("/api/photos", data={
            "plant_id": str(p.id), "category": "washing", "link_type": "washing_draft",
            "link_id": draft_ref, "phase": phase, "slot": str(slot),
        }, files=[photo_file()])

    before_ids = [draft("before", slot).json()["records"][0]["id"] for slot in (1, 2)]
    after_ids = [draft("after", slot).json()["records"][0]["id"] for slot in (1, 2)]
    assert all(before_ids) and all(after_ids)

    saved = client.post("/api/scheduled/washing/daily-reports/sheet", json={
        "plant_id": str(p.id),
        "entries": [{"report_date": report_date.isoformat(), "job_status": "Done",
                     "tables_cleaned": 1, "table_numbers": [1]}],
    })
    assert saved.status_code == 200, saved.text
    report_id = saved.json()["reports"][0]["id"]
    db.expire_all()
    report = db.get(WashingDailyReport, uuid.UUID(report_id))
    adopted = {entry["photo_id"]: entry for entry in report.evidence}
    assert set(adopted) == set(before_ids + after_ids), "both phases move onto the entry"
    assert all(adopted[pid]["kind"] == "before" for pid in before_ids)
    assert all(adopted[pid]["kind"] == "after" for pid in after_ids)
    for photo_id in before_ids + after_ids:
        photo = db.get(SitePhoto, uuid.UUID(photo_id))
        assert photo.link_type == "washing" and photo.link_id == report_id
        # The recorded time is the capture time, not the time the entry was written.
        assert adopted[photo_id]["at"] == photo.created_at.isoformat()


def test_washing_draft_rejects_cross_plant_reference(client, db):
    login_user(client, db, role="O&M Head", email="before-draft-validation@example.com")
    p = plant(db, "Draft Validation Plant")
    other = plant(db, "Other Draft Plant")
    db.add(WashingConfig(plant_id=p.id, tables_per_cycle=4))
    db.commit()
    assert client.post("/api/photos", data={
        "plant_id": str(p.id), "category": "washing", "link_type": "washing_draft",
        "link_id": f"{other.id}|{business_today().isoformat()}",
        "phase": "before", "slot": "1",
    }, files=[photo_file()]).status_code == 422
    assert client.get("/api/photos/links", params={
        "plant_id": str(p.id), "kind": "washing_draft",
    }).status_code == 422


def test_a_record_under_review_loads_every_thumbnail_in_one_request(client, db):
    """What a reviewer waits for: one authenticated call instead of one per photo, and the
    pictures themselves read from Storage instead of copied through this process."""
    from app.photos.router import THUMBNAIL_URL_TTL_SECONDS

    login_user(client, db)
    p = plant(db, 'Review Speed Plant')
    ids = []
    for _ in range(8):
        r = client.post('/api/photos', data={'plant_id': str(p.id), 'category': 'other'},
                        files=[photo_file()])
        assert r.status_code == 201, r.text
        ids.append(r.json()['records'][0]['id'])

    batched = client.get('/api/photos/thumbnails', params={'ids': ','.join(ids)})
    assert batched.status_code == 200, batched.text
    items = batched.json()['items']
    assert [item['id'] for item in items] == ids, 'answered in the order asked for'
    # A URL per photo, pointing at that photo's own thumbnail object, and no bytes at all.
    for item, photo_id in zip(items, ids):
        row = db.get(SitePhoto, uuid.UUID(photo_id))
        assert item['url'] == '%s/object/sign/%s/%s?token=signature-for-%s' % (
            StorageStub.base, StorageStub.bucket, row.thumbnail_path, row.thumbnail_path)
        assert 'data' not in item, 'the thumbnail bytes no longer come through the application'
    assert StorageStub.signed == [
        (db.get(SitePhoto, uuid.UUID(photo_id)).thumbnail_path, THUMBNAIL_URL_TTL_SECONDS)
        for photo_id in ids
    ], 'each thumbnail is signed once, for the stated lifetime'
    # The URL list is short-lived and must not be cached or replayed.
    assert batched.headers['Cache-Control'] == 'no-store'
    assert batched.json()['expiresIn'] == THUMBNAIL_URL_TTL_SECONDS

    # Repeats collapse, and the batch never grows past what one record needs.
    assert len(client.get('/api/photos/thumbnails',
                          params={'ids': ids[0] + ',' + ids[0]}).json()['items']) == 1
    assert client.get('/api/photos/thumbnails',
                      params={'ids': ','.join(ids * 3)}).status_code == 422
    assert client.get('/api/photos/thumbnails', params={'ids': ''}).status_code == 422
    assert client.get('/api/photos/thumbnails', params={'ids': 'not-a-uuid'}).status_code == 422
    assert client.get('/api/photos/thumbnails',
                      params={'ids': str(uuid.uuid4())}).status_code == 404
    # The literal path is not read as a photo id by the /{photo_id} route next to it.
    assert client.get('/api/photos/' + ids[0]).status_code == 200

    # One object missing from Storage costs that photo a second request, not the whole batch.
    lost = db.get(SitePhoto, uuid.UUID(ids[3]))
    StorageStub.objects.pop(lost.thumbnail_path)
    partial = client.get('/api/photos/thumbnails', params={'ids': ','.join(ids)})
    assert partial.status_code == 200
    assert [item['id'] for item in partial.json()['items']] == [x for x in ids if x != ids[3]]


def test_batched_thumbnails_stay_inside_the_viewer_plant_scope(client, db):
    from app.core.models import UserPlantAssignment

    mine = plant(db, 'Scoped Mine')
    theirs = plant(db, 'Scoped Theirs')
    head = login_user(client, db, role='O&M Head', email='scope-head@example.com')
    assert head
    seeded = []
    for target in (mine, theirs):
        r = client.post('/api/photos', data={'plant_id': str(target.id), 'category': 'other'},
                        files=[photo_file()])
        assert r.status_code == 201, r.text
        seeded.append(r.json()['records'][0]['id'])

    engineer = login_user(client, db, role='Site Engineer', email='scope-engineer@example.com')
    db.add(UserPlantAssignment(user_id=engineer.id, plant_id=mine.id))
    db.commit()
    assert client.get('/api/photos/thumbnails', params={'ids': seeded[0]}).status_code == 200
    out_of_scope = client.get('/api/photos/thumbnails', params={'ids': seeded[1]})
    assert out_of_scope.status_code in {403, 404}
    mixed = client.get('/api/photos/thumbnails', params={'ids': ','.join(seeded)})
    assert mixed.status_code in {403, 404}, 'one photo out of scope fails the whole batch'
    # A refusal must issue no URL at all: not for the photo out of scope, and not for the one
    # inside it either. Nothing in the refusal can be fetched from Storage.
    for refusal in (out_of_scope, mixed):
        body = refusal.text
        assert 'token=' not in body and 'object/sign' not in body, body
        assert '"url"' not in body and '"items"' not in body, body
    their_row = db.get(SitePhoto, uuid.UUID(seeded[1]))
    assert all(path != their_row.thumbnail_path for path, _expires in StorageStub.signed), (
        'the out-of-scope object was never even signed')


def test_a_thumbnail_url_is_signed_here_and_the_service_role_key_stays_here(client, db, monkeypatch):
    """The browser is handed a signature. The key that produced it never leaves this process."""
    from app.core.config import Settings
    import app.storage.service as storage_service

    secret = "sb_secret_service_role_value"
    login_user(client, db)
    p = plant(db, 'Signed URL Plant')
    created = client.post('/api/photos', data={'plant_id': str(p.id), 'category': 'other'},
                          files=[photo_file()])
    assert created.status_code == 201, created.text
    photo_id = created.json()['records'][0]['id']
    path = db.get(SitePhoto, uuid.UUID(photo_id)).thumbnail_path

    sent = []

    class _Signed:
        status_code = 200

        def json(self):
            return {'signedURL': '/object/sign/evidence/%s?token=a.signature.value' % path}

    class _Client:
        def post(self, url, **kwargs):
            sent.append((url, kwargs.get('headers') or {}, kwargs.get('json')))
            return _Signed()

    settings = Settings(supabase_url='https://project.supabase.co',
                        supabase_service_role_key=secret,
                        supabase_storage_bucket='evidence', database_url='sqlite://')
    monkeypatch.setattr(storage_mod, 'get_storage_http_client', lambda: _Client())
    monkeypatch.setattr('app.photos.router.SupabaseStorage',
                        lambda: storage_mod.SupabaseStorage(settings))

    response = client.get('/api/photos/thumbnails', params={'ids': photo_id})
    assert response.status_code == 200, response.text
    assert response.json()['items'][0]['url'] == (
        'https://project.supabase.co/storage/v1/object/sign/evidence/%s?token=a.signature.value' % path)
    # The key signed the URL, over HTTPS, from this process...
    assert sent[0][0].startswith('https://project.supabase.co/storage/v1/object/sign/evidence/')
    assert sent[0][1]['Authorization'] == 'Bearer ' + secret and sent[0][1]['apikey'] == secret
    assert sent[0][2] == {'expiresIn': 3600}
    # ...and nothing a browser receives carries it, or any other private marker.
    for also in (response, client.get('/api/photos/' + photo_id), client.get('/api/photos')):
        body = also.text
        assert secret not in body and 'service_role' not in body, body
        assert secret not in str(dict(also.headers))


def test_further_gallery_pages_return_rows_only_and_thumbnails_are_small_webp(client,db):
    login_user(client,db)
    p=plant(db,'Paged Plant')
    big=Image.new('RGB',(2400,1800),'#3a6f9e');out=io.BytesIO();big.save(out,format='JPEG',quality=90);out.seek(0)
    r=client.post('/api/photos',data={'plant_id':str(p.id),'category':'other'},files=[('files',('big.jpg',out,'image/jpeg'))])
    assert r.status_code==201,r.text
    assert submit(client,p,count=3).status_code==201
    first=client.get('/api/photos',params={'limit':2}).json()
    assert first['total']==4 and len(first['items'])==2 and 'summary' in first and 'facets' in first
    nxt=client.get('/api/photos',params={'limit':2,'offset':2,'meta':'false'}).json()
    assert set(nxt)=={'items','has_more','next_cursor'} and len(nxt['items'])==2 and nxt['has_more'] is False
    assert {x['id'] for x in first['items']}.isdisjoint({x['id'] for x in nxt['items']})
    thumb_path=next(k for k in StorageStub.objects if k.startswith('site-photo-thumbnails/'))
    assert thumb_path.endswith('.webp')
    with Image.open(io.BytesIO(StorageStub.objects[thumb_path][0])) as im:
        assert im.format=='WEBP' and max(im.size)<=640


def test_photo_responses_are_not_gzipped_again_but_json_is(client,db):
    login_user(client,db)
    p=plant(db,'Gzip Plant')
    assert submit(client,p,count=8).status_code==201
    listing=client.get('/api/photos',headers={'Accept-Encoding':'gzip'})
    assert listing.headers.get('content-encoding')=='gzip'
    noisy=Image.effect_noise((800,800),90).convert('RGB');out=io.BytesIO();noisy.save(out,format='JPEG');out.seek(0)
    r=client.post('/api/photos',data={'plant_id':str(p.id),'category':'other'},files=[('files',('noise.jpg',out,'image/jpeg'))])
    pid=r.json()['records'][0]['id']
    original=client.get(f'/api/photos/{pid}/image?size=original',headers={'Accept-Encoding':'gzip'})
    assert original.status_code==200 and len(original.content)>1000
    assert 'content-encoding' not in original.headers


def test_release_connection_never_commits_pending_writes(db):
    from app.core.database import release_connection
    db.add(Plant(site_code='PENDING1', plant_name='Pending'))
    release_connection(db)
    db.rollback()
    assert db.query(Plant).filter_by(site_code='PENDING1').count()==0


def test_recurring_pm_camera_evidence_slots_and_retry(client, db):
    from app.pmplan.tracking import PMTrackingActivity, CHECKLISTS, _checklist_item_id
    from app.core.timeutil import business_today
    engineer = login_user(client, db, role='Site Engineer')
    p = plant(db, 'PM Camera')
    db.add(UserPlantAssignment(user_id=engineer.id, plant_id=p.id))
    a = PMTrackingActivity(plant_id=p.id, equipment='Inverter', equipment_id='INV 1',
                           scheduled_on=business_today(), checklist=[], status='Scheduled')
    db.add(a); db.commit()
    item = _checklist_item_id(a.id, CHECKLISTS['Inverter'][0])
    payload = {'plant_id': str(p.id), 'category': 'pm', 'link_type': 'pm', 'link_id': str(a.id),
               'checklist_item_id': item, 'phase': 'before', 'slot': '1', 'submission_id': str(uuid.uuid4())}
    def post():
        return client.post('/api/photos', data=payload, files=[photo_file()])
    good = post()
    assert good.status_code == 201, good.text
    assert good.json()['records'][0]['phase'] == 'before'
    db.refresh(a)
    assert [c['task'] for c in a.checklist] == CHECKLISTS['Inverter']
    assert a.checklist[0]['id'] == item
    assert post().status_code == 200
    payload['submission_id'] = str(uuid.uuid4())
    assert post().status_code == 409
    payload.update(phase='after', slot='1', submission_id=str(uuid.uuid4()))
    assert post().status_code == 201
    # One slot past the rule has no place to go.
    payload.update(slot=str(PM_CHECKPOINT_SLOTS + 1), submission_id=str(uuid.uuid4()))
    assert post().status_code == 422
    # A full checkpoint: one Before and one After set, each photo stored as original + thumbnail.
    assert db.query(SitePhoto).count() == PM_CHECKPOINT_SLOTS * 2
    assert len(StorageStub.objects) == PM_CHECKPOINT_SLOTS * 4
    payload.update(phase='before', slot=str(PM_CHECKPOINT_SLOTS + 2), submission_id=str(uuid.uuid4()))
    assert post().status_code == 422
    payload.update(submission_id=str(uuid.uuid4()), checklist_item_id='invalid')
    assert post().status_code == 422


def test_pm_before_photos_outlive_the_session_and_the_after_set_is_added_later(client, db):
    """Before photos are evidence in their own right: taken before the work, kept without submitting
    the checklist, and still there when the engineer returns to add the After set."""
    from app.pmplan.tracking import PMTrackingActivity, CHECKLISTS, _checklist_item_id
    from app.core.timeutil import business_today
    engineer = login_user(client, db, role='Site Engineer', email='pm-two-visits@example.com')
    p = plant(db, 'PM Two Visits')
    db.add(UserPlantAssignment(user_id=engineer.id, plant_id=p.id))
    a = PMTrackingActivity(plant_id=p.id, equipment='Inverter', equipment_id='INV 1',
                           scheduled_on=business_today(), checklist=[], status='Scheduled')
    db.add(a); db.commit()
    item = _checklist_item_id(a.id, CHECKLISTS['Inverter'][0])

    def shoot(phase, slot):
        return client.post('/api/photos', data={
            'plant_id': str(p.id), 'category': 'pm', 'link_type': 'pm', 'link_id': str(a.id),
            'checklist_item_id': item, 'phase': phase, 'slot': str(slot),
            'submission_id': str(uuid.uuid4()),
        }, files=[photo_file()])

    # Morning: the Before set only. Nothing about the checklist is answered or submitted.
    for slot in PM_SLOTS:
        assert shoot('before', slot).status_code == 201
    db.refresh(a)
    assert a.status == 'Scheduled' and all(not c.get('result') for c in a.checklist)

    # The engineer comes back later: the Before photos are on the server, not in a lost tab.
    listed = client.get('/api/photos', params={'link': 'pm', 'link_id': str(a.id),
                                               'window': 'all', 'meta': 'false', 'limit': 10})
    assert listed.status_code == 200
    assert sorted(item_row['slot'] for item_row in listed.json()['items']) == sorted(PM_SLOTS)
    assert all(item_row['phase'] == 'before' for item_row in listed.json()['items'])

    # Afternoon: the work is done, so the After set is accepted now.
    for slot in PM_SLOTS:
        assert shoot('after', slot).status_code == 201
    saved = db.query(SitePhoto).filter(SitePhoto.link_type == 'pm').all()
    assert len(saved) == PM_CHECKPOINT_SLOTS * 2
    assert min(x.created_at for x in saved if x.phase == 'after') >= max(
        x.created_at for x in saved if x.phase == 'before'), "After photos carry the later time"


def test_approved_pm_record_accepts_supplementary_gallery_photos_without_changing_status(client, db):
    from app.pmplan.tracking import PMTrackingActivity
    from app.core.models import AuditLog
    from app.core.timeutil import business_today

    assignee = login_user(client, db, role='Assignee', email='pm-supplement-assignee@example.com')
    p = plant(db, 'PM Supplementary')
    activity = PMTrackingActivity(
        plant_id=p.id, equipment='Inverter', equipment_id='INV 1',
        scheduled_on=business_today(), status='Approved',
        checklist=[{'id': 'existing-check', 'task': 'Existing check', 'result': 'OK'}],
    )
    db.add(activity); db.commit()

    response = client.post('/api/photos', data={
        'plant_id': str(p.id), 'category': 'pm', 'link_type': 'pm',
        'link_id': str(activity.id), 'upload_source': 'gallery',
    }, files=[photo_file('supplement-1.jpg'), photo_file('supplement-2.jpg')])
    assert response.status_code == 201, response.text
    assert len(response.json()['records']) == 2
    db.refresh(activity)
    assert activity.status == 'Approved'
    assert activity.checklist == [{'id': 'existing-check', 'task': 'Existing check', 'result': 'OK'}]
    audit = db.query(AuditLog).filter_by(action='Uploaded PM photo evidence').order_by(AuditLog.id.desc()).first()
    assert audit.metadata_json['uploader_role'] == 'Assignee'
    assert audit.metadata_json['upload_source'] == 'gallery'
    assert audit.metadata_json['supplementary'] is True


def test_site_engineer_gallery_upload_is_rejected_by_pm_api(client, db):
    from app.pmplan.tracking import PMTrackingActivity
    from app.core.timeutil import business_today

    engineer = login_user(client, db, role='Site Engineer', email='pm-no-gallery@example.com')
    p = plant(db, 'PM No Gallery')
    db.add(UserPlantAssignment(user_id=engineer.id, plant_id=p.id))
    activity = PMTrackingActivity(
        plant_id=p.id, equipment='Inverter', equipment_id='INV 1',
        scheduled_on=business_today(), status='Scheduled',
    )
    db.add(activity); db.commit()
    response = client.post('/api/photos', data={
        'plant_id': str(p.id), 'category': 'pm', 'link_type': 'pm',
        'link_id': str(activity.id), 'upload_source': 'gallery',
    }, files=[photo_file('gallery-manipulation.jpg')])
    assert response.status_code == 403
    assert db.query(SitePhoto).count() == 0


def test_due_pm_activity_unlocks_and_wrong_role_is_rejected(client, db):
    from app.pmplan.tracking import PMTrackingActivity, CHECKLISTS, _checklist_item_id
    from app.core.timeutil import business_today
    from datetime import timedelta
    engineer = login_user(client, db, role='Site Engineer')
    p = plant(db, 'PM Locked')
    db.add(UserPlantAssignment(user_id=engineer.id, plant_id=p.id))
    today = business_today()
    due = today if today.day > 1 else today - timedelta(days=1)
    a = PMTrackingActivity(plant_id=p.id, equipment='Inverter', equipment_id='INV 1', scheduled_on=due)
    b = PMTrackingActivity(plant_id=p.id, equipment='Inverter', equipment_id='INV 2', scheduled_on=due-timedelta(days=1))
    db.add_all([a,b]); db.commit()
    payload = {'plant_id': str(p.id), 'category': 'pm', 'link_type': 'pm', 'link_id': str(a.id),
               'checklist_item_id': _checklist_item_id(a.id, CHECKLISTS['Inverter'][0]), 'phase': 'before', 'slot': '1'}
    unlocked = client.post('/api/photos', data=payload, files=[photo_file()])
    assert unlocked.status_code == 201, unlocked.text
    payload['slot'] = '1'
    login_user(client, db, role='Administration', email='admin-camera@example.com')
    assert client.post('/api/photos', data=payload, files=[photo_file()]).status_code == 403
    login_user(client, db, role='O&M Head', email='head-camera@example.com')
    payload['checklist_item_id'] = _checklist_item_id(a.id, CHECKLISTS['Inverter'][2])
    assert client.post('/api/photos', data=payload, files=[photo_file()]).status_code == 201
    assert len(StorageStub.objects) == 4
    b.status = 'Approved'; db.commit()
    login_user(client, db, role='Assignee', email='eligible-assignee-camera@example.com')
    payload['slot'] = '1'
    payload['checklist_item_id'] = _checklist_item_id(a.id, CHECKLISTS['Inverter'][3])
    assert client.post('/api/photos', data=payload, files=[photo_file()]).status_code == 201


def test_pm_requires_three_before_photos_and_not_ok_after_is_optional(client, db):
    from app.pmplan.tracking import PMTrackingActivity, CHECKLISTS, _checklist_item_id
    from app.core.timeutil import business_today
    today = business_today()
    login_user(client, db, role='O&M Head')
    p = plant(db, 'Required evidence')
    a = PMTrackingActivity(plant_id=p.id, equipment='Inverter', equipment_id='INV 1', scheduled_on=today)
    db.add(a); db.commit()
    checks = [{'result':'Not OK', 'note':'Rectification required'} for _ in CHECKLISTS['Inverter']]
    body={'action':'submit','inspected_on':today.isoformat(),'checks':checks}
    endpoint=f'/api/pm-plan/tracking/{a.id}/action'
    assert submit(client,p,kind='pm',ref=str(a.id),category='pm',count=3).status_code==201
    r=client.post(endpoint,json=body)
    assert r.status_code==422 and 'Before photo' in r.text
    for task in CHECKLISTS['Inverter']:
        item = _checklist_item_id(a.id, task)
        for slot in PM_SLOTS:
            payload={'plant_id':str(p.id),'category':'pm','link_type':'pm','link_id':str(a.id),'checklist_item_id':item,'phase':'before','slot':str(slot)}
            r=client.post('/api/photos',data=payload,files=[photo_file()]); assert r.status_code==201,r.text
    r=client.post(endpoint,json=body)
    assert r.status_code==200, r.text
    assert r.json()['status']=='Approved'
    item = _checklist_item_id(a.id, CHECKLISTS['Inverter'][0])
    for slot in PM_SLOTS:
        payload={'plant_id':str(p.id),'category':'pm','link_type':'pm','link_id':str(a.id),'checklist_item_id':item,'phase':'after','slot':str(slot)}
        r=client.post('/api/photos',data=payload,files=[photo_file()])
        assert r.status_code==201, r.text


def test_pm_retake_before_clears_after_slot(client, db):
    from app.pmplan.tracking import PMTrackingActivity, CHECKLISTS, _checklist_item_id
    from app.core.timeutil import business_today
    login_user(client, db, role='O&M Head')
    p = plant(db, 'Retake')
    a = PMTrackingActivity(plant_id=p.id, equipment='Inverter', equipment_id='INV 1', scheduled_on=business_today())
    db.add(a); db.commit()
    payload = {'plant_id':str(p.id),'category':'pm','link_type':'pm','link_id':str(a.id),'checklist_item_id':_checklist_item_id(a.id,CHECKLISTS['Inverter'][0]),'phase':'before','slot':'1'}
    before_ids=[]
    for slot in PM_SLOTS:
        old = client.post('/api/photos', data={**payload,'slot':str(slot)}, files=[photo_file()])
        assert old.status_code == 201, old.text
        before_ids.append(old.json()['records'][0]['id'])
    after_ids=[]
    for slot in PM_SLOTS:
        after = client.post('/api/photos', data={**payload,'phase':'after','slot':str(slot)}, files=[photo_file()])
        assert after.status_code == 201, after.text
        after_ids.append(after.json()['records'][0]['id'])
    old_id = before_ids[0]
    new = client.post('/api/photos', data={**payload,'replace_photo_id':old_id}, files=[photo_file()])
    assert new.status_code == 201, new.text
    # Retaking a Before photo clears that checkpoint's After set, leaving only the Before slots.
    assert db.query(SitePhoto).count() == PM_CHECKPOINT_SLOTS
    assert new.json()['records'][0]['id'] != old_id
    assert set(new.json()['cleared_photo_ids']) == set(after_ids)
    # Only the Before set's objects remain: an original and a thumbnail for each.
    assert len(StorageStub.objects) == PM_CHECKPOINT_SLOTS * 2


def test_a_checkpoint_recorded_under_the_old_count_can_still_be_retaken(client, db):
    """An older PM record keeps its photographs and stays editable; it just cannot grow.

    PM took three photographs per phase for a period, so a checkpoint from then carries six
    while the rule is now four. Holding it to four would refuse a retake of one of its own
    photographs and make an older record uneditable because the rule changed under it. The
    ceiling forbids growth, not replacement.
    """
    from app.pmplan.tracking import PMTrackingActivity, CHECKLISTS, _checklist_item_id
    from app.core.timeutil import business_today
    from app.photos.router import MAX_CHECKPOINT_PHOTOS

    login_user(client, db, role='O&M Head')
    p = plant(db, 'Older count')
    a = PMTrackingActivity(plant_id=p.id, equipment='Inverter', equipment_id='INV 1',
                           scheduled_on=business_today())
    db.add(a); db.commit()
    item = _checklist_item_id(a.id, CHECKLISTS['Inverter'][0])

    # Six rows in slots 1-3 of both phases, written straight to the table: the API refuses slot
    # 3 now, which is the point -- this is a row only the earlier rule could have produced.
    legacy = {}
    for phase in ('before', 'after'):
        for slot in (1, 2, 3):
            row = SitePhoto(plant_id=p.id, link_type='pm', link_id=str(a.id), category='pm',
                            checklist_item_id=item, phase=phase, slot=slot,
                            storage_path=f'legacy/{phase}-{slot}.jpg',
                            thumbnail_path=f'legacy/{phase}-{slot}-thumb.jpg',
                            uploader_name='Earlier Engineer', file_name=f'{phase}-{slot}.jpg',
                            content_type='image/jpeg', size_bytes=1000, thumbnail_size_bytes=100,
                            width=480, height=360)
            db.add(row); db.flush()
            legacy[(phase, slot)] = str(row.id)
    db.commit()
    assert db.query(SitePhoto).count() == 6 > MAX_CHECKPOINT_PHOTOS

    payload = {'plant_id': str(p.id), 'category': 'pm', 'link_type': 'pm', 'link_id': str(a.id),
               'checklist_item_id': item, 'phase': 'after', 'slot': '1'}

    # A retake of its own After slot 1 is allowed: the count does not grow.
    retake = client.post('/api/photos', data={**payload, 'replace_photo_id': legacy[('after', 1)]},
                         files=[photo_file()])
    assert retake.status_code == 201, retake.text
    assert retake.json()['records'][0]['id'] != legacy[('after', 1)]
    assert db.query(SitePhoto).count() == 6, 'a replacement must not add a row'
    # The photographs in slot 3 are untouched: older records stay as they are.
    assert db.query(SitePhoto).filter(SitePhoto.slot == 3).count() == 2

    # Growth is still refused. Every configured slot is occupied, so a further photograph has
    # nowhere to go, and the ceiling refuses it before the slot does.
    extra = client.post('/api/photos', data=payload, files=[photo_file()])
    assert extra.status_code == 409, extra.text
    assert db.query(SitePhoto).count() == 6


def test_cleaning_confirmation_requires_every_slot_when_photo_policy_applies():
    from app.photos.router import (WASHING_AFTER_SLOT_TUPLE, WASHING_AFTER_SLOTS,
                                   WASHING_SLOT_TUPLE, WASHING_SLOTS)
    from app.scheduled.washing_cycles import _missing_photo_kinds
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace
    report = SimpleNamespace(job_status='Done', tables_cleaned=10, is_extra=False, created_at=datetime.now(timezone.utc), report_date=datetime.now(timezone.utc).date(), evidence=[])
    assert _missing_photo_kinds(report, 10) == []
    assert len(_missing_photo_kinds(report, 10, True)) == WASHING_SLOTS + WASHING_AFTER_SLOTS
    report.evidence = ([{'kind':'before','slot':slot,'photo_id':str(uuid.uuid4())} for slot in WASHING_SLOT_TUPLE]
                       + [{'kind':'after','slot':slot,'photo_id':str(uuid.uuid4())} for slot in WASHING_AFTER_SLOT_TUPLE])
    assert _missing_photo_kinds(report, 10, True) == []
    report.report_date -= timedelta(days=4)
    assert _missing_photo_kinds(report, 10, True) == []
    report.report_date += timedelta(days=4)
    report.is_extra = True
    report.evidence = []
    assert _missing_photo_kinds(report, 10, True) == []


def test_legacy_pm_photo_can_be_linked_to_a_verified_checkpoint(client, db):
    from app.pmplan.tracking import PMTrackingActivity, CHECKLISTS, _checklist_item_id
    from app.core.models import AuditLog
    from app.core.timeutil import business_today
    head = login_user(client, db, role='O&M Head', email='pm-photo-link-head@example.com')
    p = plant(db, 'PM Photo Link')
    task = CHECKLISTS['Inverter'][0]
    activity = PMTrackingActivity(
        plant_id=p.id, equipment='Inverter', equipment_id='INV 1',
        scheduled_on=business_today(), status='Approved', submitted_by=head.id,
        checklist=[],
    )
    # The activity ID is used in the deterministic checkpoint namespace.
    db.add(activity); db.flush()
    activity.checklist = [{'id': _checklist_item_id(activity.id, task), 'task': task, 'result': 'OK'}]
    photo = SitePhoto(
        plant_id=p.id, uploaded_by=head.id, uploader_name=head.display_name,
        category='pm', description='Older PM evidence', link_type='pm', link_id=str(activity.id),
        storage_path='legacy/pm-photo.webp', file_name='pm-photo.webp',
        content_type='image/webp', size_bytes=1200,
    )
    db.add(photo); db.commit(); db.refresh(photo)
    item_id = _checklist_item_id(activity.id, task)
    response = client.patch(f'/api/photos/{photo.id}/checkpoint', json={
        'activity_id': str(activity.id), 'checklist_item_id': item_id,
    })
    assert response.status_code == 200, response.text
    assert response.json()['checklistItemId'] == item_id
    db.refresh(photo)
    assert photo.checklist_item_id == item_id
    audit = db.query(AuditLog).filter_by(action='Linked PM photo to checklist checkpoint').one()
    assert audit.entity_id == str(activity.id)
    assert audit.metadata_json['photo_id'] == str(photo.id)


def test_assigned_pm_assignee_can_link_legacy_photo_to_checkpoint(client, db):
    from app.pmplan.tracking import PMTrackingActivity, CHECKLISTS, _checklist_item_id
    from app.core.models import PlantResponsibility
    from app.core.timeutil import business_today

    assignee = login_user(client, db, role='Assignee', email='pm-photo-link-assignee@example.com')
    p = plant(db, 'PM Photo Link Assignee')
    db.add(PlantResponsibility(plant_id=p.id, area='pm', assigned_user_id=assignee.id))
    task = CHECKLISTS['Inverter'][0]
    activity = PMTrackingActivity(
        plant_id=p.id, equipment='Inverter', equipment_id='INV 1',
        scheduled_on=business_today(), status='Approved', submitted_name='Site Engineer',
    )
    db.add(activity); db.flush()
    activity.checklist = [{'id': _checklist_item_id(activity.id, task), 'task': task, 'result': 'OK'}]
    photo = SitePhoto(
        plant_id=p.id, uploaded_by=assignee.id, uploader_name=assignee.display_name,
        category='pm', description='Older PM evidence', link_type='pm', link_id=str(activity.id),
        storage_path='legacy/assignee-pm-photo.webp', file_name='assignee-pm-photo.webp',
        content_type='image/webp', size_bytes=1200,
    )
    db.add(photo); db.commit(); db.refresh(photo)

    response = client.patch(f'/api/photos/{photo.id}/checkpoint', json={
        'activity_id': str(activity.id), 'checklist_item_id': _checklist_item_id(activity.id, task),
    })
    assert response.status_code == 200, response.text
    assert response.json()['checklistItemId'] == _checklist_item_id(activity.id, task)


def test_non_pm_assignee_cannot_link_another_plants_legacy_photo(client, db):
    from app.pmplan.tracking import PMTrackingActivity, CHECKLISTS, _checklist_item_id
    from app.core.timeutil import business_today

    assignee = login_user(client, db, role='Assignee', email='pm-photo-link-other-assignee@example.com')
    p = plant(db, 'PM Photo Link Other Assignee')
    task = CHECKLISTS['Inverter'][0]
    activity = PMTrackingActivity(
        plant_id=p.id, equipment='Inverter', equipment_id='INV 1',
        scheduled_on=business_today(), status='Approved',
    )
    db.add(activity); db.flush()
    activity.checklist = [{'id': _checklist_item_id(activity.id, task), 'task': task, 'result': 'OK'}]
    photo = SitePhoto(
        plant_id=p.id, uploaded_by=assignee.id, uploader_name=assignee.display_name,
        category='pm', description='Older PM evidence', link_type='pm', link_id=str(activity.id),
        storage_path='legacy/unassigned-pm-photo.webp', file_name='unassigned-pm-photo.webp',
        content_type='image/webp', size_bytes=1200,
    )
    db.add(photo); db.commit(); db.refresh(photo)

    response = client.patch(f'/api/photos/{photo.id}/checkpoint', json={
        'activity_id': str(activity.id), 'checklist_item_id': _checklist_item_id(activity.id, task),
    })
    assert response.status_code == 403
    db.refresh(photo)
    assert photo.checklist_item_id is None


def test_legacy_pm_photo_link_rejects_checkpoint_from_another_activity(client, db):
    from app.pmplan.tracking import PMTrackingActivity, CHECKLISTS, _checklist_item_id
    from app.core.timeutil import business_today
    login_user(client, db, role='O&M Head', email='pm-photo-link-invalid@example.com')
    p = plant(db, 'PM Photo Link Invalid')
    task = CHECKLISTS['Inverter'][0]
    activity = PMTrackingActivity(plant_id=p.id, equipment='Inverter', equipment_id='INV 1',
                                  scheduled_on=business_today(), status='Approved')
    other = PMTrackingActivity(plant_id=p.id, equipment='Inverter', equipment_id='INV 2',
                               scheduled_on=business_today(), status='Approved')
    db.add_all([activity, other]); db.flush()
    activity.checklist = [{'id': _checklist_item_id(activity.id, task), 'task': task, 'result': 'OK'}]
    other.checklist = [{'id': _checklist_item_id(other.id, task), 'task': task, 'result': 'OK'}]
    db.commit()
    photo = SitePhoto(plant_id=p.id, uploader_name='Engineer', category='pm', link_type='pm',
                      link_id=str(activity.id), storage_path='legacy/pm-photo.webp',
                      file_name='pm-photo.webp', content_type='image/webp', size_bytes=1200)
    db.add(photo); db.commit(); db.refresh(photo)
    response = client.patch(f'/api/photos/{photo.id}/checkpoint', json={
        'activity_id': str(activity.id), 'checklist_item_id': _checklist_item_id(other.id, task),
    })
    assert response.status_code == 422
    db.refresh(photo)
    assert photo.checklist_item_id is None
