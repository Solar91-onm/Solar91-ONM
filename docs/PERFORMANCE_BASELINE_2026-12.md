# Performance baseline — December 2026

Target: **20–50 people using the portal at once** on Render Starter (0.5 vCPU, 512 MB, one
instance, one uvicorn worker). The plan is not changing.

## What these numbers are, and are not

Every figure below was produced by a named command against an **isolated synthetic SQLite
fixture** on one developer workstation. None of it is a Render or Supabase measurement.

That distinction decides how to read the whole document. `docs/SCALABILITY_AUDIT.md` records
Render logs showing **265–315 ms per SQL statement** against Supabase (one `/api/issues/pulse`
request logged `db_ms=1062` across 4 queries, plus `health_check_ms=212`). A local SQLite read
costs microseconds. So:

> Locally the binding constraint is **CPU**. In production it is **network round trips to the
> database**. A local run cannot see the production wall at all, and no capacity claim here is a
> production capacity claim.

Where a change helps CPU, this workstation can measure it. Where a change removes a round trip,
only Render can.

## Fixture

`python scripts/generate_scale_fixture.py --scale 10` — 50 plants, 10,000 issues, 7,500 PM tasks,
5,000 washing tables, 5,000 washing history rows, 4,000 washing reports, 500 handovers, 1,500
handover items (33,550 records), plus 4,500 daily washing reports from `--daily-washing`.

## 1. Read-endpoint latency

`python scripts/benchmark_api_latency.py --scale 10 --runs 10 --daily-washing`

Warmed FastAPI TestClient, one process, no concurrency. `app` is server time less measured SQL.

| Endpoint | wall p50 | wall p95 | app p95 | db p95 | queries | payload p50 |
|---|---:|---:|---:|---:|---:|---:|
| `overview_range_month` | 390.4 | 467.7 | 402 | 64 | 20 | 118,507 |
| `portal_overview` | 386.8 | 462.4 | 398 | 74 | 12 | 119,127 |
| `washing_board_summary` | 301.6 | 379.4 | 369 | 12 | 4 | 158,515 |
| `calendar_pm` | 142.7 | 220.9 | 200 | 18 | 6 | 1,734,073 |
| `calendar_washing` | 89.2 | 90.2 | 80 | 8 | 4 | 769,679 |
| `issues_health_page` | 62.5 | 64.0 | 21 | 43 | 3 | 168,942 |
| `plant_details` | 51.9 | 54.1 | 24 | 29 | 15 | 5,007 |
| `overview_trend_30d` | 48.3 | 49.6 | 23 | 25 | 8 | 1,069 |
| `issues_plant_tab` | 27.5 | 30.0 | 21 | 7 | 3 | 168,951 |
| `portal_activity` | 23.3 | 24.2 | 11 | 13 | 5 | 6,530 |
| `washing_plant_tab` | 22.9 | 24.0 | 16 | 6 | 4 | 16,409 |
| `portal_plants` | 11.2 | 13.1 | 10 | 1 | 2 | 29,812 |
| `bom_list` | 9.8 | 11.2 | 8 | 2 | 7 | 86 |
| `movable_assets` | 8.7 | 10.2 | 7 | 1 | 5 | 45 |
| `auth_session` | 4.0 | 5.0 | 3 | 0 | 1 | 713 |

**`app` exceeds `db` on every endpoint** — 402 vs 64, 398 vs 74, 369 vs 12. Locally this is a CPU
profile, not a database profile.

## 2. Where that CPU goes

`python scripts/profile_read_endpoints.py --scale 10 --runs 10`

cProfile inflates absolute times, so read the shares. Buckets never double-count: SQLAlchemy's
`_execute_context` calls `do_execute`, and counting both reported 104% of wall before that was
fixed; gzip is a C method filed under `~`, so matching a module path alone silently reported 0%.

