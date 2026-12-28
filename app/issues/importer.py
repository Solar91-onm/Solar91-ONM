"""Site Issues upload: raise many tickets from one spreadsheet.

Each row becomes a ticket under the same rules as the Raise Issue form (``POST /api/issues``): plant scope for
Site Engineers, plant scope for Assignees, an Assignee must be an active user with the Assignee role
(the O&M Head may extend their scope while assigning), tickets start as Open or Assigned and get an
"issue.created" history entry. Every row is checked first and nothing is saved while any row has a problem.
A row matching a ticket that is not yet closed (same plant, category and description) is skipped,
so uploading the same file twice does not raise duplicates. Closing or resolving still happens in the portal,
where evidence and root cause are recorded.
"""
from __future__ import annotations

import io
import logging
from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from openpyxl import Workbook
from openpyxl.styles import Font
from openpyxl.worksheet.datavalidation import DataValidation
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.models import AuditLog, Issue, IssueHistory, Plant, User
from app.core.security import has_portfolio_scope, user_scoped_plant_ids, work_categories
from app.core.spreadsheet import cell_text, map_columns, neutralise_formulas, parse_sheet_date, read_upload_rows
from app.issues.deadlines import deadline_hours
from app.issues.schemas import ISSUE_SEVERITIES, SEVERITY_RANK, normalize_issue_severity
from app.issues.service import PLANT_TIMEZONE, IssueService, _lock_issue_ticket_numbers, issue_local_today, next_issue_ticket_no
from app.plants.codes import normalize_site_code, plant_code_index

logger = logging.getLogger(__name__)

MAX_ISSUE_BYTES = 2 * 1024 * 1024
MAX_ISSUE_ROWS = 500
SHEET = "Site issues"
HEADERS = ("Site code", "Plant name", "Issue category", "Problem", "Serial number", "Supplier / Maker",
           "Units", "Description", "Severity", "Occurred on", "Target date", "Assignee email", "Impact", "Remarks")
ALIASES = {
    "site_code": {"Site code", "Plant code", "Site", "Code"},
    "category": {"Issue category", "Category", "Vertical"},
    "problem": {"Problem", "Subcategory", "Sub category", "Fault"},
    "serial_no": {"Serial number", "Serial no", "Serial", "Serial no.", "Equipment serial number"},
    "supplier_maker": {"Supplier / Maker", "Supplier/Maker", "Maker / Supplier", "Maker/Supplier",
                       "Supplier", "Maker", "Make", "Manufacturer"},
    "unit_count": {"Units", "No of units", "No. of units", "Number of units", "Quantity", "Qty"},
    "description": {"Description", "Issue details", "Details", "Issue description"},
    "severity": {"Severity", "Priority", "Severity / Priority"},
    "occurred": {"Occurred on", "Occurred", "Date", "Issue date", "Reported on", "Start date"},
    "target": {"Target date", "Target", "ETC", "Deadline", "Due date"},
    "assignee": {"Assignee email", "Assignee", "Assigned to"},
    "impact": {"Impact"},
    "remarks": {"Remarks", "Remark", "Current status", "Current situation", "Status remarks", "Notes", "Comments"},
}


def _category_index(db: Session) -> dict[str, str]:
    """Configured categories, keyed case-insensitively. Empty until the list is filled."""
    return {value.casefold(): value for value in work_categories(db)}


_SEVERITY_ORDER = ("Critical", "Medium")


def _norm(value: Any) -> str:
    return " ".join(str(value or "").split()).casefold()


def _scoped_plants(db: Session, user: User) -> set | None:
    return None if has_portfolio_scope(user) else (user_scoped_plant_ids(db, user) or set())


def _active_assignees(db: Session) -> list[User]:
    return list(db.scalars(select(User).where(User.role == "Assignee", User.is_active.is_(True)).order_by(User.display_name)))


def _deadline_text(hours: dict[str, int]) -> str:
    def span(h: int) -> str:
        return f"{h // 24} day{'s' if h // 24 != 1 else ''}" if h % 24 == 0 else f"{h} hours"
    return f"Critical {span(hours['Critical'])}, Medium {span(hours['Medium'])}"


