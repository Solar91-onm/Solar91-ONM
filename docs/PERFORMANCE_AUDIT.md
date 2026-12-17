# Solar91 O&M portal performance audit

**Reviewed:** 2026-12-10  
**Scope:** Repository implementation, checked-in deployment configuration, performance documentation and tests, plus warmed local API benchmarks against disposable synthetic SQLite data. No production service, database, Storage bucket, credentials or user data was accessed.

## Executive summary

The repository already contains substantial performance work: role-scoped grouped portal queries, compact summary routes, bounded/paged issue and photo reads, browser GET deduplication and caching, compressed text responses, image thumbnails, pooled database connections and request/query timing. The November engineering report records earlier before/after measurements and is retained in [SOLAR91_PERFORMANCE_ENGINEERING_REPORT.md](./SOLAR91_PERFORMANCE_ENGINEERING_REPORT.md).

This pass found and fixed one measured hot path without changing application behavior: the large PM calendar response used FastAPI's recursive JSON encoder. It now uses the existing plain-data JSON response helper, with the same endpoint, permissions, SQL, response fields and values.

The most important unresolved risks are deployment/environment verification and large compatibility/operational payloads. The live Render and Supabase dashboards were not available, so deployed region, pooler, migration state, latency and quotas remain unverified. No configuration or migration was changed by this audit.

**Superseded 2026-12-17:** this audit originally read `plan: free` in `render.yaml` and flagged a sleeping service. `render.yaml` now declares `plan: starter` and the owner confirms the live service is paid (about $8/month). Idle sleep is no longer a risk, and the plan no longer contradicts the deployment. What that leaves is the **region pairing**, which is the item that actually costs time per request -- see finding 1.

## Evidence and local measurements

The repeatable harness is `python scripts/benchmark_api_latency.py --scale 5 --runs 10 --set portal`. It creates a new SQLite database in a temporary directory, seeds synthetic records, authenticates as a synthetic user and makes warmed FastAPI TestClient requests. Scale 5 here contains 25 plants, 2,500 issues, 1,875 PM tasks and 1,000 washing reports. It is not representative production data and is not a concurrency test.

| Endpoint / condition | Before this pass | After this pass | Payload and query count |
|---|---:|---:|---|
| Portfolio PM calendar, p50 Server-Timing total | 130 ms | 51 ms | 619,774 decoded bytes; 6 queries in both runs |
| Portfolio PM calendar, p50 app time excluding DB | 124 ms | 47 ms | DB p50 5 ms → 4 ms |
| Current Module Cleaning board summary | Not isolated by the previous harness | 45 ms | 67,742 decoded bytes; 4 queries |
| Full washing overview compatibility route | 243 ms in the full-set run | Not a controlled comparison | 1,137,789 decoded bytes; 5 queries |

The PM calendar's observed p50 total fell about 61% (130 → 51 ms) and p50 app time about 62% (124 → 47 ms); response size and SQL/query count were unchanged. The optimization is in [router.py](../app/portal/router.py), using [fastjson.py](../app/core/fastjson.py). Existing JSON equivalence coverage is in [test_fastjson.py](../tests/test_fastjson.py); the calendar API test now also checks the unchanged JSON content type and response shape.

The updated benchmark measures the actual `summary=true` Module Cleaning board request separately from its full compatibility response. The two washing measurements above were separate warmed runs, not a controlled before/after experiment; do not treat their timing difference as a guaranteed gain. The compact summary omits day/cycle/productivity breakdowns by design already present in the implementation, while the full route remains available and unchanged.

**Limits:** SQLite/TestClient timings exclude real PostgreSQL/Supabase network latency, Render startup/cold starts, browser rendering, Storage and concurrent users. Wall-time percentiles are sensitive to local workstation load. No production p50/p95, 100-user capacity, PostgreSQL plan, image transfer or dashboard first-render target is claimed.

## Ten most material findings

