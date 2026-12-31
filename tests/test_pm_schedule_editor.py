"""
Pure planner and route guards.

PostgreSQL transaction verification is separate.
"""

from datetime import date
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.core.models import Plant, PMUnitConfig
from app.pmplan import schedule_editor as ed
from app.pmplan.tracking import PMTrackingActivity
from tests.conftest import login_user


def row(
    equipment="Inverter",
    equipment_id="INV 1",
    day=1,
    **kw,
):
    return PMTrackingActivity(
        id=uuid4(),
        plant_id=uuid4(),
        equipment=equipment,
        equipment_id=equipment_id,
        scheduled_on=date(2026, 12, day),
        status=kw.pop("status", "Scheduled"),
        permission=kw.pop("permission", "None"),
        checklist=kw.pop("checklist", []),
        **kw,
    )


def test_irregular_grouped_and_clamped_days():
    changes = {
        ("Inverter", i): d
        for i, d in enumerate((1, 3, 5, 8), 1)
    }

    changes[("Earth pit", None)] = 31

    ops, skipped = ed._plan_operations(
        [date(2027, 2, 1), date(2028, 2, 1)],
        changes,
        {},
        {},
        set(),
        [],
    )

    assert len(ops) == 10
    assert not skipped

    assert [o[2].day for o in ops] == [
        1, 3, 5, 8, 28,
        1, 3, 5, 8, 29,
    ]

    grouped = {
        ("Inverter", 1): 3,
        ("Inverter", 2): 3,
    }

    ops, skipped = ed._plan_operations(
        [date(2026, 12, 1)],
        grouped,
        {},
        {},
        set(),
        [],
    )

    assert len(ops) == 2
    assert ops[0][2] == ops[1][2]
    assert ops[0][3] != ops[1][3]


@pytest.mark.parametrize(
    "state",
    [
        {"status": "Pending approval"},
        {"status": "Approved"},
        {"status": "Returned"},
        {"permission": "Granted"},
        {"checklist": [{"result": "OK"}]},
        {"remarks": "field work"},
        {"submitted_name": "Engineer"},
    ],
)
def test_an_occurrence_with_history_is_re_dated_alongside_a_plain_one(
    state,
):
    """Every kind of history is re-datable by a schedule manager, and reported on the move.

    This used to skip the occurrence with history. By product decision an O&M Head or Assignee
    may move any activity, so both now move; the one with a record against it carries a note
    saying what that record is, and nothing about it is deleted.
    """
    month = date(2026, 12, 1)

    a = row(**state)
    b = row("VCB", "VCB — plant visit")

    ops, skipped = ed._plan_operations(
        [month],
        {
            ("Inverter", 1): 3,
            ("VCB", None): 8,
        },
        {},
        {
            (month, ("Inverter", 1)): a,
            (month, ("VCB", None)): b,
        },
        set(),
        [],
    )

    assert skipped == []
    assert len(ops) == 2
    carried = {op[4]["equipment"]: op[4].get("carried") for op in ops}
    assert carried["VCB"] is None                  # nothing recorded against it
    assert carried["Inverter 1"], "the occurrence with history must say what it carries"


def test_removing_an_occurrence_works_with_or_without_photographs():
    """Removal is an operation like any other, and a photograph no longer blocks it.

    It is still reported: removing an activity that has evidence attached is a bigger decision
    than removing an empty one, so the batch says so rather than staying quiet.
    """
    month = date(2026, 12, 1)

    a = row("Earth pit", "Earth pit — plant visit")

    args = (
        [month],
        {("Earth pit", None): None},
        {},
        {(month, ("Earth pit", None)): a},
    )

    with_photos, refused = ed._plan_operations(*args, {str(a.id)}, [])
    assert refused == []
    assert len(with_photos) == 1
    assert with_photos[0][2] is None
    assert with_photos[0][4]["carried"] == "has PM photographs attached"

    ops, refused = ed._plan_operations(*args, set(), [])

    assert len(ops) == 1
    assert ops[0][2] is None
    assert ops[0][4].get("carried") is None
    assert not refused


def test_duplicate_and_mismatched_inverter_validation():
    p = ed.ScheduleRequest(
        month="2026-12",
        mode="create",
        changes=[
            {
                "equipment": "Inverter",
                "inverter_no": 1,
                "day": 1,
            },
            {
                "equipment": "Inverter",
                "inverter_no": 1,
                "day": 3,
            },
        ],
    )

    with pytest.raises(HTTPException, match="Duplicate"):
        ed._changes(p, 2)

    with pytest.raises(HTTPException, match="contiguous"):
        ed._validate_inverters(
            {
                ("Inverter", 1): 1,
                ("Inverter", 3): 3,
            },
            3,
        )


