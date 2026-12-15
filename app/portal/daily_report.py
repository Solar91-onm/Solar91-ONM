"""The Overview dashboard's "Report" button: one XLSX workbook with three worksheets --
Washing, PM and Site Issues -- covering the plants the dashboard is currently showing.

Every number is read from the same engines the portal's own pages and exports already use:

  * Washing  -- ``app.scheduled.washing_cycles.washing_summary_rows`` /
                ``populate_washing_summary_sheet``, the exact rows and colours
                "Module Cleaning -> Overview -> All Plants -> Export XLSX" produces.
  * PM       -- ``app.pmplan.sheets.pm_portfolio_report_data`` /
                ``populate_pm_report_sheet``, built on the PM tracking engine
                (``app.pmplan.tracking._rows`` / ``_out`` / ``_blocker``) unchanged.
  * Issues   -- ``app.issues.importer.issues_report_data`` / ``populate_issues_report_sheet``,
                built on the register's own plant scope and resolution-date rule.

This module only resolves which plants the report covers and lays the three sheets side by
side in one workbook; no business calculation lives here.
"""
from __future__ import annotations

import io
from uuid import UUID

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from sqlalchemy.orm import Session

from app.core.models import Plant, User
from app.core.spreadsheet import neutralise_formulas
from app.issues.importer import issues_report_data, populate_issues_report_sheet
from app.plants.codes import normalize_site_code
from app.pmplan.sheets import pm_portfolio_report_data, populate_pm_report_sheet
from app.portal import service as portal_service
from app.scheduled.washing_cycles import populate_washing_summary_sheet, washing_summary_rows

# The Washing sheet's own four statuses (see populate_washing_summary_sheet): a compact legend
# written beside its table, not a fourth worksheet -- the spec calls for exactly three sheets.
_WASHING_LEGEND = (
    ("All cycles done", PatternFill(fill_type="solid", fgColor="C6EFCE")),
    ("On track", PatternFill(fill_type="solid", fgColor="FFEB9C")),
    ("Behind", PatternFill(fill_type="solid", fgColor="FFCCCC")),
    ("Late", PatternFill(fill_type="solid", fgColor="FF9999")),
)


def report_plant_ids(db: Session, user: User, plants: list[Plant], *, site_codes: list[str] | None,
                     ) -> set[UUID] | None:
    """The plant ids the report covers: every plant the dashboard filters leave visible.

    ``plants`` is the caller's already-scoped plant list (``portal_service.overview_plants``), the
    same list the Overview's own filters narrow client-side. ``site_codes``, when given, is read
    against THAT list only, so a code outside the caller's scope is refused rather than silently
    widening what the report may read -- the dashboard's own filters can never be used to reach a
    plant the viewer could not otherwise see.
    """
    if site_codes is None:
        return {plant.id for plant in plants}
    by_code = {plant.site_code: plant.id for plant in plants}
    wanted = {normalize_site_code(code) for code in site_codes if code}
    missing = wanted - set(by_code)
    if missing:
        raise ValueError(f"Not in your plant scope: {', '.join(sorted(missing))}")
    return {by_code[code] for code in wanted} if wanted else set()


def _washing_legend(sheet) -> None:
    """A compact legend in the columns right of the table, not a row or sheet of its own."""
    col = 12  # column L: the summary table (populate_washing_summary_sheet) uses A..J only.
    sheet.cell(1, col).value = "Legend"
    sheet.cell(1, col).font = Font(bold=True)
    for offset, (label, fill) in enumerate(_WASHING_LEGEND, start=2):
        sheet.cell(offset, col).fill = fill
        sheet.cell(offset, col + 1).value = label
    sheet.column_dimensions[sheet.cell(1, col).column_letter].width = 4
    sheet.column_dimensions[sheet.cell(1, col + 1).column_letter].width = 16


def build_daily_report_bytes(db: Session, user: User, *, site_codes: list[str] | None = None) -> bytes:
    """The three-sheet workbook. Raises ``ValueError`` for a site code outside the caller's scope."""
    plants = portal_service.overview_plants(db, user)
    plant_ids = report_plant_ids(db, user, plants, site_codes=site_codes)

    workbook = Workbook()
    washing_sheet = workbook.active
    washing_sheet.title = "Washing"
    washing_rows = washing_summary_rows(db, user, plant_ids=plant_ids)
    populate_washing_summary_sheet(washing_sheet, washing_rows)
    _washing_legend(washing_sheet)

    pm_sheet = workbook.create_sheet("PM")
    pm_data = pm_portfolio_report_data(db, user, plant_ids=plant_ids)
    populate_pm_report_sheet(pm_sheet, pm_data)

    issues_sheet = workbook.create_sheet("Site Issues")
    issues_data = issues_report_data(db, user, plant_ids=plant_ids)
    populate_issues_report_sheet(issues_sheet, issues_data)

    neutralise_formulas(workbook)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()
