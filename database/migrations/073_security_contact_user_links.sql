-- Link Site Engineer & Security register entries to the portal accounts they describe, and give
-- a plant access request a kind ('add' or 'transfer').
--
-- WHY
-- Solar91 kept two records of the same fact -- which Site Engineer works at which plant. The
-- authoritative one is `user_plant_assignments` (login access). The other is a free-text JSON
-- register at `plants.custom_fields.security_contacts.site_engineers[]`. Nothing linked them, so
-- the only sync that existed matched on the SPELLING of a hand-typed name, and the register went
-- stale constantly. This migration adds the link the code now matches on first.
--
-- WHAT IT TOUCHES
--   * plants.custom_fields -> security_contacts -> site_engineers[] : adds "user_id" where a
--     match is UNAMBIGUOUS. Nothing else in custom_fields is read or written -- not guards[],
--     not design_link, not liasoning, not security_guard.
--   * plant_relocation_requests : adds the request_kind column, defaulting to 'add', which is
--     exactly what every existing row already meant.
--
-- IT NEVER removes an entry, renames anyone, changes a mobile number, shift or reporting
-- manager, or writes an account's access. The only value it can ever write into the register is
-- a user_id onto an entry that has none.
--
-- SAFE TO RE-RUN: every statement is guarded, and the backfill only ever fills a user_id that is
-- currently absent, so a second run changes nothing.
--
-- REVIEW IT FIRST:
--     python scripts/report_register_account_links.py
-- prints exactly the three groups this migration reports at the end -- what it would link, what
-- it would leave alone, and which names matched more than one account -- WITHOUT writing
-- anything. Read that before running this.

BEGIN;

-- ── 1. plant_relocation_requests.request_kind ───────────────────────────────────────────────

ALTER TABLE public.plant_relocation_requests
    ADD COLUMN IF NOT EXISTS request_kind varchar(20) NOT NULL DEFAULT 'add';

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'public.plant_relocation_requests'::regclass
          AND conname = 'ck_plant_relocation_requests_kind'
    ) THEN
        ALTER TABLE public.plant_relocation_requests
            ADD CONSTRAINT ck_plant_relocation_requests_kind
            CHECK (request_kind IN ('add', 'transfer'));
    END IF;
END $$;

