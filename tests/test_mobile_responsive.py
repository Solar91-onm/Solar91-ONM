"""The whole portal, on a phone, measured in a real browser.

What this covers, and why it is shaped this way
-----------------------------------------------
Every other frontend test in this suite reads JS or CSS source. None of them can see that a
register laid out 510px wide inside a 360px card, or that the Module Cleaning month bar pushed
Today off the right edge, or that the page behind an open sheet still scrolled. All three were
real defects in the shipped portal and all three were found by running these tests.

The sweep opens every navigation route the sidebar offers -- discovered from the sidebar's own
`[data-nav]` buttons and from `Solar91PortalNav`, not from a list written here -- at eight
viewports, and asserts:

  * the document never scrolls sideways;
  * nothing is clipped past the right edge unless its own scroller carries it;
  * the page actually rendered content;
  * no JavaScript error was raised getting there.

Role tests repeat the sweep for a Site Engineer, an Assignee and a Supervisor, and check that a
role is offered exactly the routes its permissions allow -- a mobile layout must never be made
to work by widening what someone can open.

Running these alone:
    python -m pytest -q tests/test_mobile_responsive.py
    python -m pytest -q tests/test_mobile_responsive.py -k "320 or 390"
Chromium is required: python -m playwright install chromium
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.core.models import (BomItem, Issue, MovableAsset, PMCyclePlan, Plant,
                             PlantDailyGeneration, RequirementTicket, User,
                             UserPlantAssignment, WashingConfig, WashingDailyReport,
                             WashingTable)
from app.photos.router import (PM_CHECKPOINT_SLOTS, WASHING_AFTER_SLOTS, WASHING_SLOTS,
                               WASHING_STAFF_SLOTS)
from tests.conftest import login_user, seed_work_categories
from tests.mobile_portal import (PHONE_VIEWPORTS, VIEWPORTS, chromium, click_nav,
                                 measure_layout, measure_modal, measure_overflow, open_portal,
                                 portal_server, select_plant_page, select_view)

PLANT_CODE = "QAS01"
SECOND_PLANT_CODE = "QAS02"


# ── fixtures ────────────────────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def browser():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        launched = chromium(playwright)
        try:
            yield launched
        finally:
            launched.close()


@pytest.fixture
def portal(db, client):
    """A seeded portal served on a loopback port, signed in as the O&M Head."""
    login_user(client, db, role="O&M Head", name="QA O&M Head", email="head@example.invalid")
    seed_portal(db)
    with portal_server() as base_url:
        yield base_url


def seed_portal(db) -> None:
    """Enough real data for every route to render something a person could act on."""
    from app.pmplan.tracking import PMTrackingActivity

    today = date.today()
    month = today.strftime("%Y-%m")
    seed_work_categories(db)
    head = db.scalar(select(User).where(User.role == "O&M Head"))
    plants = []
    for index, (code, name) in enumerate(((PLANT_CODE, "QA Solar One"),
                                          (SECOND_PLANT_CODE, "QA Solar Two"))):
        plant = Plant(site_code=code, plant_name=name, status="active", district="Jaipur",
                      discom="JVVNL", location="Site access road",
                      address="Village road, Jaipur, Rajasthan 302001",
                      dc_capacity_kw=2500 + index * 100, ac_capacity_kw=2000 + index * 100,
                      commissioned_on=today - timedelta(days=900),
                      supervisor="QA Supervisor", assigned_engineer="QA Engineer")
        db.add(plant)
        plants.append(plant)
    db.flush()
    for plant in plants:
        db.add(WashingConfig(plant_id=plant.id, tables_per_cycle=6, frequency_days=14,
                             assigned_user_id=head.id if head else None, active=True))
        db.add_all([WashingTable(legacy_id=f"{plant.site_code}-T{n:02d}", plant_id=plant.id,
                                 inverter_no=1 + (n - 1) // 3, table_code=f"T{n:02d}")
                    for n in range(1, 19)])
        db.add_all([
            WashingDailyReport(
                plant_id=plant.id, cycle_month=month, cycle_no=1,
                report_date=today - timedelta(days=offset), job_status="Done", tables_cleaned=3,
                cleaned_table_codes=[f"T{n:02d}" for n in range(1 + offset * 3, 4 + offset * 3)],
                reported_by="QA Engineer", review_status="Confirmed", remarks="Routine cleaning")
            for offset in (1, 2)])
        db.add_all([MovableAsset(plant_id=plant.id, part=part, units=units)
                    for part, units in (("Spare inverter card", 2), ("Cleaning brush", 12),
                                        ("Safety harness", 4))])
        db.add_all([
            BomItem(plant_id=plant.id, item_name=f"PV module 545 Wp variant {n}",
                    maker="QA Maker", supplier="QA Supplier", quantity=1000 + n, unit="Nos.",
                    section="PV Section", section_order=1, sort_order=n,
                    specs="Monocrystalline PERC half-cut", test_report="TR-001",
                    warranty_cert="WC-001", invoice="INV-001")
            for n in range(1, 7)])
        db.add_all([PlantDailyGeneration(plant_id=plant.id,
                                         report_date=today - timedelta(days=offset),
                                         generation_kwh=9000 + offset * 25, cuf_gen=18)
                    for offset in range(1, 40)])
        db.add(PMCyclePlan(plant_id=plant.id, phases=[], notes=""))
    main = plants[0]
    for n, (status, severity) in enumerate((("Open", "High"), ("In Progress", "Medium"),
                                            ("Resolved", "Low"), ("Open", "Critical")), 1):
        db.add(Issue(ticket_no=f"QA-ISS-{n:03d}", plant_id=main.id,
                     description=f"Inverter {n} string current deviation seen on inspection",
                     vertical="Inverter", severity=severity, status=status,
                     occurred_at=today - timedelta(days=n)))
    db.add_all([RequirementTicket(ticket_no=f"QA-REQ-{n:03d}", plant_id=main.id,
                                  site_code=main.site_code, demand_count=n + 1,
                                  description=f"Spare stock for inverter {n} before next PM cycle",
                                  priority="Medium", status="Open")
                for n in (1, 2)])
    from app.pmplan.tracking import CHECKLISTS

    db.add_all([
        PMTrackingActivity(plant_id=main.id, equipment=name,
                           equipment_id=f"{name[:3].upper().strip()}-{index:02d}",
                           scheduled_on=today - timedelta(days=1))
        for index, name in enumerate(list(CHECKLISTS)[:3], 1)])
    # One activity already recorded and approved, inside the month the calendar opens on, so the
    # Recorded PM screen exists to be measured. Without it that screen is simply absent and the
    # sweep below skipped it -- a skip that reads as a pass.
    recorded_equipment = list(CHECKLISTS)[0]
    now = datetime.now(timezone.utc)
    db.add(PMTrackingActivity(
        plant_id=main.id, equipment=recorded_equipment,
        equipment_id=f"{recorded_equipment[:3].upper().strip()}-99",
        scheduled_on=today.replace(day=1) + timedelta(days=1), status="Approved",
        checklist=[{"id": f"recorded-{n}", "task": task, "result": "OK", "note": ""}
                   for n, task in enumerate(CHECKLISTS[recorded_equipment][:4], 1)],
        inspected_on=today.replace(day=1) + timedelta(days=1),
        submitted_by=head.id if head else None,
        submitted_name=head.display_name if head else "QA Engineer", submitted_at=now,
        reviewed_by=head.id if head else None,
        reviewed_name=head.display_name if head else "QA O&M Head", reviewed_at=now,
        remarks="Seeded record so the Recorded PM screen can be measured."))
    db.commit()


def scope_to_plant(db, user, code=PLANT_CODE, role="Site Engineer") -> None:
    plant = db.scalar(select(Plant).where(Plant.site_code == code))
    db.add(UserPlantAssignment(user_id=user.id, plant_id=plant.id, assignment_role=role))
    db.commit()


# Routes are expressed as instructions, not as a hard-coded list of pages: each one is opened
# the way the portal itself offers it, so a route that is renamed or withdrawn shows up here as
# a skip rather than as a false pass.
ROUTES = [
    ("Dashboard", "nav", "overview"),
    ("Info", "view", ("details", None)),
    ("Info (explicit info section)", "view", ("details", "info")),
    ("Health (site issues)", "view", ("details", "health")),
    ("Design/MDL", "view", ("details", "design-mdl")),
    ("Liasoning", "view", ("details", "liasoning")),
    ("BOM", "view", ("details", "bom")),
    ("Preventive Maintenance", "view", ("pm", None)),
    ("Module Cleaning", "view", ("washing", None)),
    ("Movable Assets", "view", ("movable-assets", None)),
    ("Plant · Info & Health", "plant", (PLANT_CODE, "details")),
    ("Plant · Preventive Maintenance", "plant", (PLANT_CODE, "pm")),
    ("Plant · Module Cleaning", "plant", (PLANT_CODE, "washing")),
    ("Plant · Movable Assets", "plant", (PLANT_CODE, "movable-assets")),
    ("Requirements", "nav", "requirements"),
    ("Security", "nav", "security"),
    ("Settings", "nav", "settings"),
]


def open_route(page, kind, target) -> str:
    if kind == "nav":
        return click_nav(page, target)
    if kind == "view":
        return select_view(page, target[0], target[1])
    return select_plant_page(page, target[0], target[1])


def sweep(page, errors, settle=1300):
    """Open every route in turn and return what each one measured."""
    results = []
    for label, kind, target in ROUTES:
        before = len(errors)
        outcome = open_route(page, kind, target)
        if outcome != "ok":
            results.append((label, {"skipped": outcome}))
            continue
        page.wait_for_timeout(settle)
        measured = measure_overflow(page)
        measured["errors"] = errors[before:]
        results.append((label, measured))
    return results


def assert_clean(results, viewport_label):
    problems = []
    for label, measured in results:
        if "skipped" in measured:
            continue
        if measured["documentOverflow"] > 1:
            problems.append(f"{label}: page scrolls sideways by "
                            f"{measured['documentOverflow']}px at {viewport_label}")
        if measured["clipped"]:
            problems.append(f"{label}: clipped past the right edge at {viewport_label}: "
                            + ", ".join(f"{item['element']} +{item['over']}px"
                                        for item in measured["clipped"]))
        if measured["mainTextLength"] < 20:
            problems.append(f"{label}: no content rendered at {viewport_label} "
                            f"(main text length {measured['mainTextLength']})")
        if measured["errors"]:
            problems.append(f"{label}: JavaScript error at {viewport_label}: {measured['errors']}")
    assert not problems, "\n".join(problems)


# ── the sweep ───────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("label,width,height", VIEWPORTS, ids=[entry[0] for entry in VIEWPORTS])
def test_every_route_fits_the_viewport(browser, portal, label, width, height):
    """No route may scroll the page sideways, clip content, render nothing, or throw."""
    with open_portal(browser, portal, width, height) as (page, errors):
        results = sweep(page, errors)
        opened = [name for name, measured in results if "skipped" not in measured]
        assert len(opened) >= 15, f"only {len(opened)} of {len(ROUTES)} routes opened: {results}"
        assert_clean(results, label)


def test_landscape_phone_keeps_every_route_usable(browser, portal):
    """A phone turned sideways is 844x390, not a small desktop."""
    with open_portal(browser, portal, 844, 390) as (page, errors):
        assert_clean(sweep(page, errors), "844x390 landscape")


# ── roles ───────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("role,visible,hidden", [
    # Spare Parts carries each plant's equipment numbers now, which a Site Engineer keeps up to
    # date for their own plant, so the page is offered to them; the server scopes what it shows.
    ("Site Engineer", ["view:pm", "view:washing", "view:movable-assets", "requirements", "spare-parts"],
     ["security"]),
    ("Supervisor", ["view:details", "view:pm", "view:washing", "requirements", "spare-parts"],
     ["security"]),
    ("Assignee", ["view:details", "view:pm", "view:washing", "security"], []),
])
def test_a_role_is_offered_exactly_its_own_routes_on_a_phone(browser, db, client, role,
                                                             visible, hidden):
    user = login_user(client, db, role=role, name=f"QA {role}",
                      email=f"{role.replace(' ', '').lower()}@example.invalid")
    seed_portal(db)
    if role in {"Site Engineer", "Supervisor"}:
        scope_to_plant(db, user, role=role)
    with portal_server() as base_url:
        with open_portal(browser, base_url, 390, 844) as (page, errors):
            offered = page.evaluate("""() => {
                const nav = document.getElementById('portal-primary-nav');
                return [...nav.querySelectorAll('[data-nav]')]
                    .filter(button => !button.hasAttribute('hidden'))
                    .map(button => button.dataset.nav);
            }""")
            for target in visible:
                assert target in offered, f"{role} cannot reach {target}: offered {offered}"
            for target in hidden:
                assert target not in offered, f"{role} must not be offered {target}"
            results = sweep(page, errors, settle=1000)
            assert_clean(results, f"390x844 as {role}")


# ── navigation drawer ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("label,width,height", PHONE_VIEWPORTS,
                         ids=[entry[0] for entry in PHONE_VIEWPORTS])
def test_the_drawer_opens_reaches_every_tab_and_closes(browser, portal, label, width, height):
    with open_portal(browser, portal, width, height) as (page, _errors):
        toggle = page.query_selector("[data-mobile-nav-toggle]")
        assert toggle is not None, "a phone needs the drawer toggle"
        assert page.evaluate(
            "() => getComputedStyle(document.querySelector('[data-mobile-nav-toggle]')).display"
        ) != "none", f"the drawer toggle is not shown at {label}"
        toggle.click()
        page.wait_for_timeout(450)
        assert page.get_attribute("[data-mobile-nav-toggle]", "aria-expanded") == "true"
        # Open every collapsed section the way a person does, then require that every
        # permitted tab is on screen and tall enough to tap.
        page.evaluate("""() => {
            document.querySelectorAll('.ep-nav-group__toggle').forEach(node => node.click());
        }""")
        page.wait_for_timeout(350)
        page.evaluate("""() => {
            document.querySelectorAll('[data-details-toggle]').forEach(node => node.click());
        }""")
        page.wait_for_timeout(350)
        items = page.evaluate("""() => {
            const nav = document.getElementById('portal-primary-nav');
            return [...nav.querySelectorAll('[data-nav]')]
                .filter(button => !button.hasAttribute('hidden'))
                .map(button => {
                    const box = button.getBoundingClientRect();
                    return {nav: button.dataset.nav, width: Math.round(box.width),
                            height: Math.round(box.height), right: Math.round(box.right),
                            viewport: window.innerWidth};
                });
        }""")
        unreachable = [item for item in items
                       if item["width"] == 0 or item["right"] > item["viewport"] + 1]
        assert not unreachable, f"tabs unreachable in the drawer at {label}: {unreachable}"
        tiny = [item for item in items if item["height"] < 40]
        assert not tiny, f"tabs too short to tap at {label}: {tiny}"
        page.keyboard.press("Escape")
        page.wait_for_timeout(300)
        assert page.get_attribute("[data-mobile-nav-toggle]", "aria-expanded") == "false", \
            "Escape must close the drawer"


def test_browser_back_and_forward_still_move_between_pages(browser, portal):
    with open_portal(browser, portal, 390, 844) as (page, _errors):
        select_view(page, "washing", None)
        page.wait_for_timeout(1200)
        select_view(page, "pm", None)
        page.wait_for_timeout(1200)
        page.go_back()
        page.wait_for_timeout(1200)
        title_after_back = page.inner_text("[data-topbar-title]")
        page.go_forward()
        page.wait_for_timeout(1200)
        title_after_forward = page.inner_text("[data-topbar-title]")
        assert title_after_back != title_after_forward, (
            "Back and Forward landed on the same page: history is not driving navigation "
            f"({title_after_back!r} both times)")
        assert page.query_selector(".ep-page__inner").inner_text().strip(), \
            "history navigation left an empty page"


# ── photo capture surfaces ──────────────────────────────────────────────────────

@pytest.mark.parametrize("label,width,height", [("320x568", 320, 568), ("390x844", 390, 844)])
def test_module_cleaning_record_sheet_offers_every_photo_slot_on_a_phone(browser, portal, label,
                                                                         width, height):
    """Every slot a day takes -- two Before, three After, one Staff Entry, one Staff Exit --
    on screen, inside a sheet that fits."""
    with open_portal(browser, portal, width, height) as (page, errors):
        assert select_plant_page(page, PLANT_CODE, "washing") == "ok"
        page.wait_for_timeout(2200)
        opened = page.evaluate("""() => {
            const button = document.querySelector('[data-calendar-action="open-record"]');
            if (!button) return 'no Record module cleaning button';
            button.click();
            return 'ok';
        }""")
        assert opened == "ok", opened
        page.wait_for_timeout(2000)
        fit = measure_modal(page, "[data-calendar-record-modal] .ep-calendar__dialog")
        assert not fit.get("missing"), fit
        assert fit["fitsWidth"] and fit["fitsHeight"], f"the Record sheet does not fit {label}: {fit}"
        assert fit["hasInnerScroller"], "the Record sheet must scroll inside itself, not clip"
        assert fit["pageLocked"], "the page behind the open Record sheet must not scroll"
        assert not fit["offscreenControls"], f"controls off screen at {label}: {fit}"
        slots = page.evaluate("""() => {
            const panel = document.querySelector('.ep-calendar__photo-panel');
            const rows = [...document.querySelectorAll('.ep-calendar__photo-row')];
            const slots = [...document.querySelectorAll('.ep-calendar__photo-slot')];
            return {
                rows: rows.length,
                perRow: [...new Set(rows.map(row =>
                    row.querySelectorAll('.ep-calendar__photo-slot').length))],
                clipped: slots.filter(slot =>
                    slot.getBoundingClientRect().right > window.innerWidth + 1).length,
                captureControls: document.querySelectorAll(
                    '[data-record-draft-photo], [data-washing-photo-file]').length,
                // The sheet lists every day of the month, each with its own panel; one panel
                // is what the structure is read from.
                groups: panel ? panel.querySelectorAll('.ep-calendar__photo-group').length : 0,
                staffRows: panel ? panel.querySelectorAll(
                    '.ep-calendar__photo-rows--staff .ep-calendar__photo-row').length : 0,
                staffLabels: panel ? [...panel.querySelectorAll(
                    '.ep-calendar__photo-rows--staff .ep-calendar__photo-row > strong')]
                    .map(node => node.textContent.trim()) : []
            };
        }""")
        assert slots["rows"] > 0, "the Record sheet showed no photo rows"
        # One row per phase: Before, After, Staff Entry, Staff Exit, each with its own count.
        assert sorted(slots["perRow"]) == sorted({WASHING_SLOTS, WASHING_AFTER_SLOTS, WASHING_STAFF_SLOTS}), (
            f"Before must offer {WASHING_SLOTS} slots, After {WASHING_AFTER_SLOTS} and each staff "
            f"phase {WASHING_STAFF_SLOTS}; found {slots['perRow']}")
        assert slots["staffRows"] == 2 and slots["groups"] == 2, (
            "one day's panel must hold Site Photos and Cleaning Staff Photos, the staff section "
            f"with an Entry and an Exit row; found {slots['groups']} groups, "
            f"{slots['staffRows']} staff rows")
        assert [label.split("(")[0].strip() for label in slots["staffLabels"]] == ["Staff Entry", "Staff Exit"], (
            f"the staff rows must be labelled Staff Entry and Staff Exit; found {slots['staffLabels']}")
        assert slots["clipped"] == 0, f"{slots['clipped']} photo slots clipped at {label}"
        assert slots["captureControls"] > 0, "no photo capture control on the Record sheet"
        assert not errors, f"JavaScript errors on the Record sheet: {errors}"


@pytest.mark.parametrize("label,width,height", [("320x568", 320, 568), ("390x844", 390, 844)])
def test_pm_record_checklist_photo_controls_on_a_phone(browser, portal, label, width, height):
    """Open a real PM activity and check its checkpoint photo grid, slot by slot."""
    with open_portal(browser, portal, width, height) as (page, errors):
        assert select_plant_page(page, PLANT_CODE, "pm") == "ok"
        page.wait_for_timeout(2600)
        # The plant PM page is a summary; recording is reached through its calendar.
        page.evaluate("""() => document.querySelector('[data-pmx="calendar"]')?.click()""")
        page.wait_for_timeout(2200)
        # Not simply the first activity: the calendar also carries the already-approved one,
        # which offers no Record control. pick_activity walks them until one does.
        picked = pick_activity(page, '[data-pmx="record"]')
        assert picked == "ok", picked
        started = page.evaluate(CLICK_ONE, '[data-pmx="record"]')
        assert started == "ok", started
        page.wait_for_timeout(1800)
        fit = measure_modal(page, ".s91pm-modal-card")
        assert not fit.get("missing"), fit
        assert fit["fitsWidth"], f"the PM checklist does not fit {label}: {fit}"
        assert fit["hasInnerScroller"], "the PM checklist must scroll inside itself"
        assert fit["pageLocked"], "the page behind the open PM checklist must not scroll"
        assert not fit["offscreenControls"], f"PM checklist controls off screen: {fit}"
        slots = page.evaluate("""() => {
            const buttons = [...document.querySelectorAll('[data-pmx-photo-btn][data-item-id]')];
            const perPhase = {};
            buttons.forEach(button => {
                const key = button.dataset.itemId + '|' + button.dataset.phase;
                perPhase[key] = (perPhase[key] || 0) + 1;
            });
            return {
                total: buttons.length,
                perPhase: [...new Set(Object.values(perPhase))],
                phases: [...new Set(buttons.map(button => button.dataset.phase))].sort(),
                offscreen: buttons.filter(button =>
                    button.getBoundingClientRect().right > window.innerWidth + 1).length,
                short: buttons.filter(button =>
                    button.getBoundingClientRect().height < 40).length,
                submitDisabled: !!document.querySelector(
                    '[data-pmx-submit-form] [type=submit]')?.disabled
            };
        }""")
        assert slots["total"] > 0, "the PM checklist offered no checkpoint photo controls"
        assert slots["perPhase"] == [PM_CHECKPOINT_SLOTS], (
            f"each checkpoint phase must offer {PM_CHECKPOINT_SLOTS} photo slots, the same "
            f"number the upload API accepts; found {slots['perPhase']}")
        assert slots["phases"] == ["after", "before"], slots
        assert slots["offscreen"] == 0, f"{slots['offscreen']} photo buttons off screen at {label}"
        assert slots["short"] == 0, f"{slots['short']} photo buttons under 40px tall at {label}"
        assert slots["submitDisabled"], (
            "submission must stay closed until the required checkpoint photos are captured")
        assert not errors, f"JavaScript errors on the PM checklist: {errors}"


def test_an_open_overlay_stops_the_page_behind_it_from_scrolling(browser, portal):
    """A drag that misses the dialog must do nothing, not move the register underneath."""
    with open_portal(browser, portal, 390, 844) as (page, _errors):
        assert select_plant_page(page, PLANT_CODE, "washing") == "ok"
        page.wait_for_timeout(2200)
        page.evaluate("() => window.scrollTo(0, 0)")
        page.mouse.move(195, 400)
        page.mouse.wheel(0, 600)
        page.wait_for_timeout(400)
        moved_before = page.evaluate("() => window.scrollY")
        if moved_before == 0:
            pytest.skip("this page is shorter than the viewport, so there is nothing to lock")
        page.evaluate("() => window.scrollTo(0, 0)")
        page.evaluate("""() => document.querySelector('[data-calendar-action="open-record"]')?.click()""")
        page.wait_for_timeout(1800)
        page.mouse.move(195, 780)
        page.mouse.wheel(0, 600)
        page.wait_for_timeout(400)
        assert page.evaluate("() => window.scrollY") == 0, (
            "the page scrolled behind the open Module Cleaning sheet")
        page.evaluate("""() => document.querySelector('[data-calendar-action="close-record"]')?.click()""")
        page.wait_for_timeout(900)
        assert page.evaluate(
            "() => getComputedStyle(document.documentElement).overflow") != "hidden", (
            "closing the sheet must give the page its scrolling back")


def test_tables_that_stay_tables_scroll_inside_themselves(browser, portal):
    """A genuinely wide register may scroll sideways -- but only inside its own frame."""
    with open_portal(browser, portal, 360, 740) as (page, _errors):
        assert select_plant_page(page, PLANT_CODE, "details") == "ok"
        page.wait_for_timeout(2200)
        state = page.evaluate("""() => {
            const wide = [...document.querySelectorAll('table')].filter(table =>
                table.scrollWidth > table.clientWidth + 1 ||
                table.getBoundingClientRect().width > window.innerWidth);
            return {
                documentOverflow: document.documentElement.scrollWidth - window.innerWidth,
                wideTables: wide.map(table => {
                    let host = table.parentElement, scrolls = false;
                    while (host && host !== document.body) {
                        const style = getComputedStyle(host);
                        if ((style.overflowX === 'auto' || style.overflowX === 'scroll') &&
                            host.scrollWidth > host.clientWidth) { scrolls = true; break; }
                        host = host.parentElement;
                    }
                    return {cls: String(table.className).slice(0, 50), scrolls: scrolls};
                })
            };
        }""")
        assert state["documentOverflow"] <= 1, (
            f"a wide table widened the whole document: {state}")
        orphans = [table for table in state["wideTables"] if not table["scrolls"]]
        assert not orphans, f"wide tables with nowhere to scroll (content is clipped): {orphans}"


# ── the deeper surfaces, and the full layout contract ───────────────────────────
#
# The sweep above opens pages. These open the things a person opens *on* a page -- the record
# sheets, the registers' drawers, the filter panels, the recorded history -- and hold each one
# to the whole layout contract rather than to horizontal overflow alone:
#
#   no overlapping text, nothing clipped by an ancestor that hides it instead of scrolling it,
#   no box with content it cannot scroll to, no text under 11px, no tap target under 44px.
#
# Each was measured at 360px and 390px on the shipped portal first; the fixes for what they
# found are in assets/css/pm-tracking.css, calendar.css, settings.css, design.css and
# mobile-polish.css, each with the measurement that justified it recorded beside it.

DEEP_SURFACES = [
    ("Module Cleaning record sheet", ("plant", (PLANT_CODE, "washing")),
     ['[data-calendar-action="open-record"]']),
    ("Module Cleaning day detail", ("plant", (PLANT_CODE, "washing")),
     ['[data-calendar-action="open-date"]']),
    ("Module Cleaning week span", ("plant", (PLANT_CODE, "washing")),
     ['[data-calendar-action="span-week"]']),
    ("PM record checklist", ("plant", (PLANT_CODE, "pm")),
     ['[data-pmx="calendar"]', "pick-recordable", '[data-pmx="record"]']),
    ("PM recorded history", ("plant", (PLANT_CODE, "pm")),
     ['[data-pmx="calendar"]', "pick-recorded", '[data-pmx="open-recorded"]']),
    ("PM portfolio filters", ("view", ("pm", None)), ['[data-pmx="filters-toggle"]']),
    ("Site Issue raise form", ("view", ("details", "health")),
     ['[data-issue-action="raise"]']),
    ("Site Issue actions drawer", ("view", ("details", "health")),
     ["[data-issue-review-open], [data-issue-actions]"]),
]

# Selecting the first activity is not enough: the calendar also carries activities already
# approved (no Record control) and, on another day, ones not yet open for recording. So walk
# the activities until one offers the control the surface needs -- one click per step, with the
# wait the module needs to re-render in between, which is why this is a Python loop and not one
# page.evaluate.
SELECT_NTH = """
(index) => {
  const buttons = [...document.querySelectorAll('[data-pmx="select"]')];
  if (!buttons.length) return 'none';
  if (index >= buttons.length) return 'done';
  buttons[index].click();
  return 'ok';
}
"""


def pick_activity(page, wanted: str, tries: int = 8) -> str:
    for index in range(tries):
        outcome = page.evaluate(SELECT_NTH, index)
        if outcome == "none":
            return "no activity on the PM calendar"
        if outcome == "done":
            return f"no activity offers {wanted} ({index} tried)"
        page.wait_for_timeout(1200)
        if page.query_selector(wanted):
            return "ok"
    return f"no activity offers {wanted} ({tries} tried)"


CLICK_ONE = """
(selector) => {
  const node = document.querySelector(selector);
  if (!node) return 'missing ' + selector;
  if (node.disabled) return 'disabled ' + selector;
  node.click();
  return 'ok';
}
"""


def open_surface(page, opener, steps, settle=2600) -> str:
    """Reach a surface the way a person does, or say why it could not be reached."""
    outcome = open_route(page, opener[0], opener[1])
    if outcome != "ok":
        return outcome
    page.wait_for_timeout(settle)
    for step in steps:
        if step == "pick-recorded":
            result = pick_activity(page, '[data-pmx="open-recorded"]')
        elif step == "pick-recordable":
            result = pick_activity(page, '[data-pmx="record"]')
        else:
            result = page.evaluate(CLICK_ONE, step)
        if result != "ok":
            return result
        page.wait_for_timeout(settle)
    return "ok"


def layout_problems(measured, label) -> list[str]:
    problems = []
    if measured["documentOverflow"] > 1:
        problems.append(f"{label}: the page scrolls sideways by "
                        f"{measured['documentOverflow']}px")
    for item in measured["overlaps"]:
        problems.append(f"{label}: overlapping text in {item['parent']}: "
                        f"{item['a']} over {item['b']} by {item['overlap']}")
    for item in measured["clippedByAncestor"]:
        problems.append(f"{label}: {item['element']} (\"{item['text']}\") is cut off by "
                        f"{item['over']}px by {item['clippedBy']}, which hides the overflow "
                        f"instead of scrolling it")
    for item in measured["tinyText"]:
        problems.append(f"{label}: {item['element']} renders \"{item['text']}\" at "
                        f"{item['size']}, under the 11px floor")
    for item in measured["smallTargets"]:
        problems.append(f"{label}: {item['element']} (\"{item['text']}\") has a tap target of "
                        f"{item.get('hitArea', item['size'])}")
    return problems


@pytest.mark.parametrize("label,opener,steps", DEEP_SURFACES,
                         ids=[entry[0] for entry in DEEP_SURFACES])
@pytest.mark.parametrize("width,height", [(360, 740), (390, 844)], ids=["360px", "390px"])
def test_a_surface_a_person_opens_is_laid_out_correctly(browser, portal, label, opener, steps,
                                                        width, height):
    with open_portal(browser, portal, width, height) as (page, errors):
        reached = open_surface(page, opener, steps)
        assert reached == "ok", f"{label} could not be reached at {width}px: {reached}"
        # A sticky bar covering content that has scrolled under it is what a sticky bar is for,
        # so the probe only judges that at the top of the document.
        page.evaluate("window.scrollTo(0, 0)")
        page.wait_for_timeout(300)
        measured = measure_layout(page)
        assert measured["mainTextLength"] > 20, f"{label} rendered nothing at {width}px"
        problems = layout_problems(measured, f"{label} at {width}px")
        assert not problems, "\n".join(problems)
        assert not errors, f"JavaScript errors on {label} at {width}px: {errors}"


@pytest.mark.parametrize("label,width,height", [("360x740", 360, 740), ("390x844", 390, 844)])
def test_no_page_overlaps_its_own_text_or_hides_a_control(browser, portal, label, width, height):
    """The whole layout contract, applied to every route the sidebar offers.

    `test_every_route_fits_the_viewport` checks horizontal overflow at every viewport in the
    matrix. This runs the fuller probe -- overlap, clipping, type size, tap targets -- at the
    two most common phone widths, where a 44px target and an 11px floor actually matter.
    """
    with open_portal(browser, portal, width, height) as (page, errors):
        problems = []
        for route_label, kind, target in ROUTES:
            if open_route(page, kind, target) != "ok":
                continue
            page.wait_for_timeout(1400)
            page.evaluate("window.scrollTo(0, 0)")
            page.wait_for_timeout(200)
            problems += layout_problems(measure_layout(page), f"{route_label} at {label}")
        assert not problems, "\n".join(problems)
        assert not errors, f"JavaScript errors during the sweep at {label}: {errors}"