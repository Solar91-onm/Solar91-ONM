# Supabase changes for this release

Everything you need to do on the Supabase side, in order. Nothing here touches
authentication, Clerk, `users`, roles or `role_permissions` — the sign-in and
access panel are unchanged by this release.

---

## 1. Run the migrations, in order

| Order | File | What it does |
|---|---|---|
| 1 | `database/migrations/032_remove_equipment_register.sql` | Removes the equipment register and moves Assignee scope to plants |
| 2 | `database/migrations/033_work_categories.sql` | Creates the (empty) `work_categories` table your new list goes into |
| 3 | `database/migrations/034_asset_warranty.sql` | Created `asset_warranty`. **The Asset & Warranty page has since been removed from the portal**, so nothing reads or writes this table any more. It is left in place with its rows; skip this migration on a database that does not already have it. |
| 4 | `database/migrations/035_issue_equipment_details.sql` | Adds `serial_no`, `supplier_maker` and `unit_count` to `issues` |
| 5 | `database/migrations/036_user_plant_assignments_plant_index.sql` | Adds an index on `user_plant_assignments(plant_id)` for the portal plant list and Overview (additive, no data change) |

Paste each into **Supabase → SQL Editor** and run it. All are safe to re-run.

**035 must be run before (or together with) the deploy that carries it.** The
Raise Issue form and the Site Issues upload both write those three columns, so
the portal's issue pages fail against a database that does not have them yet.
Nothing is dropped and no existing ticket is changed: all three are nullable and
nothing is back-filled.

Before you do:

- [ ] Take a backup (**Database → Backups**), or run it on staging first.
- [ ] Read step 3 below — some Assignees may need their plants set afterwards.

What it does, in the order it does it:

| Step | Action |
|---|---|
| 1 | Copies everything it will drop into a new `archive_032` schema (RLS on, `anon`/`authenticated` revoked) |
| 2 | **Migrates Assignee scope from equipment types to plants** — the only step that changes access |
| 3 | Drops `equipment`, `equipment_documents`, `user_equipment_assignments`, `user_equipment_type_assignments` |
| 4 | Drops `issues.equipment_id`, `issues.equipment_ref`, `issues.maker`, `om_tasks.equipment_ref`, and strips `supplier` / `serial_number` / `units` out of `issues.legacy_payload` |

It ends by printing any Assignee left without a plant.

---

## 2. Your new equipment list goes in `work_categories`

Migration 033 creates the table your clean list belongs in. It ships **empty** —
the old hard-coded list of 32 categories was removed with the register, because
it was the same incomplete, inconsistent list.

One row per category, holding exactly what you described:

| Column | Holds |
|---|---|
| `name` | the category, e.g. `Inverter` |
| `code` | **your own ID** for it, e.g. `INV` |
| `sub_problems` | **the sub-problems** for it, as a JSON array: `["Fan failure","IGBT fault"]` |
| `default_units` | **how many** a plant typically has |
| `area` | `Plant side` or `GSS side`, for the 30-day PM cycle |
| `sort_order` | the order it appears in every dropdown |
| `active` | uncheck instead of deleting, to keep old tickets readable |

**Two ways to fill it, both writing the same rows:**

1. **In Supabase** — there's a ready-made `INSERT` at the bottom of
   migration 033. Edit the values and run it. Re-running updates in place.
2. **In the portal** — **Settings → Categories**. Any **O&M Head or Assignee**
   can add, edit, reorder and deactivate categories there, with the
   sub-problems entered one per line. Saved immediately; no deploy needed.

Until at least one category exists:

* every category dropdown is empty, and a new PM plan or issue cannot pick one;
* the issue spreadsheet upload says *"No issue categories are configured yet"*
  rather than inventing a category;
* **Plants and Washing are unaffected** and work normally.

Per-plant unit counts stay where they already were, in `pm_unit_config`
(Preventive Maintenance → unit configuration). `default_units` above is only the
suggested starting number for a plant.

---

## 3. Tables after the migration

**Dropped (4):**

```
equipment
equipment_documents
user_equipment_assignments
user_equipment_type_assignments
```

**Columns dropped:**

```
issues.equipment_id      -- FK to equipment
issues.equipment_ref     -- free-text asset reference
issues.maker             -- asset maker
om_tasks.equipment_ref   -- free-text asset reference
```

**Added:**

```
work_categories                 -- your equipment list: categories, sub-problems, counts, IDs
```

**Kept deliberately — these reference a category, not an asset:**

```
issues.vertical                 -- the work category a ticket is raised against
issues.subcategory              -- the sub-problem, from that category's list
om_tasks.task_type              -- the work category a PM job maintains
pm_templates.equipment_type     -- column name kept for schema compatibility
pm_unit_config.equipment_type   -- column name kept for schema compatibility
pm_unit_config.total_units      -- now the ONLY source of PM unit counts
```