| Endpoint | SQL | `jsonable_encoder` | `json.dumps` | gzip | pydantic | unattributed |
|---|---:|---:|---:|---:|---:|---:|
| `overview_range_month` | 19.5% | **0.0%** | 0.4% | 0.2% | 0.0% | ~80% |
| `portal_overview` | 18.1% | **0.0%** | 0.3% | 0.3% | 0.0% | ~81% |
| `washing_board_summary` | 3.5% | **0.0%** | 0.6% | 0.4% | 0.0% | ~95% |
| `calendar_pm` | 8.0% | **0.0%** | 5.8% | 6.9% | 0.0% | ~79% |
| `issues_health_page` | 53.0% | **0.0%** | 1.3% | 2.4% | 0.0% | ~43% |

### `jsonable_encoder` costs nothing, on any of them

Not an oversight — two existing designs already avoid it:

* `app/core/fastjson.py` (`json_response`) replaces it with `json.dumps` plus a date/UUID/Decimal
  hook, and is used at 15 call sites across `operations`, `photos`, `pmplan`, `portal` and
  `scheduled`. Four of the five endpoints above go through it. It was measured at 1.5 s → 0.13 s
  for ~15,000 PM work orders.
* `issues_health_page` returns Pydantic models, which FastAPI serializes through pydantic.

**This contradicts the premise that swapping in orjson is the largest available win.** The two
costs orjson replaces total ≤6% of wall on the worst endpoint and ~1% elsewhere. Phase 1a is
measured against this table, not asserted.

### What the unattributed 79–95% actually is

`python` cProfile `tottime` ranking, `portal_overview` and `washing_board_summary`, 8 runs:

| Cost | Evidence | Reading |
|---|---|---|
| `washing_cycles.py:838 _build_overview` | 1.514 s / 8 runs = **189 ms per request** (overview); 1.789 s / 8 = **224 ms** (washing board) | The single hottest function in the portal |
| `uuid.UUID.__init__` | **36,016 calls per 8 requests** (~4,500 per request), plus 32,040 `__hash__` | UUIDs rebuilt and rehashed per row |
| `washing_cycles.py:2288 _code_number` | **54,000 calls per 8 requests** (~6,750 per request), each a `re.search` | A regex per table code, repeatedly |
| `json.decoder.decode` | 19,208 calls per 8 requests | JSON columns decoded per row |

These are concrete and local to one module. They are where the CPU is.

## 3. Requests per Dashboard open

Traced through `assets/js/overview.js :: init()` and the shell:

| # | Request | Fired by |
|---|---|---|
| 1 | `/api/auth/session` | `app.js` |
| 2 | `/api/portal/plants` | `portal-api.js` |
| 3 | `/api/portal/overview` (or `/range`) | `loadPortfolio` |
| 4 | `/api/pm-plan/unit-config` | `loadInverters` |
| 5 | `/api/issues/equipment-summary?vertical=Inverter` | `loadInverters` |
| 6 | **`/api/pm-plan/unit-config`** (again) | `loadStrings` |
| 7 | `/api/issues/equipment-summary?vertical=String` | `loadStrings` |
| 8 | `/api/portal/generation` | `loadGeneration` |

**Eight call sites, seven network requests.** Requests 4 and 6 are the same URL fired
concurrently, and `portal-api.js` dedupes only the plants call (`plantsPromise`) -- but the fetch
layer underneath it already coalesces them. `frontend/static/js/auth-gate.js :: S91_INFLIGHT` keys
in-flight GETs by URL and shares the response *text*, so the second `unit-config` call joins the
first round trip instead of making its own.

> **Correction.** An earlier draft of this section called this eight network requests and proposed
> adding a coalescer. That was a code-level count of call sites, not a measurement of the wire. The
> coalescer was written, found redundant against `S91_INFLIGHT`, and reverted. The number that
> reaches the server per Dashboard open is **seven**, and nothing here needs fixing.

With `api_max_active=20`, three simultaneous Dashboard opens still come close to filling every
slot.

## 4. Concurrency limits as configured

| Setting | Value | Source |
|---|---:|---|
| `api_max_active` | 20 | `app/core/config.py:83` |
| `api_max_queue` | 200 | `:87` |
| `api_queue_seconds` | 10.0 | `:88` |
| `db_pool_size` | 5 | `:114` |
| `db_max_overflow` | 0 | `:115` |

