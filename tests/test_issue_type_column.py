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

def test_only_critical_floats_above_equipment_rank_in_the_default_order():
    """Critical goes to the top; Medium and Low are not ranked against each other and keep the
    equipment/category priority order. Among Critical tickets, that same priority applies."""
    assert "var severityOrder = state.sort === \"priority\" ? isCritical(b) - isCritical(a) : 0;" in ISSUES_JS
    assert 'return severityOf(issue) === "Critical" ? 1 : 0;' in ISSUES_JS
    assert "severityRank(a) - severityRank(b)" not in ISSUES_JS
    # Severity is the FIRST term, ahead of equipmentRank.
    comparator = ISSUES_JS.split("var severityOrder")[1].split(";")[1]
    assert "severityOrder ||" in comparator
    assert comparator.index("severityOrder") < comparator.index("equipmentRank")


def test_a_sort_the_user_chose_still_wins():
    """The severity term is inside the `state.sort === "priority"` default branch only, and the
    column sort is applied after it."""
    assert "global.Solar91PortalSort.apply(rows, state.columnSort, COLUMNS)" in ISSUES_JS
    assert 'state.sort === "priority" ? isCritical(b) - isCritical(a) : 0' in ISSUES_JS
    # The Type column's own arrows still order all three levels.
    assert '{ key: "type", label: "Type", sort: severityRank }' in ISSUES_JS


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


def test_type_lamps_are_soft_red_light_yellow_and_light_grey_gradients_with_black_text():
    """Requested look: a round lamp with a dark rim on a tinted tile, the level in black capitals
    beneath. Low is light grey (not amber), and the word is black for every level."""
    block = ISSUES_CSS[ISSUES_CSS.index(".ep-issues__type {"):]
    block = block[:block.index(".ep-issues__table-wrap {")]
    assert "flex-direction: column;" in block and "text-transform: uppercase;" in block
    assert "color: #111;" in block
    # The lamp and its word were both cut by a fifth (20px/11px before), so the rim came down
    # with them; what matters here is that it is still a dark rim on a full circle.
    assert "border: 2px solid #2b2b2b;" in block and "border-radius: 50%;" in block
    assert "width: 16px;" in block and "height: 16px;" in block
    assert "font-size: 8.8px;" in block
    # ...but never below the portal's legible-type floor on a phone.
    assert "@media (max-width: 760px) {\n  .ep-issues__type { font-size: 11px; }" in ISSUES_CSS
    # Each lamp is a soft radial gradient that settles on the level's colour, which is also
    # its fallback fill.
    for level, colour in (("critical", "#ec1c24"), ("medium", "#ffe566"), ("low", "#d3d6d9")):
        rule = block[block.index(f".ep-issues__type--{level} i"):].split("}")[0]
        assert "radial-gradient(circle at 34% 30%" in rule, rule
        assert f"{colour} 82%)" in rule and f"background-color: {colour};" in rule, rule
    # No level overrides the black label colour.
    for level in ("critical", "medium", "low"):
        rule = block[block.index(f".ep-issues__type--{level} "):].split("}")[0]
        assert "color:" not in rule.replace("background-color", "").replace("background", "")


def test_type_heading_and_lamps_are_centred_on_the_same_line():
    """The heading used to start at the column's left edge while the lamps sat further right."""
    import re
    assert ".ep-issues__table td:nth-child(10) { text-align: center; }" in ISSUES_CSS
    assert ".ep-issues__table th:nth-child(10) .ep-sort { justify-content: center; }" in ISSUES_CSS
    # Out of the flow, so the arrows and filter button cannot push the word off centre.
    assert ".ep-issues__table th:nth-child(10) .ep-issues__filter-toggle { position: absolute; right: 0; }" in ISSUES_CSS
    assert ".ep-issues__table th:nth-child(10) .ep-sort__arrows { position: absolute; right: 15px; }" in ISSUES_CSS
    # Those rules are positional, so Type has to stay the tenth column.
    block = ISSUES_JS[ISSUES_JS.index("var COLUMNS = ["):]
    keys = re.findall(r'\{ key: "([a-zA-Z]+)"', block[:block.index("];")])
    assert keys[9] == "type", keys


