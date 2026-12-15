"""Shared drawing helpers for the Daily Portfolio Report's dashboard-style sheets (PM, Site Issues).

Every number and status these sheets show is computed by their own module (``app.pmplan.sheets``,
``app.issues.importer``); this module only places cells -- a page title band, bordered KPI cards,
a labelled segmented bar and a couple of small "coloured dot" rich-text runs reused for equipment
and priority status. Nothing here reads the database.
"""
from __future__ import annotations

from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

GREEN = "1F6F43"
GREEN_SOFT = "E6F4EA"
AMBER = "C07A00"
AMBER_SOFT = "FFF4D6"
RED = "B02A2A"
RED_SOFT = "FBE4E4"
INK = "1A2E22"
MUTED = "6B7A72"
WHITE = "FFFFFF"

_CARD_LINE = Side(style="thin", color="C9D6CE")


def dashboard_title(sheet, col_span: int, title: str, subtitle: str) -> int:
    """A full-width dark green title band plus a light subtitle line. Returns the next free row."""
    sheet.merge_cells(start_row=1, start_column=1, end_row=1, end_column=col_span)
    cell = sheet.cell(1, 1)
    cell.value = title
    cell.font = Font(bold=True, size=13, color=WHITE)
    cell.fill = PatternFill(fill_type="solid", fgColor=GREEN)
    cell.alignment = Alignment(horizontal="left", vertical="center", indent=1)
    sheet.row_dimensions[1].height = 24

    sheet.merge_cells(start_row=2, start_column=1, end_row=2, end_column=col_span)
    sub = sheet.cell(2, 1)
    sub.value = subtitle
    sub.font = Font(size=9, italic=True, color=MUTED)
    sub.alignment = Alignment(horizontal="left", vertical="center", indent=1)
    return 4


def kpi_card(sheet, row: int, col: int, span: int, title: str, value, *, subtitle: str | None = None,
            value_color: str = GREEN) -> int:
    """A bordered box: a small caption, a large value and an optional small subtitle. Returns the
    row below the card, so the caller can place the next block under it."""
    last_col = col + span - 1
    sheet.merge_cells(start_row=row, start_column=col, end_row=row, end_column=last_col)
    title_cell = sheet.cell(row, col)
    title_cell.value = title.upper()
    title_cell.font = Font(bold=True, size=8, color=MUTED)
    title_cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    sheet.merge_cells(start_row=row + 1, start_column=col, end_row=row + 1, end_column=last_col)
    value_cell = sheet.cell(row + 1, col)
    value_cell.value = value
    value_cell.font = Font(bold=True, size=20, color=value_color)
    value_cell.alignment = Alignment(horizontal="center", vertical="center")

    last_row = row + 1
    if subtitle:
        sheet.merge_cells(start_row=row + 2, start_column=col, end_row=row + 2, end_column=last_col)
        sub_cell = sheet.cell(row + 2, col)
        sub_cell.value = subtitle
        sub_cell.font = Font(size=8, color=MUTED)
        sub_cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        last_row = row + 2

    sheet.row_dimensions[row].height = 26
    sheet.row_dimensions[row + 1].height = 28
    if subtitle:
        sheet.row_dimensions[row + 2].height = 24
    for r in range(row, last_row + 1):
        for c in range(col, last_col + 1):
            sheet.cell(r, c).border = Border(
                top=_CARD_LINE if r == row else Side(style=None),
                bottom=_CARD_LINE if r == last_row else Side(style=None),
                left=_CARD_LINE if c == col else Side(style=None),
                right=_CARD_LINE if c == last_col else Side(style=None),
            )
    return last_row + 2


def kpi_row(sheet, row: int, col: int, cards: list[tuple], card_width: int, gap: int = 1) -> int:
    """Lays ``cards`` -- each ``(title, value, subtitle, value_color)`` -- side by side starting at
    ``col``, each ``card_width`` columns wide with ``gap`` blank columns between. Returns the next
    free row below the tallest card."""
    next_row = row
    c = col
    for title, value, subtitle, value_color in cards:
        next_row = max(next_row, kpi_card(sheet, row, c, card_width, title, value,
                                          subtitle=subtitle, value_color=value_color))
        c += card_width + gap
    return next_row


def _segment_widths(width: int, weights: list[float]) -> list[int]:
    """One width per weight, summing exactly to ``width``. Any strictly positive weight gets at
    least one unit -- a real, non-zero share of the total never rounds away to nothing -- and the
    rounding remainder goes to the largest segment rather than being dropped."""
    total = sum(max(w, 0) for w in weights) or 1
    widths = [max(1, round(width * max(w, 0) / total)) if w > 0 else 0 for w in weights]
    biggest = max(range(len(weights)), key=lambda i: weights[i])
    while sum(widths) > width:
        shrinkable = [i for i, w in enumerate(widths) if w > 1]
        if not shrinkable:
            break
        worst = max(shrinkable, key=lambda i: widths[i])
        widths[worst] -= 1
    widths[biggest] += width - sum(widths)
    return widths


def segmented_bar(sheet, row: int, col: int, width: int, segments: list[tuple]) -> None:
    """A proportional, coloured, single-row bar across ``width`` one-unit-wide columns starting at
    ``col``. ``segments``: ``(weight, label, fill_hex, text_color)``. A segment short of room for its
    label is left unlabelled rather than overflowing into its neighbour."""
    widths = _segment_widths(width, [weight for weight, *_ in segments])
    c = col
    for (weight, label, fill, text_color), seg_width in zip(segments, widths):
        if seg_width <= 0:
            continue
        end_c = c + seg_width - 1
        sheet.merge_cells(start_row=row, start_column=c, end_row=row, end_column=end_c)
        cell = sheet.cell(row, c)
        cell.fill = PatternFill(fill_type="solid", fgColor=fill)
        if seg_width >= 3:
            cell.value = label
            cell.font = Font(bold=True, size=8, color=text_color)
            cell.alignment = Alignment(horizontal="center", vertical="center")
        c = end_c + 1
    sheet.row_dimensions[row].height = 16


def status_dot_run(color: str):
    """One coloured-bullet run, for building a ``CellRichText`` status indicator."""
    from openpyxl.cell.rich_text import TextBlock
    from openpyxl.cell.text import InlineFont
    return TextBlock(InlineFont(color=color, b=True, sz=9), "●")


def dot_label_cell(sheet, row: int, col: int, parts: list[tuple[str, str]], *, comment: str | None = None) -> None:
    """Writes a cell made of ``(color, label)`` pairs as "<dot> label  <dot> label  ...", each dot
    coloured by its own status. Falls back to plain text when there is exactly one part, so a
    single-equipment or single-status cell stays a normal string rather than rich text."""
    from openpyxl.cell.rich_text import CellRichText, TextBlock
    from openpyxl.cell.text import InlineFont

    cell = sheet.cell(row, col)
    if not parts:
        cell.value = "—"
        return
    if len(parts) == 1:
        color, label = parts[0]
        cell.value = f"● {label}"
        cell.font = Font(color=color, bold=True, size=9)
        return
    runs = []
    for index, (color, label) in enumerate(parts):
        if index:
            runs.append(TextBlock(InlineFont(sz=9), "   "))
        runs.append(status_dot_run(color))
        runs.append(TextBlock(InlineFont(sz=9, color=INK), f" {label}"))
    cell.value = CellRichText(*runs)
    if comment:
        cell.comment = Comment(comment, "Solar91")