**The pool is 4× tighter than the request limit**: 20 admitted requests contend for 5 connections.
Phase 4's rule — never raise `api_max_active` without `DB_POOL_SIZE` — follows from this, and the
pool is already the binding limit.

There is a third limit, tighter than both, and it is easy to miss (**code inspection, not
measurement**). `_size_request_threadpool` in `app/main.py:207-233` caps AnyIO's worker threads at
`db_pool_size + db_max_overflow + 2` = **7**. Almost every endpoint here is a plain `def`, so
Starlette runs it in that pool. The real ladder for a CPU-bound read is therefore:

| Gate | Capacity | Effect when full |
|---|---:|---|
| `TrafficGuard` admission | 20 active (16 of them reads) | queue up to 10 s, then 503 + `X-Solar91-Overload` |
| AnyIO worker threads | **7** | an admitted request waits here, holding its slot |
| DB connections | 5 | `pool_wait_ms` climbs; 8 s then failure |

Reads are additionally capped at `max_active - max(1, max_active // 5)` = **16**, so four slots are
always kept for writes (`app/core/traffic.py:52`). Whether 7 threads or 5 connections binds first
depends on how much of a request is CPU and how much is SQL — which is what section 2 measured, and
locally it is overwhelmingly CPU. The ramp below is what settles it.

## 5. First-load payload

Measured from `frontend/templates/index.html`, excluding the `<noscript>` fallback block
(lines 83–96), which re-links 12 deferred stylesheets and applies only when JavaScript is off.

| Group | Files | Bytes | |
|---|---:|---:|---|
| Eager JS | 8 | 242,753 | 237 KB |
| Render-blocking CSS | 10 | 274,912 | 268 KB |
| **Critical path** | **18** | **517,665** | **506 KB** uncompressed |
| Deferred CSS (`media="print"`) | 12 | 319,526 | 312 KB |

Largest eager items: `overview.js` 113,832 · `components.css` 108,191 · `navigation.js` 66,507 ·
`site-issues.css` 48,921 · `dashboard-refresh.css` 23,707 · `data-adapter.js` 23,306 ·
`mobile-density.css` 23,435.

`overview.js` is the Dashboard and loads for everyone, including a Site Engineer who lands
elsewhere.

### Two third-party origins sit on the first-load path

Not counted in the table above, because they are not our bytes — but on a 400 ms link they cost
more than their size (**code inspection**):

| Line | Origin | Blocking? |
|---|---|---|
| `index.html:41` | `fonts.googleapis.com` stylesheet for Inter + JetBrains Mono | **render-blocking**, and it then pulls font files from `fonts.gstatic.com` |
| `index.html:605` | `cdn.jsdelivr.net` for `@supabase/supabase-js@2` | `defer`, but sign-in waits for it |

Each is a fresh DNS lookup, TCP handshake and TLS handshake before the first byte. The fonts link
costs at least two sequential round trips (CSS, then the font files it names) with text invisible or
unstyled meanwhile. Self-hosting the two Latin subsets under `/assets/` — Phase 2b — removes a
render-blocking third-party origin as well as the bytes.

## 6. Not yet measured

| Item | Why |
|---|---|
| Worker RSS at rest and under load | Pending |
| Concurrency ramp 5→50 | Pending; see the harness note below |
| Cold/warm 4G transfer and time-to-interactive | Needs a browser against a running instance |

### The Locust harness cannot be pointed at a local instance

`loadtests/safety.py:74-84` requires `scheme == "https"` and `port in (None, 443)`, so
`http://127.0.0.1:8000` is refused by construction, before any token check. The brief says to run
it locally; the constraints say its guards stay. **The guards stay.** Local concurrency is
measured with a separate loopback-only driver instead, and `loadtests/` is left untouched — so
the staging harness keeps refusing to start without explicit staging confirmation.

## 7. A bug this measurement found

`GET /api/scheduled/washing/overview` returned **500** at 10× scale: `KeyError` at
`washing_cycles.py:1842`. `_cycle_ledger` holds cycles `1..MONTHLY_CYCLE_TARGET` (3), while
`_closed_incomplete` iterated to `max(cycle_no)` read from the stored rows.
`washing_daily_reports.cycle_no` carries **no CHECK constraint** in the model or in any migration,
so one row with `cycle_no >= 4` — from an import or a hand fix — takes out that plant's entire
washing overview.

