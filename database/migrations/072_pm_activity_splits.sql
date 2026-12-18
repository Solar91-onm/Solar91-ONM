-- PM activity split effective 2026-12-01.
-- Back up first, run the read-only preview in database/manual/03_preview_pm_activity_split.sql,
-- then execute this entire file as one transaction while PM entry and recurrence are paused.
-- Uses the same advisory transaction lock as Manage PM schedule and ensure_month().
BEGIN;
SET LOCAL lock_timeout = '10s';
SET LOCAL statement_timeout = '120s';
SELECT pg_advisory_xact_lock(91391020261201);

DO $$
BEGIN
    IF to_regclass('solar91_pm.monthly_rules') IS NULL
       OR to_regclass('solar91_pm.generated_months') IS NULL
       OR to_regprocedure('solar91_pm.ensure_month(date)') IS NULL
       OR to_regprocedure('uuid_generate_v5(uuid,text)') IS NULL THEN
        RAISE EXCEPTION 'PM recurrence or uuid-ossp is missing; install prerequisites before migration 072';
    END IF;
END $$;

-- Match the lock order used by recurrence migration 053, then prevent activity,
-- photo, issue and plan writes while the two halves are remapped.
LOCK TABLE solar91_pm.monthly_rules IN SHARE ROW EXCLUSIVE MODE;
LOCK TABLE public.pm_tracking_activities IN SHARE ROW EXCLUSIVE MODE;
LOCK TABLE solar91_pm.generated_months IN SHARE ROW EXCLUSIVE MODE;

CREATE TEMP TABLE pm_split_activities ON COMMIT DROP AS
SELECT a.id AS activity_id,
       gen_random_uuid() AS new_activity_id,
       a.plant_id,
       a.equipment AS old_equipment,
       CASE a.equipment
           WHEN '4 Pole + ACDB + Aux. TX' THEN '4 Pole + ACDB'
           WHEN 'GSS visit' THEN 'GSS VCB & Kiosk'
       END AS base_equipment,
       CASE a.equipment
           WHEN '4 Pole + ACDB + Aux. TX' THEN '4 Pole + ACDB — plant visit'
           WHEN 'GSS visit' THEN 'GSS VCB & Kiosk — GSS side'
       END AS base_equipment_id,
       CASE a.equipment
           WHEN '4 Pole + ACDB + Aux. TX' THEN 'Aux. Transformer'
           WHEN 'GSS visit' THEN 'GSS Switchyard'
       END AS child_equipment,
       CASE a.equipment
           WHEN '4 Pole + ACDB + Aux. TX' THEN 'Aux. Transformer — plant visit'
           WHEN 'GSS visit' THEN 'GSS Switchyard — GSS side'
       END AS child_equipment_id,
       a.equipment_id,
       a.scheduled_on,
       a.checklist
FROM public.pm_tracking_activities AS a
WHERE a.equipment IN ('4 Pole + ACDB + Aux. TX', 'GSS visit')
  AND a.scheduled_on >= DATE '2026-12-01';

SELECT photo.id
FROM public.site_photos AS photo
JOIN pm_split_activities AS split ON photo.link_id = split.activity_id::text
WHERE photo.link_type = 'pm'
ORDER BY photo.id
FOR UPDATE OF photo;

SELECT issue.id
FROM public.issues AS issue
JOIN pm_split_activities AS split
  ON issue.source_task LIKE 'PM:' || split.activity_id::text || ':%'
  OR issue.legacy_payload::jsonb #>> '{pm_source,activity_id}' = split.activity_id::text
ORDER BY issue.id
FOR UPDATE OF issue;

SELECT plan.id
FROM public.pm_cycle_plans AS plan
WHERE plan.plant_id IN (SELECT plant_id FROM pm_split_activities)
   OR plan.plant_id IN (
       SELECT plant_id FROM solar91_pm.monthly_rules
       WHERE equipment IN ('4 Pole + ACDB + Aux. TX', 'GSS visit')
   )
ORDER BY plan.plant_id
FOR UPDATE OF plan;

DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM pm_split_activities
        GROUP BY plant_id, old_equipment, date_trunc('month', scheduled_on::timestamp)
        HAVING count(*) > 1
    ) THEN
        RAISE EXCEPTION 'Multiple combined activities exist for one plant/category/month; reconcile before migration 072';
    END IF;

    IF EXISTS (
        SELECT 1 FROM pm_split_activities AS source
        JOIN public.pm_tracking_activities AS target
          ON target.plant_id = source.plant_id
         AND target.scheduled_on >= date_trunc('month', source.scheduled_on)::date
         AND target.scheduled_on < (date_trunc('month', source.scheduled_on) + INTERVAL '1 month')::date
         AND target.equipment IN (source.base_equipment, source.child_equipment)
    ) THEN
        RAISE EXCEPTION 'A split target activity already exists in the same plant/month; reconcile before migration 072';
    END IF;

    IF EXISTS (
        SELECT 1 FROM pm_split_activities AS source
        CROSS JOIN LATERAL jsonb_array_elements(source.checklist::jsonb) AS check_item(item)
        WHERE jsonb_typeof(check_item.item) <> 'object'
           OR jsonb_typeof(check_item.item->'task') <> 'string'
           OR position(' — ' IN coalesce(check_item.item->>'task', '')) = 0
           OR CASE source.old_equipment
                WHEN '4 Pole + ACDB + Aux. TX' THEN
                    split_part(check_item.item->>'task', ' — ', 1) NOT IN
                    ('Four Pole', 'ACDB', 'Auxiliary Transformer')
                WHEN 'GSS visit' THEN
                    split_part(check_item.item->>'task', ' — ', 1) NOT IN
                    ('GSS-side VCB & Kiosk', 'GSS-side Switchyard')
                ELSE true
              END
    ) THEN
        RAISE EXCEPTION 'A combined activity has a checklist item with an unknown section prefix; no split was applied';
    END IF;

    IF EXISTS (
        SELECT 1 FROM pm_split_activities AS source
        CROSS JOIN LATERAL jsonb_array_elements(source.checklist::jsonb) AS check_item(item)
        GROUP BY source.activity_id, check_item.item->>'task'
        HAVING count(*) > 1
    ) THEN
        RAISE EXCEPTION 'A combined activity has duplicate checklist task text; item IDs cannot be mapped unambiguously';
    END IF;

    IF EXISTS (
        SELECT 1 FROM solar91_pm.monthly_rules AS rule
        WHERE rule.equipment IN ('4 Pole + ACDB + Aux. TX', 'GSS visit')
          AND rule.inverter_no IS NOT NULL
    ) THEN
        RAISE EXCEPTION 'A combined recurring rule unexpectedly has an inverter number';
    END IF;

    IF EXISTS (
        SELECT 1 FROM solar91_pm.monthly_rules AS rule
        WHERE rule.equipment IN ('4 Pole + ACDB + Aux. TX', 'GSS visit')
        GROUP BY rule.plant_id, rule.equipment
        HAVING count(*) > 1
    ) THEN
        RAISE EXCEPTION 'Multiple combined recurring rules exist for one plant/category';
    END IF;

    IF EXISTS (
        SELECT 1
        FROM solar91_pm.monthly_rules AS source
        JOIN solar91_pm.monthly_rules AS target
          ON target.plant_id = source.plant_id
         AND target.equipment = CASE source.equipment
                WHEN '4 Pole + ACDB + Aux. TX' THEN '4 Pole + ACDB'
                WHEN 'GSS visit' THEN 'GSS VCB & Kiosk'
             END
        WHERE source.equipment IN ('4 Pole + ACDB + Aux. TX', 'GSS visit')
    ) OR EXISTS (
        SELECT 1 FROM solar91_pm.monthly_rules AS source
        JOIN solar91_pm.monthly_rules AS target
          ON target.plant_id = source.plant_id
         AND target.equipment = CASE source.equipment
                WHEN '4 Pole + ACDB + Aux. TX' THEN 'Aux. Transformer'
                WHEN 'GSS visit' THEN 'GSS Switchyard'
             END
        WHERE source.equipment IN ('4 Pole + ACDB + Aux. TX', 'GSS visit')
    ) THEN
        RAISE EXCEPTION 'A split target recurring rule already exists; reconcile before migration 072';
    END IF;

    IF EXISTS (
        SELECT 1 FROM pm_split_activities AS source
        JOIN solar91_pm.monthly_rules AS target
          ON target.plant_id = source.plant_id
         AND target.equipment IN (source.base_equipment, source.child_equipment)
    ) THEN
        RAISE EXCEPTION 'A split activity plant already has a target recurring rule; reconcile before migration 072';
    END IF;
