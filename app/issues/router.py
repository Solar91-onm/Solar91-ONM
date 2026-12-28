from __future__ import annotations

from typing import Annotated
from datetime import date, datetime, timedelta, timezone
import time
import uuid
from uuid import UUID

from fastapi import APIRouter, Depends, File, Query, HTTPException, UploadFile
from fastapi.responses import Response
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import get_db, release_connection
from app.core.models import Issue, IssueHistory, OMTask, Plant, PMUnitConfig, SitePhoto, User, UserPlantAssignment, WashingConfig, WashingTable
from app.core.security import ROLE_PERMISSIONS, ensure_plant_scope, has_portfolio_scope, get_current_user, is_head, require_csrf, require_permission, text_is_current_user, user_scoped_plant_ids
from app.issues import importer as issue_importer
from app.issues.deadlines import deadline_settings, save_deadline_hours
from app.issues.repository import OPEN_ISSUE_STATUSES, EQUIPMENT_PRIORITY, IssueRepository
from app.issues.schemas import AssignmentRequest, BulkAssignRequest, CloseRequest, StepBackRequest, IssueCommentCreate, IssueCommentReview, IssueCreate, IssueDatesUpdate, IssueDeadlinesUpdate, IssueETCUpdate, IssueExportSelection, IssueOut, IssueStatusRequest, IssueStepCreate, IssueStepUpdate, IssueUpdate, IssueDeleteRequest, IssueDeletionRequestCreate, IssueDeletionReview, IssueRestoreRequest, ProgressRequest, ResolveRequest, ReopenRequest, normalize_issue_severity
from app.issues.service import IssueService
from app.photos.imaging import header_matches, optimize_photo
from app.photos.router import _photo_settings
from app.storage.service import SupabaseStorage

router=APIRouter(prefix="/api/issues",tags=["Site Issues"])
PLANT_TIMEZONE=timezone(timedelta(hours=5,minutes=30))
PORTFOLIO_ISSUE_ROLES = {"O&M Head", "Assignee", "Supervisor"}


def _require_portfolio_issue_role(user: User, *, site_code: str | None = None,
                                  plant_id: UUID | None = None) -> None:
    if not site_code and plant_id is None and user.role not in PORTFOLIO_ISSUE_ROLES:
        raise HTTPException(403, "Portfolio-wide issues are available to O&M Heads, Assignees and Supervisors")

@router.get("/assignees")
def list_issue_assignees(db:Annotated[Session,Depends(get_db)],user:Annotated[User,Depends(require_permission("issues.create"))]):
    rows=list(db.scalars(select(User).where(User.role=="Assignee",User.is_active.is_(True)).order_by(User.display_name)))
    plant_rows=db.execute(
        select(UserPlantAssignment.user_id,Plant.site_code)
        .join(User,User.id==UserPlantAssignment.user_id)
        .join(Plant,Plant.id==UserPlantAssignment.plant_id)
        .where(User.role=="Assignee",User.is_active.is_(True))
        .order_by(Plant.site_code)
    ).all()
    by_user:dict[UUID,list[str]]={}
    for user_id,site_code in plant_rows:
        by_user.setdefault(user_id,[]).append(site_code)
    return [{"id":str(row.id),"name":row.display_name,"plants":by_user.get(row.id,[])} for row in rows]

@router.get("/deadlines")
def get_issue_deadlines(db:Annotated[Session,Depends(get_db)],user:Annotated[User,Depends(get_current_user)]):
    """Default deadline (hours after raising) for new Critical and Medium tickets; the raise form uses it."""
    return deadline_settings(db)

@router.put("/deadlines",dependencies=[Depends(require_csrf)])
def put_issue_deadlines(data:IssueDeadlinesUpdate,db:Annotated[Session,Depends(get_db)],user:Annotated[User,Depends(require_permission("issues.manage"))]):
    return save_deadline_hours(db,user,data.critical_hours,data.medium_hours,data.low_hours,apply_to_open=data.apply_to_open,dry_run=data.dry_run)

@router.get("/import/template")
def issue_upload_template(db:Annotated[Session,Depends(get_db)],user:Annotated[User,Depends(require_permission("issues.create"))]):
    return Response(content=issue_importer.template_bytes(db,user),
                    media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition":'attachment; filename="Site_Issues_Template.xlsx"'})

@router.get("/export")
def export_issues(db:Annotated[Session,Depends(get_db)],user:Annotated[User,Depends(get_current_user)],site_code:str|None=None):
    """Download the full permitted Site Issues register."""
    _require_portfolio_issue_role(user, site_code=site_code)
    return Response(content=issue_importer.export_bytes(
                        db, user, site_code=site_code),
                    media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition":'attachment; filename="Site_Issues_Register.xlsx"',
                             "Cache-Control":"private, no-store"})

@router.post("/export/selected", dependencies=[Depends(require_csrf)])
def export_selected_issues(
    data: IssueExportSelection,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_current_user)],
):
    """Download exactly the loaded issue rows selected by the register's active filters."""
    if len(data.issue_ids) != len(set(data.issue_ids)):
        raise HTTPException(422, "Duplicate issue IDs are not allowed")
    return Response(content=issue_importer.export_bytes(db, user, issue_ids=data.issue_ids),
                    media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition":'attachment; filename="Site_Issues_Register.xlsx"',
                             "Cache-Control":"private, no-store"})

@router.post("/import",dependencies=[Depends(require_csrf)])
def upload_issues(db:Annotated[Session,Depends(get_db)],user:Annotated[User,Depends(require_permission("issues.create"))],file:UploadFile=File(...),dry_run:bool=True):
    return issue_importer.import_issues(db,user,file.filename or "",file.file.read(issue_importer.MAX_ISSUE_BYTES+1),dry_run=dry_run)

