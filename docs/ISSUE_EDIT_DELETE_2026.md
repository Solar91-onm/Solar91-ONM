# Solar91 O&M — Site Issue correction, reversible deletion, and restoration

## User workflow

Only a signed-in **O&M Head** sees **Move to Deleted** and **Deleted tickets**. The assigned **Assignee** can edit their ticket and request deletion from the Status menu in Edit; an O&M Head must approve the request before it enters the reversible archive.

- Open Site Issues → ticket → **Edit details** to correct severity, description, category, maker, equipment or occurrence date. Add a correction reason and **Save changes**. Fields are patched through the authenticated `/api/issues/{id}` endpoint. Changes are recorded with old/new values in the audit history.
- Open the same ticket → **Move to Deleted**. Enter a reason (at least 8 characters) and the **exact ticket number**. The server archives the ticket without destroying private evidence, work-step records, history or ticket number. It disappears from active registers, search, dashboard counts and reports.
- Open **Site Issues → Deleted tickets**, find the ticket and choose **Restore**. Enter a reason and confirm. Its original status, work history, attached photos and ticket number return to the active system. There is no automatic irreversible purge.

Administration, Site Engineers, Assignees and Viewers **cannot** directly archive or restore tickets or list the archive using the management endpoints. An Assignee may only request deletion of their own assigned ticket; only an O&M Head can approve or reject it. Role enforcement is server-side, not just a hidden button. Mutations require a verified Supabase bearer token.

## Database requirements

**Before deploying the new application**, review and back up the database, then apply the approved `database/migrations/025_issue_safe_deletion.sql` and `database/migrations/045_issue_equipment_running.sql` using a controlled Supabase migration process. Do not use `python scripts/migrate.py` as a bulk production runner; it does not track applied migrations and includes historical data-changing SQL.

Migration 025 adds nullable `issues.deleted_at`, `issues.deleted_by`, and `issues.deletion_reason` columns and two indexes. Migration 045 adds nullable `issues.equipment_running`; only an explicit `false` on an open Inverter or String issue contributes its `unit_count` to the units-down figure. Existing rows remain `NULL`, and the column does not change whether a ticket is open. No ticket data is removed or renumbered. Existing issue_history and audit_logs remain unchanged.

Take a Supabase backup before applying migrations. Use staging before production. The original O&M workflows, PM group-by-equipment quantities, Washing, Command Centre drill-downs, reports, and read-only Ask Solar91 search are preserved in this release.

## API changes

- `PATCH /api/issues/{uuid}` — existing endpoint improved to record before/after changes, accepts optional `change_reason`.
- `DELETE /api/issues/{uuid}` — O&M Head only; JSON body `{ "reason": "Duplicate entered by mistake", "confirm_ticket": "ISS-0009" }`. Soft deletion only.
- `POST /api/issues/{uuid}/deletion-request` — assigned Assignee only; requires a reason and exact ticket number.
- `POST /api/issues/{uuid}/deletion-requests/{request_id}/review` — O&M Head only; approval moves the ticket to the reversible archive, rejection keeps it active.
- `GET /api/issues/deleted?limit=100` — O&M Head only, newest deleted first.
- `POST /api/issues/{uuid}/restore` — O&M Head only; JSON body `{ "reason": "Restored after verification" }`.

`GET /api/issues`, bootstrap/state collections and site issue counts exclude deleted records. Browser state-sync cannot recreate a ticket if an archived record with the same ticket number exists. Archived tickets cannot be edited or progressed until restored.
The Site Issues dropdown defaults to open issues. **All closed issues** shows only **Resolved** and **Closed** tickets; it does not include active tickets.

## Verification

- `pytest -q` — includes `tests/test_issue_admin_archive.py`.
- `for f in frontend/static/js/*.js; do node --check "$f"; done`.
- Browser UI test was performed against simulated `apiFetch` responses, validating the edit button, confirmation dialog, archive listing and restore controls at desktop and mobile widths. This is not a live Supabase acceptance test.
- In staging with Clerk email-code sign-in, verify O&M Head operation plus 403s for other roles; check audit trail, two-browser stale state behavior, and attachment access after restoration.

## Edit, dates and close by the ticket's Assignee; configurable deadlines (October 2026)

- **Who can edit / close / request deletion.** The O&M Head on any ticket, and an **Assignee on a ticket assigned to them**. Site Engineers, Administration and other Assignees get 403. An Assignee cannot edit a Closed ticket (409) and cannot move a ticket to equipment outside their own equipment types (403). An assigned Assignee may request deletion in the Edit status dropdown by entering a reason and confirming the ticket number. The request remains pending until an O&M Head approves or rejects it; approval archives the ticket reversibly, while direct archive and restore remain O&M Head only.
- **One edit dialog** (*⋯ → Edit details* on the ticket desk, or *Edit* in the register): priority, issue type, sub-category, equipment, description, maker, start date and deadline, with a required reason. It sends one `PATCH /api/issues/{id}`; a deadline change made there is also written to `issue_etc_changes`, and a deadline before the start (or, without a start, before the ticket was raised) is refused. Changing the priority moves an untouched deadline to that priority's default so the effect is visible before saving.
- **Close and closure approval.** The compact issue drawer starts with the ticket number, plant, equipment, status, description and current actions. The full record and photos are behind **Edit full details**, collapsed by default with a per-user browser preference. **Close issue** asks for a required remark and whether the issue is resolved. Yes uses the existing Resolved workflow and records the remark as the resolution note. An Assignee can also choose **Request closure without resolving (O&M Head approval)** from Edit → Status for an open ticket, including one still Assigned or Acknowledged. This moves it to **Pending Closure**, records the requester, reason and prior status, and notifies the plant's O&M Head(s). The ticket remains open until an O&M Head confirms closure or sends it back to its prior status with a remark. **Request deletion** is a separate option for tickets raised accidentally; O&M Head approval moves the ticket to the reversible Deleted tickets archive. No by an O&M Head closes immediately with the remark as the closure reason. Notification failures are logged without undoing a committed status change. Pending Closure remains in open ticket counts.
- **Default deadlines.** *Site Issues → ⏱ Deadlines* (O&M Head): hours or days for new Critical and Medium tickets (standard 48 h / 96 h, 1 h – 90 days). Stored in `app_settings` (`issue_deadline_hours`, no migration), audited in `audit_logs`, served by `GET /api/issues/deadlines` and changed by `PUT /api/issues/deadlines` (`{"critical_hours":24,"medium_hours":72}`). They apply to tickets raised afterwards: the raise form, the Excel upload and any ticket created without a deadline. Ticking *Also move open tickets that still have the old default* (preview via `dry_run`, then `apply_to_open`) moves open tickets whose deadline is still the old default — counted from when each was raised — and logs each move in the ticket's deadline history. A ticket whose deadline was ever changed by hand, or that was given its own target date, keeps it; Resolved and Closed tickets are never touched.
- **Time zone fix.** The raise form and *Change dates* sent plant-local times without a zone, so the server stored e.g. a 10:00 deadline as 10:00 UTC (15:30 IST). They now send exact UTC instants (`s91LocalToUtc`). Tickets saved before the fix keep their stored value; open ones still on the default are corrected the next time the O&M Head moves open tickets to a new default.
- Tests: `tests/test_issue_deadlines_and_assignee_edit.py`, `tests/test_issue_workflow_rules.py`; browser: the Playwright UI suites drive the real portal against a local SQLite server.
