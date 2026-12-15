# Mobile layout audit, PM photo count, and the Module Cleaning draft slot constraint

Three pieces of work, all driven by measurement against the running portal rather than by
reading stylesheets. Nothing here changes a business rule, a permission, an API response shape
or a retention policy. The one database migration it called for, 068, was applied by hand on
2026-12-09 and is no longer required by the application; it stays applied, and must not be
rolled back.

> **Superseded on 2026-12-09, photo counts only.** The approved requirement is now **two** Before
> and **two** After photographs for a PM checkpoint and for a Module Cleaning day — see
> "Photograph counts reduced to two" at the end of this file. Everything else here still stands.
> Sections 1 and 2 below record the state of the code before that change.

## 1. Module Cleaning photographs failed from the third one on

- `site_photos.slot` is governed by one CHECK constraint, `site_photos_slot_check`. Migration
  `061_washing_four_photo_slots.sql` widened it to slots 3–4 for `link_type = 'washing'` only.
  The Record Module Cleaning sheet saves a day's Before and After photos as `washing_draft`
  until the entry itself is created, so slots 3 and 4 were refused by the constraint on **every**
  database, not only on one missing a migration. That is the reported "database error after
  about three photographs".
- `database/migrations/068_washing_draft_four_photo_slots.sql` widens the constraint to
  `link_type IN ('washing', 'washing_draft')`. It carries the read-only inspection query, a
  pre-check that must return 0, rollback notes and a `NOT VALID` + `VALIDATE CONSTRAINT`
  variant that takes no long lock. **STATUS: NOT APPLIED.** Apply it in the Supabase SQL editor
  after taking the usual backup; nothing in this repository applies it.
- `scripts/check_photo_slot_constraint.py` is read-only and reports whether a live database
  accepts every slot the portal writes. It checks washing and `washing_draft` slots 3–4 and PM
  slot 3 separately, because every database carrying 061 contains the string `'washing'` while
  only 068 names `washing_draft`. Run it against Supabase before and after applying 068:
  `SOLAR91_CHECK_DB_URL=postgresql+psycopg://... python scripts/check_photo_slot_constraint.py`
  (exit 0 = covered, 1 = a migration is missing, 2 = could not inspect).
- A failed upload answers with a six-character reference and logs the reference, SQLSTATE,
  constraint name, upload type, plant, record reference, phase and slot — never image bytes,
  credentials or personal data. When the cause is this constraint the engineer is told that
  retrying will not help and that an administrator must apply the named migration.

## 2. PM checkpoint photographs: the count is one per phase

The approved PM rule is **1 Before + 1 After per checkpoint**. `PM_CHECKPOINT_SLOTS = 1`
in the API and `PM_SLOTS = 1` in the browser are the same answer:

| Layer | Where |
| --- | --- |
| API validation and upload limit | `app/photos/router.py` (`PM_CHECKPOINT_SLOTS`, `PM_SLOT_SET`, `MAX_CHECKPOINT_PHOTOS`) |
| Submission gate | `app/pmplan/tracking.py`, which derives its slots from that constant |
| Browser slot grid and progress | `assets/js/pm-tracking.js` (`PM_SLOTS`) |
| Database constraint | `database/migrations/060_pm_checkpoint_photo_sets.sql` (already permits slot 3) |
| Documentation | `docs/PM_CHECKLIST_TRACKING.md` |
| Regression tests | `tests/test_photo_slot_constraint_contract.py` asserts the browser's number equals the API's |

An OK checkpoint needs one Before and one After photo; a Not OK checkpoint needs one Before,
with After evidence captured after rectification. N/A checkpoints need no photos. Slots 2-3 are
historical and remain visible for existing PM records.

## 3. Mobile layout

Measured with Playwright against the real portal under uvicorn, on an isolated database with
Storage stubbed: 29 surfaces (every `[data-nav]` route the sidebar offers, plus the record
sheets, day detail, week span, PM calendar, PM record checklist, recorded PM history, PM
filters, the Site Issue raise form and its actions drawer) at 11 viewports — 320, 360, 375,
390, 414, 430, 768, 1024, 1366, 1920 and 844×390 landscape. 275 checks.

Across all of them: **no page-level horizontal scrolling, no overlapping text, no JavaScript
errors.** What the sweep did find, and what each fix was:

| Surface | Measured | Cause | Fix |
| --- | --- | --- | --- |
| PM Record checklist | the After button's "Before photos first" label 4–18px outside its column, clipped, at every phone width | `.s91pm-photo-slot{align-items:flex-start}` lets a slot's controls size to their own text, escaping the `minmax(0,1fr)` grid column | `max-width:100%` on those buttons, so the label wraps (`assets/css/pm-tracking.css`) |
| Module Cleaning day detail | the drawer 10px wider than the box that clips it | `width: min(440px, 100vw)` measures the window; the drawer sits inside `.ep-page`, which has side padding and `overflow-x: clip` | `min(440px, 100%)` (`assets/css/calendar.css`) |
| Settings → equipment responsibility | Active, status and Edit/Save 49–323px outside the table, unreachable, between roughly 800px and 1100px | `overflow: hidden auto` clipped the surplus with no gesture to reach it | `overflow: auto`, the pattern the portal's other wide registers use (`assets/css/settings.css`) |
| Design / MDL | "Not added" 8–20px outside its numeric cell | `white-space: nowrap` on a two-word label | that one variant wraps (`assets/css/design.css`) |
| 27 controls across the registers | tap targets 20–39px tall, two of them 13–14px wide | the 44px floor in `mobile-density.css` and `mobile-polish.css` named the PM and calendar controls, not the registers beside them | `mobile-polish.css` section 10 names each measured control; two icon controls pinned inside a row grow their hit area through an `::after` instead of their box, so nothing moves on screen |
| PM Record checklist, 320px | the After slot buttons 34px past the right edge of a 320px screen, reachable only by scrolling the modal body sideways | a `fieldset` defaults to `min-inline-size: min-content`, so the record form's groups refused to shrink below 363px; the side panel's fieldsets already carry the reset, the modal's did not | `.s91pm-modal-body fieldset{min-width:0}` (`assets/css/pm-tracking.css`); the slot columns then measure 80px each and the grid ends 35px inside the edge |
| PM Record checklist, checkpoint header | after that reset, the "0/3 Before · 0/3 After" count (two slots per phase today) reached 351px on a 320px screen and was clipped by the group card's own `overflow: hidden` | the label and the count are both unbreakable and together need more room than the narrowed group gives (270px at 320px, 310px at 360px) | the pair wraps on a phone and stays on one line from 768px up (`assets/css/mobile-polish.css`) |
| Dashboard unit label, PM cell status line | 10px and 10.4px, under the 11px floor section 1 sets | hard-coded sizes that escape the token scale | raised to 12.5px (`assets/css/mobile-polish.css`) |
| App shell and sidebar | `height: 100vh` is taller than the visible viewport while a mobile browser shows its toolbars | a fixed viewport unit | paired `100vh` then `100dvh`, the convention the mobile drawer already uses (`assets/css/layout.css`) |

Since **December 2026** the "Module Cleaning day detail" surface is no longer a drawer: a date on
the plant's Module Cleaning calendar opens a card anchored below it (no overlay at all, see
`docs/SCHEDULED_OM_WORKFLOW.md`). The card is `calc(100vw - 16px)` wide on a phone, stacks each
label over its value under 760px, and its controls carry the same 44px floor as the rest of that
surface. The row above stays as the record of what the drawer was measured at.

Several findings were **not** defects, and are recorded here so they are not "fixed" later.
The probe in `tests/mobile_portal.py` was taught each one, because a measurement that reports
correct behaviour as a fault is worse than no measurement:

- the single-plant details table's `thead` is deliberately screen-reader-only — each row renders
  as a labelled card — so its headers sitting outside its 1px box is the pattern working;
- a sticky bar covering content that has scrolled under it is what a sticky bar is for, so that
  check now runs only with the document scrolled to the top;
- `font-size: 0` is how a Settings badge hides its words and keeps its icon: invisible by
  intent, not text too small to read;
- an element whose surplus is already hidden by a nearer ancestor is not reaching past the page.
  The welcome splash's animated sweep slides inside a 96px mask with `overflow: hidden`; its box
  crosses the viewport edge mid-animation while nothing of it is ever drawn there. The check now
  measures the visible edge, not the box;
- a checkbox is tapped through its label, so the label's row is the target that is measured;
- an icon control pinned inside a row grows its hit area through an `::after` rather than its
  box, which `getBoundingClientRect` cannot see; the check now counts a declared expansion.