# Every open browser polls /pulse every 30 s, and each SQL statement costs one network round trip to the database
# (about 0.2-0.3 s between Render and Supabase today). The answer for one visibility scope is therefore shared for a
# few seconds and dropped after any write on this worker (main.py); another worker's write shows within the TTL.
PULSE_TTL_SECONDS=10
_pulse_cache:dict[object,tuple[float,dict]]={}

def invalidate_pulse_cache()->None:
    _pulse_cache.clear()

@router.get("/pulse")
def issues_pulse(db:Annotated[Session,Depends(get_db)],user:Annotated[User,Depends(get_current_user)]):
    """Very cheap change detector used by open browsers (one aggregate query, no row data).

    The browser re-fetches its data only when ``count``, ``latest`` or ``tasks`` differ from the last pulse.
    ``tasks`` fingerprints the PM work orders in the same scope (count and last change), so a job created or changed
    by someone else also reaches open browsers; it costs no extra round trip (sub-queries of the same statement).
    O&M Head / Administration need no scope lookup; every other role is resolved to its assigned plants.
    """
    tasks=select(func.count(OMTask.id)).scalar_subquery(),select(func.max(OMTask.updated_at)).scalar_subquery()
    stmt=select(func.count(Issue.id),func.max(Issue.updated_at),*tasks).where(Issue.deleted_at.is_(None))
    if has_portfolio_scope(user):
        key:object="all"
    else:
        plant_scope=user_scoped_plant_ids(db,user)
        if not plant_scope:
            return {"count":0,"latest":None,"tasks":"0|"}
        key=("plants",frozenset(plant_scope))
        tasks=(select(func.count(OMTask.id)).where(OMTask.plant_id.in_(plant_scope)).scalar_subquery(),
               select(func.max(OMTask.updated_at)).where(OMTask.plant_id.in_(plant_scope)).scalar_subquery())
        stmt=select(func.count(Issue.id),func.max(Issue.updated_at),*tasks).where(Issue.deleted_at.is_(None),Issue.plant_id.in_(plant_scope))
    now=time.monotonic()
    hit=_pulse_cache.get(key)
    if hit and now-hit[0]<PULSE_TTL_SECONDS:
        return hit[1]
    count,latest,task_count,task_latest=db.execute(stmt).one()
    out={"count":int(count or 0),"latest":latest.isoformat() if latest else None,
         "tasks":f"{int(task_count or 0)}|{task_latest.isoformat() if task_latest else ''}"}
    if len(_pulse_cache)>500:
        _pulse_cache.clear()
    _pulse_cache[key]=(now,out)
    return out

@router.get("/equipment-summary")
def equipment_summary(db:Annotated[Session,Depends(get_db)],user:Annotated[User,Depends(get_current_user)],vertical:str|None=None):
    """Open tickets per plant for one equipment category, as counts only (one grouped query).

    The Overview's equipment tiles need per-plant counts, not the tickets themselves; reading the ticket
    list for that was ~126 KB on every sign-in.

    ``open`` counts EVERY open ticket in the category. What ``units`` counts depends on the equipment, because the
    two behave differently in the field:

    * **Strings** — a string either produces or it does not; there is no "running with a fault" state for one, so a
      string carrying an open ticket is a string that is not working. Every open String ticket's units count.
    * **Everything else (Inverters)** — an inverter can keep running with a reported fault, so only a ticket recorded
      as a breakdown (``equipment_running IS FALSE``) lowers the running count. A Running or unanswered inverter
      ticket stays open without reducing running units.

    ``breakdown_tickets`` is the same split applied to the ticket count rather than the unit count: for Strings it
    is every open ticket (there is no other kind), and for everything else it is only the tickets recorded as a
    breakdown. The Overview's "Open tickets" figure reads this field, not ``open``, so a dashboard with every
    inverter running reads 0 even while a non-breakdown ticket (documentation, a firmware note, and so on) is open.

    Scope is the caller's: a role without portfolio scope sees only its assigned plants, and a plant with no open
    ticket in this category is simply absent.
    """
    unit_total=func.coalesce(Issue.unit_count,1)
    is_string=(vertical or "").casefold()=="string"
    # CASE, not a WHERE: the open count must still include tickets whose equipment is running.
    units=(func.sum(unit_total) if is_string
           else func.sum(case((Issue.equipment_running.is_(False),unit_total),else_=0)))
    breakdown_tickets=(func.count(Issue.id) if is_string
           else func.sum(case((Issue.equipment_running.is_(False),1),else_=0)))
    stmt=(select(Plant.site_code,func.count(Issue.id),units,breakdown_tickets)
          .join(Plant,Plant.id==Issue.plant_id)
          .where(Issue.deleted_at.is_(None),Issue.status.in_(OPEN_ISSUE_STATUSES))
          .group_by(Plant.site_code))
    if vertical:
        stmt=stmt.where(func.lower(Issue.vertical)==vertical.casefold())
    if not has_portfolio_scope(user):
        plant_scope=user_scoped_plant_ids(db,user)
        if not plant_scope:
            return {"vertical":vertical,"plants":[],"open":0,"units":0,"breakdown_tickets":0,"plants_affected":0}
        stmt=stmt.where(Issue.plant_id.in_(plant_scope))
    rows=[{"site_code":code,"open":int(count or 0),"units":int(unit_total or 0),
           "breakdown_tickets":int(breakdown or 0)}
          for code,count,unit_total,breakdown in db.execute(stmt).all()]
    return {"vertical":vertical,"plants":sorted(rows,key=lambda row:row["site_code"]),
            "open":sum(row["open"] for row in rows),"units":sum(row["units"] for row in rows),
            "breakdown_tickets":sum(row["breakdown_tickets"] for row in rows),
            "plants_affected":len(rows)}