Fixed by clamping to the ledger's own domain. Behaviour is identical for every reachable value
(`highest` 0–4); only `>= 5` differs, and there the old code raised. Covered by
`tests/test_washing_cycles.py :: test_a_stored_cycle_number_past_the_monthly_target_does_not_break_the_overview`.
The fixture also generated `cycle_no` values the writer cannot produce, and now caps at the real
range. A CHECK constraint on the column is the stronger fix and is left as a migration for a
person to apply.

## 8. A second defect, in the fixture itself

`scripts/generate_scale_fixture.py` built its tables with `Base.metadata.create_all` after importing
only `app.core.models`. One mapped table lives outside that module — `pm_tracking_activities`, in
`app/pmplan/tracking.py:91` — so every fixture written by that script was missing it, and
`GET /api/portal/overview` failed against the fixture with
`sqlite3.OperationalError: no such table: pm_tracking_activities`.

This did not affect the numbers in section 1: `scripts/benchmark_api_latency.py` imports
`app.main` and then calls `create_all` itself, so its in-process database has every table. It did
make the standalone fixture unusable for anything driving a real server, which is what sections 6
needs. Fixed by importing `app.pmplan.tracking` in the generator.

`seed_daily_washing` also moved from the benchmark into the generator, so one command produces the
dataset that both the per-endpoint table and the concurrency ramp run against:

```
python scripts/generate_scale_fixture.py --scale 10 --daily-washing
```

50 plants · 10,000 issues · 7,500 PM tasks · 5,000 washing tables · 4,000 + 4,500 washing reports
= 38,050 records.

---

# Part II — after the changes

Everything below was measured on the same fixture, the same machine and the same commands as
Part I. Where a number did not move, it says so.

## 9. orjson, isolated

The endpoint benchmark cannot answer the orjson question on its own: the same working tree also
grew `overview_version` from 7 subqueries to 13, so a before/after of whole endpoints measures two
changes at once. This measures the serializer alone, on the real payload objects the real endpoints
hand `app/core/fastjson.py :: json_response`, with the real `_default` hook.

Command:

```
python <scratch>/orjson_ab.py
```

| Payload | Bytes | `json.dumps` p50 | `orjson.dumps` p50 | Saved | Share of serialize |
|---|---:|---:|---:|---:|---:|
| `calendar_pm` | 1,710,073 | 20.25 ms | 4.27 ms | **15.99 ms** | 78.9% |
| `calendar_washing` | 763,079 | 10.86 ms | 1.72 ms | 9.14 ms | 84.2% |
| `washing_board_summary` | 158,350 | 2.37 ms | 0.24 ms | 2.14 ms | 90.0% |
| `portal_overview` | 118,718 | 1.70 ms | 0.21 ms | 1.49 ms | 87.5% |
| `overview_range_month` | 118,098 | 1.70 ms | 0.21 ms | 1.49 ms | 87.6% |
| `portal_plants` | 29,512 | 0.29 ms | 0.04 ms | 0.25 ms | 87.9% |

Every pair was asserted equal after a round trip through `json.loads` before being timed.

**Verdict: kept.** It is a clear win in the one place it is used, but keep the size of that win in
proportion — 16 ms off a 139 ms `calendar_pm`, and 1.5 ms off a 434 ms `portal_overview`. It is
not the fix for the slow endpoints; serialization was never where their time went (section 2).

Memory cost, measured with `psutil` around the import: **1,816 KiB**. Against 512 MB, and against
16 ms of CPU per PM-calendar request, that is worth paying.

It also removed a latent correctness bug — see section 7.

`default_response_class=ORJSONResponse` was **not** set. Section 2 measured `jsonable_encoder` at
0.0 ms on all five heavy endpoints, because they bypass FastAPI serialization through
`json_response` entirely. Setting it would change nothing those endpoints do and would put a new
response class under every route that currently relies on the default. No measurement supported it.

## 10. `_code_number`, memoised