def template_bytes(db: Session, user: User) -> bytes:
    allowed = _scoped_plants(db, user)
    plants = [plant for plant in db.scalars(select(Plant).order_by(Plant.site_code)) if allowed is None or plant.id in allowed]
    category_list = work_categories(db)
    assignees = [person for person in _active_assignees(db) if person.email]

    workbook = Workbook()
    guide = workbook.active
    guide.title = "How to fill"
    for text in (
        "One row is one issue (ticket). Fill the 'Site issues' sheet; the lists for drop-downs are on the 'Lists' sheet.",
        "Required: Site code, Issue category and Description.",
        "Severity: optional. Blank is read as Medium, which is what every ticket is filed as.",
        "Occurred on: the day the fault happened (DD-MM-YYYY). Blank means today.",
        "Target date: when it should be fixed. Blank uses the usual deadline ("+_deadline_text(deadline_hours(db))+").",
        "Serial number, Supplier / Maker and Units: optional. What the fault was found on, who made or supplied it, and how many units it covers.",
        "Assignee email: optional. It must be an active Assignee; the ticket then starts as Assigned instead of Open.",
        "Remarks: optional. What is going on right now (e.g. 'Vendor called, spare expected Friday'). It becomes the ticket's first message.",
        "Nothing is saved until every row is correct. A row that matches a ticket that is still open is skipped.",
        "Photos, progress, resolution and closing are added in the portal on each ticket.",
    ):
        guide.append([text])
    guide.column_dimensions["A"].width = 115

    sheet = workbook.create_sheet(SHEET)
    sheet.append(HEADERS)
    for cell in sheet[1]:
        cell.font = Font(bold=True)
    sheet.freeze_panes = "A2"
    for index, width in enumerate((14, 30, 22, 24, 18, 22, 8, 50, 12, 18, 14, 24, 30, 45), start=1):
        sheet.column_dimensions[sheet.cell(1, index).column_letter].width = width
    # Occurred on and Target date.
    for column in ("J", "K"):
        for row in range(2, MAX_ISSUE_ROWS + 2):
            sheet[f"{column}{row}"].number_format = "DD-MM-YYYY"

    lists = workbook.create_sheet("Lists")
    lists.append(["Issue categories", "Severities", "Assignee emails", "Site codes", "Plant names"])
    for row, value in enumerate(category_list, start=2):
        lists.cell(row, 1, value)
    for row, value in enumerate(_SEVERITY_ORDER, start=2):
        lists.cell(row, 2, value)
    for row, person in enumerate(assignees, start=2):
        lists.cell(row, 3, person.email)
    for row, plant in enumerate(plants, start=2):
        lists.cell(row, 4, plant.site_code)
        lists.cell(row, 5, plant.plant_name)
    last = MAX_ISSUE_ROWS + 1
    # Each range is the column its list belongs to: C category, I severity, L assignee email, A site code.
    validations = [
        (DataValidation(type="list", formula1=f"'Lists'!$A$2:$A${max(2, len(category_list) + 1)}", allow_blank=True), f"C2:C{last}"),
        (DataValidation(type="list", formula1='"Critical,Medium,Low"', allow_blank=True), f"I2:I{last}"),
        (DataValidation(type="list", formula1=f"'Lists'!$C$2:$C${max(2, len(assignees) + 1)}", allow_blank=True), f"L2:L{last}"),
        (DataValidation(type="list", formula1=f"'Lists'!$D$2:$D${max(2, len(plants) + 1)}", allow_blank=True), f"A2:A{last}"),
    ]
    for validation, cells in validations:
        sheet.add_data_validation(validation)
        validation.add(cells)
    workbook.active = 1
    neutralise_formulas(workbook)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


EXPORT_HEADERS = ("Ticket", "Site code", "Plant name", "Issue category", "Problem", "Serial number",
                  "Supplier / Maker", "Units", "Description", "Severity", "Status", "Occurred on",
                  "Target date", "Assignee", "Impact", "Fixed / Closed On", "Photos")
MAX_EXPORT_ROWS = 20000


def _resolution_export_date(issue: Issue) -> date | None:
    """Prefer the date matching the final status; never show resolution dates on open tickets."""
    status = (issue.status or "").strip().casefold()
    if status == "closed":
        return issue.closed_on or issue.fixed_on
    if status in {"resolved", "solved"}:
        return issue.fixed_on or issue.closed_on
    return None