| # | Finding and root cause | Current state / safe next action |
|---|---|---|
| 1 | **Render / Supabase region pairing.** *(Updated 2026-12-17; the cold-start half of this finding is closed.)* [render.yaml](../render.yaml) now declares `plan: starter`, and the owner confirms a paid service, so the service does not sleep. It runs in `region: singapore`, which is the closest region Render offers -- there is no India region. The cost that remains is the distance from this service to the **Supabase project**: if the database is in Mumbai (`ap-south-1`) while the service is in Singapore, every query pays roughly 65 ms, and the Overview's 20 grouped queries pay it twenty times. | **Still unverified externally.** Confirm the Supabase project's region in its dashboard. If it is not `ap-southeast-1`, that single mismatch outweighs every application-side finding in this document. Moving a Supabase project's region is a migration, not a setting -- plan it rather than toggling it. |
| 2 | **PM calendar serialization CPU.** The capped portfolio month is approximately 620 KB decoded at this synthetic scale. Recursive FastAPI encoding added measurable Python time after the database work. | **Fixed in this pass.** Reuse the existing fast serializer. Response body fields, authorization, query and cap remain the same. Regression and benchmark evidence above. |
| 3 | **Large PM calendar response and client work.** Even after faster serialization, the endpoint still transfers/parses the same full event set (620 KB decoded, ~45 KB compressed at this scale). | **Still present.** The UI uses those events for daily summaries, filtering, search, details and CSV export. Further paging or on-demand details would change data flow; design and test separately rather than dropping fields. |
| 4 | **Legacy bootstrap is expensive.** The compatibility `/api/bootstrap` path still assembles multiple collections for the browser; prior synthetic runs show multi-megabyte decoded payloads and substantial Python work. | **Current portal reads use newer scoped routes**, according to the traced client and existing performance report. Keep legacy contracts intact until all callers are migrated. The updated benchmark keeps legacy routes separate from current portal routes. |
| 5 | **Full washing overview is large.** Full response retains report/day/cycle/productivity detail for compatibility and export-style use. At scale 5, a warmed local run returned about 1.14 MB decoded. | **Compact routes are already present** (`summary=true`, `include_reports=false`, optional `plant_id`); the board uses the summary and a plant tab asks for one plant. The full response remains supported. Continue moving detail reads to scoped endpoints only with caller-by-caller contract coverage. |
| 6 | **Overview has multiple grouped database round trips.** The measured monthly range used 22 queries at 25 synthetic plants, although the database portion was 14 ms p50 locally and query count is not per-plant. | **No N+1 observed in the sampled portal routes.** Queries are grouped/scoped; p50 query count stayed flat for this dataset. PostgreSQL RTT could dominate in production. Combine queries only after a real timing or query-plan finding, preserving role scope and business rules. |
| 7 | **PM calendar and washing/month history can grow with records.** The PM month endpoint caps its entry list and signals truncation; older service paths and exports may read broader record sets. | **Partly bounded and visible.** Calendar cap/truncation and export limits are covered by existing tests/docs. Review actual production volumes before changing retention or adding pagination; never truncate silently. |
| 8 | **Database index state is not knowable from migrations alone.** The repository contains many index statements, but a checked-in migration does not prove it ran in production. | **No index migration added.** Inspect the live catalog and run representative `EXPLAIN (ANALYZE, BUFFERS)` on backed-up staging before proposing an index. Existing guidance and candidate queries are in the November report. |
| 9 | **Connection pool and synchronous ORM.** The app uses synchronous SQLAlchemy sessions with a small QueuePool; each process's maximum connections is pool size plus overflow. Increasing workers or pool size multiplies that budget. | **Pool limits, timeout, idle-aware health checks, connection wait timing and slow-request logging already exist.** Checked-in Render values specify pool size 5 and overflow 0; one Uvicorn process is started by [render_start.sh](../scripts/render_start.sh). Confirm actual Supabase limits and real pool-wait logs before tuning. Do not blanket-convert sync endpoints to async. |
| 10 | **Initial frontend still loads broad shared assets.** [index.html](../frontend/templates/index.html) links portal stylesheets up front; app scripts use `defer`, and hashed static assets are cacheable. | **Scripts do not block HTML parsing.** Stylesheet splitting/bundling may reduce first-visit transfer, but requires preserving global script order and all route styles. Existing work has no measured browser-network evidence to justify a build-system change in this pass. |

## Cross-cutting checks