Section 2 put `washing_cycles.py :: _code_number` at ~6,750 calls per request, each a fresh
`re.search` over a string from a small fixed vocabulary: a plant has a few hundred table codes and
every report cites them again. It is now memoised on the normalised text, bounded at 8,192 entries.

The cache in front of the washing overview makes two very different numbers, and both are real: a
warm read is served from it, and every write drops it. Measured separately, with
`invalidate_overview_cache()` called before each cold sample.

Command:

```
python <scratch>/wash_bench.py
```

| Endpoint | Before | After | Change |
|---|---:|---:|---:|
| `washing_board_summary`, cold | 310.2 ms | **247.4 / 249.0 / 249.9 ms** | **−19.6%** |
| `portal_overview`, cold | 417.2 ms | **348.2 / 361.1 / 370.6 ms** | **−13.6%** |
| `washing_board_summary`, warm | 10.9 ms | 11.4 ms | no change (cache hit; not this path) |
| `calendar_pm`, cold | 137.3 ms | 139.3 / 144.8 / 141.4 ms | no change |

Three independent runs after the change, to show the cold numbers are not noise.

The warm/cold spread is the more important finding here: **a warm washing board is 11 ms and a cold
one is 250 ms**, a factor of 23. Every write drops that cache, so under a load mix with writes in
it the board costs the cold number, not the warm one.

## 11. The conditional-read token

`overview_version` is the entire cost of a 304. It grew from 7 subqueries to 13 so that a *delete*
moves the token — `MAX(updated_at)` alone does not notice a removed row.

Command:

```
python <scratch>/version_cost.py ; python <scratch>/version_cost_base.py
```

| | p50 | max |
|---|---:|---:|
| Before, 7 subqueries (`594186b` worktree) | 48.4 ms | 56.1 ms |
| After, 13 subqueries | **62.8 ms** | 76.4 ms |
| `overview_scope` (people + ids + version) | 71.2 ms | 76.4 ms |
| Full `portfolio` payload, scope reused | 80.2 ms | 608.6 ms (first call) |

So correctness cost **+14.4 ms (+30%)** on the token, and the token buys a 304 at 63 ms where the
200 it replaces is 348–434 ms — about **6×**. Kept.

Honest limit: these are SQLite plan costs. A 63 ms change token is not "cheap" in the sense the
brief asked for, and the query plans that produce it will not be the plans PostgreSQL chooses.
Section 6 still applies.

## 12. The concurrency ramp, pinned to one CPU

Closed-loop ramp against a local uvicorn worker, loopback only, synthetic fixture only. The server
process is pinned to logical CPU 0 and the driver is pushed onto the other eleven, so the load
generator and the thing it measures do not share a core. Each virtual user walks a realistic mix:
Dashboard open (8 concurrent GETs) → 3 s → issues page → 2 s → washing board → 2 s → PM calendar
→ 2 s → plant tab (2 GETs) → 3 s. Arrivals are staggered so users do not burst in lockstep.
A request past 20 s counts as a failure, because a person would treat it as one.

Command:

```
python scripts/loadtest_loopback.py \
  --db <temp>/solar91-scale-10x-ee3690ed.sqlite3 \
  --stages 5,10,20,30,50 --seconds 60 --pin-cpu 0 --json <scratch>/ramp_pinned.json
```

| VUs | rps | Error rate | p95 | `X-Solar91-Overload` | RSS peak | Transport errors |
|---:|---:|---:|---:|---:|---:|---|
| 5 | 0.8 | **38.2%** | 2,471.7 ms | 0 | 166.4 MB | 26 ReadTimeout |
| 10 | 1.1 | 100% | — | 0 | 164.8 MB | 105 ReadTimeout |
| 20 | 9.6 | 100% | — | 0 | 164.7 MB | 659 ConnectError, 76 ReadTimeout |
| 30 | 16.6 | 100% | — | 0 | 164.9 MB | 1,275 ConnectError |
| 50 | 27.6 | 100% | — | 0 | 164.9 MB | 2,122 ConnectError |

RSS at rest 134.3 MB, peak 166.4 MB across the whole ramp. **Memory is not the constraint** and
nothing here comes near 512 MB.

### Two findings, and they matter more than the numbers