# ── Raising a ticket ───────────────────────────────────────────────────────────────────────

def test_raising_a_ticket_asks_for_type_and_requires_it():
    """Whoever raises a ticket (a Site Engineer included) chooses its Type; nothing defaults it."""
    assert 'severity: "",' in ISSUES_JS                       # the draft starts with no Type
    assert '<select name="severity" required data-wizard-severity>' in ISSUES_JS
    assert ">Select type</option>" in ISSUES_JS
    assert '"problem", "severity", "assignee"].forEach' in ISSUES_JS   # kept across Back / Next
    assert 'validationMessage = "Choose the Type: Critical, Medium or Low."' in ISSUES_JS
    assert "severity: draft.severity," in ISSUES_JS
    assert 'severity: "Medium",\n      assigned_to' not in ISSUES_JS


def test_a_site_engineer_can_raise_a_ticket_with_the_type_they_chose(client, db):
    plant = _plant(db, "TYPRAISE")
    engineer = login_user(client, db, role="Site Engineer", name="Raise Engineer", email="raise-eng@example.com")
    db.add(UserPlantAssignment(user_id=engineer.id, plant_id=plant.id, assignment_role="Site Engineer"))
    db.commit()
    seed_work_categories(db)
    for level in ("Critical", "Medium", "Low"):
        response = client.post("/api/issues", json={
            "plant_id": str(plant.id), "description": f"{level} raised by engineer", "severity": level,
        })
        assert response.status_code in (200, 201), response.text
        assert response.json()["severity"] == level


# ── Critical first, across pages ───────────────────────────────────────────────────────────

def test_a_critical_ticket_leads_the_first_page_however_many_tickets_there_are(client, db):
    """The register loads 200 rows at a time. Ordering only the loaded rows left a Critical ticket
    on low-priority equipment on page two, so the server has to put it first before paging."""
    from datetime import datetime, timedelta, timezone
    login_user(client, db)
    plant = _plant(db, "TYPPAGE")
    now = datetime.now(timezone.utc)
    def add(ticket, severity, vertical, hours_ago):
        db.add(Issue(ticket_no=ticket, plant_id=plant.id, description="x", severity=severity, status="Open",
                     vertical=vertical, occurred_at=now, created_at=now - timedelta(hours=hours_ago)))
    for n in range(210):
        add(f"PG-{n:03}", "Medium", "Inverter", 500 - n)
    add("PG-LOW-INV", "Low", "Inverter", 600)       # older than every Medium Inverter ticket
    add("PG-MED-CCTV", "Medium", "CCTV", 700)
    add("PG-CRIT-CCTV", "Critical", "CCTV", 2)
    add("PG-HIGH-CCTV", "High", "CCTV", 1)          # legacy spelling of Critical
    add("PG-CRIT-INV", "Critical", "Inverter", 0)
    db.commit()

    first = [r["ticket_no"] for r in client.get("/api/issues?limit=200&offset=0&status=open").json()]
    second = [r["ticket_no"] for r in client.get("/api/issues?limit=200&offset=200&status=open").json()]
    # Critical first, by equipment priority among themselves, then age.
    assert first[:3] == ["PG-CRIT-INV", "PG-CRIT-CCTV", "PG-HIGH-CCTV"]
    # Low is not pushed below Medium: same equipment, older ticket, so it comes first.
    assert first[3] == "PG-LOW-INV"
    assert second[-1] == "PG-MED-CCTV"
    assert len(first) == 200 and len(set(first + second)) == 215


def test_the_health_panel_uses_the_same_three_levels():
    panel = (ROOT / "assets/js/inverter-health.js").read_text(encoding="utf-8")
    assert 'const SEVERITY_RANK = ["Critical", "Medium", "Low"];' in panel
    assert "rows.map(foldSeverity)" in panel
    assert "High: 0" not in panel and '"High"' not in panel.replace('"High" is an old spelling', "")
