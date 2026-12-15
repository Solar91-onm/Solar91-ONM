-- Migration 070: a Module Cleaning day also carries the cleaning staff's Entry and Exit photos.
--
-- STATUS: NOT APPLIED. Apply it before the Record sheet's "Cleaning Staff Photos" section can
-- save anything: without it every Entry or Exit upload is refused by the database itself with
--
--     ERROR: new row for relation "site_photos" violates check constraint "site_photos_phase_check"
--
-- The photo is not stored and its Storage objects are cleaned up, so nothing is corrupt; the
-- staff evidence simply cannot be captured. The site's Before and After photographs are
-- unaffected either way.
--
-- Nothing in this repository applies it automatically -- scripts/migrate.py refuses to run
-- against a populated database, and no deploy step runs migrations. Apply it by hand on a
-- backed-up staging database first, per docs/RENDER_DEPLOYMENT_RUNBOOK.md ("Database migration
-- safety").
--
-- ─────────────────────────── What it changes ───────────────────────────
--
-- Migration 042 added site_photos.phase and constrained it to the two site phases:
--
--     CHECK (phase IS NULL OR phase IN ('before', 'after'))
--
-- The staff photographs are a different kind of evidence -- who cleaned, arriving and leaving --
-- and must never occupy a Before or After slot or be read as one. They take their own phase
-- values, 'entry' and 'exit', on the same day row (link_type 'washing', or 'washing_draft'
-- before the day has an entry). Both fit the existing varchar(10) column; no column changes.
--
-- Additive: the predicate below is 042's with the two staff phases allowed as well. Every row
-- 042 accepts, this accepts. No row is read, written or deleted, and no index, column, policy or
-- retention rule changes. The partial unique indexes on (link_type, link_id, phase, slot) from
-- migrations 042 and 063 then give the day exactly one Entry and one Exit photograph, in slot 1,
-- without a second rule being written anywhere.
--
-- ───────────────────── Confirm before applying ─────────────────────
--
-- Read the live constraint (read-only):
--
--   SELECT conname, pg_get_constraintdef(oid)
--   FROM pg_constraint
--   WHERE conrelid = 'public.site_photos'::regclass AND contype = 'c';
--
-- Confirm no existing row would be refused by the new predicate -- it must return 0:
--
--   SELECT count(*) FROM public.site_photos
--   WHERE NOT (phase IS NULL OR phase IN ('before', 'after', 'entry', 'exit'));
--
-- The ALTER takes a brief ACCESS EXCLUSIVE lock on site_photos to validate existing rows. The
-- table is small (photo metadata only; no image bytes) and the portal retries a failed photo, so
-- this is safe during service. To avoid the validation scan entirely, use the zero-lock variant
-- at the end of this file.

BEGIN;

ALTER TABLE public.site_photos
    DROP CONSTRAINT IF EXISTS site_photos_phase_check;

ALTER TABLE public.site_photos
    ADD CONSTRAINT site_photos_phase_check CHECK (
        phase IS NULL OR phase IN ('before', 'after', 'entry', 'exit')
    );

COMMIT;

-- ─────────────────────────── Rollback ───────────────────────────
--
-- Restoring migration 042's constraint returns the database to its present behaviour. It removes
-- no data, but any staff photograph already saved would then make the constraint invalid, so
-- check for them first and remove the feature from the application before narrowing it:
--
--   SELECT count(*) FROM public.site_photos WHERE phase IN ('entry', 'exit');
--
-- ───────────────────── Zero-lock variant ─────────────────────
--
-- Instead of the block above, run these three statements (each on its own, outside a
-- transaction). NOT VALID skips the scan of existing rows; VALIDATE takes only a SHARE UPDATE
-- EXCLUSIVE lock, which does not block reads or writes:
--
--   ALTER TABLE public.site_photos DROP CONSTRAINT IF EXISTS site_photos_phase_check;
--   ALTER TABLE public.site_photos ADD CONSTRAINT site_photos_phase_check CHECK (
--       phase IS NULL OR phase IN ('before', 'after', 'entry', 'exit')
--   ) NOT VALID;
--   ALTER TABLE public.site_photos VALIDATE CONSTRAINT site_photos_phase_check;