END $$;

CREATE TEMP TABLE pm_split_items ON COMMIT DROP AS
SELECT source.activity_id,
       source.new_activity_id,
       CASE
           WHEN source.old_equipment = '4 Pole + ACDB + Aux. TX'
            AND split_part(check_item.item->>'task', ' — ', 1) = 'Auxiliary Transformer'
               THEN source.new_activity_id
           WHEN source.old_equipment = 'GSS visit'
            AND split_part(check_item.item->>'task', ' — ', 1) = 'GSS-side Switchyard'
               THEN source.new_activity_id
           ELSE source.activity_id
       END AS target_activity_id,
       CASE
           WHEN source.old_equipment = '4 Pole + ACDB + Aux. TX'
            AND split_part(check_item.item->>'task', ' — ', 1) = 'Auxiliary Transformer'
               THEN 'Aux. Transformer'
           WHEN source.old_equipment = 'GSS visit'
            AND split_part(check_item.item->>'task', ' — ', 1) = 'GSS-side Switchyard'
               THEN 'GSS Switchyard'
           ELSE source.base_equipment
       END AS target_equipment,
       check_item.item,
       check_item.item->>'task' AS task,
       check_item.ordinality,
       check_item.item->>'id' AS old_item_id,
       uuid_generate_v5(
           'd4a3c2b1-e5f6-7890-abcd-ef1234567890'::uuid,
           source.activity_id::text || ':' || (check_item.item->>'task')
       )::text AS old_derived_item_id,
       uuid_generate_v5(
           'd4a3c2b1-e5f6-7890-abcd-ef1234567890'::uuid,
           (CASE
               WHEN source.old_equipment = '4 Pole + ACDB + Aux. TX'
                AND split_part(check_item.item->>'task', ' — ', 1) = 'Auxiliary Transformer'
                   THEN source.new_activity_id
               WHEN source.old_equipment = 'GSS visit'
                AND split_part(check_item.item->>'task', ' — ', 1) = 'GSS-side Switchyard'
                   THEN source.new_activity_id
               ELSE source.activity_id
            END)::text || ':' || (check_item.item->>'task')
       )::text AS new_item_id
FROM pm_split_activities AS source
CROSS JOIN LATERAL jsonb_array_elements(source.checklist::jsonb)
     WITH ORDINALITY AS check_item(item, ordinality);

CREATE TEMP TABLE pm_split_item_aliases ON COMMIT DROP AS
SELECT activity_id, old_item_id AS old_item_id, target_activity_id, target_equipment, task,
       new_item_id, ordinality
FROM pm_split_items
WHERE old_item_id IS NOT NULL
UNION
SELECT activity_id, old_derived_item_id, target_activity_id, target_equipment, task,
       new_item_id, ordinality
FROM pm_split_items;

DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM pm_split_item_aliases
        GROUP BY activity_id, old_item_id
        HAVING count(DISTINCT target_activity_id::text || ':' || task) > 1
    ) THEN
        RAISE EXCEPTION 'Checklist item IDs are ambiguous within an activity; reconcile before migration 072';
    END IF;

    IF EXISTS (
        SELECT 1 FROM public.site_photos AS photo
        JOIN pm_split_activities AS source ON photo.link_id = source.activity_id::text
        WHERE photo.link_type = 'pm'
          AND photo.checklist_item_id IS NOT NULL
          AND NOT EXISTS (
              SELECT 1 FROM pm_split_item_aliases AS item
              WHERE item.activity_id = source.activity_id
                AND item.old_item_id = photo.checklist_item_id
          )
    ) THEN
        RAISE EXCEPTION 'A PM checkpoint photo is linked to an unknown item; reconcile before migration 072';
    END IF;

    IF EXISTS (
        SELECT 1
        FROM public.issues AS issue
        JOIN pm_split_activities AS source
          ON issue.source_task LIKE 'PM:' || source.activity_id::text || ':%'
          OR issue.legacy_payload::jsonb #>> '{pm_source,activity_id}' = source.activity_id::text
        WHERE NOT EXISTS (
            SELECT 1 FROM pm_split_item_aliases AS item
            WHERE item.activity_id = source.activity_id
              AND (
                  issue.source_task = 'PM:' || item.activity_id::text || ':' || item.old_item_id
                  OR (
                      issue.legacy_payload::jsonb #>> '{pm_source,activity_id}' = item.activity_id::text
                      AND issue.legacy_payload::jsonb #>> '{pm_source,checklist_item_id}' = item.old_item_id
                  )
              )
        )
    ) THEN
        RAISE EXCEPTION 'A corrective issue is linked to an unknown checklist item; reconcile before migration 072';
    END IF;

    IF EXISTS (
        SELECT target_activity_id, new_item_id, count(DISTINCT issue_id)
        FROM (
            SELECT DISTINCT issue.id AS issue_id, item.target_activity_id, item.new_item_id
            FROM public.issues AS issue
            JOIN pm_split_item_aliases AS item
              ON issue.source_task = 'PM:' || item.activity_id::text || ':' || item.old_item_id
              OR (
                  issue.legacy_payload::jsonb #>> '{pm_source,activity_id}' = item.activity_id::text
                  AND issue.legacy_payload::jsonb #>> '{pm_source,checklist_item_id}' = item.old_item_id
              )
        ) AS linked
        GROUP BY target_activity_id, new_item_id
        HAVING count(DISTINCT issue_id) > 1
    ) THEN
        RAISE EXCEPTION 'Multiple corrective issues target one split checkpoint; reconcile before migration 072';
    END IF;

    IF EXISTS (
        SELECT 1 FROM (
            SELECT source.activity_id, item.new_item_id,
                   CASE
                       WHEN source.activity_id = item.target_activity_id THEN source.activity_id::text
                       ELSE item.target_activity_id::text
                   END AS target_link_id,
                   photo.phase, photo.slot, count(*) AS n
            FROM public.site_photos AS photo
            JOIN pm_split_activities AS source ON photo.link_id = source.activity_id::text
            JOIN pm_split_item_aliases AS item
              ON item.activity_id = source.activity_id
             AND item.old_item_id = photo.checklist_item_id
            WHERE photo.link_type = 'pm'
              AND photo.phase IS NOT NULL
              AND photo.slot IS NOT NULL
            GROUP BY source.activity_id, item.new_item_id, target_link_id, photo.phase, photo.slot
            HAVING count(*) > 1
        ) AS duplicate_slots
    ) THEN
        RAISE EXCEPTION 'PM checkpoint photos would collide after item-ID remapping; reconcile before migration 072';
    END IF;
END $$;

CREATE TEMP TABLE pm_split_rules ON COMMIT DROP AS
SELECT rule.plant_id, rule.equipment AS old_equipment, rule.equipment_id,
       rule.day_no, rule.inverter_no,
       CASE rule.equipment
           WHEN '4 Pole + ACDB + Aux. TX' THEN '4 Pole + ACDB'
           WHEN 'GSS visit' THEN 'GSS VCB & Kiosk'
       END AS base_equipment,
       CASE rule.equipment
           WHEN '4 Pole + ACDB + Aux. TX' THEN '4 Pole + ACDB — plant visit'
           WHEN 'GSS visit' THEN 'GSS VCB & Kiosk — GSS side'
       END AS base_equipment_id,
       CASE rule.equipment
           WHEN '4 Pole + ACDB + Aux. TX' THEN 'Aux. Transformer'
           WHEN 'GSS visit' THEN 'GSS Switchyard'
       END AS child_equipment,
       CASE rule.equipment
           WHEN '4 Pole + ACDB + Aux. TX' THEN 'Aux. Transformer — plant visit'
           WHEN 'GSS visit' THEN 'GSS Switchyard — GSS side'
       END AS child_equipment_id
FROM solar91_pm.monthly_rules AS rule
WHERE rule.equipment IN ('4 Pole + ACDB + Aux. TX', 'GSS visit');

ALTER TABLE public.pm_tracking_activities
    DROP CONSTRAINT IF EXISTS pm_tracking_activities_equipment_check;