These hold a category name as plain text, matched against `work_categories`.
They keep their column names so no PM data or saved spreadsheet import has to
change. A ticket raised before a category is renamed keeps reading the way it
was raised, which is why a category already in use is deactivated rather than
deleted.

---

## 4. Re-assign Assignee plants (the one thing to check)

**This is the only behavioural change to access, so it's worth understanding.**

Before: an Assignee held equipment **types** (e.g. "Inverter"), and holding any
type exposed **every plant** in the portfolio.

After: an Assignee holds **plants**, as explicit rows in
`user_plant_assignments`. They may hold several (unlike a Site Engineer, who is
still limited to exactly one).

The migration keeps everyone working by giving each active Assignee **every
plant they could already see**. That preserves current behaviour exactly, but it
is wider than most teams want, so afterwards:

1. Open **Settings → Team access** in the portal.
2. For each Assignee, remove the plants they are not responsible for.

That is a tightening of access, never a widening, so it is safe to do gradually.

Run the migration's closing query any time to find Assignees with no plants —
they see the "access pending" screen until an O&M Head assigns them:

```sql
SELECT u.display_name, u.email
FROM users u
WHERE u.role = 'Assignee' AND u.is_active
  AND NOT EXISTS (SELECT 1 FROM user_plant_assignments a WHERE a.user_id = u.id);
```

---

## 5. Fill in the plant details (optional, but the new page reads them)

The new **Plants → Details** page shows the stored plant record. It shows
"Not available" for anything empty rather than inventing a value, so any column
you fill in appears immediately. Migration `057_plant_address.sql` adds the
separate written-address field; apply it manually after taking a backup or on
staging first. Existing plants are not backfilled because the legacy `location`
values may only be city or district names. Verify and enter full addresses
through **Edit details**. These are the ones worth checking:

```sql
SELECT site_code, plant_name,
       district, discom, address, location, latitude, longitude,
       dc_capacity_kw, ac_capacity_kw, commissioned_on, status, project_company
FROM plants
ORDER BY plant_name;
```

| Column | Used for |
|---|---|
| `address` | Written Location shown in the Plants Info table; required for new plant records |
| `district`, `discom` | Location & grid card; the portfolio table's district filter |
| `location` | Legacy location/city value; not used as a substitute for the written address or map coordinates |
| `latitude`, `longitude` | Coordinates and the separate "Open map" link; without both coordinates no map link is shown |
| `dc_capacity_kw`, `ac_capacity_kw` | Capacity tiles, DC/AC ratio, portfolio MW totals |
| `commissioned_on` | COD and the derived plant age |
| `status` | The status chip; a non-`active` plant with no records reads as "Not yet commissioned" |
| `project_company` | SPV / project column, shortened to "Project 29" in tables |

You can fill these in from the portal itself (**Edit details** on any plant, for
roles with `plants.manage`) — no SQL needed.

Site Engineers shown on a plant come from `user_plant_assignments`, not from the
free-text `plants.assigned_engineer`. The free-text value is only displayed as a
fallback, and is never used for access.

---

## 6. Storage

Nothing to do, but worth knowing: equipment documents used to be stored under
`equipment/<id>/...` in your private Storage bucket. Dropping
`equipment_documents` removes the database rows but **not** the files. To find
and remove them, list the bucket and delete that prefix:

**Supabase → Storage → (your bucket) → `equipment/`**

Leave it in place if you'd rather keep the old documents; nothing reads it any
more, and `scripts/ensure_storage.py` doesn't check for it.

---

## 7. Nothing else changes

- **One new table** (`work_categories`, above). The portal API otherwise reads
  existing tables through new endpoints.
- **No RLS change needed.** The new `/api/portal/*` routes go through the same
  FastAPI → PostgreSQL connection as every other route, and scope is applied
  server-side in `app/portal/service.py :: visible_plants`. RLS stays as
  migration 004 set it: enabled with no `anon`/`authenticated` policies.
- **No index needed for the portal API.** Its queries group by `plant_id` on
  `issues` and `om_tasks`, which the existing indexes already cover. If the
  Overview gets slow once you're past a few hundred thousand tickets, these are
  the two to add:
  ```sql
  CREATE INDEX IF NOT EXISTS ix_issues_plant_status   ON issues(plant_id, status);
  CREATE INDEX IF NOT EXISTS ix_om_tasks_plant_status ON om_tasks(plant_id, status);
  ```
- **`render.yaml` and all Render settings are untouched.** Same build command,
  same start command, same environment variables.

---

## 8. Dropping the backup

Once the release is confirmed healthy in production:

```sql
DROP SCHEMA archive_032 CASCADE;
```

Until you run that, every dropped row is still recoverable from `archive_032`.

---

# Site Engineer assignments, transfers and register sync (migration 073)

