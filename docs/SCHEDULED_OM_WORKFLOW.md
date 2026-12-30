# Preventive Maintenance — production rev15 workflow

The `/api/scheduled` endpoint and persisted audit module retain their existing identifiers for compatibility; the portal displays this workflow as **Preventive Maintenance**.

## Operational separation

- **Site Issues**: sudden/unplanned plant faults, breakdowns and urgent requests.
- **Preventive Maintenance**: preventive/recurring maintenance that is intentionally planned.
- **Washing**: an internal Preventive Maintenance section, not a separate top-level field workflow.

PM tasks, Site Issues and washing records are persisted through their domain APIs. The compatibility
`/api/state/sync` endpoint excludes those collections; changes to unrelated legacy state use
per-collection revisions so unrelated edits do not conflict with one another.

## Raising a Site Issue

On a plant's Health page, **Raise issue** opens a three-step form: Plant, Classification, and Priority & details. The plant is fixed when opened from a plant page; the portfolio issue page allows choosing an authorized plant. Classification uses the configured issue category and optional sub-problem. The final step captures severity, occurrence date, issue details, optional deadline, up to 10 evidence photos, and an optional Assignee. A ticket created by an Assignee is automatically assigned to that user and cannot be assigned to another Assignee. Creation and photo uploads use the existing authenticated issue APIs; fields unsupported by the current issue schema are not collected.

## Who can create planned work

Problem-based Preventive Maintenance creation is allowed to:

- O&M Head
- Assignee / O&M Team for explicitly assigned registered equipment; assignments may span plants

Administration is limited to the read-only Command Center and Reports. A **Site Engineer cannot create planned work** and executes the existing schedule for their assigned plants. O&M Head manages team roles, including Assignees and Site Engineers.

## Problem-based task creation

The creator chooses:

1. plant
2. maintenance asset/category
3. known problem
4. suggested/planned task
5. equipment reference
6. assignee
7. recurrence frequency
8. first due date
9. safety requirement / SOP

The backend persists the link back to the **Site Issues problem library** using `problem` and `problem_source`.

Supported maintenance categories include Inverter, Module, Transformer, Aux. Transformer, VCB Panel, VCB-Kiosk, ACCB Panel, plant/GSS switchyard, transmission line, RMS, WMS, CCTV, boundary wall, String, Earthing, LA, water pipeline, Vegetation, Modules cleaning, ABT meters, Street Light, MMS and Other.

## Execution

1. Authorized field user starts the work order.
2. **Before** photo is uploaded through FastAPI.
3. Checklist/readings/remarks are completed.
4. **After** photo is uploaded through FastAPI.
5. Both evidence slots must exist before completion.
6. FastAPI stores actual completion date and delay.
7. If an anomaly/problem is found, FastAPI creates a linked **Site Issue**.
8. If recurring, FastAPI creates the next occurrence with a fresh/empty evidence set.

Task schedule edits, execution checklist changes, resets and task-to-issue links also use dedicated
Preventive Maintenance endpoints rather than the compatibility state sync.

## Evidence

Exactly two photo slots are supported:

- `before`
- `after`

Files are uploaded to a **private Supabase Storage bucket** by FastAPI. Browser JavaScript never receives the Supabase service key. PostgreSQL stores evidence metadata/object references, and the authenticated backend proxies evidence viewing.

Completed task evidence is immutable through the normal workflow.

## Plant scope

- O&M Head: portfolio
- Administration: read-only Command Center and Reports
- Assignee: explicitly assigned registered equipment and matching work, including across plants
- Site Engineer: only explicitly assigned plants; zero assignments remain pending access

## PM follow-up and alert ladder

An unfinished PM job uses its planned due date for escalation, including legacy unit jobs grouped by plant, equipment type and cycle. The alert ladder sends an Assignee reminder 3 days before the due date and on the due date; at 1 day late it notifies the Assignee and O&M Head, at 3 days late it also notifies the plant's Site Engineer, and at 7 days late it marks the job critical and notifies the Assignee and O&M Head. A future promised date pauses only the no-follow-up reminder. A missed promise notifies the Assignee and O&M Head once; a late job without contact is reminded every 2 days. Completed and cancelled jobs receive no further alerts. The optional Monday summary is off by default.

