# PM activity split — effective 1 December 2026

The recurring PM activities `4 Pole + ACDB + Aux. TX` and `GSS visit` are split into four independent checklist records from December 2026 onward:

| Activity | Checklist items |
| --- | ---: |
| 4 Pole + ACDB | 26 |
| Aux. Transformer | 25 |
| GSS VCB & Kiosk | 22 |
| GSS Switchyard | 27 |

The current task text, ordering and applicable guidance remain unchanged. The existing combined records scheduled before December 2026 remain available with their historical checklist. New December 2026, January 2027 and later recurring schedules use the four split categories.

Each split activity has its own date, status, checklist, permission, approval, photos, notifications and corrective-issue workflow. Same-day activities are independent for one-time and future schedule changes. The original activity ID stays with `4 Pole + ACDB` or `GSS VCB & Kiosk`; the child record receives a new ID. Migration 072 recalculates checklist item IDs, moves checkpoint photos and issue references, preserves untagged activity photos on the original, and leaves ticket IDs/numbers unchanged. It updates generated-month counts directly because `ensure_month()` does not rebuild a month already recorded in its ledger.

The PM dashboard, plant tracker, calendar, equipment matrix, overview activity totals and PM summary export count persisted activity rows. Thus a split pair contributes two rows rather than one. The recurring ledger count is refreshed from persisted activity rows for each generated month.

## Deployment order

1. **Stage and preview.** Test the application changes and migration on an isolated staging copy. Run [03_preview_pm_activity_split.sql](../database/manual/03_preview_pm_activity_split.sql) as read-only SQL. Review the affected activities, checklist sections, photos, issues, existing target activities/rules, and generated-month count estimates. Do not proceed if any item is unmapped or a conflict is reported.
2. **Back up and verify restore readiness.** Create a protected full-database backup using the organization's approved Supabase/PostgreSQL backup process. Keep it outside the application repository and confirm the DBA can restore it to a separate database. A table-only export is not a substitute for the database backup because this migration changes constraints, rules, functions and linked records.
3. **Pause writes.** Announce a short PM maintenance window. Stop the application-managed PM recurrence worker (`PM_RECURRING_JOB=false`, then restart the web instances) and verify it is stopped. The application has no PM-specific server-side write-pause switch; use the approved portal maintenance/read-only procedure or briefly stop/block API traffic so users cannot submit, approve, return, change schedules, upload PM photos or raise PM issues during the transaction. Do not rely on hiding buttons in the browser.
4. **Apply migration 072 once, as one transaction.** Run the entire [072_pm_activity_splits.sql](../database/migrations/072_pm_activity_splits.sql) in the established migration process. It takes the existing PM advisory transaction lock. Do not split the file into separate executions. A preflight exception rolls the transaction back; stop and reconcile the reported data rather than guessing.
5. **Deploy application code.** Deploy the matching application revision after the database transaction commits. Do not resume PM writes on an old application version.
6. **Verify before resuming.** Re-run the read-only preview; confirm no combined rules remain, activity dates and statuses are unchanged, each split activity is present, checkpoint photos and issue links resolve, and generated-month counts match persisted rows. On staging, verify December and January recurrence, individual schedule shifts, submit/approve/return, evidence, issue raising, notifications, filters and exports. Then restart with the existing recurrence setting and resume portal access.

## Backup and rollback

- **Before commit:** any migration error aborts the transaction. Do not issue compensating SQL; inspect the preflight message and resolve the data with the PM owner before retrying.
- **After commit, before PM writes resume:** if application deployment or verification fails, keep PM writes and recurrence paused. Restore the pre-migration full backup to a separate database, validate it, and have the DBA follow the approved database recovery/cutover procedure. Do not overwrite production without explicit authorization.
- **After PM writes resume:** stop PM writes and recurrence first. Preserve/export the new PM activity rows, photos and issue links created since resumption, then have the DBA plan recovery from the pre-migration backup and reconcile those new records. There is intentionally no automatic reverse migration: merging two independently edited, approved records back into one would risk data loss.

## Re-application and safety

Migration 072 is a single transaction and is safe to run again after a successful commit: no combined activities or recurring rules remain to clone, the phase metadata is set to the same values, and the function and constraints are replaced with the same definitions. It does not delete records, reset workflow state, change scheduled dates, or rebuild generated months. Do not test this by pointing at a live or shared database; the repeat-application check belongs in an isolated PostgreSQL test environment.

No live database was accessed and no migration was executed as part of this code change.