> Added 2026-12-22. Everything above this line describes the 032–036 release and
> is kept for reference. **Migrations 069–072 were applied without being written
> up here**, so check which of them your database already has before you start —
> `073` is the only one this section covers.

## 1. What changes, and why

The portal kept **two records of the same fact** — which Site Engineer works at
which plant:

| Record | Where | Edited from |
|---|---|---|
| Login access (**authoritative**) | `users` + `user_plant_assignments` | Settings → Plant & engineer assignments |
| The Site Engineer & Security register | `plants.custom_fields → security_contacts → site_engineers[]` (free-text JSON) | The Site Engineer & Security page |

Nothing linked them. The only sync that existed matched on the **spelling of a
hand-typed name** and ran on one of the several paths that change access, so the
register went stale constantly. This release makes login access the source of
truth and gives each register entry an optional link to the account it describes.

`073` does two things:

1. Adds **`plant_relocation_requests.request_kind`** — `varchar(20) NOT NULL
   DEFAULT 'add'`, checked against `('add','transfer')`. Every existing row
   already meant `add`, which is exactly what the default gives it.
2. **Backfills `user_id`** into `site_engineers[]` entries, by exact
   normalized-name match against active `Site Engineer` accounts, and **only
   where the answer is unambiguous**: exactly one account normalizes to that
   name, *and* that name appears once in that plant's array.

It never removes an entry, renames anyone, changes a mobile number, shift or
reporting manager, or writes an account's access. The only value it can write
into the register is a `user_id` onto an entry that has none. It does not read
or write `guards[]`, `design_link`, `liasoning` or any other `custom_fields`
key. It is wrapped in `BEGIN; … COMMIT;` and is safe to re-run.

## 2. What to run, in order

**Step 1 — read the dry run first.** It writes nothing and opens no transaction:

```bash
python scripts/report_register_account_links.py
# or, machine-readable:
python scripts/report_register_account_links.py --json
```

It needs `DATABASE_URL` in the environment and prints the same three groups the
migration reports, before anything has happened:

```
Register account links — DRY RUN. Nothing was written.

  Register entries (site engineers): 90
  Active Site Engineer accounts:     86
  Already linked:                    0
  Would be linked by migration 073:  71
  Left unlinked (no account):        15
  Ambiguous (left unlinked):         4

1. WOULD BE LINKED
   SITE     #   REGISTER NAME                ACCOUNT
   ABH01    0   Ajay Singh                   ajay.singh@example.com

2. AMBIGUOUS — left unlinked on purpose; link these by hand
   ALN02    1   Ramesh Kumar                 2 accounts normalize to this name
            candidate: ramesh.kumar@example.com
            candidate: ramesh.kumar2@example.com

3. LEFT UNLINKED — free-text entries, which is a valid state
   BHT01    0   Hari Lal                     no active Site Engineer account
```

(The numbers above are the shape of the output, not a prediction — run it to see
your own.)

**Step 2 — read group 2.** An ambiguous name is left alone deliberately: a wrong
link is worse than no link, because the reconciler then carries that entry and
its mobile number to whatever plants the account covers. Decide those by hand
after the migration, with the register's **Link to account** control.

**Step 3 — back up, then run the migration.** Supabase → **Database → Backups**
(or run it on staging first), then paste
`database/migrations/073_security_contact_user_links.sql` into Supabase →
**SQL Editor** and run it. It prints its own summary as `NOTICE` lines:

```
NOTICE:  --- migration 073: register account links ---
NOTICE:  Entries linked to an account this run: 71
NOTICE:  Entries left WITHOUT a link:           19
NOTICE:  Names matching more than one account, or listed twice on one plant
         (left unlinked on purpose -- link these by hand from the register):
         ramesh kumar, suresh yadav
NOTICE:  Names with no active Site Engineer account at all (free-text entries,
         which are valid and stay as they are): hari lal, mohan das
NOTICE:  Guards were not read or written. No entry was removed, renamed or edited.
```

Those counts should match the dry run. If they do not, something changed between
the two runs — re-run the dry run and compare before going further.

Re-running `073` prints `Entries linked to an account this run: 0`, because every
link it could make is already there. That is the expected second run, not a
failure.

**Step 4 — deploy.** `request_kind` must exist before the deploy that carries
it: the plant access request API writes it on every new request, and the review
card reads it.

## 3. Entries left unlinked are fine

An entry with no `user_id` is a **valid, supported state** — the register has
always held guards and engineers with no portal login, and it still does. The
only consequence is that an unlinked row is **not kept in step automatically**:
the reconciler matches on `user_id` first and falls back to the normalized name,
and it never name-matches a row that already carries a link. The register page
marks each engineer row **Account linked** or **not linked** so this is visible
where it matters.

## 4. What someone relying on today's workflow will notice