The notification worker remains hourly and idempotent. It records each alert in `pm_alert_log`, keyed by job/group, due date and alert level. Per-user, optional per-plant settings are stored in `notification_preferences` with module `pm`; event switches control in-app and email delivery. Team recipient rules can be changed by the O&M Head.

Routes:

- `GET /api/scheduled/tasks/{work_order_no}/alerts` returns the alert history and levels reached for the current due date.
- `GET /api/pm-plan/alert-preferences?plant_id={id}` reads effective settings with defaults.
- CSRF-protected `PUT /api/pm-plan/alert-preferences` saves event delivery choices and, for the O&M Head, the team recipient rule.
- The existing CSRF-protected `POST /api/pm-plan/run-daily` remains available for authorized manual runs.

Apply `database/migrations/023_pm_alerts_and_preferences.sql` after migration 022, or run the updated `database/SUPABASE_RUN_THIS.sql`.

## Washing

Washing retains:

- inverter → table/string mapping
- optional secondary inverter mapping
- unique table identifiers
- plant frequency / crew
- individual/bulk logging
- history
- rain, water shortage, breakdown, access restriction, safety stand-down and Other exceptions
- rescheduling and next-due date
- days-since-last-wash / compliance reporting

### Washing setup spreadsheet

O&M users can download a validated Excel template, export the current setup, and import `.xlsx` or UTF-8 `.csv` files from the Washing portfolio. Match plants using the existing **Site code**; the plant name is informational. Imports support up to 500 rows and 2 MB, validate all rows before applying changes, and offer a dry-run preview. Blank values preserve existing settings. A new setup needs a table count; Assignee and other settings may be added later. Table-count reductions are blocked when recorded reports or washing history would be affected.

The API routes are `GET /api/scheduled/washing/template`, `GET /api/scheduled/washing/export`, and CSRF-protected `POST /api/scheduled/washing/import`. Apply `database/migrations/020_washing_import_setup.sql` before deploying this feature; the migration adds setup active/notes fields and an index supporting batched report lookups. Regenerate the bundled blank template with `scripts/build_washing_template.py`.

## Persistence

Core tables:

- `om_tasks`
- `issues`
- `washing_config`
- `washing_tables`
- `washing_history`
- `pm_followups`
- `pm_due_changes`
- `pm_alert_log`
- `notification_preferences`
- `audit_logs`

Latest production fields are introduced by `007_rev14_production.sql`.

## Washing cycle dates, assignment and plant search (October 2026)
- **Plant Washing calendar (December 2026: no overlays)**: hovering, focusing or tapping a date shows a card anchored beside that date with what was saved for it — the cycle and status, tables cleaned, which tables, the not-done reason, the remark and who recorded it — plus the cycle's own figures (confirmed, awaiting review, due date). A section with no saved value is not drawn, and nothing is invented for a date with no record: a past date reads *Not recorded*, a future one says the date has not arrived. The card is built from the month already loaded, so hovering fetches nothing. **Clicking a date opens no drawer and no modal**: it pins the card, which stays while the pointer is on it and closes on Escape, on a second click of the same date, or on a click away from it. The day's own actions live on the card — *Record this date* when the sheet accepts one, and Approve / Reject for a day awaiting a decision the viewer may make; extra cleaning's Edit / Count as cleaning / Remove stay on the Module Cleaning board and the record sheet, with the same role checks. The date drawer and the *View details* overlay inside it were removed from this calendar; the portfolio calendar and the PM calendars keep their daily summary. O&M Heads and washing Assignees can open **Set up module cleaning** in the calendar header to set the plant's table numbering and assigned Assignee; Administration sees the same button and opens the dialog read-only (see *Table numbering* below).
- **Table numbering (December 2026, migration 079)**: *Set up module cleaning* asks how a plant's tables are numbered, two ways:
  - **Table count** — tables 1 to N. This is how every plant was set up before, and is unchanged.
  - **Table range** — tables *From* to *To*, for a site whose tables carry their own numbers. A plant numbered 301–506 is set up as 301–506 and is then recorded, reviewed, listed and photographed under those numbers, instead of being squeezed into 1–206 and matching nothing on site.

  Either way the plant cleans the same **number** of tables in a cycle, so `tables_per_cycle` keeps its meaning and every cycle, ledger, grade and compliance figure is computed from exactly the number it was before. Only the first table number is new (`washing_config.table_start_number`, 1 on every existing plant). Table numbers still stop at 5000: `table_start + table_count - 1 <= 5000`.

  **When a change takes effect.** Renumbering a plant that has already recorded cleaning in the current month would strand that month's records on tables the plant no longer has, so:
  - nothing recorded this month → the new numbering applies at once (this is every first-time setup);
  - already recorded this month → the change is **held** on `next_table_start_number` / `next_tables_per_cycle` / `next_range_from_month` and takes over on the 1st of next month. The dialog stays open and says so rather than closing on a silent half-success, and saving the numbering that is already running cancels anything held.

  Resolution is by month (`_config_range` / `_plant_table_range`), so an older month's cycle sheet still reads in the numbers its days were recorded under. `GET …/plants/{id}/cycles` and the washing overview both return `table_start`, `table_end`, `table_count` and `pending_range`.

  **Who may do what.** Only the O&M Head or an Assignee can save the setup (`_is_washing_manager`, enforced by `POST /api/scheduled/washing/setup`). Administration may **open** the dialog and read it — every field is disabled and there is no Save — and more generally now reads module cleaning across the portfolio without being able to change any of it (`WASHING_READ_ONLY_ROLES`; recording, editing, deleting, reviewing, recounting and cycle-date changes all refuse it). Site Engineers and Supervisors see no setup button, as before.