ALTER TABLE public.pm_tracking_activities
    ADD CONSTRAINT pm_tracking_activities_equipment_check
    CHECK (equipment IN (
        'Inverter', 'ACCB', 'IDT Transformer', 'VCB',
        '4 Pole + ACDB + Aux. TX', 'GSS visit',
        '4 Pole + ACDB', 'Aux. Transformer', 'GSS VCB & Kiosk', 'GSS Switchyard',
        'Transmission line', 'Earth pit', 'Miscellaneous'
    ));

ALTER TABLE solar91_pm.monthly_rules
    DROP CONSTRAINT IF EXISTS monthly_rules_equipment_check;
ALTER TABLE solar91_pm.monthly_rules
    ADD CONSTRAINT monthly_rules_equipment_check
    CHECK (equipment IN (
        'Inverter', 'ACCB', 'IDT Transformer', 'VCB',
        '4 Pole + ACDB + Aux. TX', 'GSS visit',
        '4 Pole + ACDB', 'Aux. Transformer', 'GSS VCB & Kiosk', 'GSS Switchyard',
        'Transmission line', 'Earth pit', 'Miscellaneous'
    ));

UPDATE solar91_pm.monthly_rules AS rule
SET equipment = split.base_equipment,
    equipment_id = split.base_equipment_id
FROM pm_split_rules AS split
WHERE rule.plant_id = split.plant_id
  AND rule.equipment = split.old_equipment
  AND rule.equipment_id = split.equipment_id;

INSERT INTO solar91_pm.monthly_rules(plant_id, equipment, equipment_id, day_no, inverter_no)
SELECT plant_id, child_equipment, child_equipment_id, day_no, NULL
FROM pm_split_rules;

ALTER TABLE solar91_pm.monthly_rules
    DROP CONSTRAINT monthly_rules_equipment_check;
ALTER TABLE solar91_pm.monthly_rules
    ADD CONSTRAINT monthly_rules_equipment_check
    CHECK (equipment IN (
        'Inverter', 'ACCB', 'IDT Transformer', 'VCB',
        '4 Pole + ACDB', 'Aux. Transformer', 'GSS VCB & Kiosk', 'GSS Switchyard',
        'Transmission line', 'Earth pit', 'Miscellaneous'
    ));

INSERT INTO public.pm_tracking_activities(
    id, plant_id, equipment, equipment_id, scheduled_on, status, checklist, remarks, inspected_on,
    submitted_by, submitted_name, submitted_at, reviewed_by, reviewed_name, reviewed_at, review_note,
    permission, permission_reason, requested_by, requested_name, requested_at, authorised_by,
    authorised_name, authorised_at, authorisation_note, created_at, updated_at
)
SELECT split.new_activity_id, activity.plant_id, split.child_equipment, split.child_equipment_id,
       activity.scheduled_on, activity.status, '[]'::jsonb, activity.remarks, activity.inspected_on,
       activity.submitted_by, activity.submitted_name, activity.submitted_at, activity.reviewed_by,
       activity.reviewed_name, activity.reviewed_at, activity.review_note, activity.permission,
       activity.permission_reason, activity.requested_by, activity.requested_name, activity.requested_at,
       activity.authorised_by, activity.authorised_name, activity.authorised_at,
       activity.authorisation_note, activity.created_at, activity.updated_at
FROM pm_split_activities AS split
JOIN public.pm_tracking_activities AS activity ON activity.id = split.activity_id;

UPDATE public.pm_tracking_activities AS activity
SET equipment = split.base_equipment,
    equipment_id = split.base_equipment_id,
    updated_at = activity.updated_at
FROM pm_split_activities AS split
WHERE activity.id = split.activity_id;

WITH remapped_checklists AS (
    SELECT target_activity_id AS activity_id,
           jsonb_agg(
               (item - 'id') || jsonb_build_object('id', new_item_id)
               ORDER BY ordinality
           ) AS checklist
    FROM pm_split_items
    GROUP BY target_activity_id
    UNION ALL
    SELECT split.new_activity_id, '[]'::jsonb
    FROM pm_split_activities AS split
    WHERE NOT EXISTS (
        SELECT 1 FROM pm_split_items AS item WHERE item.activity_id = split.activity_id
    )
)
UPDATE public.pm_tracking_activities AS activity
SET checklist = remapped.checklist
FROM remapped_checklists AS remapped
WHERE activity.id = remapped.activity_id;