@router.get("/equipment-units")
def issue_equipment_units(
    plant_id: UUID,
    vertical: str,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(require_permission("issues.create"))],
):
    """Return only the selected plant's unit count for the issue Breakdown picker."""
    equipment_type = vertical.strip().casefold()
    if equipment_type not in {"inverter", "string"}:
        raise HTTPException(422, "Choose Inverter or String")
    plant = db.get(Plant, plant_id)
    if plant is None:
        raise HTTPException(404, "Plant not found")
    ensure_plant_scope(db, user, plant_id)
    total = db.scalar(select(PMUnitConfig.total_units).where(
        PMUnitConfig.plant_id == plant_id,
        func.lower(PMUnitConfig.equipment_type) == equipment_type,
    ))
    inferred = False
    if total is None and equipment_type == "string":
        washing = db.get(WashingConfig, plant_id)
        total = washing.tables_per_cycle if washing and washing.tables_per_cycle else db.scalar(
            select(func.count(WashingTable.id)).where(WashingTable.plant_id == plant_id)
        )
        inferred = bool(total)
    return {
        "total_units": int(total or 0),
        "inferred_from_module_cleaning": inferred,
    }

@router.get("",response_model=list[IssueOut])
def list_issues(db:Annotated[Session,Depends(get_db)],user:Annotated[User,Depends(get_current_user)],plant_id:UUID|None=None,status:str|None=None,severity:str|None=None,assignee:str|None=None,vertical:str|None=None,site_code:str|None=None,project_number:str|None=None,occurred_from:datetime|None=None,occurred_to:datetime|None=None,created_from:datetime|None=None,created_to:datetime|None=None,solved_from:datetime|None=None,solved_to:datetime|None=None,q:str|None=None, mine:bool=False,offset:int=0,limit:int=Query(50,le=200),action_summary:bool=False):
    _require_portfolio_issue_role(user, site_code=site_code, plant_id=plant_id)
    plant_scope=user_scoped_plant_ids(db,user)
    severity = normalize_issue_severity(severity)
    rows = IssueRepository(db).list(plant_id=plant_id,status=status,severity=severity,assignee=assignee,vertical=vertical,site_code=site_code,project_number=project_number,occurred_from=occurred_from,occurred_to=occurred_to,created_from=created_from,created_to=created_to,solved_from=solved_from,solved_to=solved_to,q=q,allowed_plant_ids=plant_scope,owner_id=user.id if mine else None,offset=offset,limit=limit,equipment_priority_order=True)
    if not rows:
        return rows
    assigned_ids = {row.assigned_to for row in rows if row.assigned_to}
    assignee_names = dict(db.execute(
        select(User.id, User.display_name).where(User.id.in_(assigned_ids))
    ).all()) if assigned_ids else {}
    items = [IssueOut.model_validate(row) for row in rows]
    for row, item in zip(rows, items):
        if row.assigned_to and assignee_names.get(row.assigned_to):
            item.assignee_text = assignee_names[row.assigned_to]
    if not action_summary:
        return items
    # A single bounded query for the authorized page, not one history query per ticket.
    ranked = select(
        IssueHistory.issue_id, IssueHistory.day_status, IssueHistory.work_date,
        IssueHistory.created_at, IssueHistory.next_expected_on, IssueHistory.actor_name,
        func.substr(IssueHistory.note, 1, 160).label("note"),
        func.substr(IssueHistory.next_step, 1, 160).label("next_step"),
        func.count().over(partition_by=IssueHistory.issue_id).label("action_count"),
        func.row_number().over(partition_by=IssueHistory.issue_id,
            order_by=(IssueHistory.created_at.desc(), IssueHistory.id.desc())).label("rn"),
    ).where(IssueHistory.issue_id.in_([row.id for row in rows]),
            IssueHistory.action == "issue.progress").subquery()
    summaries = {entry.issue_id: entry for entry in db.execute(select(ranked).where(ranked.c.rn == 1))}
    action_notes = {}
    for issue_id, note, step in db.execute(select(IssueHistory.issue_id, IssueHistory.note, IssueHistory.next_step).where(
            IssueHistory.issue_id.in_([row.id for row in rows]), IssueHistory.action == "issue.progress")):
        action_notes.setdefault(issue_id, []).extend([note or "", step or ""])
    result = []
    for row, item in zip(rows, items):
        name = (row.vertical or "").strip().lower()
        item.equipment_rank = next((rank for rank, aliases in EQUIPMENT_PRIORITY.items() if name in aliases), 4)
        entry = summaries.get(row.id)
        item.action_count = int(entry.action_count) if entry else 0
        item.action_search = " ".join(action_notes.get(row.id, []))
        if entry:
            item.latest_action = {"day_status": entry.day_status, "work_date": entry.work_date,
                "at": entry.created_at, "next_expected_on": entry.next_expected_on,
                "actor": entry.actor_name, "note": entry.note, "next_step": entry.next_step}
        result.append(item)
    return result