- **API routes and authorization:** Reviewed the main/router structure and portal, scheduled, issue, photo, requirements, plant, equipment, field/chat, import, calendar, notification, user, BOM and movable-asset areas at the routing and performance-documentation level. Existing server-side role and plant-scope checks remain in place; no permission code changed.
- **Database and migrations:** Reviewed SQLAlchemy pooling and migration index presence. No production connection, schema inspection, index creation, SQL execution or migration was performed. Live schema state is unknown.
- **Files and evidence:** Existing implementation uses compressed/resized image handling, bounded thumbnails, lazy image loading, batched thumbnail URLs and a shared Storage HTTP client. No Storage request or private photo was read.
- **Chat and retention:** Existing assistant documentation states bounded role-scoped operational retrieval, no server-side chat log, and ten-day browser-local history retention. No chat or retention behavior changed.
- **Deployment/startup:** Docker starts one Uvicorn process and health checks `/health/ready`; migrations are not automatically run by the start script. This is repository configuration only, not confirmation of the deployed Render service.
- **Monitoring:** Existing `Server-Timing` and slow-request logs record route-template timing, query count/time, connection creation/checks and pool waits without logging tokens, request bodies or query strings.
- **Caching:** Existing client request sharing and short-lived scoped caches are present. Washing overview cache invalidation is process-local; if deployment adds workers/instances, another process can serve cached summary data until its TTL. Multi-instance coherence is not claimed.

## Changes made in this audit

1. [app/portal/router.py](../app/portal/router.py): PM/washing calendar endpoint now returns through the existing `json_response` helper; request and response contract are unchanged.
2. [tests/test_performance_paths.py](../tests/test_performance_paths.py): assert calendar HTTP status, JSON content type and existing kind/month/truncation/entry shape.
3. [scripts/benchmark_api_latency.py](../scripts/benchmark_api_latency.py): benchmark the current Module Cleaning board's compact summary separately; label the full washing overview as a compatibility route rather than a current board request.
4. [docs/LOAD_TESTING_GUIDE.md](./LOAD_TESTING_GUIDE.md): align endpoint coverage description with the current summary request.

No schema, database records, migrations, permissions, business rules, API fields, Render settings, dependency manifests, paid services or production services were changed.

## Browser pass, 2026-12-17: what the portal actually requests

