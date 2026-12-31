# Solar91 — PM checklist tracking (changes-only deployment)

## Install

1. Back up your Supabase database and test on staging. For a new PM tracking installation, run `database/migrations/051_pm_checklist_tracking.sql` before deploying the application files. Apply `database/migrations/060_pm_checkpoint_photo_sets.sql` after the previously installed migrations and before deploying the updated application. It remaps existing checkpoint After-photo slots and enforces unique phase/slot assignments; resolve any duplicate-slot preflight error before retrying.
2. Overlay the changed files from this archive onto the matching paths in the original Solar91-ONM project, then deploy the existing application normally. No new Python or JavaScript dependencies are required.
3. For the permanent recurring workflow, use Manage PM schedule as O&M Head or Assignee after verifying the existing recurrence schema. No sample records have been inserted into your live database.
4. Sign in as a Site Engineer assigned to one or more plants to record a checklist; Site Engineer submissions await O&M Head approval. Assignees and O&M Heads can also record eligible checklists, which are approved on submission. An O&M Head or an Assignee can grant/deny a permission request. Existing portal authentication and Site Engineer plant scope are used.

For the four-activity split effective **1 December 2026**, follow [PM_ACTIVITY_SPLIT_RELEASE.md](./PM_ACTIVITY_SPLIT_RELEASE.md) and apply migration 072 only after its read-only preview, staging validation and backup. Pause PM entry and the recurrence worker during the migration. December 2026 and later generated months are converted in place; the existing combined activities before December remain historical records.

## SQL scheduling

For December 2026 and later, allowed `equipment` values include:

- `Inverter`
- `ACCB`
- `4 Pole + ACDB`
- `Aux. Transformer`
- `GSS VCB & Kiosk`
- `GSS Switchyard`
- `Transmission line`
- `Earth pit`
- `Miscellaneous`

The historical `4 Pole + ACDB + Aux. TX` and `GSS visit` categories remain valid only for existing activities scheduled before 1 December 2026.

Use your actual database values. The following is a **commented example**, not a preloaded schedule:

```sql
-- Verify the plant ID and site code first:
SELECT id, site_code, plant_name FROM plants ORDER BY site_code;

-- Replace the example site code, equipment IDs and dates with the approved actual schedule.
-- INSERT INTO pm_tracking_activities (plant_id, equipment, equipment_id, scheduled_on)
-- SELECT p.id, v.equipment, v.equipment_id, v.scheduled_on::date
-- FROM plants p
-- CROSS JOIN (VALUES
--   ('Inverter', 'REPLACE_WITH_ACTUAL_INVERTER_ID_1', '2026-11-01'),
--   ('Inverter', 'REPLACE_WITH_ACTUAL_INVERTER_ID_2', '2026-11-03'),
--   ('ACCB', 'REPLACE_WITH_ACTUAL_ACCB_ID', '2026-11-15')
-- ) AS v(equipment, equipment_id, scheduled_on)
-- WHERE p.site_code = 'REPLACE_WITH_ACTUAL_SITE_CODE';

-- Review the resulting monthly assignments:
SELECT p.site_code, a.equipment, a.equipment_id, a.scheduled_on, a.status, a.permission
FROM pm_tracking_activities a JOIN plants p ON p.id = a.plant_id
WHERE a.scheduled_on >= DATE '2026-11-01' AND a.scheduled_on < DATE '2026-12-01'
ORDER BY p.site_code, a.scheduled_on, a.equipment_id;
```

Enter one row for each physical inverter. The migration prohibits repeating the same inverter ID (ignoring case and surrounding spaces) in the same plant/calendar month. Other equipment can have multiple independent visits where the schedule calls for them. Do not edit workflow fields or delete submitted activities through SQL. For schedule changes, coordinate with the O&M Head and use a maintenance window; application actions serialize by plant row lock, but direct SQL writes must explicitly acquire the same lock if done concurrently. The database administrator is trusted.

## Workflow and metrics

