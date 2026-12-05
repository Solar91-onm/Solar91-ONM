-- ============================================================================
-- 064  Supabase Auth cut-over — PREVIEW (read-only, changes nothing)
-- ============================================================================
--
-- Run this BEFORE 065_supabase_auth_relink_apply.sql and read every section.
--
-- Why this exists
-- ---------------
-- Sign-in moved from Clerk to Supabase Auth (Google). Every existing row in
-- `users` still holds a *Clerk* user id in `external_subject`. A Supabase
-- token carries a different `sub`, so on the first Google sign-in
-- app/auth/service.py finds no row by subject, finds the row by e-mail, and —
-- because the row is neither an invite nor a linkable legacy account — raises
--
--     409  "This email is linked to a different account."
--
-- i.e. every current user would be locked out on day one.
--
-- 065 re-arms each row by rewriting `external_subject` to 'invite:<email>',
-- which is the one shape `upsert_supabase_user()` links by e-mail. The new
-- Supabase subject is written on that person's first successful sign-in.
--
-- This preview only SELECTs. It is safe to run on production at any time.
-- ============================================================================

-- A. Headline counts -----------------------------------------------------------
-- "would_be_relinked" is how many people 065 re-arms.
-- "already_armed"     are invite rows (added but never signed in) — untouched.
-- "no_email_LOCKED_OUT" cannot be linked by e-mail at all: see section D.
select
  count(*)                                                                as total_users,
  count(*) filter (where email is not null
                     and external_subject not like 'invite:%')            as would_be_relinked,
  count(*) filter (where external_subject like 'invite:%')                as already_armed,
  count(*) filter (where email is null)                                   as no_email_locked_out,
  count(*) filter (where auth_provider = 'clerk')                         as provider_clerk,
  count(*) filter (where auth_provider = 'supabase')                      as provider_supabase,
  count(*) filter (where auth_provider not in ('clerk', 'supabase'))      as provider_other,
  count(*) filter (where is_active)                                       as active_users,
  count(*) filter (where not is_active)                                   as disabled_users
from users;

-- B. Every row 065 would change, with the exact value it would write ----------
-- Check that each of these is a real person you expect to keep access, and that
-- the e-mail is the one they will press "Continue with Google" with.
select
  email,
  display_name,
  role,
  is_active,
  auth_provider,
  external_subject                                as external_subject_now,
  'invite:' || lower(email)                       as external_subject_after
from users
where email is not null
  and external_subject not like 'invite:%'
order by is_active desc, role, lower(email);

-- C. BLOCKER — duplicate e-mails ----------------------------------------------
-- Two rows with the same address both become link candidates, and
-- upsert_supabase_user() then refuses with
--   409 "More than one Solar91 account matches this email."
-- Any row returned here must be merged or deactivated BEFORE running 065.
-- Expected result: 0 rows.
select
  lower(email)                                    as email_lower,
  count(*)                                        as rows_sharing_this_email,
  string_agg(auth_provider || ' / ' || role || ' / active=' || is_active, ' | '
             order by auth_provider)              as the_rows
from users
where email is not null
  and auth_provider in ('clerk', 'supabase')
group by lower(email)
having count(*) > 1;

-- C2. BLOCKER — duplicate Gmail mailboxes (dots and +tags ignored) ------------
-- Mirrors canonical_email() in app/auth/emails.py: for gmail.com /
-- googlemail.com, dots and anything after "+" are ignored, so
-- ram.kumar@gmail.com and ramkumar+site@gmail.com are ONE mailbox and produce
-- the same 409. Expected result: 0 rows.
with canon as (
  select
    id, email, role, is_active, auth_provider,
    case
      when split_part(lower(email), '@', 2) in ('gmail.com', 'googlemail.com')
           and replace(split_part(split_part(lower(email), '@', 1), '+', 1), '.', '') <> ''
      then replace(split_part(split_part(lower(email), '@', 1), '+', 1), '.', '') || '@gmail.com'
      else lower(email)
    end as canonical
  from users
  where email is not null
    and auth_provider in ('clerk', 'supabase')
)
select
  canonical                                       as canonical_mailbox,
  count(*)                                        as rows_sharing_this_mailbox,
  string_agg(email || ' (' || auth_provider || ' / ' || role || ')', ' | '
             order by email)                      as the_rows
from canon
group by canonical
having count(*) > 1;

-- D. BLOCKER — rows with no e-mail --------------------------------------------
-- 065 cannot re-arm these (there is nothing to link by) and Supabase sign-in
-- cannot reach them. If any of these is a live user, set their e-mail first.
-- Expected result: 0 rows.
select id, display_name, role, is_active, auth_provider, external_subject
from users
where email is null;

-- E. BLOCKER — the value 065 writes is already taken --------------------------
-- `users` has unique(auth_provider, external_subject). This finds a row whose
-- target 'invite:<email>' is already used by a DIFFERENT row under the same
-- provider, which would abort 065. Expected result: 0 rows.
select
  target.id                                       as row_being_relinked,
  target.email,
  target.auth_provider,
  'invite:' || lower(target.email)                as wanted_external_subject,
  blocker.id                                      as already_used_by_row,
  blocker.email                                   as already_used_by_email
from users target
join users blocker
  on blocker.auth_provider = target.auth_provider
 and blocker.external_subject = 'invite:' || lower(target.email)
 and blocker.id <> target.id
where target.email is not null
  and target.external_subject not like 'invite:%';

-- E2. BLOCKER — the value 065 writes would be too long -----------------------
-- The column is `text` in PostgreSQL, but app/core/models.py declares
-- String(255), so a longer value would break the ORM rather than the database.
-- Expected result: 0 rows.
select id, email, length('invite:' || lower(email)) as would_be_length
from users
where email is not null
  and external_subject not like 'invite:%'
  and length('invite:' || lower(email)) > 255;

-- F. Who holds O&M Head ---------------------------------------------------------
-- Confirm at least one ACTIVE O&M Head is in section B (or already armed), or
-- nobody can administer the portal after the cut-over.
select email, display_name, is_active, auth_provider, external_subject
from users
where role = 'O&M Head'
order by is_active desc, lower(email);

-- ============================================================================
-- Sections C, C2, D, E and E2 must all return 0 rows before you run 065.
-- Nothing above changed any data.
-- ============================================================================
