-- ============================================================================
-- 065  Supabase Auth cut-over — APPLY
-- ============================================================================
--
-- NOT REQUIRED for the December 2026 cut-over. Do not run it as part of that.
--
-- app/auth/service.py adopts Clerk-era rows by e-mail (the legacy_accounts
-- branch), so no re-arming is needed. Verified live on 5 Dec 2026: a Clerk-era
-- row linked with a genuine Supabase token and no 409.
--
-- Running this overwrites every external_subject, destroying the Clerk user
-- ids and with them the ability to roll the application back to Clerk.
-- Only run it if the legacy_accounts branch is reverted.
--
-- Re-arms every account so the next Supabase (Google) sign-in links by e-mail.
-- The matching_invites branch in app/auth/service.py picks these up and writes
-- the new Supabase subject on the first successful sign-in.
--
-- RUN 064_supabase_auth_relink_preview.sql FIRST and confirm its sections C,
-- C2, D, E and E2 all returned 0 rows. This script re-checks every one of those
-- blockers and changes nothing if any of them is still present.
--
-- Take a Supabase backup (Database -> Backups) before running.
--
-- Paste the whole file into Supabase -> SQL Editor and run it. It is ONE
-- statement: a single DO block, so the checks and the update either all apply
-- or none do, with no explicit BEGIN/COMMIT to interfere with the transaction
-- its caller (the SQL Editor, or scripts/migrate.py) already provides.
--
-- Safe to re-run: rows already armed are skipped.
--
-- What it does NOT do:
--   * no role, permission, plant assignment or is_active value is changed
--   * `auth_provider` is left as-is; app/auth/service.py accepts 'clerk' and
--     'supabase' as link candidates and sets 'supabase' on first sign-in
--   * no O&M record, evidence or audit history is touched
-- ============================================================================

do $migration$
declare
  duplicate_emails   bigint;
  duplicate_mailbox  bigint;
  missing_emails     bigint;
  subject_conflicts  bigint;
  oversized          bigint;
  relinked           bigint;
  armed              bigint;
  total              bigint;
  heads              bigint;
begin
  -- ── 1. Refuse while any blocker from the preview is still present ─────────

  -- C: two rows share an address -> 409 "More than one Solar91 account matches"
  select count(*) into duplicate_emails from (
    select 1
    from users
    where email is not null
      and auth_provider in ('clerk', 'supabase')
    group by lower(email)
    having count(*) > 1
  ) duplicates;

  -- C2: two rows share one Gmail mailbox once dots and +tags are ignored
  select count(*) into duplicate_mailbox from (
    select 1
    from users
    where email is not null
      and auth_provider in ('clerk', 'supabase')
    group by case
      when split_part(lower(email), '@', 2) in ('gmail.com', 'googlemail.com')
           and replace(split_part(split_part(lower(email), '@', 1), '+', 1), '.', '') <> ''
      then replace(split_part(split_part(lower(email), '@', 1), '+', 1), '.', '') || '@gmail.com'
      else lower(email)
    end
    having count(*) > 1
  ) duplicates;

  -- Guards D, E and E2 below are deliberately NOT filtered by auth_provider:
  -- they are wider than the UPDATE, so at worst they refuse a run over a row
  -- this script would not have touched. That is the safe direction. Do not
  -- narrow them to match the UPDATE without re-reading guards C and C2, where
  -- a filter narrower than the UPDATE is what allowed an unchecked write.

  -- D: a row with no address cannot be linked by e-mail at all
  select count(*) into missing_emails from users where email is null;

  -- E: unique(auth_provider, external_subject) would be violated
  select count(*) into subject_conflicts
  from users target
  join users blocker
    on blocker.auth_provider = target.auth_provider
   and blocker.external_subject = 'invite:' || lower(target.email)
   and blocker.id <> target.id
  where target.email is not null
    and target.external_subject not like 'invite:%';

  -- E2: longer than the 255 characters app/core/models.py declares for the column
  select count(*) into oversized
  from users
  where email is not null
    and external_subject not like 'invite:%'
    and length('invite:' || lower(email)) > 255;

  if duplicate_emails > 0 then
    raise exception
      'Refused: % e-mail address(es) are used by more than one user row. Merge or deactivate them first (preview section C).',
      duplicate_emails;
  end if;
  if duplicate_mailbox > 0 then
    raise exception
      'Refused: % Gmail mailbox(es) are reached by more than one user row once dots and +tags are ignored. Resolve them first (preview section C2).',
      duplicate_mailbox;
  end if;
  if missing_emails > 0 then
    raise exception
      'Refused: % user row(s) have no e-mail address and could not sign in after the cut-over. Set their e-mail first (preview section D).',
      missing_emails;
  end if;
  if subject_conflicts > 0 then
    raise exception
      'Refused: % row(s) would collide with an existing invite identity (preview section E).',
      subject_conflicts;
  end if;
  if oversized > 0 then
    raise exception
      'Refused: % row(s) have an e-mail so long that the new identity would exceed 255 characters (preview section E2).',
      oversized;
  end if;

  -- ── 2. Re-arm every account so the next sign-in links it by e-mail ────────

  -- The provider filter matches guards C and C2 above, and matches the
  -- candidate query in upsert_supabase_user(), which only ever considers
  -- auth_provider in ('clerk', 'supabase'). Without it this statement would
  -- re-arm rows under some other provider that no guard had checked for
  -- duplicates, and that sign-in can never link anyway.
  update users
     set external_subject = 'invite:' || lower(email),
         updated_at       = now()
   where email is not null
     and auth_provider in ('clerk', 'supabase')
     and external_subject not like 'invite:%';

  get diagnostics relinked = row_count;

  -- ── 3. Report what this block is about to commit ──────────────────────────

  -- Same scope as the UPDATE: a row under another provider is neither armed
  -- nor arm-able, so counting it would overstate how ready the cut-over is.
  select count(*) filter (where external_subject like 'invite:%'),
         count(*),
         count(*) filter (where role = 'O&M Head' and is_active
                            and external_subject like 'invite:%')
    into armed, total, heads
  from users
  where auth_provider in ('clerk', 'supabase');

  raise notice 'Supabase cut-over: % row(s) re-armed in this run.', relinked;
  raise notice 'Armed for e-mail linking: % of % linkable user rows (clerk/supabase).', armed, total;
  raise notice 'Active O&M Heads armed: %.', heads;
  if heads = 0 then
    raise warning 'No ACTIVE O&M Head is armed for linking. Check preview section F before you deploy.';
  end if;
end;
$migration$;

-- ============================================================================
-- Afterwards, re-run section A of 064 (the preview): "would_be_relinked" should
-- be 0 and "already_armed" should equal the number of users with an e-mail.
--
-- Rollback: there is no automatic undo — the previous Clerk subjects are gone
-- once this commits. Restore from the backup taken above if the cut-over is
-- abandoned. Rolling the APPLICATION back to Clerk after this has run requires
-- that restore, because Clerk sign-in looks rows up by the Clerk subject this
-- script overwrites. See docs/SUPABASE_AUTH_CUTOVER.md.
-- ============================================================================
