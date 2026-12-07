-- ============================================================================
-- 066  Daily generation from the SolarSmart Developer API
-- ============================================================================
-- Two additive changes behind the Command Center's Generation tile:
--
--   1. plants.solarsmart_site_id — which SolarSmart site a plant's generation comes from.
--      NULL means "not mapped", which is a normal state: the plant simply contributes
--      nothing to the tile. Nothing in either system links a Solar91 plant to a SolarSmart
--      site, so this column is filled by review, not by a derived name match. Use
--      scripts/propose_generation_mapping.py to produce a proposal and apply it by hand
--      after checking it. The partial unique index stops two plants claiming one site.
--
--   2. plant_daily_generation — one stored daily generation report (DGR) per plant per IST
--      calendar date. The SolarSmart API is per-site, so the portal never calls it during a
--      request; the daily job in app/generation/sync.py fills this table and
--      GET /api/portal/generation reads only it. Unique on (plant_id, report_date), so a
--      re-sync of a corrected DGR updates the day rather than duplicating it.
--
-- Additive only: no column is dropped, no row is deleted, no existing row is rewritten.
-- Apply after a staging backup; do not run against production without approval.
-- ============================================================================
BEGIN;

ALTER TABLE IF EXISTS plants
    ADD COLUMN IF NOT EXISTS solarsmart_site_id uuid;

COMMENT ON COLUMN plants.solarsmart_site_id IS
    'SolarSmart site UUID this plant''s daily generation is read from; NULL = not mapped.';

CREATE UNIQUE INDEX IF NOT EXISTS ux_plants_solarsmart_site_id
    ON plants (solarsmart_site_id) WHERE solarsmart_site_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS plant_daily_generation (
    id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    plant_id           uuid NOT NULL REFERENCES plants(id) ON DELETE CASCADE,
    -- The DGR's own date: a calendar date in Asia/Kolkata. Named report_date so the column
    -- does not shadow the SQL date type.
    report_date        date NOT NULL,
    -- data.summary.total_generation.generation — total daily inverter generation, in kWh.
    -- A real zero-generation day is stored as 0; a day with no report is absent, and the
    -- tile renders that as an em-dash, never as a zero.
    generation_kwh     numeric(14,3),
    -- data.summary.day_summary.cuf_gen — generation capacity utilisation, percent.
    cuf_gen            numeric(8,4),
    -- Which SolarSmart site the row was read from, so a re-mapped plant's history stays traceable.
    solarsmart_site_id uuid,
    dgr_id             varchar(64),
    fetched_at         timestamptz NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_plant_daily_generation_day
    ON plant_daily_generation (plant_id, report_date);
-- The tile always reads a date window across the plants in the caller's scope.
CREATE INDEX IF NOT EXISTS ix_plant_daily_generation_date
    ON plant_daily_generation (report_date);

-- Generation is read through the authenticated API only, like every other O&M table: no
-- anon or authenticated PostgREST access.
ALTER TABLE IF EXISTS plant_daily_generation ENABLE ROW LEVEL SECURITY;
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        REVOKE ALL ON TABLE plant_daily_generation FROM anon;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        REVOKE ALL ON TABLE plant_daily_generation FROM authenticated;
    END IF;
END $$;

COMMIT;