- **Changing a Site Engineer's plants now changes the register too**, on every
  path: Settings → Plant & engineer assignments, Settings → Team & access, a
  role change, deactivating an account, and confirming a plant access request.
  Previously only one of those touched the register at all.
- **Disabling an engineer, or moving them off Site Engineer, removes their
  register entries.** The removed entries are written verbatim into the audit log
  and the toast offers **Undo**, which restores them.
- **A plant access request can now be a transfer.** "I've moved to a new plant"
  removes the old plant's access on confirm; "I need access to another plant
  too" behaves exactly as every request did before.
- **Moving a *linked* engineer with the register's Move button moves their login
  access as well.** Moving an unlinked, free-text person still touches only the
  register. The confirmation text says which of the two is about to happen.

## 5. Nothing else changes

- **No new table, no RLS change, no index.** `request_kind` is one column on an
  existing table; the backfill writes into an existing `jsonb` column.
- **No new runtime dependency**, no Redis and no queue.
- **`render.yaml` and all Render settings are untouched.**
- Every `custom_fields` write stays **merged server-side**, so a stale client
  still cannot drop `design_link`, `liasoning` or anything else.

---

# Requirements catalogue (migration 074)

> Added 2026-12-28. Covers `074_requirement_catalogue.sql` only.

## 1. What changes

The Requirements page now shows a fixed equipment catalogue, **Category > Equipment >
Sub part / Specification**, taken from `Portal_Equipment_Wise_List.xlsx` (both sheets merged:
181 rows, 11 categories, 86 equipment). Each specification shows its make and the number
installed at a plant, and has a Raise Requirement button. A raised requirement is an ordinary
`material_requests` row: it is reviewed, approved, rejected or cancelled exactly as before.

`074` is **additive**. It creates three tables and fills only the first:

| Table | What it holds |
|---|---|
| `requirement_catalogue` | The 181 catalogue rows (code, category, equipment, specification, makes, unit, order) |
| `plant_requirement_quantities` | Numbers a manager enters per plant and item. **Starts empty.** |
| `material_request_details` | Which catalogue item, make and submission each catalogue-raised request came from |

RLS is enabled and `anon` / `authenticated` are revoked on all three, as on every other table.
Nothing existing is altered, dropped or back-filled. The insert uses `ON CONFLICT DO NOTHING`,
so the file is safe to re-run.

## 2. What to run, in order

1. Take a backup (**Database → Backups**), or run it on staging first.
2. Paste `database/migrations/074_requirement_catalogue.sql` into **Supabase → SQL Editor** and run it.
3. Check: `select count(*) from requirement_catalogue;` returns **181**.
4. Deploy. **Run 074 before the deploy that carries it.** Without these tables the Requirements
   page shows a load error. No other page reads them.

## 3. Where "No. of Items" comes from

The workbook has no quantities, so nothing is invented. For each plant and item the page shows,
in this order:

1. a number a manager entered on the page (`plant_requirement_quantities`);
2. the plant's **BOM** (`bom_items`), only where one BOM line clearly names that one
   specification, with matching ratings and unit;
3. the plant's **PM unit counts** (`pm_unit_config`), for String Inverter, ACCB Box, Inverter Duty
   Transformer, Auxiliary Transformer and VCB Panel.

Anything else shows **Not recorded**, never zero. BOM lines that could not be matched to exactly
one item are counted and shown on the plant, so a manager can enter those numbers by hand.

## 4. Nothing else changes

- No change to auth, roles, `role_permissions`, RLS on existing tables, Storage or `render.yaml`.
- Site Engineers and Supervisors now see **Requirements** in the sidebar (their own plants only,
  enforced on the server). Spare Parts stays hidden for them.
- No new runtime dependency, no Redis and no queue.

---

# Site Engineer number changes wait for approval (migration 075)

> Added 2026-12-28. Covers `075_requirement_quantity_changes.sql` only. Run it **after 074**.

## 1. What changes

On the Requirements page a Site Engineer can no longer change a plant's "No. of Items" directly.
They propose a new number (and make) with a reason, and it waits until an **O&M Head or Assignee**
approves it. Only then is it written to `plant_requirement_quantities`, with an audit entry.
A rejection needs a reason and changes nothing. The proposer can withdraw a waiting change.
Nobody can approve their own change, and each plant item can have only one waiting change at a time.

Waiting changes count in the page's **Pending** figure and in the sidebar's Requirements badge.

`075` is **additive**. It creates one table, `requirement_quantity_changes`, plus a partial unique
index (one `Pending` row per plant item) and a status index. RLS is enabled and `anon` /
`authenticated` are revoked, as on every other table. Nothing existing is altered, dropped or
back-filled, and the file uses `IF NOT EXISTS`, so it is safe to re-run.

## 2. What to run, in order

1. Take a backup (**Database → Backups**), or run it on staging first.
2. Make sure `074` has been run (`select count(*) from requirement_catalogue;` returns 181).
3. Paste `database/migrations/075_requirement_quantity_changes.sql` into **Supabase → SQL Editor**
   and run it.
