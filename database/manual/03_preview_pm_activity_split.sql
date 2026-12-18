-- Read-only preview for migration 072. Run before the backup and migration.
-- Do not run migration 072 until every collision and unknown-reference count is zero.

WITH affected AS (
    SELECT id, plant_id, equipment, scheduled_on, checklist
    FROM public.pm_tracking_activities
    WHERE equipment IN ('4 Pole + ACDB + Aux. TX', 'GSS visit')
      AND scheduled_on >= DATE '2026-12-01'
)
SELECT equipment, count(*) AS activity_rows, count(DISTINCT plant_id) AS plants,
       count(*) FILTER (WHERE status <> 'Scheduled' OR permission <> 'None'
                         OR checklist::jsonb <> '[]'::jsonb) AS rows_with_work
FROM public.pm_tracking_activities
WHERE equipment IN ('4 Pole + ACDB + Aux. TX', 'GSS visit')
  AND scheduled_on >= DATE '2026-12-01'
GROUP BY equipment
ORDER BY equipment;

WITH items AS (
    SELECT activity.id, activity.plant_id, activity.equipment, activity.scheduled_on,
           item.value->>'task' AS task,
           split_part(item.value->>'task', ' — ', 1) AS section
    FROM public.pm_tracking_activities AS activity
    CROSS JOIN LATERAL jsonb_array_elements(activity.checklist::jsonb) AS item(value)
    WHERE activity.equipment IN ('4 Pole + ACDB + Aux. TX', 'GSS visit')
      AND activity.scheduled_on >= DATE '2026-12-01'
)
SELECT equipment,
       CASE
           WHEN equipment = '4 Pole + ACDB + Aux. TX' AND section IN ('Four Pole', 'ACDB')
               THEN '4 Pole + ACDB'
           WHEN equipment = '4 Pole + ACDB + Aux. TX' AND section = 'Auxiliary Transformer'
               THEN 'Aux. Transformer'
           WHEN equipment = 'GSS visit' AND section = 'GSS-side VCB & Kiosk'
               THEN 'GSS VCB & Kiosk'
           WHEN equipment = 'GSS visit' AND section = 'GSS-side Switchyard'
               THEN 'GSS Switchyard'
           ELSE 'UNMAPPED'
       END AS new_equipment,
       count(*) AS checklist_items,
       count(*) FILTER (WHERE task IS NULL OR position(' — ' IN coalesce(task, '')) = 0)
           AS missing_section_delimiter
FROM items
GROUP BY equipment, new_equipment
ORDER BY equipment, new_equipment;

WITH affected AS (
    SELECT id::text AS activity_id, plant_id, equipment, scheduled_on,
           date_trunc('month', scheduled_on::timestamp)::date AS month_start
    FROM public.pm_tracking_activities
    WHERE equipment IN ('4 Pole + ACDB + Aux. TX', 'GSS visit')
      AND scheduled_on >= DATE '2026-12-01'
)
SELECT affected.equipment,
       count(*) FILTER (WHERE photo.checklist_item_id IS NULL) AS untagged_photos_staying_on_original,
       count(*) FILTER (WHERE photo.checklist_item_id IS NOT NULL) AS tagged_checkpoint_photos_to_remap,
       count(*) AS all_photos
FROM affected
LEFT JOIN public.site_photos AS photo
  ON photo.link_type = 'pm' AND photo.link_id = affected.activity_id
GROUP BY affected.equipment
ORDER BY affected.equipment;

WITH affected AS (
    SELECT id, equipment, checklist
    FROM public.pm_tracking_activities
    WHERE equipment IN ('4 Pole + ACDB + Aux. TX', 'GSS visit')
      AND scheduled_on >= DATE '2026-12-01'
),
item_aliases AS (
    SELECT affected.id AS activity_id, item.value->>'id' AS item_id
    FROM affected
    CROSS JOIN LATERAL jsonb_array_elements(affected.checklist::jsonb) AS item(value)
    WHERE item.value->>'id' IS NOT NULL
    UNION
    SELECT affected.id,
           uuid_generate_v5(
               'd4a3c2b1-e5f6-7890-abcd-ef1234567890'::uuid,
               affected.id::text || ':' || (item.value->>'task')
           )::text
    FROM affected
    CROSS JOIN LATERAL jsonb_array_elements(affected.checklist::jsonb) AS item(value)
)
SELECT 'unknown_checkpoint_photo_item_id' AS check_name, count(DISTINCT photo.id) AS rows
FROM public.site_photos AS photo
JOIN affected ON photo.link_id = affected.id::text
WHERE photo.link_type = 'pm'
  AND photo.checklist_item_id IS NOT NULL
  AND NOT EXISTS (
      SELECT 1 FROM item_aliases
      WHERE item_aliases.activity_id = affected.id
        AND item_aliases.item_id = photo.checklist_item_id
  )
