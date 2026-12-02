-- Migration 059: Read index for the central Module Cleaning photo gallery.
--
-- STATUS: NOT APPLIED. Nothing in this repository applies it automatically — scripts/migrate.py
-- refuses to run against a populated database, and no deploy step runs migrations. Apply it by
-- hand on a backed-up staging database first, per docs/RENDER_DEPLOYMENT_RUNBOOK.md
-- ("Database migration safety").
--
-- Additive and reversible: it creates one index. No table, column, row, policy or permission is
-- changed, and no data is read or written. Safe to apply while the application is serving.
--
-- ─────────────────────────── Why this index ───────────────────────────
--
-- app/photos/router.py `module_cleaning_gallery` drives its scan from:
--     WHERE site_photos.link_type = 'washing'
--     ORDER BY site_photos.created_at DESC, site_photos.id DESC
--     LIMIT 48
-- and app/photos/retention.py `purge_expired_washing_photos` drives the three-day sweep from:
--     WHERE site_photos.link_type = 'washing' AND site_photos.created_at < :cutoff
--     ORDER BY site_photos.created_at, site_photos.id
--
-- The nearest existing index is ix_site_photos_link_created (link_type, link_id, created_at)
-- from migration 043. It cannot order these queries: link_id sits between the equality column
-- and the sort column, so PostgreSQL must read every washing row and sort it. The gallery's
-- first page therefore gets more expensive with every cleaning photo ever uploaded, even though
-- it only ever shows 48 rows.
--
-- A partial index keyed on the sort columns answers both queries from the index in order, and
-- stays small because it only covers washing evidence. Partial-on-link_type follows the pattern
-- already established by ux_site_photos_washing_slot (042) and ix_site_photos_pm_item (056).
--
-- ───────────────────── Confirm the plan before applying ─────────────────────
--
-- Run these on staging with representative data. Apply the index only if the "before" plan shows
-- a sequential scan on site_photos or a sort of many rows, and the "after" plan improves.
--
--   EXPLAIN (ANALYZE, BUFFERS)
--   SELECT id FROM site_photos
--   WHERE link_type = 'washing'
--   ORDER BY created_at DESC, id DESC
--   LIMIT 48;
--
--   EXPLAIN (ANALYZE, BUFFERS)
--   SELECT id FROM site_photos
--   WHERE link_type = 'washing' AND created_at < now() - interval '3 days'
--   ORDER BY created_at, id
--   LIMIT 5000;
--
-- Check first that nothing equivalent already exists, so no duplicate index is created:
--   SELECT indexname, indexdef FROM pg_indexes
--   WHERE schemaname = 'public' AND tablename = 'site_photos';

BEGIN;

CREATE INDEX IF NOT EXISTS ix_site_photos_washing_created
    ON public.site_photos (created_at DESC, id DESC)
    WHERE link_type = 'washing';

COMMIT;

-- ───────────────────── Applying to a live production database ─────────────────────
--
-- The statement above runs inside a transaction, which is what scripts/migrate.py needs when it
-- initialises an EMPTY database (it applies every migration in one transaction). On a populated
-- production database, take the ACCESS EXCLUSIVE lock out of the picture and build the index
-- without blocking writes by running this INSTEAD of the block above — on its own, with no
-- BEGIN/COMMIT, because CREATE INDEX CONCURRENTLY cannot run inside a transaction block:
--
--   CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_site_photos_washing_created
--       ON public.site_photos (created_at DESC, id DESC)
--       WHERE link_type = 'washing';
--
-- If a CONCURRENTLY build is interrupted it can leave an INVALID index behind. Check with:
--   SELECT indexrelid::regclass FROM pg_index WHERE NOT indisvalid;
-- and drop any invalid one before retrying.
--
-- ─────────────────────────────── Rollback ───────────────────────────────
--
-- Dropping the index returns the plans to exactly their present behaviour. It removes no data.
--
--   DROP INDEX CONCURRENTLY IF EXISTS public.ix_site_photos_washing_created;
--
-- (Use plain DROP INDEX IF EXISTS if you are inside a transaction block.)
--
-- ───────────────── Candidates deliberately NOT included here ─────────────────
--
-- docs/SOLAR91_PERFORMANCE_ENGINEERING_REPORT.md section 8 lists four further index candidates
-- for issues and om_tasks. They are hypotheses: no PostgreSQL plan has been taken for them, and
-- the existing indexes may already cover them. They are intentionally left out of this migration
-- rather than applied blind. Evaluate them with the EXPLAIN statements in that section, and if a
-- plan justifies one, add it as its own numbered migration with its own evidence.
