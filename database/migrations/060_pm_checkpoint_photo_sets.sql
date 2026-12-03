-- PM checkpoints now use slots 1-3 independently for Before and After.
-- Existing checkpoint After photos used slot 2; move them to the new first position.
BEGIN;

DO $$
BEGIN
    IF EXISTS (
        SELECT 1
        FROM public.site_photos
        WHERE link_type = 'pm'
          AND checklist_item_id IS NOT NULL
          AND phase IN ('before', 'after')
          AND slot IS NOT NULL
        GROUP BY link_id, checklist_item_id, phase,
                 CASE WHEN phase = 'after' AND slot = 2 THEN 1 ELSE slot END
        HAVING COUNT(*) > 1
    ) THEN
        RAISE EXCEPTION 'Duplicate PM checkpoint photo slots must be reconciled before migration 060';
    END IF;
END $$;

ALTER TABLE public.site_photos
    DROP CONSTRAINT IF EXISTS site_photos_slot_check;
ALTER TABLE public.site_photos
    ADD CONSTRAINT site_photos_slot_check CHECK (
        slot IS NULL
        OR slot BETWEEN 1 AND 2
        OR COALESCE(link_type = 'pm' AND checklist_item_id IS NOT NULL AND slot = 3, FALSE)
    );

UPDATE public.site_photos
SET slot = 1
WHERE link_type = 'pm'
  AND checklist_item_id IS NOT NULL
  AND phase = 'after'
  AND slot = 2;

CREATE UNIQUE INDEX IF NOT EXISTS ux_site_photos_pm_checkpoint_slot
    ON public.site_photos (link_type, link_id, checklist_item_id, phase, slot)
    WHERE link_type = 'pm'
      AND checklist_item_id IS NOT NULL
      AND phase IS NOT NULL
      AND slot IS NOT NULL;

COMMIT;