- **Cycle dates for any month**: the washing plant overlay has a *Cycles & dates* tab with a month switcher (two years back to one year ahead). The O&M Head / washing Assignee can set every cycle's start and deadline to any day of that month and save all three at once (`PUT /api/scheduled/washing/plants/{id}/cycle-schedule`). Ticking *Use these dates every month from … on* stores a repeating pattern (`cycle_overrides["pattern"]`, day numbers clamped to short months) and clears one-off dates of later months. `GET /api/scheduled/washing/plants/{id}/cycles?month=YYYY-MM` returns a month's cycles; Site Engineers can read their own plant only.
- **Past data**: the O&M team can record washing for any past date (it counts towards that month's cycles); Site Engineers keep the 45-day limit.
- **Washing scope**: in Settings → Team access, washing is given to an Assignee like an equipment type ("💧 Washing (module cleaning)" = `Modules cleaning`).
- **Assignee role only**: PM jobs, task reassignment and schedule edits refuse a person who is an O&M Head, Administration or Site Engineer; "Assign to" lists show active Assignees only. Older free-text names that match no portal user are left as they are.
- **Plant search**: every plant drop-down (top bar, Site Issues, PM, washing, raise-issue wizard, Team access) opens a type-to-search list.

## Washing cycle sheet (October 2026)
- **Record washing** in the plant calendar opens the selected cycle's daily sheet. Enter the table numbers or ranges cleaned for each day, in either ascending or descending order; the saved record and display preserve that entered order, while the inclusive count is calculated from the selected tables. Saving submits only days with a range, with optional remarks, in one request. A table cannot be recorded twice in a cycle; rejected reports do not reserve tables, and tables can be recorded again in a new cycle. Days already reported show their count, table range, status and remarks. Site Engineers can report within the existing 45-day limit; O&M Head / washing Assignees can back-fill within the API's supported date range.
- `POST /api/scheduled/washing/daily-reports/sheet` saves up to 62 days of one plant in one transaction (all or nothing). Days that already have a pending or confirmed report are refused (edit those instead). The Site Engineer who submitted a *Pending* report can edit it until the O&M Head or that plant's washing Assignee confirms it; a rejected report can be corrected and resubmitted for review. A Site Engineer's days stay *Pending* and raise **one** review notification for the whole sheet; O&M Head / washing Assignee entries are saved as confirmed.
- `POST /api/scheduled/washing/daily-reports/confirm` lets the O&M Head or the plant's washing Assignee confirm several pending days at once (never their own; all or nothing), with one summary notification plus a cycle-completed notification when a cycle finishes.
- **Photos**: Module Cleaning photos remain optional by default. The O&M Head can require evidence for a configured plant; in that case, a pending completed day entered within 3 days of the work needs its site photographs -- two Before and three After -- before confirmation. The cleaning staff's Entry and Exit photographs are evidence, not a condition of confirmation: a day is never blocked on them, so days recorded before they existed can still be confirmed. Older back-filled days and extra-cleaning reports retain their existing exemption. Assignee/O&M entries retain their existing immediate-confirmation behavior when no photo requirement applies.
- Cleaning and issue evidence uses the authenticated `/api/photos` pipeline. Field evidence uses 480px/q65 thumbnails; originals are removed after `PHOTO_RETENTION_DAYS` (default 30), while thumbnails and metadata remain. Configure `PHOTO_RETENTION_DAILY_JOB=1` on one continuously running worker for the daily Storage API sweep; the job logs reclaimed bytes. `python scripts/purge_photo_originals.py --dry-run` previews eligible originals. The shared gallery keeps its 640px/q70 default.
- **Module Cleaning evidence**: each daily record carries seven slots in one photo evidence panel: the site's two Before and three After photographs (`WASHING_SLOTS` and `WASHING_AFTER_SLOTS` in `app/photos/router.py`, the numbers the sheet and the API both read) and, in their own section beside them, the cleaning staff's one Entry and one Exit photograph (`WASHING_STAFF_PHASES`, phases `entry` and `exit`, one slot each). Staff photographs are stored on the same day row under their own phase, never in a Before or After slot, so site evidence and attendance evidence are never read as each other; `database/migrations/070_washing_staff_photo_phases.sql` has to be applied for `site_photos_phase_check` to accept them. They carry no Before-photo dependency -- staff arrive before any site photograph is taken. Slots 3 and 4 were offered for a period; migrations 060, 061 and 068 still permit them on a live database and days already recorded with three or four photographs keep them, shown read-only under "Before/After · earlier" on the Record sheet. Nothing writes those slots now. Migration 063 adds unique draft Before-photo slots. Before and After photos can be uploaded, replaced or removed for a blank date before table readings are entered. Both phases persist as date-scoped drafts and are linked to the matching entry in the same transaction when it is saved (`_attach_washing_photo_drafts`), each keeping the time it was captured. Drafts are not removed by evidence expiry or original-only retention. The site phases are a pair and are recorded in order: the After photo of a slot is refused, by the API and not only by the form, until that slot's Before photo is saved, and a Before photo cannot be removed while its After photo exists. The third After photograph has no Before of the same number, so it waits for the whole Before set, and a Before photo cannot be removed while it exists either. This holds for a saved report as well as for a date with no entry yet. Photos themselves remain optional; it is their order that is enforced. A slot holds one image or PDF; PDFs are capped at 10 MiB and accepted only in these slots. A partial unique index makes the one-file-per-slot rule the database's, not the form's. Each photo is tagged with its Before/After stage and cleaning date in the daily gallery and full-screen viewer. PDFs are stored unchanged and shown with a document thumbnail. Linked Module Cleaning files, thumbnails and photo-register rows are permanently removed 15 days after upload; the daily report and its workflow history remain. Who may add evidence is unchanged: the report's submitter, the O&M Head, or the plant's module cleaning Assignee, before review. Other roles see the evidence read-only.
- **Photo compression**: Raise Issue (including added and resolution evidence), PM checklist and Module Cleaning image uploads use the shared browser compressor before upload. It applies EXIF orientation, preserves aspect ratio, caps the longest side at 1600 px, tries WebP at q0.8, and falls back to JPEG if WebP encoding is unavailable. A result over the 300 KB target is re-encoded at q0.62 and then q0.5, stopping as soon as it fits and otherwise uploading the smallest encode. The target is best-effort; photos are not enlarged and are never uploaded uncompressed when image compression fails. On the server every stored photo is held to `PHOTO_MAX_BYTES` (400 KB by default): one over it is re-encoded down the same kind of quality ladder to a `PHOTO_MIN_QUALITY` floor of 45 and, only if still over, loses one dimension step. An oversized WebP from the browser is therefore no longer stored byte-for-byte, and a lossless PNG copy that will not fit is encoded lossily. A photo is never rejected for being large. PDFs remain unchanged. The UI reports preparation and upload stages and keeps failed evidence available for retry. Plant Requirements remains text-only.
- **Raise Issue photos**: at most four per ticket. The ticket is created first and the photos follow, linked by its ticket number under a browser-generated `submission_id`; if the upload fails the ticket still stands and the retry re-sends under the same id, which the API answers with the photos already saved rather than storing a second copy. `Issue.photo_count` is maintained by the API across both linked photos and legacy evidence, so the register shows the server's number. Issue detail adds and removes photos in place.
- `GET /api/scheduled/washing/plants/{id}/cycles?month=` now also returns that month's reports (all statuses) for the sheet.
- **Compliance and 0 days**: weekly compliance is tables cleaned ÷ tables due over the last 7 days. A day with 0 tables cleaned is left out of "due" only when its remark names an **excused reason** (whole words, any case: "Heavy rain since morning" matches *Rain*; "training" does not). This applies as soon as the day is reported (awaiting confirmation or confirmed); a rejected report never excuses its day, and a day where tables were also cleaned is never left out. Any other 0 day (e.g. "Labour absent", or no remark) counts as 0 cleaned against that day's target. Older entries saved with a specific not-done reason (e.g. *Rain*) still count. The same rule drives the weekly compliance alert and the day view's "vs target".
- **Delayed by reason**: a plant behind a cycle deadline is "delayed by reason" when the excused days in that late cycle (from its start, or the day after the previous cycle was completed if later, up to today) are at least as many as the days it is late, e.g. 3 days late with 3 rain days. The overview sends `excused_days_late_cycle` and `delay_excused` per plant (O&M team only). The Command Center's *Panel washing* card counts active plants as **On track** (every cycle due by today's date completed), **Delayed by reason** or **Not on track**; each slice opens the washing register filtered to those plants.
- **"Not done" reasons** (the record sheet's dropdown): *Rain*, *Water shortage*, *Water pipeline connection pending*, *Water flexible pipe unavailable*, *High water tanker rates*, *MOP unavailable*, *Water tank fitting pending*, *Machine breakdown*, *Access restriction*, *Safety stand-down*, *Cycle Gap*, *Other* — in that order, *Other* last. Held in two places that must match: `WashingExceptionReason` in `app/scheduled/schemas.py` (the three requests that accept a reason all use that one alias) and `NOT_DONE_REASONS` in `assets/js/operations-calendar.js`; `tests/test_portal_frontend.py::test_record_sheet_saves_a_not_done_day_with_its_reason` compares the two. `washing_daily_reports.exception_reason` is `varchar(80)`, so values must fit in 80 characters, and there is no database CHECK — the schema is the only validator. Reasons are **added, never removed**: the column also holds free text written before the list existed, and dropping a value would fail validation the next time such a record is edited. **This list is not the excused list below**: a new reason does not excuse a 0-table day from compliance until the O&M Head adds it to `washing_excused_reasons`.
- **Excused reasons list** (backend only, no portal screen): defaults *Work not started*, *Rain*, *Water shortage*; stored in `app_settings` (`washing_excused_reasons`). `GET /api/scheduled/washing/compliance-reasons` (O&M Head and washing Assignees) returns the list; the O&M Head changes it with `POST` `{"reason": "…"}` (add one), `DELETE ?reason=…` (remove one) or `PUT` `{"reasons": [...]}` (replace the list; up to 50 reasons of up to 80 characters, duplicates ignored). Every change is written to the audit log.

## Spreadsheet uploads (October 2026)
- **Daily washing upload** (Washing → *Upload Excel* → *Daily washing*): download a month's sheet (`GET /api/scheduled/washing/daily-template?month=YYYY-MM[&plant_ids=…]`), pre-filled with one row per set-up plant and day up to today; saved days show their values and status. Type *Tables cleaned* (0 when no washing was done; there is no reason column), leave empty days empty, and upload (`POST /api/scheduled/washing/daily-import?dry_run=true|false`, .xlsx or UTF-8 .csv, 2 MB, 3,000 day rows). A user's own file with the columns *Site code*, *Date* (DD-MM-YYYY), *Tables cleaned*, *Remarks* also works. Rules match the cycle sheet: O&M Head / washing Assignee rows are saved as confirmed; a Site Engineer's rows (own plant, last 45 days) stay pending with one review notification per plant; cycle numbers and completion are worked out exactly as day-by-day entry would. Every row is checked first and nothing is saved while any row has a problem. A day already saved with the same values is reported as *Already saved* and skipped; a different value for a saved day is a problem (edit that day in the portal). Dates older than two years are refused (the cycle sheet cannot show them).
- The *Plant setup* tab keeps the existing washing setup import.
- **Site Issues upload** (Site Issues → *Upload Excel*): `GET /api/issues/import/template` and `POST /api/issues/import?dry_run=true|false` (500 rows). Required: Site code, Issue category, Description, Severity. Optional: Problem, Equipment / unit (linked to a registered unit of the plant when it matches), Occurred on, Target date (default deadline by severity: 2 / 4 / 10 days, as in the Raise Issue form), Assignee email, Maker, Impact. Same scope rules as Raise Issue; tickets start as Open or Assigned with an `issue.created` history entry. A row matching a ticket that is not closed (same plant, category, equipment, description) is skipped. Heads and Assignees get one summary notification each; critical tickets still alert individually. Resolving and closing stay in the portal (evidence and root cause are required there).
- **Preventive Maintenance**: the existing plan upload now offers the *Excel template* (`/static/templates/PM_Task_Plan_Template.xlsx`) next to the CSV template; the upload buttons are shown to the O&M Head only, matching the server rule. Completing PM work by spreadsheet is not supported because completion requires before/after photos.
- **Remarks column in every upload sheet**: daily washing (stored on the day's report), washing setup (the column formerly called *Notes*; files with *Notes* still import), Site Issues (saved as the ticket's first message, shown in its activity) and the PM plan (added to the log of every task the row creates). Use it for the current situation, e.g. "vendor called, spare expected Friday".
- **Washing beyond three cycles** (e.g. robot cleaning finishing the month early): once all three cycles of a month are complete, further days are no longer refused — by the upload, the cycle sheet or the single-day report. They are saved on cycle 3 as extra washing; no fourth cycle is created and the completed cycles stay as they were (a confirmation of an extra day never re-announces a completed cycle). The month's record counts **times washed** (confirmed cycle tables ÷ tables per cycle) and **extra cleaning** (confirmed mid-cycle re-cleaning plus work after cycle 3). Both appear in the *Monthly summary* sheet of the downloaded month workbook (with cycle completion dates, tables awaiting review, days worked and days not done), in the cycle sheet header, and as `summary` in `GET /api/scheduled/washing/plants/{id}/cycles?month=`; this recordkeeping total is separate from compliance, which credits only post-cycle-three extra work.

## Sequential Module Cleaning cycles (November 2026)
- Cycles advance by **distinct tables cleaned**, not by the calendar date range. Cycle 2 begins only after all configured tables in Cycle 1 are cleaned; Cycle 3 begins only after Cycle 2 is complete. A table already recorded in an incomplete cycle is refused for every role; between-cycle re-cleaning is recorded through the separate *Extra Cleaning* action. Cycle 3 is the last cycle; extra washing after all three cycles is recorded on Cycle 3.
- Cycle date ranges and deadlines remain rate targets: they show how quickly the plant is being cleaned, but do not start or skip a cycle. The record sheet keeps the active cycle selectable after its scheduled date window and prevents selecting a cycle that has not started.
- Back-filling, editing or deleting a day re-numbers later records in date order using `_cycle_sequence` in `app/scheduled/washing_cycles.py`. A new cycle is assigned only after the preceding cycle reaches its table count. The cycle-rule version change triggers a one-time historical recount on startup, with audit entries; this version also splits only unambiguous legacy reports whose fresh tables exactly complete a cycle and whose repeated tables can safely move into the next cycle. The original report keeps its ID and evidence; the split entry is separately audited. Do not run it directly against production without approval.

## Same-day cleaning and Extra Cleaning (November 2026)

- **Record module cleaning** allows one regular entry per plant/date by default. If a regular entry already exists for a date in another cycle, that date is not offered again as a blank row; saved entries remain visible in their own cycle.
- A blank date row in the cycle sheet offers optional Before and After photo capture before table numbers are entered, and the step is open by default on today's row. Each photo saves the moment it is taken as a date-scoped draft and survives closing and reopening the sheet; saving an entry attaches them to its report. An After slot stays locked, showing "Save Before N first", until that slot's Before photo is saved. Both stages remain optional.
- **A day that finishes its cycle rolls into the next one automatically (December 2026).** The engineer types the whole day's work in one table list, in the order it was cleaned. If some of those tables are already in the running cycle and the remaining ones **exactly** finish it, the sheet saves the day as two ordinary entries on the same date: the tables that complete the running cycle, then the repeats as the first day of the next cycle. No confirmation is asked and no button has to be pressed — `planDay` in `assets/js/operations-calendar.js` splits the list and posts both entries together. The entered order is preserved inside each part. Both entries follow the usual review path: a Site Engineer's save is Pending for O&M Head / washing Assignee confirmation, a manager's save is Confirmed.
- The same roll-over happens when a day is **edited**, which is how an engineer corrects an entry while it is still Pending. `update_daily_report` splits the day when `_cycles_already_full` holds (all three cycles already complete) or when `_kept_work_finishes_its_cycle` holds (the non-repeated tables exactly complete the running cycle). The edited report keeps its ID and its evidence; the rolled-over tables become a second ordinary entry on the same date and are separately audited.
- If the fresh tables do **not** finish the cycle, the repeat is refused whole with a 409 and nothing is written: counting it would make the cycle look complete with tables still dirty. The sheet says how many tables the cycle still needs and points to **+ Extra cleaning** for re-cleaning.
- The former manual **Start Cycle N on [date]** control was removed from the record sheet in December 2026, together with `sameDayNextCycleCandidate`, the same-day mode it opened, and the `.ep-calendar__record-cycle-start` style. Nothing replaces it: the roll-over above is automatic, so there is no mode to enter. Entries already saved through the old control are untouched. The backend still accepts an explicit `same_day_next_cycle` entry marker (`_assert_same_day_next_cycle_allowed`, with its confirmed-completion-date, duplicate and backdating guards intact) -- the sheet simply no longer sends it.
- Between-cycle re-cleaning -- a repeat while the running cycle still has tables to clean -- uses the separate **+ Extra cleaning** action; only a day whose fresh tables finish the cycle is split into the next cycle on the same date. Explicit extra entries can share a date with a regular entry and remain visible in the calendar, but do not count toward cycle progress or plant compliance while any of the three cycles is incomplete.
- When Cycle 3 is completed and more tables are cleaned that same day, the remaining tables continue to be recorded as extra cleaning (`is_extra`, migration 048). Further washing on later dates after all three cycles is also counted as extra on Cycle 3; this post-cycle-three work increases the plant's compliance, and no fourth cycle is created.
- Existing historical entries created by the former same-date rollover behavior are retained. The one-time historical recount/split repair remains audited.
- Plant calendar chips show each report's cycle number, so historical same-date entries remain distinguishable by cycle.
- O&M Heads and active Assignees can correct or remove an extra-cleaning record from its calendar detail; removal requires confirmation and is audit-logged. Other roles cannot edit or delete these entries.
- **The same three actions are on the Module Cleaning board** (November 2026), so an entry recorded by mistake no longer has to be found inside a plant's calendar. The board's existing *Entry status* filter gained **Extra cleaning**: it lists the month's entries within the plant, cycle and date already filtered, labelled and coloured exactly as the calendar labels them — purple *During cycle N* for `is_extra` re-cleaning, blue *After cycle N* for `post_cycle` days. Each entry shows its date, tables, cycle, remark and reporter; the three actions (*Edit extra cleaning*, *Count as cleaning (not extra)*, *Remove extra cleaning* behind the same two-step confirm) appear only where the server already answered `can_edit`, i.e. the O&M Head or an active Assignee. Everyone else sees the entry read-only. The **+ Extra cleaning** form is reachable from the board too, pre-scoped to the plant filtered, and asks which plant first when none is in scope.
- **The blue *After cycle N* badge is per month** (December 2026): the board's overview reads about three months of reports in one request, and the `post_cycle` flag used to be derived by running the cycle sequence over that whole window, so once one month filled its three cycles every later month's ordinary day came back flagged as cleaning done after the cycles. It is derived per `cycle_month` now, exactly as the per-plant cycle sheet (`month_cycles`) derives it. The filter still lists both kinds — purple re-cleaning during a cycle and blue cleaning after all three — and **+ Extra cleaning** stays available whatever the cycles' state, because re-cleaning during a running cycle is what it records.
- Both screens drive all of this through one module, `assets/js/extra-cleaning.js`: the labels, the colour classes, the three actions, the two-step confirm, the table-number parser and the form. No endpoint, permission rule or confirm flow was added — the board uses the existing `PATCH`/`DELETE /api/scheduled/washing/daily-reports/{id}` and `POST .../sheet`, and the server-side guard remains the only permission. After any change the board re-reads `GET /api/scheduled/washing/overview` rather than patching a figure locally, because converting an entry moves tables into a cycle's progress and can complete it; the entry list is read from that same call (`include_reports=true`, with `report_days` trimmed to the month) only while the Extra cleaning filter is on.
- A cycle's sheet may include the previous cycle's completion date as its range start, but will not offer a blank ordinary-entry row when that date already has a regular record.
- When a date contains multiple saved entries (for example, regular work and explicit extra cleaning), the sheet preserves each report separately and orders them by `created_at`.
- **Carried-over tables are named on the cycle header.** Cycles 1 and 2 count up to the plant's table count and hand the surplus to the next cycle (`_cycle_ledger`), so a cycle's total can legitimately exceed the days listed on its own sheet — those earlier days sit on the previous cycle's sheet. The header therefore reads `514 of 207 tables (414 on this sheet + 100 carried over from Cycle 2)` whenever a cycle was handed work. It uses `carried_in_confirmed` from `GET /api/scheduled/washing/plants/{id}/cycles`, which is the carried part of the **confirmed** figure shown; `carried_in` includes work still awaiting confirmation and so explains `confirmed + pending` instead. No count changed — only what the sheet says about it.

## Cleaning activity compliance
- Dashboard, plant profile and Module Cleaning monthly compliance use confirmed cleaning work against the month's plan, rounded to one decimal place. Mid-cycle extra cleaning stays as a calendar record and does not increase compliance; only extra cleaning recorded after all three cycles are complete contributes to a plant's score. A plant's score can exceed 100% when the total confirmed work exceeds the plan. Portfolio scores remain capped so one plant's surplus cannot cover another plant's shortfall. Pending and rejected reports do not count as confirmed work.
- The Module Cleaning board's card ring and table percentage show the plant's monthly compliance rate; the C1/C2/C3 bars show per-cycle table progress. Cycle dates and the existing lateness threshold continue to measure pace; they do not determine the activity-compliance score.
- The Module Cleaning board defaults to cards and offers a per-user cards/table view preference. Its table view shows the saved cleaning range and table count for the selected date, or the selected cycle's month-to-date reports when All dates is selected; All cycles uses the plant's current cycle. These values come from the existing overview payload and refresh when the board is opened. The “Compliance (%)” column matches the card ring. Switching views only rerenders the already-loaded rows.
- A period with no planned activity reports 0% and is labeled as unscheduled. The current washing schema has no cancelled-activity status/history, so no status is invented or excluded as cancelled. It also has no reliable module-area values; Cleaning Coverage is therefore not shown. Actual module area per table or report would be required to calculate it.

## Washing day summary and cycle sheet view (October 2026)
- **Record washing** shows at least 10 days without scrolling (rows are one line: status chips and reporter side by side; the sheet is up to 66% of the screen tall). The plant overlay no longer has its own inner scroll box, and a re-render of the same view (month loaded, days saved or confirmed) keeps the overlay and the sheet where the user had scrolled.
- **Cycle updates & confirmations** shows *Today*: the plants whose tables were cleaned today and confirmed, cleaned but awaiting confirmation, and not cleaned / not reported (each plant opens its overlay). **Day summary** opens any day, for all plants or one plant: plants grouped by that day's status (same rules as *Day by day*: confirmed, awaiting review, not done with reason, rejected, not reported), tables cleaned, the day's target and the difference (O&M team only; field users never receive targets), cycles completed on that washing date, and confirmations made that day (by confirmation time, India time, whatever day was washed) with who confirmed. Backed by `GET /api/scheduled/washing/day-activity?day=YYYY-MM-DD[&plant_id=…]` (read-only; O&M team: every set-up plant, Site Engineer: own plants).
