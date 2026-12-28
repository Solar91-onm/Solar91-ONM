-- ============================================================================
-- 075  Requirements page: Site Engineer changes wait for approval
-- ============================================================================
-- Additive. Creates one new table. No existing table, column or row is altered.
-- Needs migration 074 (requirement_catalogue) first.
--
--   requirement_quantity_changes  a proposed new number of items (and make) for
--                                 one catalogue row at one plant. A Site Engineer
--                                 proposes it; it is written to
--                                 plant_requirement_quantities only when an
--                                 O&M Head or Assignee approves it. The figure
--                                 shown when it was proposed is kept beside it.
--
-- At most one change per plant item waits at a time (partial unique index).
--
-- Safe to run again.
-- ============================================================================
BEGIN;

CREATE TABLE IF NOT EXISTS requirement_quantity_changes (
    id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    plant_id           uuid NOT NULL REFERENCES plants(id) ON DELETE CASCADE,
    item_id            uuid NOT NULL REFERENCES requirement_catalogue(id) ON DELETE CASCADE,
    quantity           numeric(14,3) NOT NULL,
    make               varchar(160),
    note               text,
    status             varchar(16) NOT NULL DEFAULT 'Pending',
    previous_quantity  numeric(14,3),
    previous_make      varchar(160),
    previous_source    varchar(16),
    requested_by       uuid REFERENCES users(id) ON DELETE SET NULL,
    reviewed_by        uuid REFERENCES users(id) ON DELETE SET NULL,
    reviewed_at        timestamptz,
    review_note        text,
    created_at         timestamptz NOT NULL DEFAULT now(),
    updated_at         timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT ck_requirement_quantity_changes_quantity CHECK (quantity >= 0),
    CONSTRAINT ck_requirement_quantity_changes_status
        CHECK (status IN ('Pending', 'Approved', 'Rejected', 'Withdrawn'))
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_requirement_quantity_changes_pending
    ON requirement_quantity_changes (plant_id, item_id) WHERE status = 'Pending';
CREATE INDEX IF NOT EXISTS ix_requirement_quantity_changes_status
    ON requirement_quantity_changes (status, created_at);

ALTER TABLE requirement_quantity_changes ENABLE ROW LEVEL SECURITY;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        REVOKE ALL ON TABLE requirement_quantity_changes FROM anon;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        REVOKE ALL ON TABLE requirement_quantity_changes FROM authenticated;
    END IF;
END $$;

COMMIT;
