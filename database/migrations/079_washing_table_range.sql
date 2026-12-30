-- ============================================================================
-- 079  A plant's module cleaning tables can start at a number other than 1
-- ============================================================================
-- Additive, and safe to run again. Adds four nullable/defaulted columns to
-- washing_config. No row is altered, back-filled or removed, and nothing is
-- dropped. Every existing plant keeps the numbering it has today.
--
-- Until now a plant's tables were always 1 .. tables_per_cycle. Several sites
-- number their tables from somewhere else entirely -- a plant whose tables run
-- 301 to 506 had to be set up as 1 to 206, so every recorded day, every cycle
-- sheet and every photograph caption carried numbers that matched nothing on
-- site.
--
-- A plant can now be set up either way, in "Set up module cleaning":
--
--   Table count   tables 1 .. tables_per_cycle          (what every plant has
--                                                        today; unchanged)
--   Table range   tables table_start_number .. (table_start_number
--                                               + tables_per_cycle - 1)
--
-- tables_per_cycle keeps its meaning exactly: the number of tables in ONE
-- cycle, and the target the compliance ratio is measured against. Only the
-- FIRST table number is new, so every cycle, ledger, grade and compliance
-- figure in the portal is computed from the same number as before.
--
--   table_start_number       the plant's first table number. 1 for every
--                            existing plant, which is today's behaviour.
--
-- Changing the numbering of a plant that has already recorded cleaning this
-- month would strand that month's records on numbers the plant no longer has,
-- so a change made mid-month is HELD and takes over on the 1st of the next
-- month. The month it is waiting for, and the range waiting with it, live in:
--
--   next_table_start_number  first table number from next_range_from_month on
--   next_tables_per_cycle    tables in one cycle from that month on
--   next_range_from_month    'YYYY-MM', the first month the held range applies
--
-- All three are NULL when nothing is waiting, which is every existing row. A
-- plant with no cleaning recorded in the current month is changed straight
-- away and never uses them.
--
-- Table numbers stay within 1 .. 5000 (table_start_number + tables_per_cycle
-- - 1 <= 5000), the same ceiling every washing request has always enforced.
-- ============================================================================

ALTER TABLE washing_config
  ADD COLUMN IF NOT EXISTS table_start_number integer NOT NULL DEFAULT 1;

ALTER TABLE washing_config
  ADD COLUMN IF NOT EXISTS next_table_start_number integer;

ALTER TABLE washing_config
  ADD COLUMN IF NOT EXISTS next_tables_per_cycle integer;

ALTER TABLE washing_config
  ADD COLUMN IF NOT EXISTS next_range_from_month varchar(7);