def test_scope_and_history_gap():
    selected = date(2027, 1, 1)
    december = date(2026, 12, 1)
    february = date(2027, 2, 1)

    p = ed.ScheduleRequest(
        month="2027-01",
        mode="edit",
        scope="future",
        changes=[
            {
                "equipment": "VCB",
                "day": 3,
            }
        ],
    )

    assert ed._target_months(
        p,
        selected,
        [december, selected, february],
        selected,
    ) == [selected, february]

    with pytest.raises(
        HTTPException,
        match="Historical month",
    ):
        ed._target_months(
            p,
            selected,
            [selected, february],
            selected,
        )

    p.scope = "month"

    assert ed._target_months(
        p,
        selected,
        [december, selected, february],
        selected,
    ) == [selected]


@pytest.mark.parametrize(
    "role,expected",
    [
        ("O&M Head", 503),
        ("Assignee", 503),
        ("Site Engineer", 403),
        ("Technician", 403),
    ],
)
def test_role_and_fail_closed_when_schema_missing(
    client,
    db,
    role,
    expected,
):
    login_user(
        client,
        db,
        role=role,
        email="ed-guard@example.com",
    )

    base = "/api/pm-plan/schedules"

    payload = {
        "month": "2026-12",
        "mode": "create",
        "scope": "future",
        "changes": [
            {
                "equipment": "Inverter",
                "inverter_no": 1,
                "day": 1,
            }
        ],
    }

    responses = [
        client.get(base),
        client.get(base + "/TEST01?month=2026-12"),
        client.post(
            base + "/TEST01/preview",
            json=payload,
        ),
        client.post(
            base + "/TEST01/save",
            json=payload,
        ),
    ]

    detail = (
        "Permanent PM recurrence SQL is not installed"
        if expected == 503
        else (
            "Only an O&M Head or Assignee may manage "
            "recurring PM schedules"
        )
    )

    for response in responses:
        assert response.status_code == expected, response.text
        assert response.json() == {"detail": detail}

    assert db.query(Plant).count() == 0
    assert db.query(PMTrackingActivity).count() == 0


def test_existing_rule_collision_preflight():
    r = {
        "equipment": "Inverter",
        "equipment_id": "INV 1",
        "day_no": 1,
        "inverter_no": 1,
    }

    with pytest.raises(HTTPException, match="collision"):
        ed._rule_map(
            [
                r,
                {
                    **r,
                    "equipment_id": "INV-01",
                },
            ]
        )


def test_assignee_schedule_authority_not_equipment_scoped():
    ed._schedule_manager(
        SimpleNamespace(role="Assignee")
    )

    ed._schedule_manager(
        SimpleNamespace(role="O&M Head")
    )

    with pytest.raises(HTTPException) as error:
        ed._schedule_manager(
            SimpleNamespace(role="Site Engineer")
        )

    assert error.value.status_code == 403

@pytest.mark.parametrize("target_day", [1, 2, 16, 25, 31])
def test_an_overdue_but_untouched_activity_shifts_to_any_day_in_its_month(target_day):
    """"Overdue" is a derived label, never a stored status, so it protects nothing.

    `app/pmplan/tracking.py` computes `late` as `scheduled_on < today and status != "Approved"`;
    the stored status of an untouched activity stays "Scheduled". So a past-dated activity
    nobody has started is an ordinary movable activity, and the editor must be able to shift it
    anywhere in the month -- forward to a future day or back to an earlier one.
    """
    month = date(2026, 12, 1)
    # Scheduled on the 3rd, so already in the past on a mid-December "today", and untouched.
    activity = row(equipment="TX line", equipment_id="TX line", day=3)
    key = ("TX line", None)

    ops, refused = ed._plan_operations(
        [month], {key: target_day}, {}, {(month, key): activity}, set(), [])

    assert refused == []
    assert len(ops) == 1
    assert ops[0][2] == date(2026, 12, target_day)
    assert ops[0][4]["from"] == "2026-12-03"
    assert ops[0][4]["to"] == f"2026-12-{target_day:02d}"


