-- A Site Engineer's self-reported "I'm moving to a different plant" request: they name the plant
-- they are currently on and the plant they are moving to, an O&M Head or Assignee confirms or
-- rejects it, and confirming tries to carry their matching entry in the FROM plant's
-- security_contacts.site_engineers register over to the TO plant (the same move the existing
-- "Move" button on the Site Engineer and Security page already performs by hand). This table does
-- not change account access (user_plant_assignments) -- it is a directory-only request.
BEGIN;

CREATE TABLE IF NOT EXISTS plant_relocation_requests (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    from_site_code varchar(80) NOT NULL,
    to_site_code varchar(80) NOT NULL,
    note text,
    status varchar(20) NOT NULL DEFAULT 'pending',
    decided_by uuid REFERENCES users(id) ON DELETE SET NULL,
    decided_at timestamptz,
    decision_note text,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT ck_plant_relocation_requests_status CHECK (status IN ('pending', 'confirmed', 'rejected'))
);

CREATE INDEX IF NOT EXISTS ix_plant_relocation_requests_status_created
    ON plant_relocation_requests(status, created_at);

ALTER TABLE plant_relocation_requests ENABLE ROW LEVEL SECURITY;
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        REVOKE ALL ON TABLE plant_relocation_requests FROM anon;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        REVOKE ALL ON TABLE plant_relocation_requests FROM authenticated;
    END IF;
END $$;

COMMIT;