**1. `X-Solar91-Overload` is zero at every stage.** The admission guard never shed a single
request. Past 10 VUs the failures are `ConnectError`: the TCP accept queue filled because the
single worker's event loop was never scheduled long enough to accept. Requests died *before any
Python middleware saw them*, so `api_max_active`, the 200-deep queue and the 10 s queue timeout
were all bypassed. **A request-admission guard cannot protect a worker whose event loop is
starved.** This is the single most important thing the ramp found, and no amount of re-tuning
`api_max_active` addresses it — tuning a limit that is never reached changes nothing.

**2. The wall arrives below 5 concurrent users on one core, with this fixture.** At 5 VUs, p95 is
already 2.5 s and 38% of requests exceed 20 s. A Dashboard open is 7 concurrent reads whose
server-side cost is measured in section 1 at ~400 ms each for `portal_overview` alone; five people
opening the Dashboard is ~28 simultaneous reads against one core.

### What this measurement is not

Pinning to one Windows logical CPU is a **harsher** model than Render's 0.5 vCPU in one respect
and a **softer** one in another, and neither correction is estimated here:

* Render's 0.5 vCPU is a scheduler share of a modern server core, which bursts; an exclusively
  pinned consumer core does not burst but also is not throttled.
* The fixture is **10× the current portfolio** (50 plants, 10,000 issues). Section 1's per-endpoint
  costs scale with it, so the per-request CPU here is far above today's.
* SQLite in-process, not PostgreSQL over a network. Query plans and the cost of a round trip both
  differ, in both directions.

So this names the *resource* that gives out and the *mechanism* by which it gives out. It does not
license a production user count. See section 15 for what would.

## 13. Naming the wall: the event loop, not any configured limit

Section 12 left a contradiction. The guard reported `X-Solar91-Overload: 0` at every stage while
100% of requests failed. Either the guard was working perfectly (its queue always drained inside
10 s) or it was never running at all. Those two look identical from outside, so this asks directly.

The probe fires N concurrent reads at one endpoint and, **while they are in flight**, polls
`/health` once a second. `/health` touches no database, and `TrafficGuard.__call__` returns early
for any path that does not start with `/api/`. So `/health` answers from the event loop and nothing
else. If it stays fast, the loop is healthy and the stall is behind it in the worker threads. If it
hangs, the loop itself is blocked.

Command:

```
python <scratch>/guard_probe.py
```

| Load | Completed | `X-Solar91-Overload` | `/health` during load |
|---|---:|---:|---|
| 120 concurrent `/api/portal/plants` | 36 of 120 | **0** | **8 × ReadTimeout at 10 s** |
| 120 concurrent `/api/portal/overview` | 0 of 120 | **0** | **8 × ReadTimeout at 10 s** |

`/api/portal/plants` costs **10.85 ms** per section 1. One hundred and twenty of them is about
1.3 s of work. It took 40 s and finished 36.

### The finding

**The single uvicorn worker's event loop stops being scheduled under load.** Everything else
follows from it:

1. **The admission guard cannot run, so it never sheds.** `api_max_active`, the 200-deep queue and
   the 10 s queue timeout are all implemented in ASGI middleware, which is *on the event loop*. A
   starved loop cannot answer 503. This is why `X-Solar91-Overload` is zero at every stage of every
   run in this document. **Re-tuning `api_max_active` cannot fix a limit that is never reached** —
   see the measurement below.
2. **Requests die in the TCP accept queue.** The `ConnectError` flood at 20+ VUs in section 12 is
   the accept backlog overflowing because the loop never gets to `accept()`.
3. **`/health` does not answer.** Render polls that path. Under the load this document describes,
   **the platform health check would fail and the instance could be restarted** — turning a slow
   portal into a restarting one. This is the most serious consequence and it is not a performance
   problem; it is an availability problem.

### Re-tuning the limit does not fix it

Phase 4 asked for `api_max_active` to be re-tuned against measurement. It was, and the measurement
says tuning is not the answer.

```
API_MAX_ACTIVE=7 python scripts/loadtest_loopback.py --db <temp>/...10x... \
  --stages 10 --seconds 45 --request-timeout 25
```