def test_a_started_activity_moves_but_says_what_it_is_carrying():
    """An O&M Head or Assignee may re-date any activity; history is reported, never a refusal."""
    month = date(2026, 12, 1)
    key = ("TX line", None)
    started = row(equipment="TX line", equipment_id="TX line", day=3,
                  remarks="Partially completed, awaiting spare")

    ops, refused = ed._plan_operations(
        [month], {key: 25}, {}, {(month, key): started}, set(), [])

    assert refused == []
    assert len(ops) == 1
    assert ops[0][2] == date(2026, 12, 25)
    detail = ops[0][4]
    assert detail["from"] == "2026-12-03" and detail["to"] == "2026-12-25"
    # The move is reported with what the visit already had against it.
    assert detail["carried"] == "has recorded work (remarks)"
    assert detail["carried_code"] == "recorded"


def test_shifting_an_activity_to_the_day_it_already_sits_on_is_not_a_change():
    month = date(2026, 12, 1)
    key = ("TX line", None)
    activity = row(equipment="TX line", equipment_id="TX line", day=15)

    ops, refused = ed._plan_operations(
        [month], {key: 15}, {}, {(month, key): activity}, set(), [])

    assert ops == [] and refused == []


@pytest.mark.parametrize("make,expected", [
    (lambda r: setattr(r, "status", "Pending approval"), "already pending approval"),
    (lambda r: setattr(r, "status", "Approved"), "already approved"),
    (lambda r: setattr(r, "permission", "Requested"), "has a permission request (requested)"),
    (lambda r: setattr(r, "checklist", [{"result": "OK"}]),
     "has checklist results recorded against it"),
    (lambda r: setattr(r, "inspected_on", date(2026, 12, 3)),
     "has recorded work (inspected on)"),
])
def test_each_kind_of_history_names_itself_and_still_moves(make, expected):
    """Every kind of history is re-datable, and each names itself rather than sharing one word.

    An activity held by an approval is a different thing from one held by a photograph; the
    scheduler is told which, and the move goes through either way.
    """
    month = date(2026, 12, 1)
    key = ("TX line", None)
    activity = row(equipment="TX line", equipment_id="TX line", day=3)
    make(activity)

    ops, refused = ed._plan_operations(
        [month], {key: 25}, {}, {(month, key): activity}, set(), [])

    assert refused == []
    assert len(ops) == 1
    assert ops[0][2] == date(2026, 12, 25)
    assert ops[0][4]["carried"] == expected


def test_a_photographed_activity_moves_and_keeps_its_photographs():
    """Photos no longer block a move, and they are not deleted: the activity id never changes,
    so every linked photograph travels with it to the new date."""
    month = date(2026, 12, 1)
    key = ("TX line", None)
    activity = row(equipment="TX line", equipment_id="TX line", day=15)

    ops, refused = ed._plan_operations(
        [month], {key: 25}, {}, {(month, key): activity}, {str(activity.id)}, [])

    assert refused == []
    assert ops[0][2] == date(2026, 12, 25)
    assert ops[0][4]["carried"] == "has PM photographs attached"
    assert ops[0][1] is activity          # same row, so the photo links are untouched


def test_an_overlapping_legacy_work_order_is_still_refused():
    """Not a history rule: moving onto a legacy work order would duplicate the visit."""
    month = date(2026, 12, 1)
    key = ("VCB", None)
    activity = row(equipment="VCB", equipment_id="VCB", day=3)
    task = SimpleNamespace(task_type="VCB", due_on=date(2026, 12, 25),
                           planned_due_on=None, start_on=None)

    ops, refused = ed._plan_operations(
        [month], {key: 25}, {}, {(month, key): activity}, set(), [task])

    assert ops == []
    assert refused[0]["reason"] == "Overlapping legacy PM work order"


def test_protection_reason_is_none_for_a_plain_untouched_activity():
    assert ed._protection(row(day=15), set()) == (None, None)
    assert ed._protected(row(day=15), set()) is False


def test_this_month_only_touches_this_month_and_leaves_later_months_alone():
    """Changing an equipment's date for this month must not change next month's.

    "This month only" moves the selected month's activity and nothing else: `_target_months`
    returns that one month, so no later activity is in the planner's reach, and `_prepare`
    builds `rule_changes` only for the recurring scope, so the monthly rule that generates
    every future month is left exactly as it was.
    """
    december = date(2026, 12, 1)
    january = date(2027, 1, 1)
    february = date(2027, 2, 1)
    generated = [december, january, february]

    month_scope = ed.ScheduleRequest(month="2026-12", mode="edit", scope="month",
                                     changes=[{"equipment": "TX line", "day": 25}])
    assert ed._target_months(month_scope, december, generated, december) == [december]

    # The recurring scope is the one that reaches forward, and only from the effective month.
    future_scope = ed.ScheduleRequest(month="2026-12", mode="edit", scope="future",
                                      changes=[{"equipment": "TX line", "day": 25}])
    assert ed._target_months(future_scope, december, generated, december) == generated