- The new PM pages read the SQL-assigned checklist activities. All-plant matrix/cards, plant tracker and calendar use the same API and data. A scheduled date must arrive before an engineer can submit. Actual inspection dates can be later than the scheduled date, but cannot be future dates or earlier than the scheduled date.
- Site Engineers scoped to the plant, portfolio Assignees and O&M Heads can submit eligible activities. Every check requires an OK / Not OK / N/A result. Non-OK checks require observations. Each non-N/A checkpoint requires one Before photo; each OK checkpoint also requires one After photo. Capture After evidence for Not OK findings after rectification as follow-up evidence. N/A checkpoints retain the existing required-justification behavior and do not require photos. Slots 2-3 remain historical and are not offered for new PM uploads. An O&M Head can waive both photo phases for a reasoned range of PM dates up to 92 days, including future scheduled dates; the activity still cannot be submitted before its scheduled date, and any submission missing photos is explicitly audited. Replacing a Before photo explicitly warns and clears that checkpoint's saved After photo so the replacement evidence can be captured again. Existing PM photos in historical slots 2-3 remain visible and downloadable. PM photo rows expire 30 days after upload; the checklist and audit history remain. Submission creates no Site Issue: the plant's PM Assignee reviews the record and raises the Not OK findings they confirm in one go; see `docs/PM_CORRECTIVE_ISSUES.md`.
- An Assignee or O&M Head can add supplementary camera or gallery photos to an existing submitted or approved PM record. The original activity, checklist answers, completion percentage and approval status are unchanged. A supplementary uploader can remove their own post-submission photos before or after checkpoint tagging; the PM Assignee and O&M Head retain their existing gallery deletion permissions. The delete is audited and updates only the photo evidence count.
- Site Engineer submissions are `Pending approval`; Assignee and O&M Head submissions are approved immediately and record the submitter as reviewer. Only O&M Head can approve or return Site Engineer submissions for correction. An O&M Head can also approve an already-returned activity as-is from its calendar detail, with a required reason; this preserves the submitted checklist and evidence and records the decision in the audit history. Approving is confirmed on screen before it is sent. An approval given by mistake can be withdrawn by an Assignee or the O&M Head from the activity's detail panel with a required reason: the activity returns to `Pending approval` with its checklist, readings and photographs unchanged, the approval stamp is cleared, the reason is kept on the record and in the audit history, and the engineer and the plant's Assignees are notified. Withdrawing is not available for any other status. Approval is the only status included in the new checklist completion percentage. An unapproved activity remains overdue after its scheduled date, including while it awaits review; only future activities can be sequence-locked.
- An activity becomes submittable on its own scheduled date even if an earlier activity is unfinished or unapproved. Earlier activities remain unchanged and overdue; the O&M Head or an Assignee can manually move an unstarted activity to a later date through **Manage PM schedule**. Before its own scheduled date, an earlier-date unapproved activity can still lock it. Same-date activities can proceed together. An Assignee can grant a requested future activity. An O&M Head can grant a request or select one or more blocked future activities across plants from the **Manage PM schedule** editor; the batch is limited to one month, requires a reason, validates every selected activity before writing, and records an audit entry per activity. A grant applies only to the selected activity; it does not change dates or complete or move earlier work, and the activity still cannot be submitted before its own scheduled date. The existing cycle-plan and work-order systems are not changed.
- Existing cycle-plan markers stay visible if there is no corresponding tracking assignment for the same plant/category/date. Unassigned checklist-covered markers show `Not assigned`; they do not enter the tracking denominator or sequence. Populate **every** checklist-covered planned activity through SQL before using the new workflow operationally. For IDT Transformer, VCB and GSS visit, no checklist was invented. Their existing records remain visible separately and are not included in the new locking/approval system. Legacy work orders remain separate, with their original statuses and history; do not duplicate work by creating new tracking assignments for already completed legacy jobs without reconciling them first. The combined four-pole category tracks the four-pole check only, not completion of ACDB or auxiliary transformer. Weather Station & UPS, Fire & Safety and separate module/structure/robot schedules are excluded. The five inverter-group checks remain as in the Monthly worksheet.
- A plant with **no PM schedule at all** is set up from the same **Manage PM schedule** editor, by O&M Head or Assignee. Two things used to block this and no longer do. First, a plant with no saved Inverter `pm_unit_config` reads as **0 inverters** instead of refusing to open the editor: its ten single-visit equipment types can be scheduled, and the editor says on screen that the inverter count is missing. Second, creation requires a day for every inverter only where a count is saved; inverter rounds are added later through Edit, which now accepts a plant whose inverters are not all scheduled yet. A rule naming an inverter **beyond** the configured count is still refused, because that is a count that was lowered and left rounds behind.
- The plant dropdown also offers **All plants with no PM schedule yet**. It lists every active plant with no recurring rule, pre-ticked, and gives each selected plant the same day for each of the ten single-visit types, from the chosen period on (`GET /api/pm-plan/schedules/bulk/unplanned`, `POST .../bulk/preview`, `POST .../bulk/save`). **Inverters are never part of a batch**: counts differ per plant, so each plant's rounds are set in its own editor afterwards. A batch never touches a plant that already has a schedule, is capped at 25 plants, writes each plant through the same planner and audit entry as a single-plant save, and reports any plant it could not set up cleanly (its own activity history, a legacy work order) as **skipped** rather than forcing it. Preview then save, with a token, as elsewhere in this editor.
- The new CSV export includes assigned records and existing schedule/work-order context, with source and status distinguished. The main Overview displays the new monthly scoped checklist progress when assigned records exist, with legacy work-order counts labelled separately. Legacy trend and health calculations still use their original data sources to avoid silently mixing metrics. The recurring schedule editor appears for O&M Head and Assignee roles. Its **Unlock multiple blocked activities** section is O&M Head-only and adds no separate dashboard or per-row action. Manual approval or return of Site Engineer submissions remains restricted to O&M Head; checklist submission follows the separate role/state rules above.

