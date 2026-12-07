# Render deployment runbook

This runbook describes the current FastAPI + Supabase (Auth, PostgreSQL, Storage) + Render deployment. It does not create a Render service or apply database changes.

## Runtime configuration

- Render Blueprint: `render.yaml`
- Build: Render builds the root `Dockerfile` (Python 3.12 slim; installs `requirements.txt`).
- Start: `sh scripts/render_start.sh`
- Process: `uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8000}" --proxy-headers --forwarded-allow-ips="*"`
- Health check: `/health/ready`
- Static files and templates are served by FastAPI from the packaged `frontend/` directory.
- Render Free may sleep after inactivity. The service is for testing/demo use, not continuous operations.

## Required Render environment variables

Configure these in the Render service environment. Never place secret values in Git or browser code.

| Name | Purpose |
| --- | --- |
| `APP_ENV` | Set to `production`. |
| `DEBUG` | Set to `false`. |
| `DATABASE_URL` | Supabase PostgreSQL Session Pooler URI using `postgresql+psycopg://`, port `5432`, and `sslmode=require`. |
| `SUPABASE_URL` | Project URL, for example `https://<project-ref>.supabase.co`; used for Storage. |
| `SUPABASE_SERVICE_ROLE_KEY` | Server-only service credential for private Storage operations. Never expose it to the frontend. |
| `SUPABASE_STORAGE_BUCKET` | Private evidence bucket name; default is `scheduled-om-evidence`. |
| `SUPABASE_ANON_KEY` | Supabase anon/publishable key; public by design and sent to the browser to start Google sign-in. Never the service-role key. |
| `SUPABASE_JWT_ISSUER` | Exact issuer of Supabase access tokens, including the path: `https://<project-ref>.supabase.co/auth/v1`. The JWKS is read from `<issuer>/.well-known/jwks.json`; do not set a JWKS URL here. |
| `SOLARSMART_API_KEY` | Server-only SolarSmart Developer API bearer key. Set its value in Render; never commit or expose it to browser code. |
| `ALLOWED_ORIGINS` | Comma-separated exact HTTPS origins; include the Render URL and any active custom domain. |

`PORT` is assigned by Render and must not be set manually. Other optional settings include `BOOTSTRAP_ADMIN_EMAILS`, `APP_PUBLIC_URL`, `RESEND_API_KEY`, `MAIL_FROM`, `MAX_UPLOAD_MB`, the `DB_POOL_*` variables, and the invitation limits below. `PM_DAILY_JOB` defaults to `0`.

### Invitation email limits

Invitation sending uses shared PostgreSQL-backed hourly quotas and a resend cooldown. Defaults can be overridden with the listed environment variables; `429` responses include `Retry-After`. Rate-limit recipient keys are hashed. Bulk imports validate and reserve the complete unique-recipient batch before changing users or sending mail, and an identical completed upload returns its cached result for 24 hours.

| Environment variable | Default | Purpose |
| --- | ---: | --- |
| `INVITE_DIRECT_PER_HOUR` | `20` | Actor quota for direct invites and resends. |
| `INVITE_PROFILE_PER_HOUR` | `5` | Actor quota for pending-invite email corrections. |
| `INVITE_BULK_PER_HOUR` | `500` | Actor quota for bulk-import invitations. |
| `INVITE_BULK_MAX_PER_IMPORT` | `500` | Maximum unique invitees in one import. |
| `INVITE_RECIPIENT_PER_HOUR` | `3` | Maximum invitation emails to one canonical recipient. |
| `INVITE_RESEND_COOLDOWN_SECONDS` | `600` | Minimum delay between resends to the same recipient. |
| `INVITE_IMPORT_IDEMPOTENCY_HOURS` | `24` | Retention for completed import receipts. |

Before deploying the invitation limiter, review and manually apply the additive `database/migrations/050_invite_rate_limits.sql` through the controlled migration process above. Application startup does not create these tables. A duplicate upload that is still marked `processing` returns HTTP 409; do not retry that file until its original request has finished or an operator has investigated the incomplete receipt.

Before enabling Supervisor assignments, review and manually apply the additive `database/migrations/058_supervisor_user_assignment.sql` through the same controlled process. It adds an account reference to `plants`; it does not backfill the legacy free-text Supervisor names, which must be matched to accounts by an authorized manager.

### Generation tile setup

The browser reads stored daily values from `/api/portal/generation`; it does not call SolarSmart. The daily server job calls SolarSmart only when `SOLARSMART_API_KEY` is configured and at least one plant has a reviewed `solarsmart_site_id` mapping. Before enabling it, review and manually apply additive migration `database/migrations/066_plant_daily_generation.sql`, then review the proposals from `python scripts/propose_generation_mapping.py` and apply only verified plant-to-site IDs. The job starts after the service is configured and ready, then refreshes once per IST day. When no plants are mapped yet, it checks again hourly so a later mapping can be picked up without waiting for the next day. Startup and sync outcomes are recorded in the Render logs.

#### Mapping plants

Run these commands in the Render shell, or locally with the intended `DATABASE_URL` and `SOLARSMART_API_KEY` configured. The first command is a dry run; `--apply` writes only high-confidence coordinate matches to currently unmapped plants, and `--sync` immediately pulls their DGR data:

```sh
python scripts/apply_generation_mapping.py
python scripts/apply_generation_mapping.py --apply --sync
```

Set `SOLARSMART_API_KEY` manually in Render (`render.yaml` uses `sync: false`). Plants without coordinates will not reach high confidence and need an operator-reviewed mapping. The `.env` included in a local ZIP uses SQLite; mapping there does not change the Render/Supabase database. Hard-refresh the dashboard after syncing because its adapter caches generation data.

## Supabase Auth setup (Google sign-in)

1. In **Supabase - Authentication - Providers**, enable **Google** with your own Google Cloud OAuth client ID and secret.
2. In **Authentication - URL Configuration**, set the Site URL to the deployed HTTPS origin and add redirect URLs for that origin, `<origin>/**`, and `http://localhost:8000/**` for local work.
3. In **Authentication - Signing Keys**, keep an asymmetric key active (this project uses **ECC P-256 / ES256**). The server verifies tokens against the project JWKS, so a key rotation needs no deploy.
4. Set `SUPABASE_ANON_KEY` and `SUPABASE_JWT_ISSUER` in the service environment. Only the anon key reaches the browser.
5. Leave email/password and other providers **disabled**. The server accepts an address as verified only when the token's server-controlled `app_metadata` shows a provider that verifies e-mail ownership (Google); `user_metadata` is end-user writable and is never trusted for that decision.
6. Adding a person in **Settings - Login access** is what grants access: there is no provider-side invitation. Their first Google sign-in on that exact address links the row and keeps their role and plant assignments.
7. Access is revoked by setting a user inactive in Solar91, which is enforced on every authenticated endpoint, not only at sign-in.
5. Keep the Supabase evidence bucket private. The application uses its server-side service-role key and applies Solar91 route/role checks before file access.
6. Back up the database and Storage objects before schema changes. A database backup does not include Storage objects.

## Database migration safety

The Render startup process runs `scripts/preflight.py` and `scripts/ensure_storage.py`; it does **not** apply SQL migrations. This is intentional: the repository's historical SQL set includes data-changing statements, and `scripts/migrate.py` has no migration ledger or per-file approval mechanism.

Before a test or production deployment:

1. Identify the exact unapplied migration(s) from the database's actual schema and the migration history.
2. Take a database backup and Storage-object backup; confirm restoration access.
3. Review each SQL file, including any `DELETE`, `DROP`, or data rewrite, with the database owner.
4. Apply only the approved SQL against the intended Supabase project using its SQL editor or a controlled migration process. Do not blindly run `scripts/migrate.py` against a populated database.
5. Verify schema and representative records/relationships before routing users to the service.

The application checks PostgreSQL connectivity for readiness but does not prove that every application table is current. The `SUPABASE_URL` setting must be the HTTPS project origin (or a localhost origin for local development), without `/rest/v1`, `/auth/v1`, query parameters, or fragments. Validation errors do not include the configured URL.

Production startup retries transient PostgreSQL/Storage connection failures with exponential backoff capped at 60 seconds while readiness remains unavailable. Deterministic configuration errors and a missing or public Storage bucket do not retry. Startup verifies the configured bucket only; it never creates, changes, or deletes a bucket. Verify that the existing `scheduled-om-evidence` bucket is private before deployment; if it is missing or public, stop and investigate without recreating or changing it.

### `relation "users" does not exist` / `/health/ready` returns `schema_missing`

The service reached a PostgreSQL database that has no Solar91 tables. This usually happens after switching to a new Supabase project: `DATABASE_URL` points at the new project but its schema was never created, or it still points at a different project than the one holding the data.

- Startup preflight now checks for the core tables (`users`, `plants`, `issues`, `om_tasks`), logs `ERROR: ... Solar91 tables are missing` with the user/host it used, keeps the portal unavailable, and re-checks with back-off. It becomes ready by itself once the schema exists; no redeploy is needed.
- API requests that hit a missing core table return `503 database_schema_missing` with one concise log line per minute instead of a traceback on every refresh.
- To fix: in Supabase SQL editor for the intended project run `select to_regclass('public.users');`. Or, from a machine whose `.env` has that project's `DATABASE_URL`: `python scripts/migrate.py --check` (read-only). For a brand-new empty project, `python scripts/migrate.py` applies every migration in one transaction; it refuses to run when Solar91 tables already exist. `NULL` means the schema is absent. Confirm you are on the right project first, then apply the approved migrations in order as described above. Moving existing data from the old project is a separate, explicitly approved step.

## Deploy and smoke test

1. Review the Git diff and tests, then push the approved branch to GitHub.
2. In Render, create/refresh the Blueprint from `render.yaml`; verify it will create/update only the intended `solar91-om` service.
3. Add the environment variables above in Render and deploy. Do not deploy if preflight fails.
4. Confirm `/health` returns HTTP 200 and `/health/ready` returns HTTP 200 with `status: "ready"` and `auth_configured: true`.
5. Open the service URL, press **Continue with Google**, and verify `/api/auth/session`, plant scope, issue workflows, evidence access, and sign-out.
6. Review Render logs for startup/preflight errors without copying credentials or tokens into tickets.
7. Record the actual deployed URL and smoke-test results. A successful build alone is not a deployment smoke test.