CREATE TEMP TABLE pm_split_photos ON COMMIT DROP AS
SELECT DISTINCT photo.id AS photo_id, item.target_activity_id, item.new_item_id
FROM public.site_photos AS photo
JOIN pm_split_item_aliases AS item
  ON photo.link_type = 'pm'
 AND photo.link_id = item.activity_id::text
 AND photo.checklist_item_id = item.old_item_id;

UPDATE public.site_photos AS photo
SET link_id = mapped.target_activity_id::text,
    checklist_item_id = mapped.new_item_id
FROM pm_split_photos AS mapped
WHERE photo.id = mapped.photo_id;

CREATE TEMP TABLE pm_split_issues ON COMMIT DROP AS
SELECT DISTINCT issue.id AS issue_id, item.target_activity_id, item.new_item_id
FROM public.issues AS issue
JOIN pm_split_item_aliases AS item
  ON issue.source_task = 'PM:' || item.activity_id::text || ':' || item.old_item_id
  OR (
      issue.legacy_payload::jsonb #>> '{pm_source,activity_id}' = item.activity_id::text
      AND issue.legacy_payload::jsonb #>> '{pm_source,checklist_item_id}' = item.old_item_id
  );

UPDATE public.issues AS issue
SET source_task = 'PM:' || mapped.target_activity_id::text || ':' || mapped.new_item_id,
    legacy_payload = CASE
        WHEN issue.legacy_payload::jsonb ? 'pm_source' THEN
            jsonb_set(
                jsonb_set(issue.legacy_payload::jsonb, '{pm_source,activity_id}',
                          to_jsonb(mapped.target_activity_id::text), true),
                '{pm_source,checklist_item_id}', to_jsonb(mapped.new_item_id), true
            )
        ELSE issue.legacy_payload::jsonb
    END
FROM pm_split_issues AS mapped
WHERE issue.id = mapped.issue_id;

-- Keep the existing cycle phase, day, span and legacy categories unchanged.
-- The added tracking_categories metadata represents separate checklist records
-- sharing that phase's date; it does not alter the legacy cycle's sequence.
UPDATE public.pm_cycle_plans AS plan
SET phases = (
    SELECT jsonb_agg(
        CASE phase.value->>'phase'
            WHEN '4 Pole + ACDB + Aux. TX' THEN
                phase.value || jsonb_build_object(
                    'tracking_categories', jsonb_build_array('4 Pole + ACDB', 'Aux. Transformer'))
            WHEN 'GSS visit' THEN
                phase.value || jsonb_build_object(
                    'tracking_categories', jsonb_build_array('GSS VCB & Kiosk', 'GSS Switchyard'))
            ELSE phase.value
        END
        ORDER BY phase.ordinality
    )
    FROM jsonb_array_elements(plan.phases::jsonb) WITH ORDINALITY AS phase(value, ordinality)
)
WHERE EXISTS (
    SELECT 1 FROM jsonb_array_elements(plan.phases::jsonb) AS phase(value)
    WHERE phase.value->>'phase' IN ('4 Pole + ACDB + Aux. TX', 'GSS visit')
);

UPDATE solar91_pm.generated_months AS generated
SET activity_count = (
    SELECT count(*)::integer
    FROM public.pm_tracking_activities AS activity
    WHERE activity.scheduled_on >= generated.month_start
      AND activity.scheduled_on < (generated.month_start + INTERVAL '1 month')::date
)
WHERE generated.month_start >= DATE '2026-12-01';

DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM solar91_pm.monthly_rules
        WHERE equipment IN ('4 Pole + ACDB + Aux. TX', 'GSS visit')
    ) THEN
        RAISE EXCEPTION 'Combined PM recurring rules remain after split; transaction rolled back';
    END IF;
    IF EXISTS (
        SELECT 1 FROM pm_split_activities AS split
        WHERE NOT EXISTS (
            SELECT 1 FROM public.pm_tracking_activities AS activity
            WHERE activity.id = split.activity_id
              AND activity.equipment = split.base_equipment
              AND activity.scheduled_on = split.scheduled_on
        ) OR NOT EXISTS (
            SELECT 1 FROM public.pm_tracking_activities AS activity
            WHERE activity.id = split.new_activity_id
              AND activity.equipment = split.child_equipment
              AND activity.scheduled_on = split.scheduled_on
        )
    ) THEN
        RAISE EXCEPTION 'A split activity failed verification; transaction rolled back';
    END IF;
    IF EXISTS (
        SELECT 1 FROM public.site_photos AS photo
        JOIN pm_split_photos AS mapped ON mapped.photo_id = photo.id
        WHERE photo.link_id <> mapped.target_activity_id::text
           OR photo.checklist_item_id <> mapped.new_item_id
    ) THEN
        RAISE EXCEPTION 'A checkpoint photo failed relinking verification; transaction rolled back';
    END IF;
    IF EXISTS (
        SELECT 1 FROM public.issues AS issue
        JOIN pm_split_issues AS mapped ON mapped.issue_id = issue.id
        WHERE issue.source_task <> 'PM:' || mapped.target_activity_id::text || ':' || mapped.new_item_id
    ) THEN
        RAISE EXCEPTION 'A corrective issue failed relinking verification; transaction rolled back';
    END IF;
END $$;

-- Existing generated months return without rebuilding. New months use the split
-- rules and retain all current validation, locking and conflict checks.
CREATE OR REPLACE FUNCTION solar91_pm.ensure_month(p_month date)
RETURNS integer
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog
AS $$
DECLARE
    v_end date;
    v_days integer;
    v_count integer;
    v_inserted integer;
