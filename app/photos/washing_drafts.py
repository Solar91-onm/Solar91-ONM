"""Stable references for Before photos saved before a Module Cleaning record exists."""
from datetime import date
from uuid import UUID


def washing_draft_ref(plant_id: UUID, report_date: date) -> str:
    return f"{plant_id}|{report_date.isoformat()}"


def parse_washing_draft_ref(value: str) -> tuple[UUID, date]:
    try:
        plant_text, date_text = value.split("|", 1)
        plant_id = UUID(plant_text)
        report_date = date.fromisoformat(date_text)
    except (ValueError, TypeError):
        raise ValueError("Invalid Module Cleaning photo draft") from None
    if report_date.isoformat() != date_text:
        raise ValueError("Invalid Module Cleaning photo draft")
    return plant_id, report_date