4. Check: `select count(*) from requirement_quantity_changes;` returns **0**.
5. Deploy.

If the deploy goes out before 075, the Requirements page still loads and managers can still set
numbers. Only the approval list reports that the change table is missing, and Site Engineers'
proposals fail with a visible error until 075 is run.

## 3. Roles

- New permission `requirements.approve`, defined in `app/core/security.py` for **O&M Head** and
  **Assignee**. Permissions are read from code, so there is nothing to add to `role_permissions`.
- **Administration** keeps `requirements.manage` (it can still set numbers directly) but cannot
  approve Site Engineer changes.
- Supervisors stay view-only.

## 4. Numbers now follow each plant's BOM

There is no schema change for this. "No. of Items" is still taken in the order given in the 074
section: manual number, then BOM, then PM units. BOM matching now recognises far more of the
wording real BOQ sheets use: spelling variants, cores/sq.mm forms, and names such as "XLPO cable",
"HT cable", "rafter" or "purlin". Lines for other sizes, ratings or materials are still left
unmatched. Editing a plant's BOM under **Plants › plant › Info › BOM** updates the catalogue view
on its next load. (That view has since moved to **Spare Parts › All Plants** — see migration 076
below — and the drawer's "Open this plant's BOM" link was removed; the BOM page itself stays where
it is, under **Plants › plant › Info › BOM**.)

## 5. Nothing else changes

- No change to auth, existing RLS, Storage or `render.yaml`.
- No new runtime dependency, no Redis and no queue.

---

# Stock operations name a catalogue sub-part and its make (migration 076)

## 1. What changes

**Spare Parts** is now two tabs. **Stock** is the live register it always was; **All Plants**
(**My Plant** for a Site Engineer) is the equipment-catalogue view that used to sit on the
Requirements page. The Requirements page keeps only raising a requirement and its ticket table.
That move is frontend only — no schema change, no new route, no change to who may read what.

The one schema change is in the **Stock Operation** form. It used to offer a flat **Item** list
read from `inventory_catalogue`, which is filled lazily — a row appears there the first time a
sub-part is *requested*. A plant that had never raised a requirement therefore saw an empty
"Select item" and could not record a receipt at all.

The form now picks an item the way the rest of the portal names one: **category → item → sub part
→ make**, read from `requirement_catalogue` (the 181 rows migration 074 loaded), for the chosen
location:

- Operations that take stock **off** a location — Stock Out, Material Consumption, Stock
  Transfer — offer only the sub-parts that location actually holds.
- Stock Receipt, Material Return and Stock Adjustment offer the whole catalogue, with the sub-parts
  that plant is recorded as holding listed first and marked with that number.
- Choosing a sub-part shows its unit, what the location holds now, and what the plant is recorded
  as holding, so the figures are on screen while the number is typed.
- Transfers now ask where the stock is going, adjustments for the counted quantity, and returns for
  the condition. Those three operations could not be submitted from this form before.

Because one catalogue row covers every make of a sub-part, the make belongs to the movement rather
than to the item, so `inventory_transactions` gains one column for it.

The stock item behind a sub-part is created and linked on first use (the same helper the
requirements side already used), so a sub-part is one item whether it was requested or moved, and
balances are never split across two rows for the same part.

`076` is **additive**: one nullable column, `IF NOT EXISTS`, nothing back-filled, nothing dropped,
and safe to re-run.

## 2. What to run, in order

1. Take a backup (**Database → Backups**), or run it on staging first.
2. Make sure `071` and `074` have been run
   (`select count(*) from inventory_locations;` and `select count(*) from requirement_catalogue;`
   — the second returns 181).
3. Paste `database/migrations/076_inventory_transaction_make.sql` into
   **Supabase → SQL Editor** and run it.
4. Check:
   `select column_name from information_schema.columns where table_name = 'inventory_transactions' and column_name = 'make';`
   returns one row.
5. Deploy.

**Run 076 before (or together with) the deploy.** The application maps `make` on
`inventory_transactions`, so a deploy against a database without the column fails on every read of
that table — the approvals list and the register included — not only on new operations.

## 3. Roles

No new permission and no change to `role_permissions`. Spare Parts is now reachable by the roles
that already held `inventory.view`, which includes Site Engineers and Supervisors; the server still
answers each of them only for the locations they are scoped to, and a Site Engineer still sees one
plant's store and never the Central Warehouse. Submitting and approving are unchanged:
`inventory.submit` raises an operation, `inventory.approve` decides it, and nobody approves their
own.

## 4. Nothing else changes

- No change to auth, existing RLS, Storage or `render.yaml`.
- No new runtime dependency, no Redis and no queue.
- No existing transaction, balance or ledger row is altered.

---