COMMENT ON COLUMN public.plant_relocation_requests.request_kind IS
    '''add'' = grant access at to_site_code and keep from_site_code (the original, default '
    'behaviour). ''transfer'' = grant at to_site_code AND withdraw from_site_code, carrying the '
    'register entry across; exactly one destination is allowed.';

-- ── 2. Backfill the register's account links ────────────────────────────────────────────────
--
-- Name matching mirrors normalized_person_name() in app/plants/service.py: non-breaking spaces
-- and runs of whitespace collapsed, dots and commas around an initial removed, case folded.
-- Initials and middle names are NOT noise -- "Pranjal Dave" and "Pranjal R Dave" stay different
-- people, because matching past that risks carrying the wrong person's entry to another plant.

CREATE OR REPLACE FUNCTION pg_temp.s91_normalize_person_name(value text)
RETURNS text LANGUAGE sql IMMUTABLE AS $$
    SELECT lower(btrim(regexp_replace(
        regexp_replace(replace(coalesce(value, ''), E'\u00a0', ' '), '[.,]+', ' ', 'g'),
        '\s+', ' ', 'g')));
$$;

-- Every active Site Engineer account, by normalized name, with how many accounts share it.
CREATE TEMP TABLE s91_073_accounts AS
SELECT
    pg_temp.s91_normalize_person_name(u.display_name) AS norm_name,
    min(u.id::text)                                   AS user_id,
    count(*)                                          AS account_count
FROM public.users u
WHERE u.role = 'Site Engineer'
  AND u.is_active IS TRUE
  AND pg_temp.s91_normalize_person_name(u.display_name) <> ''
GROUP BY 1;

-- Every register entry, with its position in the array and how many entries on the SAME plant
-- normalize to the same name.
CREATE TEMP TABLE s91_073_entries AS
SELECT
    p.id                                                       AS plant_id,
    p.site_code                                                AS site_code,
    e.ordinality - 1                                           AS entry_index,
    e.entry                                                    AS entry,
    pg_temp.s91_normalize_person_name(e.entry->>'name')        AS norm_name,
    count(*) OVER (
        PARTITION BY p.id, pg_temp.s91_normalize_person_name(e.entry->>'name')
    )                                                          AS same_name_on_plant
FROM public.plants p
CROSS JOIN LATERAL jsonb_array_elements(
    CASE
        WHEN jsonb_typeof(COALESCE(p.custom_fields -> 'security_contacts' -> 'site_engineers',
                                   '[]'::jsonb)) = 'array'
        THEN p.custom_fields -> 'security_contacts' -> 'site_engineers'
        ELSE '[]'::jsonb
    END
) WITH ORDINALITY AS e(entry, ordinality)
WHERE jsonb_typeof(e.entry) = 'object';

-- The rows this run will link: exactly one account for that name, that name appears once on the
-- plant, and the entry carries no link yet.
CREATE TEMP TABLE s91_073_linkable AS
SELECT en.plant_id, en.site_code, en.entry_index, en.entry->>'name' AS name, ac.user_id
FROM s91_073_entries en
JOIN s91_073_accounts ac ON ac.norm_name = en.norm_name
WHERE ac.account_count = 1
  AND en.same_name_on_plant = 1
  AND COALESCE(en.entry->>'user_id', '') = '';

-- Apply them, one plant at a time, writing ONLY into
-- custom_fields -> security_contacts -> site_engineers[i] -> user_id.
-- jsonb_set on a specific index leaves every sibling entry, every other security_contacts key
-- (guards included) and every other custom_fields key exactly as they were.
DO $$
DECLARE
    row_to_link RECORD;
BEGIN
    FOR row_to_link IN SELECT * FROM s91_073_linkable ORDER BY site_code, entry_index LOOP
        UPDATE public.plants
           SET custom_fields = jsonb_set(
                   custom_fields,
                   ARRAY['security_contacts', 'site_engineers',
                         row_to_link.entry_index::text, 'user_id'],
                   to_jsonb(row_to_link.user_id),
                   true)
         WHERE id = row_to_link.plant_id
           -- Re-checked against the row as it stands, so this stays correct (and a no-op on a
           -- second run) even if the array shifted between the SELECT above and this UPDATE.
           AND COALESCE(custom_fields #>> ARRAY['security_contacts', 'site_engineers',
                                                row_to_link.entry_index::text, 'name'], '')
               = row_to_link.name
           AND COALESCE(custom_fields #>> ARRAY['security_contacts', 'site_engineers',
                                                row_to_link.entry_index::text, 'user_id'], '')
               = '';
    END LOOP;
END $$;

-- ── 3. What this run did ────────────────────────────────────────────────────────────────────

DO $$
DECLARE
    linked_count int;
    unlinked_count int;
    ambiguous_names text;
    unmatched_names text;
BEGIN
    SELECT count(*) INTO linked_count FROM s91_073_linkable;

    SELECT count(*) INTO unlinked_count
    FROM s91_073_entries en
    WHERE COALESCE(en.entry->>'user_id', '') = ''
      AND NOT EXISTS (
          SELECT 1 FROM s91_073_linkable lk
          WHERE lk.plant_id = en.plant_id AND lk.entry_index = en.entry_index
      );

    SELECT string_agg(DISTINCT en.entry->>'name', ', ' ORDER BY en.entry->>'name')
      INTO ambiguous_names
    FROM s91_073_entries en
    JOIN s91_073_accounts ac ON ac.norm_name = en.norm_name
    WHERE ac.account_count > 1 OR en.same_name_on_plant > 1;

    SELECT string_agg(DISTINCT en.entry->>'name', ', ' ORDER BY en.entry->>'name')
      INTO unmatched_names
    FROM s91_073_entries en
    WHERE NOT EXISTS (SELECT 1 FROM s91_073_accounts ac WHERE ac.norm_name = en.norm_name);

    RAISE NOTICE '--- migration 073: register account links ---';
    RAISE NOTICE 'Entries linked to an account this run: %', linked_count;
    RAISE NOTICE 'Entries left WITHOUT a link:           %', unlinked_count;
    RAISE NOTICE 'Names matching more than one account, or listed twice on one plant (left '
                 'unlinked on purpose -- link these by hand from the register): %',
                 COALESCE(ambiguous_names, 'none');
    RAISE NOTICE 'Names with no active Site Engineer account at all (free-text entries, which '
                 'are valid and stay as they are): %', COALESCE(unmatched_names, 'none');
    RAISE NOTICE 'Guards were not read or written. No entry was removed, renamed or edited.';
END $$;

DROP TABLE IF EXISTS s91_073_linkable;
DROP TABLE IF EXISTS s91_073_entries;
DROP TABLE IF EXISTS s91_073_accounts;

COMMIT;
