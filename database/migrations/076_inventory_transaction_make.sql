-- ============================================================================
-- 076  Stock operations record which make moved
-- ============================================================================
-- Additive, and safe to run again. Adds one nullable column.
--
-- Spare Parts > Stock now picks an item the way the rest of the portal names
-- one: category > equipment > sub part / specification, from
-- `requirement_catalogue` (migration 074). Each sub-part carries its makes, so
-- an operation can say which brand actually moved -- 40 Renew modules out, not
-- 40 unspecified ones. That belongs on the movement, not on the item: one
-- catalogue row covers every make of that sub-part.
--
--   inventory_transactions.make   the make chosen when the operation was
--                                 raised. NULL on every existing row and on any
--                                 operation raised without one.
--
-- Nothing is back-filled and no existing row is touched.
--
-- **Run this before (or together with) the deploy that carries it.** The
-- application maps this column on `inventory_transactions`, so a deploy against
-- a database without it fails on every read of that table, not only on new
-- operations.
-- ============================================================================
BEGIN;

ALTER TABLE inventory_transactions
    ADD COLUMN IF NOT EXISTS make varchar(160);

COMMENT ON COLUMN inventory_transactions.make IS
    'Make/brand chosen for this movement, from the sub-part''s makes in requirement_catalogue.';

COMMIT;