@router.get("/status-counts")
def issue_status_counts(db:Annotated[Session,Depends(get_db)],user:Annotated[User,Depends(get_current_user)],plant_id:UUID|None=None,site_code:str|None=None,occurred_from:datetime|None=None,occurred_to:datetime|None=None,created_from:datetime|None=None,created_to:datetime|None=None,solved_from:datetime|None=None,solved_to:datetime|None=None,mine:bool=False):
    """Live ticket counts per status for the register's scope (one grouped query, no row data).

    The register's status chips used to count the rows the browser had loaded, which is one
    200-row page at most, so a portfolio holding more issues than that showed a smaller
    "Open + in progress" than the Dashboard's "Open Site Issues" tile. Both now count the
    same rows in the database. Scope is the caller's, exactly as for ``GET /api/issues``.
    """
    _require_portfolio_issue_role(user, site_code=site_code, plant_id=plant_id)
    plant_scope=user_scoped_plant_ids(db,user)
    by_status=IssueRepository(db).status_counts(plant_id=plant_id,site_code=site_code,occurred_from=occurred_from,occurred_to=occurred_to,created_from=created_from,created_to=created_to,solved_from=solved_from,solved_to=solved_to,allowed_plant_ids=plant_scope,owner_id=user.id if mine else None)
    return {"total":sum(by_status.values()),
            "open":sum(count for status,count in by_status.items() if status in OPEN_ISSUE_STATUSES),
            "byStatus":by_status}

@router.get("/by-ticket/{ticket_no}", response_model=IssueOut)
def issue_by_ticket(ticket_no: str, db: Annotated[Session, Depends(get_db)],
                    user: Annotated[User, Depends(get_current_user)]):
    row = IssueRepository(db).by_ticket(ticket_no)
    if row is None:
        raise HTTPException(404, "Issue not found")
    ensure_plant_scope(db, user, row.plant_id)
    return row

@router.get("/deleted", response_model=list[IssueOut])
def list_deleted_issues(db:Annotated[Session,Depends(get_db)],user:Annotated[User,Depends(require_permission("issues.manage"))],limit:int=Query(100,ge=1,le=200)):
    return IssueRepository(db).list(deleted_only=True,limit=limit)

@router.delete("/{issue_id}", dependencies=[Depends(require_csrf)])
def delete_issue(issue_id:UUID, data:IssueDeleteRequest, db:Annotated[Session,Depends(get_db)], user:Annotated[User,Depends(require_permission("issues.manage"))]):
    return IssueService(db).archive(issue_id,data,user)

@router.post("/{issue_id}/deletion-request", dependencies=[Depends(require_csrf)])
def request_issue_deletion(issue_id:UUID, data:IssueDeletionRequestCreate, db:Annotated[Session,Depends(get_db)], user:Annotated[User,Depends(get_current_user)]):
    return IssueService(db).request_deletion(issue_id,data,user)

@router.post("/{issue_id}/deletion-requests/{request_id}/review", dependencies=[Depends(require_csrf)])
def review_issue_deletion(issue_id:UUID, request_id:UUID, data:IssueDeletionReview, db:Annotated[Session,Depends(get_db)], user:Annotated[User,Depends(get_current_user)]):
    return IssueService(db).review_deletion(issue_id,request_id,data,user)

@router.post("/{issue_id}/restore", response_model=IssueOut, dependencies=[Depends(require_csrf)])
def restore_issue(issue_id:UUID, data:IssueRestoreRequest, db:Annotated[Session,Depends(get_db)], user:Annotated[User,Depends(require_permission("issues.manage"))]):
    return IssueService(db).restore(issue_id,data,user)

@router.get("/{issue_id}/activity")
def get_issue_activity(issue_id:UUID,db:Annotated[Session,Depends(get_db)],user:Annotated[User,Depends(get_current_user)],include_days:bool=False):
    issue=IssueRepository(db).by_id(issue_id)
    if not issue:
        raise HTTPException(404,"Issue not found")
    _require_issue_action_scope(db,user,issue_id)
    rows=list(db.scalars(select(IssueHistory).where(IssueHistory.issue_id==issue_id).order_by(IssueHistory.created_at,IssueHistory.id)))
    entries=[{
        "id":str(row.id),"action":row.action,"note":row.note,
        "status_from":row.status_from,"status_to":row.status_to,
        "metadata":row.metadata_json or {},"actor":row.actor_name or "System",
        "at":row.created_at.isoformat() if row.created_at else None,
        "work_date":row.work_date.isoformat() if row.work_date else None,
        "day_status":row.day_status,"next_step":row.next_step,
        "next_expected_on":row.next_expected_on.isoformat() if row.next_expected_on else None,
        "review_state":row.review_state,"reviewed_by":str(row.reviewed_by) if row.reviewed_by else None,
        "reviewed_by_name":row.reviewed_by_name,
        "reviewed_at":row.reviewed_at.isoformat() if row.reviewed_at else None,
        "review_note":row.review_note,
        "review_on_behalf_of":str(row.review_on_behalf_of) if row.review_on_behalf_of else None,
        "date":(row.work_date or (row.created_at.replace(tzinfo=timezone.utc) if row.created_at and row.created_at.tzinfo is None else row.created_at).astimezone(PLANT_TIMEZONE).date()).isoformat() if row.work_date or row.created_at else None,
    } for row in rows]
    if not include_days:
        return entries

    created_at=issue.created_at
    if created_at.tzinfo is None:
        created_at=created_at.replace(tzinfo=timezone.utc)
    first_day=created_at.astimezone(PLANT_TIMEZONE).date()
    today=datetime.now(timezone.utc).astimezone(PLANT_TIMEZONE).date()
    last_day=issue.closed_on if issue.status=="Closed" and issue.closed_on else today
    if last_day<first_day:
        last_day=first_day
    grouped:dict[date,list[dict]]={}
    for entry in entries:
        entry_date=date.fromisoformat(entry["date"]) if entry["date"] else first_day
        grouped.setdefault(entry_date,[]).append(entry)
    days=[]
    round_no=1
    current=first_day
    while current<=last_day:
        day_entries=grouped.get(current,[])
        if any(entry["action"]=="issue.reopened" for entry in day_entries):
            round_no+=1
        work_entries=[entry for entry in day_entries if entry["action"]=="issue.progress"]
        hours=sum(float((entry["metadata"] or {}).get("hours",0) or 0) for entry in work_entries)
        statuses=[entry.get("day_status") or "Worked" for entry in work_entries]
        if not day_entries:
            summary="no update"
        elif "Worked" in statuses:
            summary=f"Worked · {hours:g} hrs" if hours else "Worked"
        elif statuses:
            summary=statuses[-1]
        else:
            summary=f"{len(day_entries)} update(s)"
        days.append({
            "date":current.isoformat(),"day_no":(current-first_day).days+1,
            "round_no":round_no,"summary":summary,"hours":round(hours,2),
            "day_status":statuses[-1] if statuses else None,"entries":day_entries,
        })
        current+=timedelta(days=1)
    return {"activity":entries,"days":days}

