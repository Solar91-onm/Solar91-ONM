-- ============================================================================
-- 078  An O&M Head can take an existing requirement ticket off the portal
-- ============================================================================
-- Additive, and safe to run again. Adds two nullable columns and one index.
-- No row is altered, back-filled or removed, and nothing is dropped.
--
-- The Existing Plant Requirements register (migration 047) had only Open and
-- Completed. A ticket raised by mistake, or one superseded by the catalogue
-- requirements that replaced that register, stayed on the page for good.
--
-- An O&M Head can now remove one. It leaves every list, filter and count in the
-- portal at once, and cannot be reopened from there. The row itself is kept:
--
--   deleted_at    when it was taken off the portal. NULL on every ticket that
--                 is still there, which is every existing row.
--   deleted_by    who did it.
--
-- Kept rather than deleted on purpose. A removal is one click on an operations
-- portal, and a ticket removed by mistake must be recoverable:
--
--   UPDATE requirement_tickets
--      SET deleted_at = NULL, deleted_by = NULL
--    WHERE ticket_no = 'REQ-...';
--
-- Every removal also writes an audit_logs entry naming the ticket, the plant
-- and the person, so the record of what was removed does not depend on this
-- table either.
--
-- **Run this before (or together with) the deploy that carries it.** Every read
-- of the register filters on `deleted_at`, so a deploy against a database
-- without the column fails on the whole Existing Plant Requirements section.
-- ============================================================================
BEGIN;

ALTER TABLE requirement_tickets
    ADD COLUMN IF NOT EXISTS deleted_at timestamptz,
    ADD COLUMN IF NOT EXISTS deleted_by uuid REFERENCES users(id) ON DELETE SET NULL;

-- The register reads the tickets that are still on the portal, newest first.
CREATE INDEX IF NOT EXISTS ix_requirement_tickets_live
    ON requirement_tickets (status, created_at)
    WHERE deleted_at IS NULL;

COMMENT ON COLUMN requirement_tickets.deleted_at IS
    'When an O&M Head took this ticket off the portal. NULL while it is still shown.';
COMMENT ON COLUMN requirement_tickets.deleted_by IS
    'Who took it off the portal. Set NULL if that account is removed.';

COMMIT;
