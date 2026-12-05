# Sign-in cut-over: Clerk → Supabase Auth (Google)

One chance, ~60 live users. Read this through once before you start.

**Total hands-on time:** about 20 minutes. **Risk window:** the deploy itself (~3 minutes),
during which nobody can sign in. People already signed in keep working until their token
expires (about an hour), then they are asked to sign in again with Google.

Pick a quiet window (early morning, before site teams are logging work).

---

## Before you start

- [ ] **Take a Supabase backup**: Database → Backups. A database backup does **not** include
      Storage objects, but this cut-over changes neither Storage nor any O&M record.
- [ ] Confirm the Supabase dashboard work is done (it already is): Google provider enabled,
      Site URL `https://solar91-onm.onrender.com`, redirect URLs for the Site URL,
      `https://solar91-onm.onrender.com/**` and `http://localhost:8000/**`, and an active
      **ECC P-256 (ES256)** signing key.
- [ ] Have the Render dashboard and the Supabase SQL Editor open in two tabs.
- [ ] Tell the team: "You'll be signed out once. Sign back in with the **Continue with Google**
      button, using the same email address. Nothing you have saved is affected."

---

## Step 1 — Run the migration preview (read-only, changes nothing)

In **Supabase → SQL Editor**, run:

```
database/migrations/064_supabase_auth_relink_preview.sql
```

Read every section. **Sections C, C2, D and E must all return 0 rows.**

| Section | What it means if it returns rows |
| --- | --- |
| **C** | Two user rows share one e-mail → that person gets `409`. Merge or deactivate one first. |
| **C2** | Two rows reach one Gmail mailbox once dots/`+tags` are ignored → same `409`. Resolve first. |
| **D** | A user row has no e-mail → cannot sign in with Google at all. Set their e-mail first. |
| **E** | The value the migration would write is already taken → the migration aborts. Resolve first. |

Section **A** tells you how many people will be re-armed; section **B** lists them with the
exact value that will be written; section **F** confirms at least one **active O&M Head** is in
that list. If section F is empty, stop — nobody would be able to administer the portal.

> Do not go on until C, C2, D and E are all empty.

## Step 2 — Set the environment variables (before deploying)

In **Render → solar91-om → Environment**, add:

| Key | Value |
| --- | --- |
| `SUPABASE_ANON_KEY` | the project's **anon / publishable** key — *not* the service-role key |
| `SUPABASE_JWT_ISSUER` | `https://rzonysizyladirptllns.supabase.co/auth/v1` |

Leave `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY` and `SUPABASE_STORAGE_BUCKET` exactly as they
are — Storage depends on them.

**Keep the three `CLERK_*` variables in place for now.** They are ignored by the new code, and
leaving them means a rollback needs only a redeploy of the old image, not re-entering secrets.
Delete them a week later (step 7).

Save the variables but **do not deploy yet** — Render may auto-deploy on save; if it does, that
is fine, because the new code is not pushed yet.

> **Do not skip this step and deploy first.** `scripts/preflight.py` now treats a missing
> `SUPABASE_ANON_KEY` or `SUPABASE_JWT_ISSUER` as a permanent configuration error (exit 2).
> `app/main.py` then leaves `bootstrap_ready` false, and **every route except `/health`,
> `/health/ready` and `/health/version` answers `503 {"status":"initializing"}`** — the whole
> portal, not just sign-in — so Render's health check fails the deploy. Preflight does not retry a
> permanent failure, so adding the variable afterwards only takes effect on the next restart
> (saving an environment variable in Render triggers one).

## Step 3 — Run the migration

In **Supabase → SQL Editor**, run:

```
database/migrations/065_supabase_auth_relink_apply.sql
```

It re-checks every blocker from step 1 and aborts without changing anything if one is still
present. It runs as one transaction. It reports how many rows it armed and warns if no active
O&M Head is among them.

Re-run section A of the preview to confirm: `would_be_relinked` should now be `0`, and
`already_armed` should equal the number of users with an e-mail address.

**This step is safe to run before the deploy.** Clerk sign-in is already broken for re-armed
rows at this point, so keep the gap between step 3 and step 4 short — do them back to back.

> If you prefer zero gap, you may run step 4 first and step 3 second: the application links a
> Clerk-era row by verified e-mail on its own (see "Why the order is forgiving" below).

## Step 4 — Deploy

Push / deploy the new code. Watch the Render log for:

```
Solar91 starting version=...
```

Then check the health endpoint:

```bash
curl -s https://solar91-onm.onrender.com/health/ready
```

Expect:

```json
{"status":"ready","auth_provider":"supabase","auth_configured":true,"storage_configured":true}
```

If instead you get `503 {"status":"initializing"}` and the Render log shows

