-- Store the authoritative Supervisor account separately from the legacy free-text plants.supervisor.
-- No existing names are backfilled: a display name cannot safely identify an authenticated user.
BEGIN;

ALTER TABLE public.plants
    ADD COLUMN IF NOT EXISTS supervisor_user_id uuid;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conrelid = 'public.plants'::regclass
          AND conname = 'plants_supervisor_user_id_fkey'
    ) THEN
        ALTER TABLE public.plants
            ADD CONSTRAINT plants_supervisor_user_id_fkey
            FOREIGN KEY (supervisor_user_id)
            REFERENCES public.users(id)
            ON DELETE SET NULL;
    END IF;
END $$;

CREATE INDEX IF NOT EXISTS ix_plants_supervisor_user_id
    ON public.plants (supervisor_user_id)
    WHERE supervisor_user_id IS NOT NULL;

COMMENT ON COLUMN public.plants.supervisor_user_id IS
    'Authoritative Supervisor account assignment for plant-scoped read access; plants.supervisor remains legacy display text.';

COMMIT;