def export_bytes(
    db: Session,
    user: User,
    *,
    site_code: str | None = None,
    issue_ids: list[UUID] | None = None,
) -> bytes:
    """The Site Issues register as a workbook, in the caller's plant scope.

    When ``issue_ids`` is provided, export only that selected loaded page. Deleted or out-of-scope
    IDs are rejected as stale instead of being silently omitted. Otherwise export the full register.
    """
    if issue_ids is not None and len(issue_ids) > MAX_EXPORT_ROWS:
        raise HTTPException(422, "A selected-issues export can contain at most 20,000 rows")
    allowed = _scoped_plants(db, user)
    plants = {plant.id: plant for plant in db.scalars(select(Plant))}
    statement = select(Issue).where(Issue.deleted_at.is_(None))
    if allowed is not None:
        if not allowed:
            statement = statement.where(False)
        else:
            statement = statement.where(Issue.plant_id.in_(allowed))
    if site_code:
        wanted = normalize_site_code(site_code)
        match = next((plant for plant in plants.values() if normalize_site_code(plant.site_code) == wanted), None)
        if match is None:
            raise HTTPException(404, "No plant matches that site code")
        if allowed is not None and match.id not in allowed:
            raise HTTPException(403, "That plant is outside your scope")
        statement = statement.where(Issue.plant_id == match.id)
    if issue_ids is not None:
        if issue_ids:
            statement = statement.where(Issue.id.in_(issue_ids))
        else:
            statement = statement.where(False)
    # Newest first, and bounded: a register download must not become an unbounded table read.
    rows = list(db.scalars(statement.order_by(Issue.created_at.desc()).limit(MAX_EXPORT_ROWS)))
    if issue_ids is not None and len(rows) != len(issue_ids):
        raise HTTPException(409, "Some selected issues are no longer available. Refresh the register and try again.")
    if issue_ids is not None:
        rows_by_id = {issue.id: issue for issue in rows}
        rows = [rows_by_id[issue_id] for issue_id in issue_ids]

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = SHEET
    sheet.append(EXPORT_HEADERS)
    for cell in sheet[1]:
        cell.font = Font(bold=True)
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = f"A1:{sheet.cell(1, len(EXPORT_HEADERS)).column_letter}1"
    for issue in rows:
        plant = plants.get(issue.plant_id)
        sheet.append([
            issue.ticket_no,
            plant.site_code if plant else None,
            plant.plant_name if plant else None,
            issue.vertical,
            issue.subcategory,
            issue.serial_no,
            issue.supplier_maker,
            issue.unit_count,
            issue.description,
            normalize_issue_severity(issue.severity),
            issue.status,
            issue.occurred_at.astimezone(PLANT_TIMEZONE).date() if issue.occurred_at else None,
            issue.etc_at.astimezone(PLANT_TIMEZONE).date() if issue.etc_at else None,
            issue.assignee_text,
            issue.impact,
            _resolution_export_date(issue),
            issue.photo_count or 0,
        ])
    for index, width in enumerate((16, 14, 30, 22, 24, 18, 22, 8, 50, 12, 16, 14, 14, 24, 30, 14, 10), start=1):
        sheet.column_dimensions[sheet.cell(1, index).column_letter].width = width
    # Occurred on, Target date, and the consolidated resolution date.
    for column in ("L", "M", "P"):
        for row in range(2, len(rows) + 2):
            sheet[f"{column}{row}"].number_format = "DD-MM-YYYY"
    # A cell beginning = + - @ is otherwise executed as a formula when the file is opened.
    neutralise_formulas(workbook)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def _occurred_at(day: date, now: datetime) -> datetime:
    """09:00 plant time on the day it happened (never later than now)."""
    stamp = datetime.combine(day, time(9, 0), tzinfo=PLANT_TIMEZONE).astimezone(timezone.utc)
    return min(stamp, now)


def _target_at(day: date) -> datetime:
    """End of the target day, plant time."""
    return datetime.combine(day, time(23, 59), tzinfo=PLANT_TIMEZONE).astimezone(timezone.utc)


