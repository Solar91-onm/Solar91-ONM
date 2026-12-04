-- Reserve one Before photo per slot while a Module Cleaning date has no report yet.
BEGIN;

CREATE UNIQUE INDEX IF NOT EXISTS ux_site_photos_washing_draft_slot
    ON public.site_photos (link_type, link_id, phase, slot)
    WHERE link_type = 'washing_draft' AND phase IS NOT NULL;

COMMIT;