@router.post("/{issue_id}/comments",dependencies=[Depends(require_csrf)])
def create_issue_comment(issue_id:UUID,data:IssueCommentCreate,db:Annotated[Session,Depends(get_db)],user:Annotated[User,Depends(require_permission("issues.view"))]):
    row=IssueRepository(db).by_id(issue_id)
    if not row: raise HTTPException(404,"Issue not found")
    _require_issue_action_scope(db,user,issue_id)
    if row.status=="Closed":
        # The O&M Head closing a ticket ends its conversation; the full history stays on the ticket.
        raise HTTPException(409,"This ticket is closed. Reopen it to continue the conversation")
    evidence_ids={
        str(entry.get("id"))
        for entry in (row.legacy_payload or {}).get("evidence",[])
        if isinstance(entry,dict)
    }
    if any(evidence_id not in evidence_ids for evidence_id in data.evidence_ids):
        raise HTTPException(422,"Comment photos must be uploaded to this issue first")
    comment=data.message.strip()
    if not comment and not data.evidence_ids:
        raise HTTPException(422,"Add a message or attach a photo")
    # An update from someone who cannot work the ticket -- a Site Engineer reporting from site --
    # is recorded straight away and is never hidden, but is marked Pending so the Assignee and the
    # O&M Head can see what still needs their acknowledgement. Their own updates need none.
    needs_review="issues.progress" not in ROLE_PERMISSIONS.get(user.role,set())
    entry=IssueHistory(
        issue_id=row.id,action="issue.message",note=comment or "Shared photo update",
        actor_id=user.id,actor_name=user.display_name,
        review_state="Pending" if needs_review else None,
        metadata_json={"evidence_ids":data.evidence_ids,"intent":data.intent,"role":user.role},
    )
    db.add(entry)
    row.updated_at=datetime.now(timezone.utc)
    db.flush()
    from app.notifications.service import notify_issue_assignee_and_heads
    notify_issue_assignee_and_heads(
        db,plant_id=row.plant_id,assigned_to=row.assigned_to,
        event_type="issue_message",title=f"Ticket update — {row.ticket_no}",
        message=comment[:240] or "A photo update was added to the ticket.",
        target_id=row.ticket_no,include_heads=True,
        dedupe_key=f"issue-message:{entry.id}",
        additional_user_ids=[row.created_by] if row.created_by and row.created_by!=user.id else [],
    )
    db.commit()
    db.refresh(entry)
    return {
        "id":str(entry.id),"action":entry.action,"note":entry.note,
        "status_from":None,"status_to":None,"metadata":entry.metadata_json,
        "actor":entry.actor_name,"at":entry.created_at.isoformat() if entry.created_at else None,
    }

@router.post("/{issue_id}/comments/{entry_id}/review",dependencies=[Depends(require_csrf)])
def review_issue_comment(issue_id:UUID,entry_id:UUID,data:IssueCommentReview,db:Annotated[Session,Depends(get_db)],user:Annotated[User,Depends(require_permission("issues.progress"))]):
    """Acknowledge a reported update, and tell its author what to do next.

    Only the people who may work the ticket can acknowledge, and only within their plant scope.
    The update itself is not altered: acknowledging is a receipt on the existing history row, so
    nothing a site engineer recorded can be edited or removed by this.
    """
    row=IssueRepository(db).by_id(issue_id)
    if not row: raise HTTPException(404,"Issue not found")
    _require_issue_action_scope(db,user,issue_id)
    entry=db.get(IssueHistory,entry_id)
    if not entry or entry.issue_id!=row.id or entry.action!="issue.message":
        raise HTTPException(404,"Update not found")
    if entry.review_state!="Pending":
        raise HTTPException(409,"This update has already been acknowledged")
    entry.review_state="Acknowledged"
    entry.reviewed_by=user.id
    entry.reviewed_by_name=user.display_name
    entry.reviewed_at=datetime.now(timezone.utc)
    next_step=(data.next_step or "").strip()
    if next_step: entry.next_step=next_step
    row.updated_at=datetime.now(timezone.utc)
    db.flush()
    # The person who reported it hears back -- that it was seen, and the next step where one was
    # given. Nobody else is notified: the Assignee and the heads were told when it was posted.
    if entry.actor_id and entry.actor_id!=user.id:
        from app.notifications.service import notify_issue_assignee_and_heads
        notify_issue_assignee_and_heads(
            db,plant_id=row.plant_id,assigned_to=None,
            event_type="issue_message",title=f"Update acknowledged — {row.ticket_no}",
            message=next_step[:240] or f"{user.display_name} acknowledged your update.",
            target_id=row.ticket_no,include_heads=False,
            dedupe_key=f"issue-message-review:{entry.id}",
            additional_user_ids=[entry.actor_id],
        )
    db.commit()
    return {"id":str(entry.id),"review_state":entry.review_state,
            "reviewed_by_name":entry.reviewed_by_name,
            "reviewed_at":entry.reviewed_at.isoformat() if entry.reviewed_at else None,
            "next_step":entry.next_step}