def import_issues(db: Session, user: User, filename: str, content: bytes, *, dry_run: bool) -> dict[str, Any]:
    headers, rows = read_upload_rows(filename, content, sheet=SHEET, max_bytes=MAX_ISSUE_BYTES,
                                     max_rows=MAX_ISSUE_ROWS, row_label="issue rows")
    columns = map_columns(headers, ALIASES)
    # Severity is not required: every ticket is filed at the same priority, so a
    # sheet without the column (or with it left blank) imports as Medium.
    missing = [label for field, label in (("site_code", "Site code"), ("category", "Issue category"),
                                          ("description", "Description")) if field not in columns]
    if missing:
        raise HTTPException(422, "The file needs these columns: " + ", ".join(missing))
    if not dry_run:
        # Same lock as the Raise Issue form: ticket numbers and the duplicate check run one upload at a time.
        _lock_issue_ticket_numbers(db)

    plants = plant_code_index(db.scalars(select(Plant)))
    categories = _category_index(db)
    allowed = _scoped_plants(db, user)
    assignees = _active_assignees(db)
    by_email = {person.email.casefold(): person for person in assignees if person.email}
    by_name: dict[str, list[User]] = {}
    for person in assignees:
        by_name.setdefault(_norm(person.display_name), []).append(person)
    now = datetime.now(timezone.utc)
    today = issue_local_today()

    records: list[dict[str, Any]] = []
    for number, values in rows:
        def get(field: str) -> Any:
            index = columns.get(field)
            return values[index] if index is not None and index < len(values) else None

        errors: list[str] = []
        notes: list[str] = []
        site_text = cell_text(get("site_code"))
        plant = plants.get(normalize_site_code(site_text)) if site_text else None
        if not site_text:
            errors.append("Site code is required")
        elif plant is None:
            errors.append(f"Site code {site_text} was not found")
        elif allowed is not None and plant.id not in allowed:
            errors.append(f"{plant.site_code} is outside your plant scope")
        category_text = cell_text(get("category"))
        category = categories.get(category_text.casefold())
        if not category_text:
            errors.append("Issue category is required")
        elif category is None:
            errors.append(
                f"Issue category '{category_text}' is not a configured category (see the Lists sheet)"
                if categories else
                "No issue categories are configured yet. Add them in Settings -> Categories first."
            )
        description = " ".join(cell_text(get("description")).split())
        if not description:
            errors.append("Description is required")
        elif len(description) > 4000:
            errors.append("Description must be 4000 characters or fewer")
        severity_text = cell_text(get("severity"))
        # Blank means Medium, matching how tickets raised in the portal are filed.
        severity = normalize_issue_severity(severity_text) if severity_text else "Medium"
        if severity not in ISSUE_SEVERITIES:
            errors.append("Severity must be Critical or Medium")
        problem = cell_text(get("problem"))
        serial_no, supplier_maker = cell_text(get("serial_no")), cell_text(get("supplier_maker"))
        impact, remarks = cell_text(get("impact")), cell_text(get("remarks"))
        for label, value, limit in (("Problem", problem, 160),
                                    ("Serial number", serial_no, 120), ("Supplier / Maker", supplier_maker, 160),
                                    ("Impact", impact, 4000), ("Remarks", remarks, 4000)):
            if len(value) > limit:
                errors.append(f"{label} must be {limit} characters or fewer")
        unit_count = None
        unit_text = cell_text(get("unit_count"))
        if unit_text:
            try:
                unit_count = int(float(unit_text))
            except ValueError:
                errors.append("Units must be a whole number")
            else:
                if not 1 <= unit_count <= 100000:
                    errors.append("Units must be between 1 and 100000")
        occurred = target = None
        try:
            occurred = parse_sheet_date(get("occurred"))
            if occurred is not None and occurred > today:
                errors.append("Occurred on cannot be in the future")
        except ValueError:
            errors.append(f"Occurred on '{cell_text(get('occurred'))}' is not a date; use DD-MM-YYYY")
        try:
            target = parse_sheet_date(get("target"))
            if target is not None and target < (occurred or today):
                errors.append("Target date cannot be before the day the issue occurred (today when Occurred on is blank)")
        except ValueError:
            errors.append(f"Target date '{cell_text(get('target'))}' is not a date; use DD-MM-YYYY")
        assignee = None
        assignee_text = cell_text(get("assignee"))
        if assignee_text:
            assignee = by_email.get(assignee_text.casefold())
            if assignee is None:
                matches = by_name.get(_norm(assignee_text), [])
                if len(matches) == 1:
                    assignee = matches[0]
                elif len(matches) > 1:
                    errors.append(f"More than one Assignee is called {assignee_text}; use their email")
                else:
                    errors.append(f"{assignee_text} is not an active Assignee")
        records.append({
            "row": number, "plant": plant, "site_text": site_text, "category": category, "description": description,
            "severity": severity, "problem": problem or None,
            "serial_no": serial_no or None, "supplier_maker": supplier_maker or None, "unit_count": unit_count,
            "impact": impact or None, "remarks": remarks or None, "occurred": occurred, "target": target, "assignee": assignee,
            "errors": errors, "notes": notes, "action": "New",
        })

    # Tickets already open for the plants in the file, so a re-upload does not duplicate them.
    plant_ids = {r["plant"].id for r in records if r["plant"] is not None}
    open_tickets: dict[tuple, str] = {}
    if plant_ids:
        for ticket_no, plant_id, vertical, description in db.execute(
            select(Issue.ticket_no, Issue.plant_id, Issue.vertical, Issue.description).where(
                Issue.plant_id.in_(plant_ids), Issue.deleted_at.is_(None), Issue.status != "Closed",
            )
        ):
            open_tickets.setdefault((plant_id, _norm(vertical), _norm(description)), ticket_no)

    seen: dict[tuple, int] = {}
    for record in records:
        if record["errors"]:
            continue
        key = (record["plant"].id, _norm(record["category"]), _norm(record["description"]))
        if key in seen:
            record["errors"].append(f"Same issue as row {seen[key]}")
            continue
        seen[key] = record["row"]
        if key in open_tickets:
            record["action"] = "Already open"
            record["notes"] = [f"Already raised as {open_tickets[key]}; skipped"]
            continue

    for record in records:
        if record["errors"]:
            record["action"] = "Problem"
    problems = [{"row": r["row"], "errors": r["errors"]} for r in records if r["errors"]]
    to_create = [r for r in records if r["action"] == "New"]
    result: dict[str, Any] = {
        "kind": "issues",
        "new": len(to_create),
        "unchanged": sum(1 for r in records if r["action"] == "Already open"),
        "problems": problems,
        "critical": sum(1 for r in to_create if r["severity"] == "Critical"),
        "assigned": sum(1 for r in to_create if r["assignee"] is not None),
        "saved": 0,
        "tickets": [],
        "rows": [{
            "row": r["row"], "site_code": r["plant"].site_code if r["plant"] else r["site_text"],
            "plant": r["plant"].plant_name if r["plant"] else "", "category": r["category"] or "",
            "description": r["description"][:120], "remarks": (r["remarks"] or "")[:120], "severity": r["severity"] or "",
            "assignee": r["assignee"].display_name if r["assignee"] else "", "action": r["action"],
            "detail": "; ".join(r["notes"]), "errors": r["errors"],
        } for r in records],
    }
    if dry_run or problems or not to_create:
        db.rollback()
        return result

    service = IssueService(db)
    # Same default deadlines as the Raise Issue form; the O&M Head sets them (app/issues/deadlines.py).
    hours = deadline_hours(db)
    try:
        number = int(next_issue_ticket_no(db)[4:])
        created: list[tuple[dict[str, Any], Issue]] = []
        for record in to_create:
            assignee = record["assignee"]
            occurred_at = _occurred_at(record["occurred"], now) if record["occurred"] else now
            issue = Issue(
                ticket_no=f"ISS-{number:04d}", plant_id=record["plant"].id,
                vertical=record["category"], subcategory=record["problem"],
                serial_no=record["serial_no"], supplier_maker=record["supplier_maker"],
                unit_count=record["unit_count"],
                description=record["description"], severity=record["severity"],
                status="Assigned" if assignee else "Open", occurred_at=occurred_at,
                etc_at=_target_at(record["target"]) if record["target"] else now + timedelta(hours=hours[record["severity"]]),
                assigned_to=assignee.id if assignee else None, assignee_text=assignee.display_name if assignee else None,
                impact=record["impact"], photo_count=0, created_by=user.id,
                legacy_payload={"evidence": []},
            )
            number += 1
            db.add(issue)
            created.append((record, issue))
        db.flush()
        for record, issue in created:
            service._history(issue, "issue.created", user, status_to=issue.status, metadata={"source": "excel-upload", "row": record["row"]})
            if record["remarks"]:
                # The current situation from the sheet opens the ticket's conversation, like a first update message.
                db.add(IssueHistory(issue_id=issue.id, action="issue.message", note=record["remarks"], actor_id=user.id,
                                    actor_name=user.display_name,
                                    metadata_json={"evidence_ids": [], "intent": "update", "role": user.role, "source": "excel-upload"}))
        db.add(AuditLog(user_id=user.id, actor_name=user.display_name, action="Uploaded site issues", module="Issues",
                        metadata_json={"created": len(created), "skipped_open": result["unchanged"],
                                       "first_ticket": created[0][1].ticket_no, "last_ticket": created[-1][1].ticket_no}))
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "Ticket numbers changed while saving; upload the file again") from exc
    except Exception:
        db.rollback()
        raise
    issues = [issue for _record, issue in created]
    _notify_upload(db, user, issues, {r["plant"].id: r["plant"].site_code for r, _issue in created})
    result["saved"] = len(issues)
    result["tickets"] = [issue.ticket_no for issue in issues]
    return result