| `api_max_active` | Error rate | p95 | rps | `X-Solar91-Overload` |
|---:|---:|---:|---:|---:|
| 20 (current) | 42.6% | 1,596 ms | 1.5 | 0 |
| 7 (= threadpool size) | **31.4%** | **1,454 ms** | **1.7** | **0** |

Better, and still broken: zero shedding either way. **`api_max_active` was left at 20.** Lowering
it is an improvement that treats a symptom, and changing a production admission limit on the
strength of one local SQLite run is not justified. What the number should be is a question for a
measurement taken after the loop-starvation cause is fixed, because that fix will change it.

### More worker threads make it worse

```
DB_POOL_SIZE=1 python <scratch>/guard_probe.py     # threadpool = pool + overflow + 2 = 3
```

| Worker threads | Completed of 120 | `/health` during load |
|---:|---:|---|
| 7 (`DB_POOL_SIZE=5`, current) | 23 | 8 × ReadTimeout |
| 3 (`DB_POOL_SIZE=1`) | **68** | 8 × ReadTimeout |

Cutting the threadpool from 7 to 3 roughly **tripled** completions. That is the signature of GIL
contention: the endpoints are plain `def`, so Starlette runs them in AnyIO's threadpool, every one
of them is CPU-bound pure Python, and they hold the GIL in a convoy that the event-loop thread must
compete with. Adding threads adds contenders, not throughput.

> **Honest limit on these two rows:** a `pytest` run was using the machine during them, so the
> absolute counts are not clean. The *direction* is, and it matches the uncontended runs in the
> table above (36 and 42 of 120 at 7 threads). The `/health` timeouts were first observed in a
> clean run with nothing else on the machine.

### What this does not say

It does not say the fix. Plausible causes, in the order a next session should test them, none of
them measured here:

* **GIL convoy from CPU-bound endpoint threads** — best supported by the evidence above. The fix
  is less Python per request (sections 9–11 are a start and are nowhere near enough), not more
  threads and not a bigger pool.
* **Synchronous gzip on the loop, outside the guard's accounting.** `TextGZipMiddleware`
  compresses in the ASGI chain. The PM calendar is 1.7 MB; gzip level 6 of that is tens of
  milliseconds of loop block per request. Worse, it sits *outside* `TrafficGuard`:

  ```
  APP_ENV=production python -c "import app.main as m; print([x.cls.__name__ for x in m.app.user_middleware])"
  → [BaseHTTPMiddleware ×4, TextGZipMiddleware, CORSMiddleware, TrafficGuard, HTTPSRedirectMiddleware]
  ```

  Starlette's `user_middleware` lists outermost first, so a request's admission slot is
  **released before its response is compressed**. The guard therefore undercounts the work
  actually in flight, by exactly the most expensive part of the largest responses. Section 9
  measured serialization per payload but **not** the gzip step — that gap is real.
* **SQLite in-process on the same core**, which PostgreSQL over a socket would not reproduce.

Whether this reproduces on Render against PostgreSQL is **unmeasured and must not be assumed
either way**. What is measured is that it reproduces locally, on the code as deployed, and that
the mechanism — middleware-based admission control on a starved loop — is not SQLite-specific.

## 14. What changed, what was reverted, what was never done

### Changed, with the measurement that justified it

| Change | Justified by | Effect |
|---|---|---|
| `orjson` in `fastjson._dump` | §9 | 0.25–16 ms off serialization; +1.8 MB RSS; fixed the NaN bug (§7) |
| `_code_number` memoised | §2 call count, §10 | cold washing board −19.6%, cold overview −13.6% |
| ETag/304 on three overview reads | §11 | 304 at 63 ms replaces a 348–434 ms 200 |
| `overview_version` 7 → 13 subqueries | §11 | +14.4 ms, buys delete detection a `MAX(updated_at)` misses |
| `overview.js` out of the shell | §5 | eager JS 242,753 → 177,241 B |
| Self-hosted fonts | §5 | removed two third-party origins from the critical path |
| Precompressed assets + esbuild stage | §5 | critical path 145,307 → 78,972 B on the wire (−45.7%) |
| Navigation preload in the service worker | §5 | — (not separately measured) |