@router.post("/{issue_id}/evidence",dependencies=[Depends(require_csrf)])
def upload_issue_evidence(issue_id:UUID,db:Annotated[Session,Depends(get_db)],user:Annotated[User,Depends(require_permission("issues.create"))],files:list[UploadFile]=File(...)):
    row=IssueRepository(db).by_id(issue_id)
    if not row: raise HTTPException(404,"Issue not found")
    _require_issue_action_scope(db,user,issue_id)
    if not files: raise HTTPException(422,"Choose at least one photo")
    if len(files) < 2:
        raise HTTPException(422,"Attach at least 2 photos when submitting issue photo evidence")
    existing=[dict(entry) for entry in (row.legacy_payload or {}).get("evidence",[]) if isinstance(entry,dict)]
    if len(existing)+len(files)>10: raise HTTPException(422,"An issue can have no more than 10 evidence photos")
    max_bytes=get_settings().max_upload_mb*1024*1024
    accepted={"image/jpeg":"jpg","image/png":"png","image/webp":"webp"}
    prepared=[]
    for file in files:
        content_type=(file.content_type or "").lower()
        if content_type not in accepted: raise HTTPException(415,"Only JPEG, PNG and WebP photos are supported")
        data=file.file.read(max_bytes+1)
        if len(data)>max_bytes: raise HTTPException(413,f"Each photo must be no larger than {get_settings().max_upload_mb} MB")
        if len(data)<32: raise HTTPException(422,"A selected photo is empty or invalid")
        if not header_matches(content_type, data[:12]):
            raise HTTPException(415, "The selected file content does not match its image type")
        prepared.append((file,data,content_type))
    # Checks are done: hand the pooled connection back before the re-encode and the Storage
    # uploads, which are both slow on a field connection. Holding it here is what makes the
    # portal feel hung for other users.
    release_connection(db)
    storage=SupabaseStorage()
    uploaded=[]
    try:
        for file,raw_data,raw_content_type in prepared:
            # Re-encoded the same way as every other evidence photo in the app (WebP, EXIF/GPS
            # stripped, brought under the storage byte budget) -- this was the one upload left
            # storing the original bytes byte-for-byte, so the biggest camera photos of a
            # ticket's close-out were also the ones never getting the saving the rest of the
            # app already has.
            photo=optimize_photo(raw_data,raw_content_type,_photo_settings("issue"))
            data,content_type,ext=photo.data,photo.content_type,"webp"
            evidence_id="ISSUEEV-"+uuid.uuid4().hex[:12].upper()
            path=f"issues/{row.id}/{uuid.uuid4().hex}.{ext}"
            storage.upload(path,data,content_type)
            uploaded.append({
                "id":evidence_id,"at":datetime.now(timezone.utc).isoformat(),"by":user.display_name,
                "name":file.filename or f"photo.{ext}","size":len(data),"content_type":content_type,
                "storage_path":path,"url":f"/api/issues/{row.id}/evidence/{evidence_id}",
            })
        row.legacy_payload={**(row.legacy_payload or {}),"evidence":existing+uploaded}
        linked_count = db.scalar(select(func.count(SitePhoto.id)).where(
            SitePhoto.link_type == "issue", SitePhoto.link_id == row.ticket_no
        )) or 0
        row.photo_count=int(linked_count)+len(existing)+len(uploaded)
        row.updated_at=datetime.now(timezone.utc)
        db.add(IssueHistory(issue_id=row.id,action="issue.evidence_uploaded",note=f"Uploaded {len(uploaded)} evidence photo(s)",actor_id=user.id,actor_name=user.display_name,metadata_json={"evidence_ids":[entry["id"] for entry in uploaded]}))
        db.commit()
        return uploaded
    except Exception:
        db.rollback()
        storage.remove([entry["storage_path"] for entry in uploaded])
        raise

@router.get("/{issue_id}/evidence/{evidence_id}")
def get_issue_evidence(issue_id:UUID,evidence_id:str,db:Annotated[Session,Depends(get_db)],user:Annotated[User,Depends(get_current_user)]):
    row=IssueRepository(db).by_id(issue_id)
    if not row: raise HTTPException(404,"Issue not found")
    _require_issue_action_scope(db,user,issue_id)
    entry=next((item for item in (row.legacy_payload or {}).get("evidence",[]) if item.get("id")==evidence_id),None)
    if not entry or not entry.get("storage_path"): raise HTTPException(404,"Issue photo evidence not found")
    release_connection(db)  # the Storage download can be slow; do not hold a pooled connection through it
    data,content_type=SupabaseStorage().download(str(entry["storage_path"]))
    return Response(content=data,media_type=content_type,headers={"Cache-Control":"private, max-age=60"})

