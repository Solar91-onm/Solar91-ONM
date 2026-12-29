-- ============================================================================
-- 077  Every change to a plant's number of items is kept, not only the ones
--      that waited for approval
-- ============================================================================
-- Additive, and safe to run again. Widens one CHECK, drops one NOT NULL, adds
-- two indexes. No row is altered, back-filled or removed.
--
-- Migration 075 created `requirement_quantity_changes` for the one case that
-- needed a second pair of eyes: a Site Engineer asking for a number to be
-- changed. Two things change now.
--
-- 1. A Site Engineer's **first** entry for an item at their own plant is saved
--    straight away -- there is nothing yet to overwrite, and making them wait
--    for approval to fill in a blank stopped the numbers being filled in at all.
--    Only a later change to a number somebody has already entered waits for an
--    O&M Head or Assignee, who are now notified when one arrives.
--
-- 2. Spare Parts > All Plants gains a history, for the O&M Head, Administration
--    and Assignees, of every entry and every decision. For that, a direct save
--    is recorded here too, with status 'Saved', beside the proposals -- so the
--    history is one table, one query and one status column rather than a guess
--    stitched together from the audit log.
--
--   status            gains 'Saved': entered and applied at once, by someone
--                     who did not need approval for it (a manager, or a Site
--                     Engineer filling in a blank). Never 'Pending', so the
--                     "one waiting change per plant item" index is unaffected.
--   quantity          becomes nullable, so clearing a number back to the BOM
--                     figure is recorded as what it is instead of as a zero.
--
-- The four existing statuses, the partial unique index on 'Pending' and every
-- existing row keep their exact meaning.
--
-- **Run this before (or together with) the deploy that carries it.** The
-- application writes 'Saved' rows on every manual save, which a database still
-- holding the old CHECK refuses -- so saving a number would fail outright.
-- ============================================================================
BEGIN;

-- A cleared number is not a zero: `NULL` records that the plant went back to
-- its BOM/PM figure. CHECK (quantity >= 0) passes on NULL, so it still stands.
ALTER TABLE requirement_quantity_changes
    ALTER COLUMN quantity DROP NOT NULL;

ALTER TABLE requirement_quantity_changes
    DROP CONSTRAINT IF EXISTS ck_requirement_quantity_changes_status;
ALTER TABLE requirement_quantity_changes
    ADD CONSTRAINT ck_requirement_quantity_changes_status
    CHECK (status IN ('Pending', 'Approved', 'Rejected', 'Withdrawn', 'Saved'));

-- The history reads newest first, filtered by plant and by who decided it.
CREATE INDEX IF NOT EXISTS ix_requirement_quantity_changes_plant
    ON requirement_quantity_changes (plant_id, created_at DESC);
CREATE INDEX IF NOT EXISTS ix_requirement_quantity_changes_reviewed_by
    ON requirement_quantity_changes (reviewed_by, created_at DESC)
    WHERE reviewed_by IS NOT NULL;

COMMENT ON COLUMN requirement_quantity_changes.status IS
    'Pending / Approved / Rejected / Withdrawn for a change that needed approval; '
    'Saved for one applied at once by someone who did not need it.';
COMMENT ON COLUMN requirement_quantity_changes.quantity IS
    'The number entered, or NULL where the entry cleared it back to the BOM/PM figure.';

COMMIT;
