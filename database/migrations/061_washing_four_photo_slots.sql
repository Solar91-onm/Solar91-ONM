-- Module Cleaning daily reports now support four images in each Before/After phase.
-- Preserve the existing PM checkpoint third slot while allowing washing slots 3 and 4.
BEGIN;

ALTER TABLE public.site_photos
    DROP CONSTRAINT IF EXISTS site_photos_slot_check;

ALTER TABLE public.site_photos
    ADD CONSTRAINT site_photos_slot_check CHECK (
        slot IS NULL
        OR slot BETWEEN 1 AND 2
        OR COALESCE(
            link_type = 'washing'
            AND phase IN ('before', 'after')
            AND slot BETWEEN 3 AND 4,
            FALSE
        )
        OR COALESCE(
            link_type = 'pm'
            AND checklist_item_id IS NOT NULL
            AND slot = 3,
            FALSE
        )
    );

COMMIT;