def test_a_this_month_move_plans_one_operation_for_that_month_only():
    december = date(2026, 12, 1)
    key = ("TX line", None)
    this_month = row(equipment="TX line", equipment_id="TX line", day=15)
    # A January activity exists too; month scope must never see it.
    ops, refused = ed._plan_operations(
        [december], {key: 25}, {}, {(december, key): this_month}, set(), [])

    assert refused == []
    assert len(ops) == 1
    assert ops[0][2] == date(2026, 12, 25)
    assert all(op[2].month == 12 for op in ops)


@pytest.mark.parametrize(
    ("selected", "other"),
    [
        ("4 Pole + ACDB", "Aux. Transformer"),
        ("Aux. Transformer", "4 Pole + ACDB"),
        ("GSS VCB & Kiosk", "GSS Switchyard"),
        ("GSS Switchyard", "GSS VCB & Kiosk"),
    ],
)
def test_split_activities_reschedule_independently_in_month_and_future(selected, other):
    december, january = date(2026, 12, 1), date(2027, 1, 1)
    selected_key, other_key = (selected, None), (other, None)
    rows = {}
    for month in (december, january):
        for key in (selected_key, other_key):
            activity = row(equipment=key[0], equipment_id=key[0], day=5)
            activity.scheduled_on = month.replace(day=5)
            rows[(month, key)] = activity

    month_ops, refused = ed._plan_operations(
        [december], {selected_key: 25}, {}, rows, set(), [],
    )
    assert refused == []
    assert [(op[0], op[2]) for op in month_ops] == [(selected_key, date(2026, 12, 25))]
    assert rows[(december, other_key)].scheduled_on == date(2026, 12, 5)
    assert rows[(january, selected_key)].scheduled_on == date(2027, 1, 5)

    future_ops, refused = ed._plan_operations(
        [december, january], {selected_key: 25}, {}, rows, set(), [],
    )
    assert refused == []
    assert [(op[0], op[2]) for op in future_ops] == [
        (selected_key, date(2026, 12, 25)),
        (selected_key, date(2027, 1, 25)),
    ]
    assert rows[(december, other_key)].scheduled_on == date(2026, 12, 5)
    assert rows[(january, other_key)].scheduled_on == date(2027, 1, 5)


def test_rule_changes_are_built_only_for_the_recurring_scope():
    """The one line that keeps next month untouched, read from the source it governs."""
    import inspect
    source = inspect.getsource(ed._prepare)
    before, _, after = source.partition('if payload.scope == "future":')
    assert after, "_prepare must gate rule_changes on the recurring scope"
    assert "rule_changes.append" not in before, \
        "a rule change is built outside the recurring scope; this month only would move next month too"


# ── Plants that have no PM schedule at all ──────────────────────────────────────────────────
#
# A plant added to the portfolio has no recurring rules and, usually, no saved inverter count
# either. Both used to shut the editor: the count check refused to open it, and creation
# demanded a day for every inverter. These tests hold open the path that gives such a plant,
# or every such plant at once, its ten single-visit days.


def test_a_plant_with_no_inverter_count_reads_as_zero_inverters(db):
    """No Inverter pm_unit_config is a new plant, not a misconfiguration."""
    plant = Plant(site_code="NEW01", plant_name="Brand New")
    db.add(plant)
    db.commit()

    assert ed._unit_count(db, plant.id) == 0


def test_two_inverter_configs_are_still_refused(db):
    plant = Plant(site_code="NEW02", plant_name="Two Rows")
    db.add(plant)
    db.flush()
    db.add_all([
        PMUnitConfig(plant_id=plant.id, equipment_type="Inverter", total_units=4, units_per_day=1),
        PMUnitConfig(plant_id=plant.id, equipment_type="inverter ", total_units=9, units_per_day=1),
    ])
    db.commit()

    with pytest.raises(HTTPException, match="Expected exactly one"):
        ed._unit_count(db, plant.id)


def test_editing_allows_a_plant_whose_inverters_are_not_scheduled_yet():
    """Created before its count was saved, or the count was raised: both are fillable gaps."""
    ed._validate_existing_inverters({("ACCB", None): {}}, 9)
    ed._validate_existing_inverters({("Inverter", 1): {}, ("Inverter", 2): {}}, 9)