@router.post("",response_model=IssueOut,status_code=201,dependencies=[Depends(require_csrf)])
def create_issue(data:IssueCreate,db:Annotated[Session,Depends(get_db)],user:Annotated[User,Depends(require_permission("issues.create"))]):
    plant_id = data.plant_id
    if plant_id is None and not is_head(user):
        allowed = user_scoped_plant_ids(db, user) or set()
        if len(allowed) == 1:
            plant_id = next(iter(allowed))
        else:
            raise HTTPException(422, "A plant is required for scoped issue creation")
    if plant_id:
        ensure_plant_scope(db,user,plant_id)
    # The Assignee is validated (and, for the O&M Head, given the plant scope) inside IssueService.create.
    if plant_id != data.plant_id:
        data = data.model_copy(update={"plant_id": plant_id})
    return IssueService(db).create(data,user)

@router.patch("/{issue_id}",response_model=IssueOut,dependencies=[Depends(require_csrf)])
def update_issue(issue_id:UUID,data:IssueUpdate,db:Annotated[Session,Depends(get_db)],user:Annotated[User,Depends(get_current_user)]):
    """Correct a ticket's details and dates: the O&M Head on any ticket, an Assignee on an open ticket assigned to them."""
    if user.role!="O&M Head":
        if user.role!="Assignee":
            raise HTTPException(403,"Only the O&M Head or the ticket's Assignee can edit a ticket")
        # The service authorizes against the locked row, avoiding a stale ownership check.
    return IssueService(db).update(issue_id,data,user)

@router.patch("/{issue_id}/dates",response_model=IssueOut,dependencies=[Depends(require_csrf)])
def change_issue_dates(issue_id:UUID,data:IssueDatesUpdate,db:Annotated[Session,Depends(get_db)],user:Annotated[User,Depends(get_current_user)]):
    """Start date + deadline of a ticket: O&M Head, or the Assignee the ticket is assigned to. Never a Site Engineer."""
    _require_issue_workflow_role(user)
    _require_issue_workflow_scope(db,user,issue_id)
    return IssueService(db).change_dates(issue_id,data,user)

@router.post("/{issue_id}/reset",response_model=IssueOut,dependencies=[Depends(require_csrf)])
def reset_issue(issue_id:UUID,db:Annotated[Session,Depends(get_db)],user:Annotated[User,Depends(require_permission("issues.manage"))]):
    _require_issue_action_scope(db,user,issue_id)
    return IssueService(db).reset(issue_id,user)

@router.post("/bulk-assign",dependencies=[Depends(require_csrf)])
def bulk_assign_issues(data:BulkAssignRequest,db:Annotated[Session,Depends(get_db)],user:Annotated[User,Depends(require_permission("issues.manage"))]):
    """Assign up to 500 tickets to one Assignee in one transaction (O&M Head only)."""
    result=IssueService(db).bulk_assign(data,user)
    return {"assigned":[IssueOut.model_validate(row).model_dump(mode="json") for row in result["assigned"]],
            "skipped":result["skipped"],"assignee":result["assignee"]}

@router.post("/{issue_id}/assign",response_model=IssueOut,dependencies=[Depends(require_csrf)])
def assign_issue(issue_id:UUID,data:AssignmentRequest,db:Annotated[Session,Depends(get_db)],user:Annotated[User,Depends(require_permission("issues.manage"))]): return IssueService(db).assign(issue_id,data,user,False)

@router.post("/{issue_id}/reassign",response_model=IssueOut,dependencies=[Depends(require_csrf)])
def reassign_issue(issue_id:UUID,data:AssignmentRequest,db:Annotated[Session,Depends(get_db)],user:Annotated[User,Depends(require_permission("issues.manage"))]): return IssueService(db).assign(issue_id,data,user,True)

def _require_issue_action_scope(db:Session,user:User,issue_id:UUID):
    row=IssueRepository(db).by_id(issue_id)
    if not row: return
    if user.role=="O&M Head": return
    ensure_plant_scope(db,user,row.plant_id)

def _require_issue_workflow_role(user:User):
    if user.role not in {"O&M Head","Assignee"}:
        raise HTTPException(403,"Only an Assignee or O&M Head can advance the issue workflow")

def _require_issue_workflow_scope(db:Session,user:User,issue_id:UUID):
    row=IssueRepository(db).by_id(issue_id,for_update=True)
    if not row:
        raise HTTPException(404,"Issue not found")
    _require_issue_action_scope(db,user,issue_id)
    if user.role=="Assignee":
        if row.assigned_to is not None and row.assigned_to!=user.id:
            raise HTTPException(403,"Only the assigned Assignee can advance this ticket")
        if row.assigned_to is None:
            # Older tickets were assigned by name only. Accept the person whose name it is and link the ticket to them.
            if not row.assignee_text:
                raise HTTPException(403,"This ticket has not been assigned yet. Ask the O&M Head to assign it first")
            if not text_is_current_user(row.assignee_text,user):
                raise HTTPException(403,"Only the assigned Assignee can advance this ticket")
            row.assigned_to=user.id
    return row


@router.post("/{issue_id}/status",response_model=IssueOut,dependencies=[Depends(require_csrf)])
def transition_issue_status(issue_id:UUID, data:IssueStatusRequest, db:Annotated[Session,Depends(get_db)], user:Annotated[User,Depends(get_current_user)]):
    _require_issue_workflow_role(user)
    status = data.status.strip()
    if status=="Pending Parts/Vendor":
        status="Pending Vendor"
    allowed_statuses = {"Open","Assigned","Acknowledged","In Progress","Pending Vendor","Pending Parts/Vendor","Closed"}
    if status not in allowed_statuses:
        raise HTTPException(422, "Unsupported issue status")
    _require_issue_workflow_scope(db,user,issue_id)
    return IssueService(db).transition(issue_id,status,user,note=(data.note or "").strip() or None)