BEGIN
    IF p_month IS NULL OR p_month < DATE '2026-12-01' OR extract(day FROM p_month) <> 1 THEN
        RAISE EXCEPTION 'Month must be its first day, on or after December 2026';
    END IF;
    PERFORM pg_advisory_xact_lock(91391020261201);
    IF EXISTS (SELECT 1 FROM solar91_pm.generated_months WHERE month_start = p_month) THEN
        RETURN 0;
    END IF;
    LOCK TABLE solar91_pm.monthly_rules IN SHARE MODE;
    SELECT count(*) INTO v_count FROM solar91_pm.monthly_rules;
    IF v_count = 0 THEN
        RAISE EXCEPTION 'No PM rules configured';
    END IF;
    v_end := (p_month + INTERVAL '1 month')::date;
    v_days := v_end - p_month;
    PERFORM plant.id
    FROM public.plants AS plant
    WHERE plant.id IN (SELECT plant_id FROM solar91_pm.monthly_rules)
    ORDER BY plant.id
    FOR UPDATE;
    IF EXISTS (
        SELECT 1 FROM solar91_pm.monthly_rules AS rule
        JOIN public.plants AS plant ON plant.id = rule.plant_id
        WHERE lower(coalesce(plant.status, '')) = 'inactive'
    ) THEN
        RAISE EXCEPTION 'A plant with PM rules is inactive; review its rules';
    END IF;
    IF EXISTS (
        SELECT 1
        FROM (
            SELECT plant_id, count(*) AS n, min(inverter_no) AS lo, max(inverter_no) AS hi
            FROM solar91_pm.monthly_rules
            WHERE equipment = 'Inverter'
            GROUP BY plant_id
        ) AS inverter_rules
        LEFT JOIN LATERAL (
            SELECT count(*) AS n, max(total_units) AS total
            FROM public.pm_unit_config AS config
            WHERE config.plant_id = inverter_rules.plant_id
              AND lower(btrim(config.equipment_type)) = 'inverter'
        ) AS config ON true
        WHERE config.n <> 1
           OR config.total IS DISTINCT FROM inverter_rules.n
           OR inverter_rules.lo <> 1
           OR inverter_rules.hi <> inverter_rules.n
    ) THEN
        RAISE EXCEPTION 'Inverter count/number mismatch; reconcile pm_unit_config and rules';
    END IF;
    IF EXISTS (
        SELECT 1 FROM public.pm_tracking_activities AS activity
        WHERE activity.plant_id IN (SELECT plant_id FROM solar91_pm.monthly_rules)
          AND activity.scheduled_on >= p_month
          AND activity.scheduled_on < v_end
          AND NOT EXISTS (
              SELECT 1 FROM solar91_pm.monthly_rules AS rule
              WHERE rule.plant_id = activity.plant_id
                AND rule.equipment = activity.equipment
                AND rule.equipment_id = activity.equipment_id
                AND activity.scheduled_on = p_month + least(rule.day_no, v_days) - 1
          )
    ) THEN
        RAISE EXCEPTION 'Different existing checklist schedule in %; no records overwritten', p_month;
    END IF;
    IF EXISTS (
        SELECT 1 FROM solar91_pm.monthly_rules AS rule
        WHERE NOT EXISTS (
            SELECT 1 FROM public.pm_tracking_activities AS activity
            WHERE (activity.plant_id, activity.equipment, activity.equipment_id, activity.scheduled_on)
                = (rule.plant_id, rule.equipment, rule.equipment_id,
                   p_month + least(rule.day_no, v_days) - 1)
        )
        AND EXISTS (
            SELECT 1 FROM public.om_tasks AS task
            WHERE task.plant_id = rule.plant_id
              AND (
                  (task.due_on >= p_month AND task.due_on < v_end)
                  OR (task.planned_due_on >= p_month AND task.planned_due_on < v_end)
                  OR (task.start_on >= p_month AND task.start_on < v_end)
              )
              AND CASE rule.equipment
                  WHEN 'Inverter' THEN lower(btrim(task.task_type)) = 'inverter'
                  WHEN 'IDT Transformer' THEN lower(btrim(task.task_type)) IN ('idt', 'idt transformer', 'transformer')
                  WHEN 'VCB' THEN lower(btrim(task.task_type)) IN ('vcb', 'vcb panel')
                  WHEN 'GSS VCB & Kiosk' THEN lower(btrim(task.task_type)) IN
                      ('gss visit', 'gss vcb & kiosk', 'vcb - gss side', '4 pole - gss side')
                  WHEN 'GSS Switchyard' THEN lower(btrim(task.task_type)) IN
                      ('gss visit', 'gss switchyard', 'switchyard')
                  WHEN 'ACCB' THEN lower(btrim(task.task_type)) IN ('accb', 'accb panel')
                  WHEN '4 Pole + ACDB' THEN lower(btrim(task.task_type)) IN
                      ('4 pole', 'four pole', '4 pole + acdb', '4 pole + acdb + aux. tx', 'acdb')
                  WHEN 'Aux. Transformer' THEN lower(btrim(task.task_type)) IN
                      ('aux. transformer', 'auxiliary transformer', 'aux. transformer + acdb',
                       '4 pole + acdb + aux. tx')
                  WHEN 'Transmission line' THEN lower(btrim(task.task_type)) = 'transmission line'
                  WHEN 'Earth pit' THEN lower(btrim(task.task_type)) IN ('earthing', 'earth pit')
                  WHEN 'Miscellaneous' THEN lower(btrim(task.task_type)) = 'miscellaneous'
                  ELSE false
              END
        )
    ) THEN
        RAISE EXCEPTION 'Overlapping legacy PM work orders in %; reconcile before creating new activities', p_month;
    END IF;
    INSERT INTO public.pm_tracking_activities(plant_id, equipment, equipment_id, scheduled_on)
    SELECT plant_id, equipment, equipment_id, p_month + least(day_no, v_days) - 1
    FROM solar91_pm.monthly_rules
    ON CONFLICT (plant_id, equipment, equipment_id, scheduled_on) DO NOTHING;
    GET DIAGNOSTICS v_inserted = ROW_COUNT;
    IF (
        SELECT count(*) FROM public.pm_tracking_activities AS activity
        WHERE activity.plant_id IN (SELECT plant_id FROM solar91_pm.monthly_rules)
          AND activity.scheduled_on >= p_month
          AND activity.scheduled_on < v_end
    ) <> v_count THEN
        RAISE EXCEPTION 'Generated activity count did not match rules for %', p_month;
    END IF;
    INSERT INTO solar91_pm.generated_months(month_start, activity_count, inserted_count)
    VALUES (p_month, v_count, v_inserted);
    RETURN v_inserted;
END;
$$;

COMMIT;
