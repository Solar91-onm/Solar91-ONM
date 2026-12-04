-- ============================================================================
-- 062  Site Engineer movable-asset edits require approval
-- ============================================================================
-- Stores proposed quantity changes separately from the approved movable_assets
-- rows. One pending request per plant prevents conflicting submissions.
-- Apply additively after a staging backup; do not run against production without approval.
-- ============================================================================
BEGIN;

CREATE TABLE IF NOT EXISTS movable_asset_edits (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    plant_id        uuid NOT NULL REFERENCES plants(id) ON DELETE CASCADE,
    submitted_by_id uuid REFERENCES users(id) ON DELETE SET NULL,
    submitted_name  varchar(255) NOT NULL,
    changes         jsonb NOT NULL,
    status          varchar(20) NOT NULL DEFAULT 'Pending'
                    CHECK (status IN ('Pending', 'Approved', 'Rejected')),
    reviewed_by_id  uuid REFERENCES users(id) ON DELETE SET NULL,
    reviewed_name   varchar(255),
    reviewed_at     timestamptz,
    review_note     text,
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_movable_asset_edits_one_pending
    ON movable_asset_edits (plant_id) WHERE status = 'Pending';
CREATE INDEX IF NOT EXISTS ix_movable_asset_edits_plant_created
    ON movable_asset_edits (plant_id, created_at);

ALTER TABLE IF EXISTS movable_asset_edits ENABLE ROW LEVEL SECURITY;
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        REVOKE ALL ON TABLE movable_asset_edits FROM anon;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        REVOKE ALL ON TABLE movable_asset_edits FROM authenticated;
    END IF;
END $$;

COMMIT;