```
Deployment setup failed: preflight.py exited with status 2
```

then one of the two new variables is missing, is still a placeholder, or the issuer does not end
in `/auth/v1`. The log lines just above it name the exact problem. Fix the variable in Render —
saving it restarts the service and re-runs preflight — and **do not** proceed to step 5. The
portal serves 503 to everyone until this is resolved; it does not fall back to a degraded
sign-in.

(`auth_configured: false` on an otherwise ready response is not reachable through this path: the
same check that sets it also fails preflight. If you ever see it, the deploy is running code
older than this cut-over.)

## Step 5 — Verify, in this order

1. **Public config** — only the anon key is published:
   ```bash
   curl -s https://solar91-onm.onrender.com/api/auth/config
   ```
   Expect `{"provider":"supabase","configured":true,"url":"...","anon_key":"sb_publishable_..."}`.
   If you see anything resembling a service-role key (`sb_secret_…`, or a long key with
   `"role":"service_role"` inside it), **stop and roll back**: the wrong key is in
   `SUPABASE_ANON_KEY`.

2. **Your own sign-in** — open the portal in a private window, press **Continue with Google**,
   choose your O&M Head Google account. You should land in the portal with your role intact.

3. **One engineer** — ask someone whose Gmail matches their Solar91 address to sign in. Confirm
   they land on their plant and their assignments are unchanged.

4. **A stranger is refused** — sign in with a Google account that is *not* in the users table.
   Expect the panel to say the account is not registered and to name the address used. No
   portal data should appear.

5. **Revocation still works** — set a test user inactive in **Settings → Login access** and
   confirm they are refused (this is enforced on every endpoint, not only at sign-in).

6. **Evidence** — open a PM or washing record with photos and confirm the gallery still loads.

## Step 6 — Tell the team

"Sign-in has moved to Google. Press **Continue with Google** and use the same email address as
before. If it says your account isn't registered, send me the exact address it shows."

## Step 7 — A week later

- Delete `CLERK_PUBLISHABLE_KEY`, `CLERK_SECRET_KEY` and `CLERK_ISSUER` from Render.
- Disable or delete the Clerk application.

---

## Rollback

### If sign-in fails before you ran the migration (step 3)

Redeploy the previous image in **Render → Deploys → (previous successful deploy) → Redeploy**.
The `CLERK_*` variables are still set, so Clerk sign-in resumes immediately. Nothing else to do.

### If sign-in fails after you ran the migration

The migration overwrote each row's Clerk subject, so the old code can no longer find people by
Clerk id. You have two options, in order of preference:

1. **Fix forward (usually right).** Almost every failure here is a wrong environment variable,
   not broken code. Check `/health/ready` and `/api/auth/config`, correct
   `SUPABASE_ANON_KEY` / `SUPABASE_JWT_ISSUER`, and redeploy. This takes minutes and loses
   nothing.

2. **Roll back fully.** Redeploy the previous image **and** restore the `users` table from the
   backup you took. A database restore brings back the Clerk subjects; without it, rolling the
   code back leaves everyone locked out. O&M records, evidence and audit history are untouched
   by this cut-over, so restoring only `users` is enough — but check that no user was added or
   had their role changed between the backup and the restore, because those edits would be lost.

### Why the order is forgiving

`upsert_supabase_user()` links a Clerk-era row (`auth_provider = 'clerk'` holding a Clerk
subject) to a Google-verified address on its own. Migration 065 is therefore a clean, explicit
cut-over rather than a precondition: if you forget to run it, or run it after the deploy,
people still sign in and still keep their roles. That is deliberate — it removes the "one
chance" from the timing.

---

## What is enforced, and what is not

- **The allowlist is unchanged.** Only an address already in the `users` table (or in
  `BOOTSTRAP_ADMIN_EMAILS`) can sign in; everyone else gets `403`. Adding a person in
  **Settings → Login access** is what grants access — Google sign-in needs no invitation
  e-mail, so the e-mail they receive is now just a notification telling them to press
  **Continue with Google**.
- **`is_active = false` is the revocation path** and is checked by the single dependency behind
  every authenticated endpoint, so it takes effect everywhere, not only at sign-in.
- **The anon key is public by design.** It is in the page source and that is correct; it grants
  nothing on its own because the portal's own API checks the signed token and the user's role.
  The service-role key is server-only and is never rendered.
- **An address counts as verified only when the token's `app_metadata` names a provider that
  verifies e-mail ownership** (Google). `user_metadata.email_verified` is end-user writable, so
  it is never trusted for that decision. Keep email/password sign-in **disabled** in Supabase:
  if it is enabled, those accounts are refused with `403` rather than silently trusted.