@router.post("/{issue_id}/step-back",response_model=IssueOut,dependencies=[Depends(require_csrf)])
def step_back_issue(issue_id:UUID,data:StepBackRequest,db:Annotated[Session,Depends(get_db)],user:Annotated[User,Depends(require_permission("issues.progress"))]):
    """Move a ticket back one stage: the O&M Head on any ticket, an Assignee on their own ticket."""
    _require_issue_workflow_role(user)
    _require_issue_workflow_scope(db,user,issue_id)
    return IssueService(db).step_back(issue_id,data,user)

@router.post("/{issue_id}/reopen",response_model=IssueOut,dependencies=[Depends(require_csrf)])
def reopen_issue(issue_id:UUID,db:Annotated[Session,Depends(get_db)],user:Annotated[User,Depends(require_permission("issues.manage"))],data:ReopenRequest|None=None):
    return IssueService(db).reopen(issue_id,(data.model_dump() if data else {}),user)

@router.post("/{issue_id}/acknowledge",response_model=IssueOut,dependencies=[Depends(require_csrf)])
def acknowledge_issue(issue_id:UUID,db:Annotated[Session,Depends(get_db)],user:Annotated[User,Depends(require_permission("issues.progress"))]):
    _require_issue_workflow_role(user)
    _require_issue_workflow_scope(db,user,issue_id); return IssueService(db).transition(issue_id,"Acknowledged",user)

@router.post("/{issue_id}/start",response_model=IssueOut,dependencies=[Depends(require_csrf)])
def start_issue(issue_id:UUID,db:Annotated[Session,Depends(get_db)],user:Annotated[User,Depends(require_permission("issues.progress"))]):
    _require_issue_workflow_role(user)
    _require_issue_workflow_scope(db,user,issue_id); return IssueService(db).transition(issue_id,"In Progress",user)

@router.post("/{issue_id}/progress",response_model=IssueOut,dependencies=[Depends(require_csrf)])
def add_progress(issue_id:UUID,data:ProgressRequest,db:Annotated[Session,Depends(get_db)],user:Annotated[User,Depends(require_permission("issues.progress"))]):
    _require_issue_workflow_role(user)
    _require_issue_workflow_scope(db,user,issue_id); return IssueService(db).progress(issue_id,data,user)

def _require_issue_step_editor(db:Session,user:User,issue_id:UUID):
    if user.role not in {"O&M Head","Assignee"}:
        raise HTTPException(403,"Only the assigned Assignee or O&M Head can edit work steps")
    _require_issue_workflow_scope(db,user,issue_id)

@router.get("/{issue_id}/steps")
def list_issue_steps(issue_id:UUID,db:Annotated[Session,Depends(get_db)],user:Annotated[User,Depends(require_permission("issues.view"))]):
    if not IssueRepository(db).by_id(issue_id):
        raise HTTPException(404,"Issue not found")
    _require_issue_action_scope(db,user,issue_id)
    return IssueService(db).list_steps(issue_id)

@router.post("/{issue_id}/steps",dependencies=[Depends(require_csrf)])
def add_issue_step(issue_id:UUID,data:IssueStepCreate,db:Annotated[Session,Depends(get_db)],user:Annotated[User,Depends(get_current_user)]):
    _require_issue_step_editor(db,user,issue_id)
    return IssueService(db).add_step(issue_id,data.title,data.position,user)

@router.patch("/{issue_id}/steps/{step_id}",dependencies=[Depends(require_csrf)])
def update_issue_step(issue_id:UUID,step_id:UUID,data:IssueStepUpdate,db:Annotated[Session,Depends(get_db)],user:Annotated[User,Depends(get_current_user)]):
    _require_issue_step_editor(db,user,issue_id)
    return IssueService(db).update_step(issue_id,step_id,data,user)

@router.delete("/{issue_id}/steps/{step_id}",dependencies=[Depends(require_csrf)])
def remove_issue_step(issue_id:UUID,step_id:UUID,db:Annotated[Session,Depends(get_db)],user:Annotated[User,Depends(get_current_user)]):
    _require_issue_step_editor(db,user,issue_id)
    IssueService(db).remove_step(issue_id,step_id,user)
    return {"removed":True}

@router.post("/{issue_id}/etc",response_model=IssueOut,dependencies=[Depends(require_csrf)])
def change_issue_etc(issue_id:UUID,data:IssueETCUpdate,db:Annotated[Session,Depends(get_db)],user:Annotated[User,Depends(get_current_user)]):
    _require_issue_workflow_role(user)
    _require_issue_workflow_scope(db,user,issue_id)
    return IssueService(db).change_etc(issue_id,data,user)

@router.post("/{issue_id}/resolve",response_model=IssueOut,dependencies=[Depends(require_csrf)])
def resolve_issue(issue_id:UUID,data:ResolveRequest,db:Annotated[Session,Depends(get_db)],user:Annotated[User,Depends(require_permission("issues.resolve"))]):
    _require_issue_workflow_role(user)
    _require_issue_workflow_scope(db,user,issue_id); return IssueService(db).transition(issue_id,"Resolved",user,resolve=data)

@router.post("/{issue_id}/close",response_model=IssueOut,dependencies=[Depends(require_csrf)])
def close_issue(issue_id:UUID,data:CloseRequest,db:Annotated[Session,Depends(get_db)],user:Annotated[User,Depends(get_current_user)]):
    """Close a ticket: the O&M Head on any ticket, an Assignee on a ticket assigned to them. Both are logged."""
    if user.role!="O&M Head":
        if user.role!="Assignee":
            raise HTTPException(403,"Only the O&M Head or the ticket's Assignee can close a ticket")
        _require_issue_workflow_scope(db,user,issue_id)
    return IssueService(db).close(issue_id,data,user)