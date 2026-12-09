-- Migration 068: Module Cleaning DRAFT photos need the same four slots as a saved entry.
--
-- STATUS: APPLIED by hand on 2026-12-09, and no longer needed by the application from the same
-- day. The approved requirement became two Before and two After photographs for a Module
-- Cleaning day, so WASHING_SLOTS = 2 in app/photos/router.py and nothing writes slot 3 or 4 at
-- all. Slots 1 and 2 are what migration 042 already permits, so the defect described below can
-- no longer occur.
--
-- Leaving this applied is correct and costs nothing: the predicate only WIDENS what the column
-- accepts, so every row the portal writes today still passes it, and days recorded while four
-- slots were offered stay valid rows that the Record sheet still shows (read-only, under
-- "Before · earlier" / "After · earlier"). DO NOT roll it back to narrow the column to slots
-- 1-2: any row already in slot 3 or 4 would make the constraint invalid. If the four-photo
-- requirement is ever restored, nothing has to be applied again.
-- See docs/MOBILE_LAYOUT_AND_PHOTO_SLOT_AUDIT.md, "Photograph counts reduced to two".
--
-- Nothing in this repository applies it automatically — scripts/migrate.py
-- refuses to run against a populated database, and no deploy step runs migrations. Apply it by
-- hand on a backed-up staging database first, per docs/RENDER_DEPLOYMENT_RUNBOOK.md
-- ("Database migration safety").
--
-- ─────────────────────────── The defect ───────────────────────────
--
-- Migration 061 widened site_photos_slot_check so a Module Cleaning day could carry four Before
-- and four After photos. It named one link type:
--
--     link_type = 'washing' AND phase IN ('before','after') AND slot BETWEEN 3 AND 4
--
-- But a Before photo is taken before the work starts, which is before the day has an entry to
-- link to. app/photos/router.py saves those as link_type = 'washing_draft' (migration 063 gave
-- them their own unique index) and app/scheduled/washing_cycles.py `_attach_washing_photo_drafts`
-- relinks them to 'washing' when the entry is saved. Both phases take this path: assets/js/
-- operations-calendar.js `uploadDraftPhoto` posts link_type=washing_draft for Before AND After.
--
-- 'washing_draft' was never added to the constraint, so on EVERY database — including one with
-- 061 applied — a draft photo is accepted in slots 1 and 2 and rejected in slots 3 and 4:
--
--     ERROR: new row for relation "site_photos" violates check constraint "site_photos_slot_check"
--
-- From the site that is "the third photograph fails with a database error", on every plant, for
-- every engineer, permanently. The photo is not saved and its Storage objects are cleaned up, so
-- nothing is corrupt; the evidence simply cannot be captured.
--
-- ─────────────────────────── This change ───────────────────────────
--
-- Additive: the predicate below is migration 061's with 'washing_draft' allowed wherever
-- 'washing' is. Every row 061 accepts, this accepts. No row is read, written or deleted, no
-- column or index changes, and no photo-retention rule changes.
--
-- Apply AFTER 060 and 061. If 061 was never applied, applying this file alone is still correct
-- and sufficient: the predicate below is the complete, final definition of the constraint.
--
-- ───────────────────── Confirm before applying ─────────────────────
--
-- Read the live constraint (read-only; or run scripts/check_photo_slot_constraint.py):
--
--   SELECT conname, pg_get_constraintdef(oid)
--   FROM pg_constraint
--   WHERE conrelid = 'public.site_photos'::regclass AND contype = 'c';
--
-- Confirm no existing row would be refused by the new predicate — it must return 0. A non-zero
-- count means some other migration is missing and this one must not be applied until that is
-- understood:
--
--   SELECT count(*) FROM public.site_photos
--   WHERE NOT (
--       slot IS NULL
--       OR slot BETWEEN 1 AND 2
--       OR COALESCE(link_type IN ('washing','washing_draft')
--                   AND phase IN ('before','after') AND slot BETWEEN 3 AND 4, FALSE)
--       OR COALESCE(link_type = 'pm' AND checklist_item_id IS NOT NULL AND slot = 3, FALSE)
--   );
--
-- The ALTER takes a brief ACCESS EXCLUSIVE lock on site_photos to validate existing rows. The
-- table is small (photo metadata only; no image bytes) and the portal retries a failed photo, so
-- this is safe during service. To avoid the validation scan entirely, add the constraint NOT
-- VALID and validate it separately — see "Zero-lock variant" at the end of this file.

BEGIN;

ALTER TABLE public.site_photos
    DROP CONSTRAINT IF EXISTS site_photos_slot_check;

ALTER TABLE public.site_photos
    ADD CONSTRAINT site_photos_slot_check CHECK (
        slot IS NULL
        OR slot BETWEEN 1 AND 2
        OR COALESCE(
            link_type IN ('washing', 'washing_draft')
            AND phase IN ('before', 'after')
            AND slot BETWEEN 3 AND 4,
            FALSE
        )
        OR COALESCE(
            link_type = 'pm'
            AND checklist_item_id IS NOT NULL
            AND slot = 3,
            FALSE
        )
    );

COMMIT;

-- ─────────────────────────── Rollback ───────────────────────────
--
-- Restoring migration 061's constraint returns the database to its present behaviour. It removes
-- no data, but any draft photo already saved in slot 3 or 4 would then make the constraint
-- invalid, so check for them first:
--
--   SELECT count(*) FROM public.site_photos
--   WHERE link_type = 'washing_draft' AND slot BETWEEN 3 AND 4;
--
-- ───────────────────── Zero-lock variant ─────────────────────
--
-- Instead of the block above, run these three statements (each on its own, outside a
-- transaction). NOT VALID skips the scan of existing rows; VALIDATE takes only a SHARE UPDATE
-- EXCLUSIVE lock, which does not block reads or writes:
--
--   ALTER TABLE public.site_photos DROP CONSTRAINT IF EXISTS site_photos_slot_check;
--   ALTER TABLE public.site_photos ADD CONSTRAINT site_photos_slot_check CHECK (
--       slot IS NULL OR slot BETWEEN 1 AND 2
--       OR COALESCE(link_type IN ('washing','washing_draft')
--                   AND phase IN ('before','after') AND slot BETWEEN 3 AND 4, FALSE)
--       OR COALESCE(link_type = 'pm' AND checklist_item_id IS NOT NULL AND slot = 3, FALSE)
--   ) NOT VALID;
--   ALTER TABLE public.site_photos VALIDATE CONSTRAINT site_photos_slot_check;