### Tried and reverted, because it did not help

* **In-flight GET coalescing in `assets/js/portal-api.js`.** Written, tested (6 passing tests),
  then found redundant: `frontend/static/js/auth-gate.js :: S91_INFLIGHT` already coalesces at the
  fetch layer, and more safely — it shares the response *text*, so each caller parses its own copy
  and one module's data can never mutate another's. Reverted, tests deleted, §3 corrected.
* **`api_max_active` 20 → 7.** Measurably better (§13) and deliberately **not kept**: it treats a
  symptom of loop starvation, and the right value is unanswerable until that is fixed.

### Asked for and deliberately not done, with the reason

* **`default_response_class=ORJSONResponse`** — §2 measured `jsonable_encoder` at 0.0 ms on all
  five heavy endpoints, because they bypass FastAPI serialization entirely. No measurement
  supported it; it would only put a new response class under every route relying on the default.
* **Service-worker stale-while-revalidate, poller visibility/backoff/jitter, GET coalescing** —
  already implemented before this work started. Reported as already-present rather than claimed
  as new. Only navigation preload was genuinely missing.
* **A consolidated Dashboard endpoint (3a)** and **the N+1 hunt with `EXPLAIN ANALYZE` (3d)** —
  not done. §13 changes the priority: consolidating seven reads into one helps a loop that is
  starved by CPU per request, but it is a large change to transaction scope and cache seeding, and
  it should be designed against the loop-starvation fix rather than ahead of it. §2 also shows the
  query counts are modest (3–23) — the cost is per-row Python, not round trips, so an N+1 hunt was
  the wrong tool for this codebase. No index migration was written, as instructed.

### Never verified, and what it would take

| Claim | Status | To verify |
|---|---|---|
| The Docker asset stage builds | **Build-stage commands run verbatim in a clean tree; `npm ci` and `build_assets.mjs` both succeed and write the two paths the Dockerfile copies.** The image itself has never been built — Docker is not installed here. | One `docker build .` |
| No Node in the runtime image | Read, not measured | `docker run … which node` |
| RSS on Linux | Measured on **Windows** (134–166 MB) | Same measurement in the deployed container |
| Cold/warm first load on 4G | **Not run.** `scripts/measure_first_load.py` is written and untested | Run it; it is a long-task approximation, not Lighthouse |
| Any behaviour against PostgreSQL/Supabase | Not measured at all | A staging instance |
| Any production concurrency number | Not measured | See §15 |

## 15. What would license a production user count

Nothing in this document does. To get one:

1. Fix the loop starvation in §13 and re-run §12's ramp. Until the guard can shed, the ramp
   measures a stall, not a capacity.
2. Re-run against **PostgreSQL**, not SQLite, at the **real portfolio size**, not 10×.
3. Re-run on **Render**, against a non-production instance, with the `loadtests/` guards intact.
   Those guards require `https`, port 443 and `SOLAR91_LOADTEST_ENV=staging`, so by construction
   they cannot be pointed at localhost or at production. They were not modified.
4. Confirm `/health` answers throughout, because the platform health check depends on it.

---

> **At 5 concurrent users on one CPU with the 10× fixture, the portal serves a realistic mix at a
> p95 of 2.5 s with 38% of requests exceeding 20 s, measured by
> `python scripts/loadtest_loopback.py --stages 5,10,20,30,50 --seconds 60 --pin-cpu 0`.
> Past 5, the event loop gives out first — not CPU headroom, not the 512 MB (peak RSS 166 MB),
> not the DB pool, not `api_max_active`, and not the 10 s queue timeout. The single worker's loop
> stops being scheduled, which is why `X-Solar91-Overload` is zero at every stage and `/health`
> itself times out under load.**

The brief asked for a commitment to 20–30 concurrent users and said to give the real N if it were
24. The real N, on this measurement, is **5** — and the honest qualifier is that this is one
logical CPU, SQLite in-process, and a fixture ten times the current portfolio, so the production
number is unknown and is not 5 by implication. It is also not 20. §15 is what it would take to
know, and no number should be quoted to anyone until that is done.