The tap-target and type-size checks apply below 768px only, matching where the portal's own 44px
rules apply and where the pointer is a thumb.

Desktop was re-measured at 1024, 1366 and 1920 after every change: no clipping, no overlap, no
overflow. No desktop column, calculation, workflow, permission or chart was changed.

### Tests

- `tests/mobile_portal.py` — the browser harness: viewport matrix, a non-writable Supabase stub
  so the CDN bundle cannot replace it, every off-origin request aborted, and the layout probe
  (document overflow, clipping past a non-scrolling ancestor, sibling text overlap, scroll
  traps, type size, tap targets including a declared hit-area expansion, sticky overlap).
- `tests/test_mobile_responsive.py` — the sweep at every viewport, the role tests (a role is
  offered exactly its own routes; permissions are never widened to simplify navigation), the
  drawer, browser back and forward, the photo-capture surfaces, overlay scroll lock, and the
  deep surfaces above held to the whole layout contract at 360px and 390px.
- `tests/test_washing_photo_round_trip.py` — each Before and each After slot of a cleaning day on
  its own, parametrised over `WASHING_SLOTS`; the Before-before-After rule, an idempotent resend,
  replacement leaving one row and no orphan object, a database failure leaving no row and no
  orphan followed by a successful retry, and the day's drafts moving onto the saved entry and
  reading back from it.
- `tests/test_photo_slot_constraint_contract.py` — the newest migration's CHECK expression is
  extracted from `database/migrations/` and exercised with every combination the portal writes.
- `tests/test_pm_request_cache.py` — see below.

## 4. One duplicate API request

Measured by recording every request the portal makes while walking 19 navigations: no endpoint
was called twice for one navigation, second visits to a page cost zero requests, and no screen
pulled more than 9.5 KB. One real duplicate: opening a plant's PM calendar refetched
`GET /api/pm-plan/tracking?month=…&site_code=…&compact=true`, byte-identical to the request the
plant's PM page had made seconds earlier. The module does cache the payload, but keyed the cache
by screen state — plant, month, view, selected date, compliance — while a plant-scoped request
depends only on month and plant. Overview and calendar were two keys for one request.

The cache is now keyed by the request URL itself (`assets/js/pm-tracking.js`), so the key cannot
drift from the request again. Measured after: that navigation costs 0 requests instead of 1 and
8.5 KB; the whole journey 30 requests instead of 31. `tests/test_pm_request_cache.py` holds it,
and also holds the two cases that must stay separate requests.

No N+1 was found: with the portfolio grown from 2 plants to 12, the SQL statement count of each
of the eleven hottest endpoints was unchanged. Query counts and timings were taken on SQLite
test data — the statement counts are the real numbers the ORM issues, the milliseconds are not
production latency.

## Photograph counts reduced to two (2026-12-09)

The approved requirement changed: a PM checkpoint takes **two** Before and **two** After
photographs, and a Module Cleaning day takes **two** Before and **two** After. Section 2 above
recorded three for PM, and section 1 four per phase for cleaning; both are superseded.

Still one number per workflow, in the same two places as before:

| Workflow | Number | Read by |
| --- | --- | --- |
| PM checkpoint | `PM_CHECKPOINT_SLOTS = 1` in `app/photos/router.py` | the upload API, the per-checkpoint ceiling, the submission gate in `app/pmplan/tracking.py`, and `PM_SLOTS` in `assets/js/pm-tracking.js` |
| Module Cleaning day, site photos | `WASHING_SLOTS = 2` (Before) and `WASHING_AFTER_SLOTS = 3` (After) in `app/photos/router.py` | the upload API, the auto-slot picker in `app/scheduled/router.py`, the missing-evidence list in `app/scheduled/washing_cycles.py`, and the same two numbers in `assets/js/operations-calendar.js` |
| Module Cleaning day, staff photos | `WASHING_STAFF_PHASES = ("entry", "exit")`, one slot each, in `app/photos/router.py` | the upload API, the draft adoption in `app/scheduled/washing_cycles.py`, and the Cleaning Staff Photos section in `assets/js/operations-calendar.js`; needs migration 070 for `site_photos_phase_check` |

What this does **not** do:

- **No migration, and none needed.** Slots 1 and 2 are what migration 042 already permits on
  every database, so lowering the counts cannot be refused by the CHECK constraint. Migrations
  060, 061 and 068 widened it to slots 3 and 4; 068 was applied by hand on 2026-12-09, just
  before this change. It stays applied and stays harmless: the predicate only widens, every row
  the portal writes today passes it, and rows recorded under the earlier requirement remain
  valid because of it. **Do not roll it back** to narrow the column to slots 1-2 — any row
  already in slot 3 or 4 would make the constraint invalid. `scripts/check_photo_slot_constraint.py`
  now reads the configured sets, so it reports a two-slot portal as covered on any database
  carrying 042.
- **No evidence is hidden or deleted.** A PM checkpoint photographed in slot 3 still appears in
  the recorded-PM gallery, which lists saved photographs rather than slots. A cleaning day
  recorded with three or four per phase shows the surplus on the Record sheet under
  "Before · earlier" / "After · earlier", read-only: no Replace, no Remove, no capture control.
  The sheet still requests eight photographs per day (`WASHING_PHOTO_FETCH`) so an older day
  loads in full.
- **No retention, permission or workflow rule changes.**

`MAX_CHECKPOINT_PHOTOS` is `PM_CHECKPOINT_SLOTS * 2`, now two, and a checkpoint recorded while
two or three slots per phase were offered can carry historical photos. That ceiling therefore forbids **growth**, never
replacement: it is never lower than what the checkpoint held when the request arrived, so a
retake of one of those historical photographs is accepted and a new growth slot is not. Without that, an older
record would have become uneditable because the rule changed under it. Submission is unaffected
either way: the gate asks for the site photographs -- two Before and three After -- which such a checkpoint already has.

## Four boxes sized by a rule that no longer described them (2026-12-09)

Reported from screenshots of the running portal, reproduced and then measured in Chromium
through the harness in `tests/mobile_portal.py`. All four are stylesheet-only; no markup, API,
permission or workflow changed. `tests/test_layout_fit_regressions.py` measures each one — with
the fixes reverted, 11 of its 12 cases fail.

| What was wrong | Where | Why |
| --- | --- | --- |
| The sidebar carried a horizontal scrollbar on every page | `.ep-nav-item--top` in `assets/css/components.css` | `.ep-nav-item` is `width: 100%`, and 100% is the full width of `.ep-sidebar__scroll`; the rule's own `margin: 0 12px` then pushed the button 24px past it. That box sets `overflow-y: auto`, so `overflow-x` computes to `auto` too. Now `width: auto`. The group toggles beside it already avoided this with `calc(100% - 24px)`. |
| "All conditions" and "All districts" cut mid-word on a 1440-wide laptop | `.ep-filterbar > .ep-filter` in `assets/css/components.css` | `flex: 1 1 0` gave every filter the same width whatever it had to show, so the SPV filter sat half empty beside two that were clipped. Now `flex: 1 1 auto`: each starts at the width its own label and value need, and only the surplus is shared. `Clear view`, a button wearing `.ep-filter__select`, was pinned with `flex: 0 0 auto` so it is not squeezed to two lines by the change. |
| "+ Extra cleaning" drawn on top of the cycle line on a phone | `.ep-calendar__record-modal` in `assets/css/calendar.css` | The record sheet's dialog is a flex column. Its header had no `flex`, so the default `flex-shrink: 1` squeezed it back to `min-height: 58px` while its wrapped second line of actions was laid out below that — over the progress row. The header, progress and tabs are now `flex: 0 0 auto` and the body `flex: 1 1 auto`: the chrome keeps its height and only the body scrolls. The wrapped actions also gained `margin-left: auto` so they stay at the right edge instead of sitting under the plant's name. |
| "ABHANERI 01" broken into ABH / ANE / RI 01 on the PM portfolio | `table.ep-responsive-cards > tbody > tr > :is(td, th)` in `assets/css/mobile-density.css` | On a phone that table becomes cards and each cell a two-column grid of caption and value. The desktop rule `.s91pm-matrix th:first-child { max-width: 140px }` is a column cap, and it still applied to the card row, leaving a 54px value column. `max-width: 100%` now carries `!important`, as `width` and `min-width` in the same rule already did and for the same reason. |

A note on the last one: `overflow-wrap: anywhere` on those cells is deliberate and stays. It is
not the cause — `anywhere` only made the collapse visible, by letting the name break anywhere
once the column was too narrow to hold it.