def test_editing_still_refuses_a_rule_for_an_inverter_the_plant_does_not_have():
    with pytest.raises(HTTPException, match="beyond the 2 configured"):
        ed._validate_existing_inverters({("Inverter", 1): {}, ("Inverter", 5): {}}, 2)


def test_a_batch_needs_every_single_visit_type_and_never_an_inverter():
    def request(changes):
        return ed.BulkRequest(month="2026-12", changes=changes)

    every = [{"equipment": name, "inverter_no": None, "day": 5} for name in ed.SINGLE]
    assert ed._bulk_changes(request(every)) == {name: 5 for name in ed.SINGLE}

    with pytest.raises(HTTPException, match="set per plant"):
        ed._bulk_changes(request([{"equipment": "Inverter", "inverter_no": 1, "day": 2}]))

    with pytest.raises(HTTPException, match="still unset"):
        ed._bulk_changes(request(every[:-1]))

    with pytest.raises(HTTPException, match="choose a day"):
        ed._bulk_changes(request([{"equipment": ed.SINGLE[0], "inverter_no": None, "day": None}]))

    with pytest.raises(HTTPException, match="Duplicate"):
        ed._bulk_changes(request([every[0], {**every[0], "day": 9}]))


@pytest.mark.parametrize("role,expected", [
    ("O&M Head", 503), ("Assignee", 503), ("Site Engineer", 403), ("Supervisor", 403),
])
def test_the_batch_routes_need_the_same_role_and_fail_closed(client, db, role, expected):
    """Same two guards as every other route here: who may, and is the SQL installed."""
    login_user(client, db, role=role, email="ed-bulk-guard@example.com")
    base = "/api/pm-plan/schedules"
    payload = {"month": "2026-12",
               "changes": [{"equipment": name, "inverter_no": None, "day": 4} for name in ed.SINGLE]}

    for response in (client.get(base + "/bulk/unplanned"),
                     client.post(base + "/bulk/preview", json=payload),
                     client.post(base + "/bulk/save", json=payload)):
        assert response.status_code == expected, response.text

    assert db.query(PMTrackingActivity).count() == 0


def test_the_batch_routes_are_not_read_as_a_site_code():
    """"/bulk/preview" must reach the batch, never the single-plant route with site_code "bulk"."""
    from app.main import app
    paths = [r.path for r in app.routes if "/schedules/" in getattr(r, "path", "")]
    assert paths.index("/api/pm-plan/schedules/bulk/preview") < \
        paths.index("/api/pm-plan/schedules/{site_code}/preview")
    assert "/api/pm-plan/schedules/bulk/unplanned" in paths
    assert "/api/pm-plan/schedules/bulk/save" in paths


def _single_days(day=6):
    return {(name, None): day for name in ed.SINGLE}


def test_a_new_plant_is_created_from_its_ten_single_visit_types_alone():
    """No inverter count saved: the ten types are the whole schedule, and that is enough."""
    ed._check_create_shape(_single_days(), 0)


def test_a_plant_with_inverters_must_still_schedule_every_one_of_them():
    with pytest.raises(HTTPException, match="every inverter and all ten"):
        ed._check_create_shape(_single_days(), 3)

    ed._check_create_shape({**_single_days(), **{("Inverter", n): n for n in (1, 2, 3)}}, 3)

    with pytest.raises(HTTPException, match="contiguous"):
        ed._check_create_shape({**_single_days(), ("Inverter", 1): 1, ("Inverter", 3): 3}, 3)


def test_the_batch_leaves_the_inverters_of_a_counted_plant_for_its_own_editor():
    """require_inverters False: the ten types are accepted even where inverters exist."""
    ed._check_create_shape(_single_days(), 12, require_inverters=False)

    # A batch that smuggles in an inverter day is refused: the batch's shape is the ten types
    # and nothing else, so one inverter without the other eleven is not a schedule it may write.
    with pytest.raises(HTTPException, match="all ten single-visit"):
        ed._check_create_shape({**_single_days(), ("Inverter", 1): 2}, 12, require_inverters=False)


def test_creation_always_needs_a_day_for_every_single_visit_type():
    short = _single_days()
    short.pop((ed.SINGLE[0], None))
    with pytest.raises(HTTPException, match="all ten single-visit"):
        ed._check_create_shape(short, 0)

    blank = _single_days()
    blank[(ed.SINGLE[0], None)] = None
    with pytest.raises(HTTPException, match="all ten single-visit"):
        ed._check_create_shape(blank, 0)