## Navigation and the plant tracker

- The all-plants dashboard opens a plant straight on **that plant's PM calendar**, in the month the dashboard was showing, from both the Matrix and the Cards view. The calendar carries **← Back to all plants**, which returns the dashboard with its search, filters, layout and scroll position unchanged. The plant's PM tracker is reached from the Plants tab, where its **Open PM calendar** button opens the same calendar with **← Back to plant tracker**.
- The portfolio summary tiles are interactive filters: **Plants planned** filters the planning scope, **Scheduled** shows plants with assigned activities, and Approved / Pending approval / Overdue / Locked filter plants with a matching activity. Click a selected tile again to clear that tile's filter; the other search and filter controls continue to apply.
- The all-plants matrix defaults to site-code alphabetical order. The portfolio's **Date** filter requests only activities scheduled for that day and shows plants with activity on that date; clicking a plant carries the selected date into its PM calendar. The date must belong to the selected **Period**; changing Period clears an incompatible date. **Compliance** filters plants by their period status: On schedule, Behind, Not started or Not planned. Clear filters resets both. The date and compliance filters do not change activity scheduling, approvals or locking.
- Each split record is counted separately in the PM activity totals, portfolio monthly checklist counts, tracker, calendar, equipment matrix and PM summary export. Migration 072 recalculates existing generated-month ledger counts from the persisted activities.
- The Plants-tab PM tracker shows equipment-wise progress and sequence control. Open the PM calendar to view individual activities and their checklist or approval details.
- An activity that is not open to the signed-in user for recording can still be opened read-only: the checklist renders with a "Preview only — nothing is saved" banner, its submit button disabled, and the submit path refuses to send it. The server refuses it as well.
- Checklist actions now also raise notifications (submission, approval, return, permission request and decision) and a daily reminder for overdue activities and the approval queue. See `docs/NOTIFICATION_CENTRE_AND_EQUIPMENT_RESPONSIBILITY.md`.

## Validation

`pytest -q tests/test_pm_tracking.py` exercises cross-plant scope, incomplete/abnormal check validation, unlock on the activity's scheduled date despite earlier unfinished work, future-activity locks and permission overrides, independent inverter approval, reasoned O&M Head approval of returned activities, return/resubmit, same-date unlock and legacy marker visibility. Browser tests cover the returned-activity approval control and the PM checklist flows. The standalone design preview is illustrative and is not a live database or an authentication system. Run the complete project test suite and verify on a staging Supabase/PostgreSQL instance before production. No live Supabase credentials were provided and no migration has been executed against your database.

## Checklist catalogue releases

See [PM_ACTIVITY_SPLIT_RELEASE.md](./PM_ACTIVITY_SPLIT_RELEASE.md) for the December 2026 split and deployment sequence. [PM_CHECKLIST_V3_RELEASE.md](./PM_CHECKLIST_V3_RELEASE.md) and [PM_CHECKLIST_V2_RELEASE.md](./PM_CHECKLIST_V2_RELEASE.md) are historical catalogue release records. The legacy scheduling examples earlier in this document are historical context; do not rerun existing loaders or migrations for this content update.
