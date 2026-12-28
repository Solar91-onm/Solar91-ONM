from __future__ import annotations

from datetime import timezone

from sqlalchemy import String, case, cast, func, or_, select
from sqlalchemy.orm import Session

from app.core.models import Issue, IssueHistory, Plant, User
from app.issues.schemas import SEVERITY_STORED_AS
from app.plants.codes import normalize_site_code

OPEN_ISSUE_STATUSES = (
    "Open", "Assigned", "Acknowledged", "In Progress", "Pending Vendor",
    "Pending Parts/Vendor", "Pending Closure",
)

# What the Dashboard's "Closed Today" figure treats as a closing transition. Kept identical to
# app/portal/service.py :: solved_issue_ids on purpose -- the tile's number and the list its link
# opens are the same question asked twice, and they must not drift apart.
SOLVED_TRANSITION_STATUSES = ("Resolved", "Solved", "Closed")


def _as_utc(value):
    """An aware datetime as UTC; naive values and None pass through unchanged.

    The Dashboard's day links send business-day (IST) bounds. Postgres compares instants, but
    SQLite drops the offset and compares wall-clock text, so the same query would answer for a
    window 5h30 away. Normalising here makes both engines answer the same question.
    """
    if value is None or getattr(value, "tzinfo", None) is None:
        return value
    return value.astimezone(timezone.utc)


# Internal ordering only: these ranks are not ticket severity, status or labels.
# Match stored equipment names and historical aliases, independent of case.
EQUIPMENT_PRIORITY = {
    1: ("inverter", "inverters", "inv", "string", "strings", "solar pv modules",
        "solar pv module", "pv module", "pv modules", "solar module", "module", "modules",
        "grid side tripping and voltage issue", "grid", "gss", "gss visit", "gss / switchyard",
        "switchyard", "switchyard - plant side", "transmission line", "tx line", "transmission",
        "idt", "idt transformer", "transformer", "inverter duty transformer", "vcb", "vcb panel",
        "vcb-kiosk", "vcb - gss side", "ht panel", "accb", "accb panel", "acdb", "acdb panel",
        "dcdb", "scb", "mccb", "4 pole", "four pole", "four pole equipment", "4 pole - gss side"),
    2: ("aux. transformer", "aux transformer", "auxiliary transformer", "aux. transformer + acdb",
        "auxiliary tx", "aux tx", "aux. tx", "earthing", "earthing system", "earth pit", "earth pits",
        "la", "lightning arrester", "water pipe line", "water pipeline", "water pump",
        "water pipeline and motor", "water pipe line and motor", "water system", "motor", "vegetation",
        "oltc(rtcc)"),
    3: ("communication", "communication system", "scada", "rms", "com100", "wms", "weather station",
        "weather monitoring system", "weather station & ups", "modules cleaning", "module cleaning",
        "module washing", "module cleaning / washing", "washing", "cleaning", "robot"),
    4: ("cctv", "street light", "streetlight", "street lights", "streetlights", "boundary wall",
        "bike", "miscellaneous", "misc", "other", "others", "abt meters", "ups", "pv area"),
    5: ("mms", "mms and modules tightness", "module mounting structure", "module mounting structure (mms)",
        "structure", "4 pole structure", "module tightness", "modules tightness", "piling and foundation",
        "foundation", "civil work", "civil works", "erection", "erection issue", "erection issues", "installation"),
}


def equipment_priority_rank():
    equipment = func.lower(func.trim(func.coalesce(Issue.vertical, "")))
    # Unknown/custom categories are ordinary non-generation equipment until mapped.
    return case(*((equipment.in_(names), rank) for rank, names in EQUIPMENT_PRIORITY.items()), else_=4)


def critical_first_rank():
    """0 for Critical (and its legacy spelling High), 1 for everything else. Medium and Low are
    deliberately not ranked against each other: they keep the equipment priority order."""
    return case((Issue.severity.in_(SEVERITY_STORED_AS["Critical"]), 0), else_=1)