def _notify_upload(db: Session, user: User, issues: list[Issue], site_codes: dict) -> None:
    """One summary per person instead of one alert per ticket; critical tickets still alert one by one.
    A failing notification never undoes the upload."""
    try:
        from app.notifications.service import notify_issue_assignee_and_heads, notify_users, users_with_role

        batch = str(issues[0].id)
        span = issues[0].ticket_no if len(issues) == 1 else f"{issues[0].ticket_no} – {issues[-1].ticket_no}"
        critical = [issue for issue in issues if issue.severity == "Critical"]
        notify_users(
            db, users_with_role(db, {"O&M Head"}), event_type="issue_created",
            title=f"{len(issues)} issue{'s' if len(issues) != 1 else ''} uploaded",
            message=f"{user.display_name} raised {span} from a spreadsheet"
                    + (f" · {len(critical)} critical" if critical else "")
                    + " · " + ", ".join(sorted(set(site_codes.values()))[:8]),
            target_type="issue", target_id=issues[0].ticket_no, dedupe_key=f"issue-upload:{batch}",
        )
        for issue in critical:
            notify_issue_assignee_and_heads(
                db, plant_id=issue.plant_id, assigned_to=issue.assigned_to, event_type="critical_issue",
                title="Critical issue raised — " + issue.ticket_no,
                message=f"{site_codes.get(issue.plant_id, '')} · {issue.description[:180]}",
                target_id=issue.ticket_no, include_heads=True, dedupe_key=f"issue-created:{issue.id}",
            )
        per_user: dict[Any, tuple[User, list[Issue]]] = {}
        for issue in issues:
            if issue.severity == "Critical":
                continue
            if issue.assigned_to:
                people = [db.get(User, issue.assigned_to)]
            else:
                people = []  # unassigned tickets are escalated to the O&M Head, not random plant users
            for person in people:
                if person is not None and person.is_active and person.id != user.id:
                    per_user.setdefault(person.id, (person, []))[1].append(issue)
        for person, tickets in per_user.values():
            notify_users(
                db, [person], event_type="issue_created",
                title=f"{len(tickets)} new issue{'s' if len(tickets) != 1 else ''} for you",
                message=", ".join(t.ticket_no for t in tickets[:6]) + (f" and {len(tickets) - 6} more" if len(tickets) > 6 else "")
                        + f" · uploaded by {user.display_name}",
                target_type="issue", target_id=tickets[0].ticket_no, dedupe_key=f"issue-upload:{batch}:mine",
            )
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("Issue upload notification failed; the tickets were created")