# A plant's first entry is saved, later changes are approved, and there is a history (migration 077)

## 1. What changes

Three things, on **Spare Parts → All Plants** (**My Plant** for a Site Engineer).

**A Site Engineer's first entry for an item is saved at once.** Migration 075 made every entry by a
Site Engineer wait for approval, including filling in a blank — which is what stopped the blanks
being filled in. Now:

| Who | What they are doing | What happens |
|---|---|---|
| O&M Head, Assignee, Administration | anything | saved at once, as before |
| Site Engineer | first entry for that item | **saved at once** |
| Site Engineer | changing a number already entered | waits for an O&M Head or Assignee |

"First entry" means no number has been *entered by hand* for that plant item. A figure read from
the plant's BOM or from its PM unit counts is not an entry — nobody typed it — so typing over it is
still a first entry. The server decides this from `plant_requirement_quantities`, and the page only
labels its button to match; a Site Engineer still cannot write that table directly.

**The approvers are told.** A change that needs a decision now writes a notification to every O&M
Head and to the Assignees responsible for that plant, naming the plant, the item, the old and new
figures and who asked. It appears in the bell and the notification centre under **Spare Parts**, and
opening it goes to that page. Whoever asked is then told what was decided. Nobody is notified about
their own request, and a notification that cannot be written never undoes the entry itself.

**A History box.** Below the page, for the O&M Head, Administration and Assignees — the three roles
that hold `requirements.manage` — every number ever entered and what became of it: who entered it,
what it was before, who decided it, when, and any note. Filter by plant, by the approver who decided
it, or by status (Saved / Awaiting approval / Approved / Rejected / Withdrawn). Filtering by an
approver leaves out what nobody has decided yet, which is what that filter means. A Site Engineer
has `requirements.view` only and the route refuses them; their own waiting changes stay in
**Changes to number of items** as before.

To make the history one table and one query, a save is recorded in
`requirement_quantity_changes` too, with status `Saved`:

- `status` gains `Saved` — entered and applied at once by somebody who did not need approval for
  it. Never `Pending`, so the "one waiting change per plant item" index from 075 is untouched, and
  the Pending counts and the sidebar badge are unchanged.
- `quantity` becomes nullable, so clearing a number back to the BOM figure is recorded as cleared
  rather than as a zero.

`077` is **additive**: it widens one CHECK, drops one NOT NULL and adds two indexes. No row is
altered, back-filled or removed; nothing is dropped; safe to re-run.

## 2. What to run, in order

1. Take a backup (**Database → Backups**), or run it on staging first.
2. Make sure `074` and `075` have been run.
3. Paste `database/migrations/077_requirement_quantity_history.sql` into **SQL Editor** and run it.
4. Check:
   `select conname, pg_get_constraintdef(oid) from pg_constraint where conname = 'ck_requirement_quantity_changes_status';`
   — the definition now lists `'Saved'`.
5. Deploy.

**Run 077 before (or together with) the deploy.** The application writes a `Saved` row on every
manual save. A database still holding the old CHECK refuses it — and while the number itself is
written first and would still be saved, every save would leave its history row behind.

## 3. Roles

No new permission for this part. `requirements.approve` (O&M Head, Assignee) still decides changes;
`requirements.manage` (O&M Head, Assignee, Administration) opens the history.

---

# An O&M Head can take an existing requirement ticket off the portal (migration 078)

## 1. What changes

The **Existing Plant Requirements** register (migration 047) had only Open and Completed, so a
ticket raised by mistake — or one superseded by the catalogue requirements that replaced that
register — stayed on the page for good.

Each row now has a **Remove** button for the O&M Head. It asks first, then the ticket leaves every
list, filter and count in the portal at once and cannot be reopened from there; every route answers
404 for it afterwards.

**The row is kept.** `requirement_tickets` gains `deleted_at` and `deleted_by`, and every read
filters on `deleted_at IS NULL`. A removal by mistake is undone in the database:

```sql
UPDATE requirement_tickets
   SET deleted_at = NULL, deleted_by = NULL
 WHERE ticket_no = 'REQ-...';
```

Every removal also writes an `audit_logs` entry with the ticket number, status, priority, item count
and full text, plus the plant and the person — so what was removed is on record independently of
that row.

This applies to the legacy register only. The catalogue-based requirements in **Requests and
history** carry approvals, stock reservations and fulfilment, and are not removable.

`078` is **additive**: two nullable columns and one partial index, `IF NOT EXISTS`, nothing
back-filled or dropped, safe to re-run.

## 2. What to run, in order

1. Take a backup (**Database → Backups**), or run it on staging first.
2. Paste `database/migrations/078_requirement_ticket_archive.sql` into **SQL Editor** and run it.
3. Check:
   `select count(*) from requirement_tickets where deleted_at is not null;` returns **0**.
4. Deploy.