class IssueRepository:
    def __init__(self, db: Session):
        self.db = db

    def list(
        self, *, plant_id=None, status=None, severity=None, assignee=None, vertical=None,
        site_code=None, project_number=None, occurred_from=None, occurred_to=None,
        created_from=None, created_to=None, solved_from=None, solved_to=None,
        q=None, allowed_plant_ids=None, assigned_user: User | None = None, owner_id=None, offset=0, limit=50, include_deleted=False, deleted_only=False, equipment_priority_order=False,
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
        elif status == "closed":
            stmt = stmt.where(Issue.status.in_(("Resolved", "Closed")))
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
        # created_* is NOT occurred_*. When an issue happened and when it was entered are
        # different days often enough to matter: the Dashboard's "Raised Today" counts
        # Issue.created_at (app/portal/service.py :: raised_today), so a link from that figure
        # has to filter on the same column or the list contradicts the number clicked.
        if created_from: stmt = stmt.where(Issue.created_at >= _as_utc(created_from))
        if created_to: stmt = stmt.where(Issue.created_at < _as_utc(created_to))
        # "Closed Today" is a status *transition*, not a column. An issue resolved today may have
        # been reopened since, so Issue.status and Issue.closed_on both fail to find it; the
        # Dashboard counts distinct IssueHistory rows whose status_to became a closed state
        # inside the window, and this matches that exactly, EXISTS rather than a join so a
        # ticket closed twice in one day is still one row.
        if solved_from or solved_to:
            history = select(IssueHistory.id).where(
                IssueHistory.issue_id == Issue.id,
                IssueHistory.status_to.in_(SOLVED_TRANSITION_STATUSES),
            )
            if solved_from: history = history.where(IssueHistory.created_at >= _as_utc(solved_from))
            if solved_to: history = history.where(IssueHistory.created_at < _as_utc(solved_to))
            stmt = stmt.where(history.exists())
        if q:
            like = f"%{q.lower()}%"
            stmt = stmt.where(or_(func.lower(Issue.ticket_no).like(like), func.lower(Issue.description).like(like), func.lower(func.coalesce(Issue.vertical, " ")).like(like)))
        # id breaks ties so offset paging ("Load more") never repeats or skips issues created in the same instant.
        # Critical first has to be decided here, before paging: the register loads 200 rows at a
        # time, so ordering only the loaded rows in the browser would leave a Critical ticket on
        # low-priority equipment stranded on a later page, nowhere near the top.
        ordering = [critical_first_rank(), equipment_priority_rank()] if equipment_priority_order else []
        return list(self.db.scalars(stmt.order_by(*ordering, Issue.created_at.asc() if equipment_priority_order else Issue.created_at.desc(), Issue.id.asc() if equipment_priority_order else Issue.id.desc()).offset(offset).limit(limit)))

    def status_counts(
        self, *, plant_id=None, site_code=None, occurred_from=None, occurred_to=None,
        created_from=None, created_to=None, solved_from=None, solved_to=None,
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
        # Kept in step with ``list`` above: the register's status chips must count the same rows
        # the table lists, or a "Raised Today" link shows four tickets above a chip reading 300.
        if created_from:
            stmt = stmt.where(Issue.created_at >= _as_utc(created_from))
        if created_to:
            stmt = stmt.where(Issue.created_at < _as_utc(created_to))
        if solved_from or solved_to:
            history = select(IssueHistory.id).where(
                IssueHistory.issue_id == Issue.id,
                IssueHistory.status_to.in_(SOLVED_TRANSITION_STATUSES),
            )
            if solved_from:
                history = history.where(IssueHistory.created_at >= _as_utc(solved_from))
            if solved_to:
                history = history.where(IssueHistory.created_at < _as_utc(solved_to))
            stmt = stmt.where(history.exists())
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
