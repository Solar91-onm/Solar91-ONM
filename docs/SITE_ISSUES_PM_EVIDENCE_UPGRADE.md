# Solar91 O&M — cumulative changed-files upgrade

Apply these files over the original uploaded Solar91-ONM repository. Do not apply earlier experimental packages afterward. No production deployment performed.

- Site Issues: internal equipment rank, oldest first by default; existing table, toolbar, filter chips, tracking, separate action drawer, action summaries. No visible P1–P5 categories.
- PM: checkpoint-linked before/after photographs mandatory for new submissions; existing three-photo floor retained. Existing approved records unchanged. Retake support before submission; legacy unlinked evidence remains separate.
- All-plants PM: simplified matrix and detailed activity drill-down.
- Dashboard: clear view and date/plant context for supported drill-downs. Full tile-by-tile browser validation remains pending.
- Cleaning: photos remain optional by default. When an O&M Head enables the per-plant photo policy, pending recent completed reports require 4 Before + 4 After photos; existing backfill and extra-cleaning exemptions remain. The daily gallery and viewer show each photo's stage and cleaning date. Existing confirmed records are not reopened. Apply migration 061 after the existing photo migrations. Private report gallery remains available.
- Existing camera and photo authorization retained. No new database migration: plant photo setting uses existing washing configuration JSON. Verify storage consumption for mandatory PM evidence, physical camera access, and live Supabase before production.

## Verification
Previous focused run: 33 backend tests passed; 3 UI tests passed. Latest cleaning policy/evidence regression run: 9 passed. Python compilation, changed JavaScript syntax, and git diff whitespace checks passed. Full suite not rerun after latest edits. Older action-log browser tests targeted the former Edit Issue overlay and failed in an intermediate run; final browser coverage remains incomplete. No automatic CCTV inventory/health monitoring is introduced by this package.