The PM/washing reminder loop is disabled by default. If it is required, operate it on exactly one continuously running worker after confirming its schedule, idempotency, and alerting. Do not enable it on multiple web replicas. Render Free sleep/restarts can interrupt the loop.

Photo-original retention uses the Supabase Storage API, not SQL or `pg_cron`. Set `PHOTO_RETENTION_DAILY_JOB=1` on exactly one continuously running worker to sweep daily at 02:15 UTC. The loop is disabled by default; Render Free sleep/restarts can delay it, so run `python scripts/purge_photo_originals.py --dry-run` before enabling and check the application logs for bytes reclaimed. Administrators can also trigger a sweep from the authenticated photo-storage endpoint.

### Photo storage budget (Supabase Free plan)

The private evidence bucket is sized against the Free plan's 1 GB. Two thresholds, both configurable:

| Setting | Default | Effect |
| --- | --- | --- |
| `STORAGE_WARN_BYTES` | `800000000` (800 MB) | Uploads still succeed; the response carries `storage_warning` and the Login access screen shows the meter in its warning band. |
| `STORAGE_BLOCK_BYTES` | `950000000` (950 MB) | A further photo upload is refused with **HTTP 507** and exactly `Photo storage is full — contact an administrator.` |

The guard projects the usage of the photos being uploaded before storing them, so a batch cannot cross the block
threshold part-way. **A refused photo never costs the record it belonged to**: the cleaning report or issue is saved
first, and only the photo upload fails, so the field user keeps their work and can retry once space is freed.

Bucket usage is read through the Storage API and cached in-process for 180 seconds. It is read on an upload and on the
administrator screen only — never while a page renders. `GET /api/photos/storage-usage` (O&M Head or Administration)
returns `used_bytes`, `capacity_bytes`, `warn_bytes` and `block_bytes`; `?refresh=true` bypasses the cache. Where
Supabase Storage is not configured for the environment, it answers `configured: false` with a null `used_bytes`
rather than failing, so the screen states the situation instead of showing an error.

`POST /api/photos/retention/purge` (same roles, CSRF-protected) runs the retention sweep on demand. It deletes
full-resolution originals older than `PHOTO_RETENTION_DAYS` through the Storage API, keeps every thumbnail and
metadata row, stamps `original_purged_at`, and logs the bytes reclaimed. Re-running it is a no-op: rows already
stamped are skipped. After a purge, requesting a photo's original serves its thumbnail with an
`X-Photo-Original-Purged: true` header, and the viewer says the full-resolution copy was removed.

Never point `scripts/purge_photo_originals.py` at production without `--dry-run` first.

## Rollback and recovery

- Application rollback: use Render's prior known-good deployment/commit. Verify the previous image starts and passes `/health/ready`.
- Database rollback: no automatic rollback is provided. Restore only from a verified backup under the database owner's change procedure; never use a destructive reset to recover.
- Storage rollback: restore evidence objects separately and verify object metadata/paths against database references.
- Restore the required environment variables from the organization's secret manager/approved record, not from logs or committed files.

## Release limitations

No Render service is created or deployed by repository changes alone. Before production use, demonstrate database and Storage restoration, confirm monitoring/alerts, run end-to-end Auth and resource-scope tests against a non-production Supabase project, and select hosting that meets availability and background-job requirements.

## October 2026: browser-freeze recovery and Supabase settings

This release makes frontend assets revalidate after deployment, clears old modals during navigation, limits recursive render storms, and avoids live-refresh redraws while the operator interacts with the UI.

**Supabase project**: `SUPABASE_URL` is used for Storage; it is not the database credential. The configuration does **not** contain a completed `DATABASE_URL`. Obtain the **PostgreSQL Session Pooler** connection string from Supabase Dashboard → Connect; paste it into Render Environment (set `sslmode=require`). Ensure the database schema was previously migrated before connecting production.

`SUPABASE_SERVICE_ROLE_KEY` must be configured **only in Render → service → Environment** (and locally in ignored `.env` if needed). Do **not** put the live key into `.env.example`, `render.yaml`, frontend JS, committed source, logs, or a downloadable ZIP. Because a service-role credential was shared in a conversation/file, rotate it in the Supabase dashboard and replace the Render environment value with the newly issued key.

Set `APP_PUBLIC_URL` to your actual deployed HTTPS URL, `ALLOWED_ORIGINS` to that exact origin (plus any custom domain), and `BOOTSTRAP_ADMIN_EMAILS` privately in Render. Redeploy after setting these values. `APP_ENV` must be `production`. Do not rely on `localhost` example origins in production.

Test `https://<your-host>/health/ready`: it must return HTTP 200; a 503 means server bootstrap/database preflight has not completed. Inspect Render deployment logs (do not share secrets). Use a new incognito tab for frontend verification; the new asset query version prevents mixed cached JS generations. Actual Render and real Supabase checks were **not** performed in this build environment.