UNION ALL
SELECT 'unknown_corrective_issue_item_id', count(DISTINCT issue.id)
FROM public.issues AS issue
JOIN affected ON issue.source_task LIKE 'PM:' || affected.id::text || ':%'
    OR issue.legacy_payload::jsonb #>> '{pm_source,activity_id}' = affected.id::text
WHERE NOT EXISTS (
    SELECT 1 FROM item_aliases
    WHERE item_aliases.activity_id = affected.id
      AND (
          issue.source_task = 'PM:' || affected.id::text || ':' || item_aliases.item_id
          OR (
              issue.legacy_payload::jsonb #>> '{pm_source,activity_id}' = affected.id::text
              AND issue.legacy_payload::jsonb #>> '{pm_source,checklist_item_id}' = item_aliases.item_id
          )
      )
)
ORDER BY check_name;

WITH affected AS (
    SELECT id::text AS activity_id
    FROM public.pm_tracking_activities
    WHERE equipment IN ('4 Pole + ACDB + Aux. TX', 'GSS visit')
      AND scheduled_on >= DATE '2026-12-01'
)
SELECT count(DISTINCT issue.id) AS linked_corrective_issues,
       count(DISTINCT issue.ticket_no) AS distinct_ticket_numbers,
       count(*) FILTER (
           WHERE issue.source_task IS NOT NULL
             AND issue.source_task LIKE 'PM:' || affected.activity_id || ':%'
       ) AS source_task_links
FROM affected
LEFT JOIN public.issues AS issue
  ON issue.source_task LIKE 'PM:' || affected.activity_id || ':%'
  OR issue.legacy_payload::jsonb #>> '{pm_source,activity_id}' = affected.activity_id;

WITH affected AS (
    SELECT plant_id, equipment,
           date_trunc('month', scheduled_on::timestamp)::date AS month_start,
           CASE equipment
               WHEN '4 Pole + ACDB + Aux. TX' THEN '4 Pole + ACDB'
               WHEN 'GSS visit' THEN 'GSS VCB & Kiosk'
           END AS base_equipment,
           CASE equipment
               WHEN '4 Pole + ACDB + Aux. TX' THEN 'Aux. Transformer'
               WHEN 'GSS visit' THEN 'GSS Switchyard'
           END AS child_equipment
    FROM public.pm_tracking_activities
    WHERE equipment IN ('4 Pole + ACDB + Aux. TX', 'GSS visit')
      AND scheduled_on >= DATE '2026-12-01'
)
SELECT 'multiple_combined_activities_per_plant_month' AS check_name, count(*) AS rows
FROM (
    SELECT plant_id, equipment, month_start
    FROM affected
    GROUP BY plant_id, equipment, month_start
    HAVING count(*) > 1
) AS conflicts
UNION ALL
SELECT 'existing_split_target_activity', count(*)
FROM affected
JOIN public.pm_tracking_activities AS target
  ON target.plant_id = affected.plant_id
 AND date_trunc('month', target.scheduled_on::timestamp)::date = affected.month_start
 AND target.equipment IN (affected.base_equipment, affected.child_equipment)
UNION ALL
SELECT 'existing_split_target_rule', count(*)
FROM affected
JOIN solar91_pm.monthly_rules AS target
  ON target.plant_id = affected.plant_id
 AND target.equipment IN (affected.base_equipment, affected.child_equipment)
UNION ALL
SELECT 'combined_recurring_rules', count(*)
FROM solar91_pm.monthly_rules
WHERE equipment IN ('4 Pole + ACDB + Aux. TX', 'GSS visit')
ORDER BY check_name;

SELECT generated.month_start, generated.activity_count AS recorded_count,
       count(activity.id) AS current_activity_rows,
       count(activity.id) + count(activity.id) FILTER (
           WHERE activity.equipment IN ('4 Pole + ACDB + Aux. TX', 'GSS visit')
       ) AS estimated_count_after_split
FROM solar91_pm.generated_months AS generated
LEFT JOIN public.pm_tracking_activities AS activity
  ON activity.scheduled_on >= generated.month_start
 AND activity.scheduled_on < (generated.month_start + INTERVAL '1 month')::date
WHERE generated.month_start >= DATE '2026-12-01'
GROUP BY generated.month_start, generated.activity_count
ORDER BY generated.month_start;

SELECT count(*) AS cycle_plans_with_legacy_split_phases
FROM public.pm_cycle_plans AS plan
CROSS JOIN LATERAL jsonb_array_elements(plan.phases::jsonb) AS phase(value)
WHERE phase.value->>'phase' IN ('4 Pole + ACDB + Aux. TX', 'GSS visit');