**Run 078 before (or together with) the deploy.** Every read of the register filters on
`deleted_at`, so a deploy against a database without the column fails on the whole Existing Plant
Requirements section.

## 3. Roles

- New permission `requirements.purge`, defined in `app/core/security.py` for the **O&M Head** alone.
  Permissions are read from code, so there is nothing to add to `role_permissions`.
- Assignees and Administration keep `requirements.manage` — they can still edit, reprioritise and
  complete a ticket — but cannot remove one, and the button is not shown to them.
- Supervisors and Site Engineers are unaffected.

## 4. Nothing else changes

- No change to auth, existing RLS, Storage or `render.yaml`.
- No new runtime dependency, no Redis and no queue.

---

# Removing a user account from Login access (no migration)

## 1. What changes

Login access gains **Remove person**, one button beside **+ Invite person**, which deletes an
account outright instead of disabling it. It is for a login created by mistake. It is not the
answer for someone who has left — that is still **Disable login** on their row, which takes
their access away and keeps every record they touched readable.

The button opens on a searchable picker of every account but the operator's own; choosing one
starts the confirmation. Three stages stand in front of the deletion, all three re-checked by
the API and not only by the page:

1. **Who may ask.** New permission `users.purge`, held by the **O&M Head** alone, and never on
   their own account or the last active O&M Head.
2. **Which accounts may go.** `GET /api/users/{id}/removal-check` counts every row in the
   database that names the account on a `SET NULL` column — an issue, a requirement ticket, a
   stock operation, an approval, a BOM line, one audit entry. If anything at all comes back, the
   removal is refused with the list of what it holds, because deleting the row would blank that
   authorship rather than remove a mistake. The column list is read from the mapped metadata, so
   a table added later is covered without anyone remembering to add it.
3. **That it is this account.** The name and the email are retyped and matched, and the
   consequence acknowledged, before `DELETE /api/users/{id}` will do anything.

A removal deletes the `users` row and, explicitly and in the same transaction, the rows that
belong to it: `user_plant_assignments`, `notifications`, `notification_preferences`,
`equipment_responsibilities`, `offline_queue`, `invite_import_receipts` and
`plant_relocation_requests`. Those are cleared by the endpoint rather than left to
`ON DELETE CASCADE`, so the result is the same whatever a given database's foreign keys are set
to do. The person is also taken off every plant's Site Engineer register, which lives in
`plants.custom_fields` and no foreign key would reach.

## 2. What to run

**Nothing.** No new table, no new column, no index — the account's foreign keys already say what
goes with it. Deploy as usual.

To see what has been removed since:

```sql
select created_at, actor_name, before_state->>'name' as removed_name,
       before_state->>'email' as removed_email, before_state->>'role' as removed_role
from audit_logs
where action = 'Removed user account'
order by created_at desc;
```

That audit row is written by the O&M Head who did it, so it survives the account it describes.
It is the only record left of the removed login: the row itself is gone and cannot be restored
from the portal. Restoring one means a point-in-time restore of the database, or inviting the
person again, which creates a new and separate account.

## 3. Roles

- New permission `users.purge`, defined in `app/core/security.py` for the **O&M Head** alone.
  Permissions are read from code, so there is nothing to add to `role_permissions`.
- Administration keeps the assignment controls it had and never sees the button.
- Everyone else is unaffected. Disabling and enabling a login is unchanged for every role that
  could already do it.

## 4. Nothing else changes

- No change to auth, existing RLS, Storage or `render.yaml`.
- No new runtime dependency, no Redis and no queue.

---

# Handing one Assignee's responsibilities to another (no migration)

## 1. What changes

Login access gains **Hand over responsibilities**, below **Site Issue Responsibility**. It moves
everything one Assignee answers for to another in a single step — the job that otherwise means
five screens and dozens of edits, where the one that gets missed is the one that quietly stops
notifying anybody.

Six things can change hands, each with its own tick, all on by default:

| Tick | Where it lives |
| --- | --- |
| Site issue responsibility | `app_settings` → `site_issue_routing_v1` (primary/backup per plant × equipment) |
| Equipment responsibility | `equipment_responsibilities` |
| Preventive Maintenance plants | `plant_responsibilities` where `area = 'pm'` |
| Health plants | `plant_responsibilities` where `area = 'health'` |
| Module cleaning plants | `washing_config.assigned_user_id` |
| Open issues and tasks | `issues.assigned_to`, `om_tasks.assignee_user_id` |

Two endpoints, both O&M Head only (`users.manage`):

- `POST /api/responsibility-handover/preview` — reads the current state and returns what would
  move, grouped by kind, with everything it would refuse to touch and why. Writes nothing.
- `POST /api/responsibility-handover/apply` — recomputes that plan against the database as it is
  at that moment and carries it out in one transaction, under the same advisory lock ticket
  creation takes, so a ticket raised mid-handover cannot be routed by half-moved rules.

