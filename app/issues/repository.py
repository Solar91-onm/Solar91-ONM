from __future__ import annotations

from sqlalchemy import String, case, cast, func, or_, select
from sqlalchemy.orm import Session

from app.core.models import Issue, Plant, User
from app.issues.schemas import SEVERITY_STORED_AS
from app.plants.codes import normalize_site_code

OPEN_ISSUE_STATUSES = (
    "Open", "Assigned", "Acknowledged", "In Progress", "Pending Vendor",
    "Pending Parts/Vendor", "Pending Closure",
)


# Presentation-only triage. No SLA, severity or assignment mutation.
def triage_rank():
    equipment = func.lower(func.trim(func.coalesce(Issue.vertical, "")))
    return case(
        (or_(func.lower(func.trim(Issue.severity)).in_(("critical", "high")),
             equipment.in_(("grid side tripping and voltage issue", "grid", "gss", "gss visit", "transmission line", "vcb", "idt transformer", "transformer", "ht panel", "switchyard"))), 1),
        (or_(equipment.in_(("inverter", "accb", "accb panel", "acdb", "aux tx", "aux. tx", "aux transformer", "aux. transformer", "auxiliary transformer", "auxiliary tx", "aux. transformer + acdb")), equipment.like("4 pole%")), 2),
        (equipment.in_(("solar pv module", "solar pv modules", "pv module", "pv modules", "module", "modules", "string", "strings", "la", "lightning arrester", "earth pit", "earthing", "dcdb", "scb", "mms", "mms and modules tightness")), 3),
        (equipment.in_(("module cleaning", "modules cleaning", "module washing", "washing", "water pipeline", "water pipe line", "water pump", "vegetation")), 4),
        else_=5,
    )


class IssueRepository:
    def __init__(self, db: Session):
        self.db = db

    def list(
        self, *, plant_id=None, status=None, severity=None, assignee=None, vertical=None,
        site_code=None, project_number=None, occurred_from=None, occurred_to=None,
        q=None, allowed_plant_ids=None, assigned_user: User | None = None, owner_id=None, offset=0, limit=50, include_deleted=False, deleted_only=False, triage_order=False, triage_priority=None,
    ):
        stmt = select(Issue)
        if deleted_only:
            stmt = stmt.where(Issue.deleted_at.is_not(None))
        elif not include_deleted:
            stmt = stmt.where(Issue.deleted_at.is_(None))
        if site_code or project_number:
            stmt = stmt.join(Plant, Plant.id == Issue.plant_id, isouter=True)
        if allowed_plant_ids is not None:
            if not allowed_plant_ids:
                return []
            stmt = stmt.where(Issue.plant_id.in_(allowed_plant_ids))
        if assigned_user is not None:
            identities = [assigned_user.display_name]
            if assigned_user.email:
                identities.append(assigned_user.email)
            text_conditions = [func.lower(func.coalesce(Issue.assignee_text, "")).like(f"%{x.lower()}%") for x in identities if x]
            stmt = stmt.where(or_(Issue.assigned_to == assigned_user.id, *text_conditions))
        if owner_id is not None: stmt = stmt.where(Issue.assigned_to == owner_id)
        if plant_id: stmt = stmt.where(Issue.plant_id == plant_id)
        if status == "open":
            stmt = stmt.where(Issue.status.in_(OPEN_ISSUE_STATUSES))
        elif status:
            stmt = stmt.where(Issue.status == status)
        if severity: stmt = stmt.where(Issue.severity.in_(SEVERITY_STORED_AS.get(severity, (severity,))))
        if assignee: stmt = stmt.where(Issue.assignee_text == assignee)
        if vertical: stmt = stmt.where(Issue.vertical == vertical)
        if site_code:
            stmt = stmt.where(Plant.site_code == normalize_site_code(site_code))
        if project_number:
            # Project number is retained in legacy_payload across older migrations.
            # Casting JSON to text keeps the filter portable across PostgreSQL and SQLite.
            needle = f"%{project_number.lower()}%"
            stmt = stmt.where(or_(cast(Issue.legacy_payload, String).ilike(needle), cast(Plant.custom_fields, String).ilike(needle), cast(Plant.legacy_payload, String).ilike(needle)))
        if occurred_from: stmt = stmt.where(Issue.occurred_at >= occurred_from)
        if occurred_to: stmt = stmt.where(Issue.occurred_at <= occurred_to)
        if q:
            like = f"%{q.lower()}%"
            stmt = stmt.where(or_(func.lower(Issue.ticket_no).like(like), func.lower(Issue.description).like(like), func.lower(func.coalesce(Issue.vertical, " ")).like(like)))
        # id breaks ties so offset paging ("Load more") never repeats or skips issues created in the same instant.
        if triage_priority is not None:
            stmt = stmt.where(triage_rank() == triage_priority)
        ordering = [triage_rank()] if triage_order else []
        return list(self.db.scalars(stmt.order_by(*ordering, Issue.created_at.desc(), Issue.id.desc()).offset(offset).limit(limit)))

    def status_counts(
        self, *, plant_id=None, site_code=None, occurred_from=None, occurred_to=None,
        allowed_plant_ids=None, owner_id=None,
    ) -> dict[str, int]:
        """Live tickets per status for one scope, as a single grouped query.

        ``list`` is paged, so counting the rows a browser happens to hold under-reports every
        total once a scope has more issues than one page. The register's status chips read
        these counts instead, which is what makes them agree with the Dashboard's
        "Open Site Issues" tile — both count rows in the database, not rows on screen.

        Only the filters the register sends to the server are honoured here. Search, equipment
        and column filters are applied in the browser and are deliberately not counted.
        """
        stmt = select(Issue.status, func.count()).where(Issue.deleted_at.is_(None))
        if allowed_plant_ids is not None:
            if not allowed_plant_ids:
                return {}
            stmt = stmt.where(Issue.plant_id.in_(allowed_plant_ids))
        if site_code:
            stmt = stmt.join(Plant, Plant.id == Issue.plant_id, isouter=True)
            stmt = stmt.where(Plant.site_code == normalize_site_code(site_code))
        if owner_id is not None:
            stmt = stmt.where(Issue.assigned_to == owner_id)
        if plant_id:
            stmt = stmt.where(Issue.plant_id == plant_id)
        if occurred_from:
            stmt = stmt.where(Issue.occurred_at >= occurred_from)
        if occurred_to:
            stmt = stmt.where(Issue.occurred_at <= occurred_to)
        return {
            str(status): int(count or 0)
            for status, count in self.db.execute(stmt.group_by(Issue.status)).all()
        }

    def by_id(self, issue_id, *, include_deleted=False, for_update=False):
        if for_update:
            # Flush authorization-side changes in this request before refreshing the locked row.
            self.db.flush()
            stmt = (
                select(Issue)
                .where(Issue.id == issue_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            row = self.db.scalar(stmt)
        else:
            row=self.db.get(Issue, issue_id)
        return row if row and (include_deleted or row.deleted_at is None) else None
    def by_ticket(self, ticket_no, *, include_deleted=False):
        stmt=select(Issue).where(Issue.ticket_no == ticket_no)
        if not include_deleted: stmt=stmt.where(Issue.deleted_at.is_(None))
        return self.db.scalar(stmt)
    def add(self, row): self.db.add(row); self.db.commit(); self.db.refresh(row); return row
    def save(self, row): self.db.add(row); self.db.commit(); self.db.refresh(row); return row
