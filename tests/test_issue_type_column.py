"""The register's "Type" column: the ticket's urgency, set here and shown as a traffic light.

Background. ``Issue.severity`` has existed all along but was never shown: every ticket was filed
as Medium and the register deliberately offered no way to change it. On 2026-12-28 it became the
"Type" column -- three levels, editable by the O&M Head and the ticket's Assignee, with Critical
floating to the top of the default order.

Two things make this more than a new column:

* "Low" used to be an **alias** for Medium. It is now a level of its own, so a stored Low row
  stops reading as Medium. "High" is still folded into Critical.
* Urgency now outranks equipment in the default order, which is the point of marking a ticket
  Critical -- but only in the default order. A sort the user asked for still wins.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from app.core.models import Issue, IssueHistory, Plant, UserPlantAssignment
from tests.conftest import login_user, seed_work_categories

ROOT = Path(__file__).resolve().parents[1]
ISSUES_JS = (ROOT / "assets/js/site-issues.js").read_text(encoding="utf-8")
ISSUES_CSS = (ROOT / "assets/css/site-issues.css").read_text(encoding="utf-8")


def _plant(db, code="TYP01"):
    plant = Plant(site_code=code, plant_name="Type Plant", status="active")
    db.add(plant); db.commit(); db.refresh(plant)
    return plant


def _issue(db, plant, ticket="TYP-1", severity="Medium", status="Open"):
    issue = Issue(ticket_no=ticket, plant_id=plant.id, vertical="Inverter",
                  description="Needs a level", severity=severity, status=status)
    db.add(issue); db.commit(); db.refresh(issue)
    return issue


# ── Who may change it ──────────────────────────────────────────────────────────────────────

def test_the_head_can_change_a_tickets_type(client, db):
    plant = _plant(db)
    seed_work_categories(db)
    login_user(client, db)
    issue = _issue(db, plant)
    r = client.patch(f"/api/issues/{issue.id}", json={"severity": "Critical"})
    assert r.status_code == 200, r.text
    assert r.json()["severity"] == "Critical"
    db.refresh(issue)
    assert issue.severity == "Critical"


def test_the_assigned_assignee_can_change_their_own_tickets_type(client, db):
    plant = _plant(db)
    seed_work_categories(db)
    head = login_user(client, db)
    issue = _issue(db, plant)
    assignee = login_user(client, db, role="Assignee", name="Owner", email="owner@example.com")
    db.add(UserPlantAssignment(user_id=assignee.id, plant_id=plant.id))
    issue.assigned_to = assignee.id
    issue.assignee_text = assignee.display_name
    db.commit()
    r = client.patch(f"/api/issues/{issue.id}", json={"severity": "Low"})
    assert r.status_code == 200, r.text
    assert r.json()["severity"] == "Low"
    assert head is not None  # the head created it; the assignee changed it


@pytest.mark.parametrize("role", ["Supervisor", "Site Engineer", "Viewer", "Administration"])
def test_no_other_role_can_change_a_tickets_type(client, db, role):
    plant = _plant(db)
    seed_work_categories(db)
    login_user(client, db)
    issue = _issue(db, plant)
    login_user(client, db, role=role, name=f"Other {role}", email=f"{role}@example.com".lower())
    r = client.patch(f"/api/issues/{issue.id}", json={"severity": "Critical"})
    assert r.status_code == 403
    db.refresh(issue)
    assert issue.severity == "Medium", "a rejected request must not change the stored level"


def test_an_unknown_level_is_rejected(client, db):
    plant = _plant(db)
    seed_work_categories(db)
    login_user(client, db)
    issue = _issue(db, plant)
    r = client.patch(f"/api/issues/{issue.id}", json={"severity": "Urgent"})
    assert r.status_code == 422


# ── It is written to the ticket's history ──────────────────────────────────────────────────

def test_a_type_change_is_recorded_with_its_before_and_after(client, db):
    plant = _plant(db)
    seed_work_categories(db)
    login_user(client, db)
    issue = _issue(db, plant)
    client.patch(f"/api/issues/{issue.id}", json={"severity": "Critical"})

    entries = db.query(IssueHistory).filter_by(issue_id=issue.id, action="issue.edited").all()
    assert len(entries) == 1
    changes = entries[0].metadata_json["changes"]
    assert changes["severity"] == {"before": "Medium", "after": "Critical"}


def test_resaving_the_same_level_records_nothing(client, db):
    plant = _plant(db)
    seed_work_categories(db)
    login_user(client, db)
    issue = _issue(db, plant, severity="Critical")
    r = client.patch(f"/api/issues/{issue.id}", json={"severity": "Critical"})
    assert r.status_code == 200
    assert db.query(IssueHistory).filter_by(issue_id=issue.id, action="issue.edited").count() == 0


def test_a_legacy_high_row_is_rewritten_to_critical_once_and_the_rewrite_is_logged(client, db):
    """"High" displays as Critical but is still stored as High until something saves the ticket.

    The drawer never sends this on its own -- it compares against the normalised level, so an
    untouched Type is simply absent from the payload (see the drawer test below). When the level
    IS set explicitly, storing the canonical value and logging the rewrite is the honest outcome:
    the stored column really did change.
    """
    plant = _plant(db)
    seed_work_categories(db)
    login_user(client, db)
    issue = _issue(db, plant, severity="High")
    r = client.patch(f"/api/issues/{issue.id}", json={"severity": "Critical"})
    assert r.status_code == 200
    db.refresh(issue)
    assert issue.severity == "Critical"
    entries = db.query(IssueHistory).filter_by(issue_id=issue.id, action="issue.edited").all()
    assert len(entries) == 1
    assert entries[0].metadata_json["changes"]["severity"] == {"before": "High", "after": "Critical"}

    # And it settles: a second identical save is a no-op.
    client.patch(f"/api/issues/{issue.id}", json={"severity": "Critical"})
    assert db.query(IssueHistory).filter_by(issue_id=issue.id, action="issue.edited").count() == 1


# ── Filtering by level ─────────────────────────────────────────────────────────────────────

def test_each_level_filters_to_itself(client, db):
    plant = _plant(db)
    login_user(client, db)
    db.add_all([
        Issue(ticket_no="T-C", plant_id=plant.id, vertical="Inverter", description="x", severity="Critical", status="Open"),
        Issue(ticket_no="T-M", plant_id=plant.id, vertical="Inverter", description="x", severity="Medium", status="Open"),
        Issue(ticket_no="T-L", plant_id=plant.id, vertical="Inverter", description="x", severity="Low", status="Open"),
    ]); db.commit()
    for level, expected in (("Critical", "T-C"), ("Medium", "T-M"), ("Low", "T-L")):
        rows = client.get("/api/issues", params={"severity": level, "site_code": plant.site_code}).json()
        assert [r["ticket_no"] for r in rows] == [expected], level


# ── The column itself ──────────────────────────────────────────────────────────────────────

def test_the_column_sits_between_the_action_log_and_the_issue_id():
    order = [line for line in ISSUES_JS.splitlines() if 'key: "' in line and "label:" in line]
    keys = [line.split('key: "')[1].split('"')[0] for line in order]
    assert "type" in keys, "the Type column must exist"
    assert keys.index("type") == keys.index("current") + 1
    assert keys.index("type") == keys.index("id") - 1


def test_the_column_sorts_by_urgency_not_alphabetically():
    """A..Z would read Critical, Low, Medium -- Low in the wrong place."""
    assert '{ key: "type", label: "Type", sort: severityRank }' in ISSUES_JS
    assert 'var SEVERITY_LEVELS = ["Critical", "Medium", "Low"];' in ISSUES_JS


def test_the_column_offers_the_same_dropdown_and_sort_arrows_as_the_others():
    filterable = ISSUES_JS.split("var FILTERABLE_ISSUE_COLUMNS = [")[1].split("]")[0]
    assert '"type"' in filterable


def test_the_filter_menu_lists_every_level_even_when_the_page_has_none():
    assert 'if (key === "type") {' in ISSUES_JS
    assert "return SEVERITY_LEVELS.slice();" in ISSUES_JS


def test_each_level_has_its_own_traffic_light():
    for level in ("critical", "medium", "low"):
        assert f".ep-issues__type--{level}" in ISSUES_CSS
        assert f".ep-issues__type--{level} i" in ISSUES_CSS
    # Colour is never the only signal: the word is in the cell beside the dot.
    assert "'<i aria-hidden=\"true\"></i>' + escape(level)" in ISSUES_JS


def test_high_is_shown_as_critical_rather_than_as_an_unknown_level():
    assert 'if (value.toLowerCase() === "high") return "Critical";' in ISSUES_JS


# ── Ordering ───────────────────────────────────────────────────────────────────────────────

def test_critical_floats_above_equipment_rank_in_the_default_order():
    assert "var severityOrder = state.sort === \"priority\" ? severityRank(a) - severityRank(b) : 0;" in ISSUES_JS
    # Severity is the FIRST term, ahead of equipmentRank.
    comparator = ISSUES_JS.split("var severityOrder")[1].split(";")[1]
    assert "severityOrder ||" in comparator
    assert comparator.index("severityOrder") < comparator.index("equipmentRank")


def test_a_sort_the_user_chose_still_wins():
    """The severity term is inside the `state.sort === "priority"` default branch only, and the
    column sort is applied after it."""
    assert "global.Solar91PortalSort.apply(rows, state.columnSort, COLUMNS)" in ISSUES_JS
    assert 'state.sort === "priority" ? severityRank(a) - severityRank(b) : 0' in ISSUES_JS


# ── The editor ─────────────────────────────────────────────────────────────────────────────

def test_the_edit_drawer_offers_type_below_status():
    status_at = ISSUES_JS.index("'<label class=\"ep-issues__wizard-field\">Status'")
    type_at = ISSUES_JS.index("'<label class=\"ep-issues__wizard-field\">Type'")
    assert status_at < type_at, "Type belongs below Status in the drawer"
    assert '<select name="severity"' in ISSUES_JS


def test_the_drawer_compares_against_the_normalised_level():
    """Otherwise a stored "High" is reported as a change to Critical on every save."""
    assert "severity: severityOf(issue)" in ISSUES_JS
    assert 'severity: read("severity") || severityOf(issue)' in ISSUES_JS


def test_every_register_column_has_a_width_and_the_widths_fill_the_table():
    """The register is table-layout: fixed inside a wrapper that clips overflow. A column with no
    width rule gets no room at all: adding Type without rebalancing hid the Edit column, the
    twelfth, off the right edge. Every column in COLUMNS (the last, "action", is the Edit pencil)
    must have a width, and together they must come to exactly 100%."""
    import re
    block = ISSUES_JS[ISSUES_JS.index("var COLUMNS = ["):]
    block = block[:block.index("];")]
    expected = len(re.findall(r"\{\s*key:", block))
    assert expected == 12 and '{ key: "action"' in block
    widths = {int(n): int(w) for n, w in re.findall(
        r"\.ep-issues__table td:nth-child\((\d+)\) \{ width: (\d+)%; \}", ISSUES_CSS)}
    assert sorted(widths) == list(range(1, expected + 1)), widths
    assert sum(widths.values()) == 100
    assert f".ep-issues__table td:nth-child({expected}) {{ text-align: center; }}" in ISSUES_CSS


def test_type_lamps_are_red_dark_amber_and_light_grey_with_black_text():
    """Requested look: a round lamp with a dark rim on a tinted tile, the level in black capitals
    beneath. Low is light grey (not amber), and the word is black for every level."""
    block = ISSUES_CSS[ISSUES_CSS.index(".ep-issues__type {"):]
    block = block[:block.index(".ep-issues__table-wrap {")]
    assert "flex-direction: column;" in block and "text-transform: uppercase;" in block
    assert "color: #111;" in block
    assert "border: 2.5px solid #2b2b2b;" in block and "border-radius: 50%;" in block
    assert ".ep-issues__type--critical i { background: #ec1c24; }" in block
    assert ".ep-issues__type--medium i   { background: #c47a0a; }" in block
    assert ".ep-issues__type--low i      { background: #d3d6d9; }" in block
    # No level overrides the black label colour.
    for level in ("critical", "medium", "low"):
        rule = block[block.index(f".ep-issues__type--{level} "):].split("}")[0]
        assert "color:" not in rule.replace("background", "")