The plan is deliberately recomputed rather than carried over from the preview: a token would let
a stale screen authorise a move the operator never saw.

## 2. What it will not do

- **Rewrite history.** `Closed`, `Resolved` and `Pending Closure` issues, and `Completed` or
  `Cancelled` tasks, keep the name of whoever did the work. Only live work moves.
- **Collapse two people into one.** Where the incoming person already holds the item — already
  the primary on a rule the leaver backs up, already the backup for an equipment category being
  handed over — that item is left exactly as it is and reported as skipped with the reason.
  Nobody ends up as their own backup, and the `equipment_responsibilities` unique index is never
  challenged.
- **Change anybody's access.** Both people must be Assignees, the one taking over must have an
  active login, and neither login is touched. Disabling or removing the leaver stays a separate
  decision on their row.

## 3. What to run

**Nothing.** No new table, column, index or permission. Deploy as usual.

To see what has been handed over since:

```sql
select created_at, actor_name,
       before_state->>'holder' as from_person,
       after_state->>'holder'  as to_person,
       after_state->'moved'    as moved,
       metadata->>'skipped'    as skipped
from audit_logs
where action = 'Handed over responsibilities'
order by created_at desc;
```

## 4. Nothing else changes

- One new notification event, `responsibility_handover`, under the existing **access** category;
  it is sent to the person taking the work on and can never undo a completed handover.
- No change to auth, existing RLS, Storage or `render.yaml`.
- No new runtime dependency, no Redis and no queue.

---

# A plant's module cleaning tables can start at a number other than 1 (migration 079)

## 1. What changes

Until now a plant's tables were always **1 to N**. Several sites number their tables from somewhere
else entirely: a plant whose tables run **301 to 506** had to be set up as 1 to 206, so every
recorded day, every cycle sheet and every photograph caption carried numbers that matched nothing
on site, and the crew had to translate in their heads.

**Set up module cleaning** now asks how the plant's tables are numbered, two ways:

- **Table count** — tables 1 to N. What every plant has today, unchanged.
- **Table range** — tables *From* to *To*. A plant numbered 301–506 is set up as 301–506 and is
  then recorded, reviewed, listed and photographed under those numbers.

Either way the plant cleans the same **number** of tables in a cycle, so `tables_per_cycle` keeps
its meaning exactly and every cycle, ledger, grade and compliance figure is computed from the same
number as before. Only the first table number is new. Table numbers still stop at 5000:
`table_start_number + tables_per_cycle - 1 <= 5000`.

**A numbering change made mid-month waits.** Renumbering a plant that has already recorded cleaning
in the current month would strand that month's records on tables the plant no longer has — a day
recorded as tables 1–50 means nothing once the plant runs 301–506 — so:

- nothing recorded this month → the new numbering applies at once (this is every first-time setup);
- already recorded this month → the change is held and takes over on the **1st of next month**. The
  dialog stays open and says so; saving the numbering already running cancels anything held.

The numbering is resolved per month, so an older month's cycle sheet still reads in the numbers its
days were recorded under.

`079` is **additive**: one column defaulted to `1` and three nullable columns on `washing_config`,
all `IF NOT EXISTS`. No row is altered, back-filled or dropped, and it is safe to re-run. Every
existing plant keeps the numbering it has today.

## 2. What to run, in order

1. Take a backup (**Database → Backups**), or run it on staging first.
2. Paste `database/migrations/079_washing_table_range.sql` into **SQL Editor** and run it.
3. Check:
   `select count(*) from washing_config where table_start_number <> 1;` returns **0**
   (nothing is renumbered by the migration itself).
4. Deploy.

**Run 079 before (or together with) the deploy.** The washing overview, the cycle sheet and the
setup dialog all read `table_start_number`, so a deploy against a database without it fails on the
whole Module Cleaning section.

## 3. Roles

- Saving the setup is unchanged: the **O&M Head** or an **Assignee** only
  (`_is_washing_manager`, enforced by `POST /api/scheduled/washing/setup`).
- **Administration** can now **open** the *Set up module cleaning* dialog and read it — every field
  is disabled and there is no Save button — and more generally reads module cleaning across the
  portfolio without being able to change any of it (`WASHING_READ_ONLY_ROLES`). Recording, editing,
  deleting, reviewing, recounting, cycle-date changes and the assignee list all still refuse it.
  This is a **read widening** for Administration, which previously saw an empty Module Cleaning page.
- **Site Engineers** and **Supervisors** are unaffected: no setup button, same plant scope as before.

## 4. Nothing else changes

- No change to auth, existing RLS, Storage or `render.yaml`.
- No new runtime dependency, no Redis and no queue.
- The washing setup **import** still carries a count only. A plant set up as a range keeps its first
  table number and simply covers more or fewer tables from there; the import now refuses a count
  that would push that plant's last table past 5000.