# ── Daily portfolio report (December 2026) ───────────────────────────────────
#
# The Site Issues worksheet of the Report button's combined workbook (app/portal/daily_report.py).
# Reuses this module's own plant scoping (_scoped_plants) and resolution-date rule
# (_resolution_export_date), so the register here can never disagree with the register's own
# Export XLSX about which issues are visible or when one counts as resolved.

def issues_report_data(db: Session, user: User, plant_ids: set[UUID] | None = None,
                       today: date | None = None) -> dict:
    """Current Site Issues summary and register rows for the daily portfolio report.

    "Current" is the open backlog -- the same OPEN_ISSUE_STATUSES the register's status chips and
    the Overview's "Open Site Issues" tile both count. "Raised Today" / "Solved Today" are always
    today in Asia/Kolkata (``issue_local_today``), never the Overview's date filter: the report
    asked for the day it was generated, not whatever period the dashboard happened to be showing.
    ``plant_ids``, given, narrows the register (still inside the caller's own scope).

    Severity has three levels (Critical, Medium, Low -- see ``app.issues.schemas``), so every
    breakdown here has three buckets. It had two until 2026-12-28, when Low stopped being an
    alias for Medium. MTTR and "SLA met" are both derived from timestamps the
    ticket already carries: ``created_at`` to the history row that first moved it into a resolved
    state today, against its own ``etc_at`` target (set from the configured deadline when the ticket
    was raised, see ``app.issues.deadlines``) -- not a new, separately invented figure.
    """
    from app.issues.repository import OPEN_ISSUE_STATUSES

    today = today or issue_local_today()
    start_at = datetime.combine(today, time.min, tzinfo=PLANT_TIMEZONE)
    end_at = datetime.combine(today + timedelta(days=1), time.min, tzinfo=PLANT_TIMEZONE)

    allowed = _scoped_plants(db, user)
    scope: set | None = allowed
    if plant_ids is not None:
        scope = set(plant_ids) if scope is None else (scope & set(plant_ids))

    plants = {plant.id: plant for plant in db.scalars(select(Plant))}
    statement = select(Issue).where(Issue.deleted_at.is_(None))
    if scope is not None:
        if not scope:
            statement = statement.where(False)
        else:
            statement = statement.where(Issue.plant_id.in_(scope))
    rows = list(db.scalars(statement.order_by(Issue.created_at.desc()).limit(MAX_EXPORT_ROWS)))

    def _severity_tally(severities) -> dict[str, int]:
        # Built from the shared vocabulary rather than a literal, so a level added in
        # app.issues.schemas cannot silently KeyError a report that nobody reads until month end.
        tally = {level: 0 for level in SEVERITY_RANK}
        for severity in severities:
            tally[normalize_issue_severity(severity)] += 1
        return tally

    open_rows = [issue for issue in rows if issue.status in OPEN_ISSUE_STATUSES]
    current_open = len(open_rows)
    current_open_by_severity = _severity_tally(issue.severity for issue in open_rows)

    raised_rows_stmt = select(Issue.severity).where(
        Issue.deleted_at.is_(None), Issue.created_at >= start_at, Issue.created_at < end_at)
    if scope is not None:
        raised_rows_stmt = raised_rows_stmt.where(False) if not scope else raised_rows_stmt.where(Issue.plant_id.in_(scope))
    raised_severities = list(db.scalars(raised_rows_stmt))
    raised_today = len(raised_severities)
    raised_today_by_severity = _severity_tally(raised_severities)

    # One row per issue first moved into a resolved state today, with what the report needs to
    # judge how fast and how well it was closed: when it was raised, its own deadline (if any),
    # and the earliest resolving timestamp today (a ticket resolved then reopened and reclosed
    # the same day still counts once, at its first resolution).
    resolved_stmt = select(
        Issue.id, Issue.created_at, Issue.etc_at, Issue.severity,
        func.min(IssueHistory.created_at).label("resolved_at"),
    ).join(IssueHistory, IssueHistory.issue_id == Issue.id).where(
        Issue.deleted_at.is_(None), IssueHistory.created_at >= start_at, IssueHistory.created_at < end_at,
        IssueHistory.status_to.in_(("Resolved", "Solved", "Closed")),
    ).group_by(Issue.id, Issue.created_at, Issue.etc_at, Issue.severity)
    if scope is not None:
        resolved_stmt = resolved_stmt.where(False) if not scope else resolved_stmt.where(Issue.plant_id.in_(scope))
    resolved_today_rows = list(db.execute(resolved_stmt))
    solved_today = len(resolved_today_rows)
    solved_today_by_severity = _severity_tally(r.severity for r in resolved_today_rows)

    mttr_hours = [
        (r.resolved_at - r.created_at).total_seconds() / 3600
        for r in resolved_today_rows if r.created_at and r.resolved_at and r.resolved_at >= r.created_at
    ]
    mttr_avg_hours = round(sum(mttr_hours) / len(mttr_hours), 1) if mttr_hours else None
    sla_eligible = [r for r in resolved_today_rows if r.etc_at is not None]
    sla_met_percent = (
        round(100 * sum(1 for r in sla_eligible if r.resolved_at <= r.etc_at) / len(sla_eligible))
        if sla_eligible else None
    )

    register = []
    for issue in rows:
        plant = plants.get(issue.plant_id)
        register.append({
            "site_code": plant.site_code if plant else None,
            "plant_name": plant.plant_name if plant else None,
            "ticket_no": issue.ticket_no,
            "vertical": issue.vertical,
            "description": issue.description,
            "status": issue.status,
            "severity": normalize_issue_severity(issue.severity),
            "occurred_on": issue.occurred_at.astimezone(PLANT_TIMEZONE).date() if issue.occurred_at else None,
            "assignee_text": issue.assignee_text,
            "resolved_on": _resolution_export_date(issue),
        })
    return {
        "today": today.isoformat(),
        "current_open": current_open, "current_open_by_severity": current_open_by_severity,
        "raised_today": raised_today, "raised_today_by_severity": raised_today_by_severity,
        "solved_today": solved_today, "solved_today_by_severity": solved_today_by_severity,
        "mttr_avg_hours": mttr_avg_hours, "sla_met_percent": sla_met_percent,
        "register": register,
    }