The audit above measured the API from a test client. This pass measured the **browser**: a real
Chromium against a local server (`tests/e2e_server.py`, isolated SQLite, 18 synthetic plants and
252 issues seeded through the portal's own authenticated API). No production service, database or
credential was touched. Resource timing and the server's own access log were both recorded, so a
request satisfied from a cache can be told apart from one that reached the server.

### First load and each sidebar page

| Page | API requests | Notes |
|---|---:|---|
| First load (Dashboard) | 9 | session, then plants / unit-config / overview-range / equipment-summary x2 in parallel, then generation, notifications summary and sidebar |
| Overview (revisit) | 1 | `/api/portal/overview?version_only=true` — a version check, not a refetch |
| Overview / Info | 4 | status-counts, categories, issues, overview |
| Overview / Health | 0 | served from what Info already loaded |
| Preventive Maintenance | 1 | `pm-plan/tracking?summary=true`, 4.9 KB |
| Module Cleaning | 1 | `washing/overview?summary=true&include_reports=false` |
| Movable Assets / BOM / Requirements | 1 each | |
| Spare Parts | 3 | categories, locations, stock |
| Login access (Settings) | 6 | storage-usage, retention, equipment-responsibilities, photos/plants, users, plant-teams |

**No duplicate request was found.** Nine distinct URLs on first load, ten on a reload; nothing is
fetched twice. The two `/api/issues/equipment-summary` calls differ by `vertical=` (Inverter and
String) and already run in parallel. The apparent second wave in the waterfall is the module
script being fetched before the page it belongs to can ask for its data, plus the browser's
six-connection limit on plain HTTP/1.1 locally; neither applies over HTTP/2 in production.

### The four specific checks

| Check | Measurement | Outcome |
|---|---|---|
| Overview database query count | `portal/overview` 12 queries / 67 ms p50; `overview/range` 20 queries / 70 ms p50, of which 13 ms is database time | **No change made.** Queries are grouped, not per-plant; the time is application-side, and both routes already use the fast serializer. Confirming this against PostgreSQL round trips needs staging. |
| PM calendar response size | 792,974 bytes decoded / 57,774 transferred, 6 queries, 63 ms p50 at benchmark scale 5 | **No change made.** The current portal does not request it on any sidebar page — the PM page reads `pm-plan/tracking?summary=true` (4.9 KB). It is reached only by opening a calendar. Trimming it still needs the API redesign item below. |
| Data refetched on page switch | Revisiting Overview issues one `version_only=true` check; revisiting Health issues nothing | **Nothing to fix.** Unchanged data is not refetched. |
| Service worker re-requesting `?v=` files | First load: 43 asset requests reach the server. Warm reload: **0**. Every asset reports `transferSize` 0 | **Nothing to fix.** `Cache-Control: immutable, max-age=31536000` on a hashed URL already satisfies the worker's background refresh from the browser's HTTP cache, so it never reaches the network. The stale-while-revalidate code was left alone. |

### The one change this pass made: stylesheets that held up the first paint

All 22 portal stylesheets were render-blocking, 132,183 bytes gzipped over 23 requests. Testing
every rule of every sheet against the live DOM on each page showed twelve whose rules match
nothing on the Dashboard — the page every signed-in user lands on.

Those twelve now load with `media="print"` and return to `all` on load: still requested on the
same visit, still in the same cascade position, but no longer blocking the first paint.
`site-issues.css` and `plant-details.css` stay blocking because each styles one control that *is*
on the Dashboard (`.ep-issues__button`, `.ep-badge-live`); `login.css` stays blocking because it
paints the sign-in panel.

| Cold first visit | Before | After |
|---|---:|---:|
| First contentful paint, Regular 3G (median of 4) | 2,346 ms | **1,670 ms** |
| Last blocking stylesheet byte, Regular 3G | 2,295 ms | n/a (no longer blocking) |
| First contentful paint, local link (median of 5) | 232 ms | 228 ms |
| Stylesheet requests | 23 | 23 |
| Stylesheet bytes transferred | 132,183 | 132,183 |
| Total first-visit bytes | 394,535 | 394,537 |

The gain is 676 ms (-29%) on a throttled link and nothing measurable on a fast one, which is what
a render-blocking change should look like: it costs bandwidth-bound first visits, not warm or
fast ones. Repeat visits were already free (0 bytes, 0 server requests) and still are. Verified by
re-running the rule-matching probe on all twelve pages: **0 differences** in applied rules before
and after, and every sheet ends on `media=all`. Held by
`test_only_the_first_screens_stylesheets_hold_up_the_first_paint`.

### Measured but deliberately not changed

* `assets/css/photo-gallery.css` (2,224 bytes gzipped) is fetched on every first visit and its
  rules match nothing on any page: the Photo Gallery is retired on purpose and
  `test_portal_frontend.py` asserts its script is absent. It is now at least non-blocking.
* `assets/css/security.css` and `pm-overview.css` also matched no rule on any probed page, but
  both belong to pages a different role or a deeper route reaches; they were deferred, not removed.
* Page JavaScript is already lazy: 18 scripts on first load, each further page pulling only its
  own module.

## Deferred work and production verification

1. Verify the actual Render plan/region and Supabase region, session-pooler URL, connection quota and applied migrations. Resolve the discrepancy with checked-in `render.yaml` before using its values operationally.
2. On isolated staging, collect `Solar91Perf.report()` and server startup/slow-request logs for representative user flows. Measure p50/p95/p99, response bytes, DB RTT, pool wait, CPU/memory, error rate and first usable browser render.
3. Run the guarded Locust workflow only against synthetic staging, escalating gradually through 1/25/50/100 users and stopping on overload or data-integrity failures; see [LOAD_TESTING_GUIDE.md](./LOAD_TESTING_GUIDE.md). It was not run for this audit.
4. Compare PostgreSQL query plans and live index catalog on staging before any index migration. No production `EXPLAIN ANALYZE`, SQL or migration was run.
5. Consider PM calendar paging/on-demand details and a staged migration away from legacy bootstrap only after designing a backward-compatible API and validating search, filters, exports, permissions and daily calendar summaries.

The approximately 100 concurrent-user target, the Supabase project region and the resulting per-query latency, production response-time targets and live-service availability remain **unverified**. The Render plan is confirmed paid (Starter) as of 2026-12-17; note that Starter is 0.5 CPU, so the application-side times in this document, measured on a developer workstation, are optimistic.