# The register's own three visual buckets (see app/portal/service.py's ISSUE_UNSOLVED_STATES /
# ISSUE_IN_PROGRESS_STATES / ISSUE_CLOSED_STATES, duplicated here rather than adding a new
# cross-module import for three short tuples the project already keeps in more than one place).
_STATUS_UNSOLVED = ("Open", "Assigned", "Acknowledged")
_STATUS_IN_PROGRESS = ("In Progress", "Pending Vendor", "Pending Parts/Vendor", "Pending Closure")
_STATUS_CLOSED = ("Resolved", "Closed")


def populate_issues_report_sheet(sheet, data: dict) -> None:
    """Write the Site Issues worksheet of the daily portfolio report as a one-page dashboard: a
    title band, three bordered KPI cards, then the detailed register.

    Columns: Site Code | Plant Name | Issue ID | Issue Category | Issue Title | Status | Priority |
             Raised Date | Assigned Person | Resolved Date

    "Priority" is the ticket's own Severity (Critical / Medium): the only triage field the live
    register and the Raise Issue form actually use. ``app/issues/priority.py`` defines a separate
    1-5 generation-impact tier, but nothing in the application calls it, so this report does not
    invent a column around dead code.
    """
    from openpyxl.styles import Alignment as _Align, Font as _Font, PatternFill as _PF

    from app.portal.report_style import (AMBER, GREEN, INK, RED, WHITE, dashboard_title,
                                         dot_label_cell, kpi_row)

    HEADERS = ("Site Code", "Plant Name", "Issue ID", "Issue Category", "Issue Title", "Status",
              "Priority", "Raised Date", "Assigned Person", "Resolved Date")
    COL_COUNT = len(HEADERS)

    plant_count = len({r["site_code"] for r in data["register"] if r["site_code"]})
    subtitle = f"Status as of: {data['today']} · Portfolio: {plant_count} Plants"
    row = dashboard_title(sheet, COL_COUNT, "SOLAR91 O&M PORTFOLIO · SITE ISSUES REGISTER & TRACKER", subtitle)

    def _severity_line(tally: dict) -> str:
        return f"{tally['Critical']} Critical · {tally['Medium']} Medium"

    cards = [
        ("Total Current Open Issues", data["current_open"],
         _severity_line(data["current_open_by_severity"]), RED),
        ("Issues Raised Today", data["raised_today"],
         _severity_line(data["raised_today_by_severity"]), AMBER),
        ("Issues Resolved Today", data["solved_today"],
         _severity_line(data["solved_today_by_severity"]), GREEN),
    ]
    row = kpi_row(sheet, row, 1, cards, card_width=3, gap=1) + 1

    mttr = f"{data['mttr_avg_hours']:g} Hrs" if data["mttr_avg_hours"] is not None else "—"
    sla = f"{data['sla_met_percent']}%" if data["sla_met_percent"] is not None else "—"
    note = sheet.cell(row, 1)
    note.value = f"Issues resolved today — Mean time to resolve: {mttr}  ·  SLA met: {sla}"
    note.font = _Font(size=9, italic=True, color=INK)
    sheet.merge_cells(start_row=row, start_column=1, end_row=row, end_column=COL_COUNT)
    row += 2

    sheet.cell(row, 1).value = "Detailed Site Issues Register"
    sheet.cell(row, 1).font = _Font(bold=True, size=11, color=INK)
    row += 1

    header_row = row
    for ci, title in enumerate(HEADERS, start=1):
        cell = sheet.cell(header_row, ci)
        cell.value = title
        cell.font = _Font(bold=True, color=WHITE)
        cell.fill = _PF(fill_type="solid", fgColor=GREEN)
        cell.alignment = _Align(horizontal="center", vertical="center")
    sheet.freeze_panes = sheet.cell(header_row + 1, 1).coordinate
    sheet.auto_filter.ref = f"A{header_row}:{sheet.cell(header_row, COL_COUNT).column_letter}{header_row}"

    _BAND_FILL = _PF(fill_type="solid", fgColor="F4F8F5")

    def _status_color(status: str) -> str:
        if status in _STATUS_CLOSED:
            return GREEN
        if status in _STATUS_UNSOLVED:
            return RED
        return AMBER  # in-progress states, and anything not in the three known groups

    first_data_row = header_row + 1
    for index, entry in enumerate(data["register"]):
        ri = first_data_row + index
        band = _BAND_FILL if index % 2 else None
        values = [
            entry["site_code"], entry["plant_name"], entry["ticket_no"], entry["vertical"],
            entry["description"], None, None, entry["occurred_on"], entry["assignee_text"],
            entry["resolved_on"],
        ]
        for ci, value in enumerate(values, start=1):
            if ci in (6, 7):
                continue  # Status and Priority are written as coloured dots below
            cell = sheet.cell(ri, ci)
            cell.value = value
            cell.alignment = _Align(horizontal="left" if ci in (2, 5) else "center", wrap_text=ci == 5)
            if band:
                cell.fill = band

        dot_label_cell(sheet, ri, 6, [(_status_color(entry["status"]), entry["status"])])
        dot_label_cell(sheet, ri, 7, [(RED if entry["severity"] == "Critical" else AMBER, entry["severity"])])
        for ci in (6, 7):
            cell = sheet.cell(ri, ci)
            cell.alignment = _Align(horizontal="left", vertical="center")
            if band:
                cell.fill = band

    for column in ("H", "J"):
        for r in range(first_data_row, first_data_row + len(data["register"])):
            sheet[f"{column}{r}"].number_format = "DD-MMM-YYYY"
    for idx, width in enumerate((12, 24, 16, 20, 42, 16, 12, 13, 20, 13), start=1):
        sheet.column_dimensions[sheet.cell(header_row, idx).column_letter].width = width
    sheet.sheet_view.showGridLines = False
