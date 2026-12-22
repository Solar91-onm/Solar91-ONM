from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_issue_detail_table_hardening_migration_is_additive_and_restrictive():
    migration = (
        ROOT / "database" / "migrations" / "029_issue_detail_tables_rls.sql"
    ).read_text(encoding="utf-8").lower()

    for table in ("public.issue_steps", "public.issue_etc_changes"):
        assert f"alter table if exists {table} enable row level security" in migration
    assert (
        "revoke all on table public.issue_steps, public.issue_etc_changes "
        "from public"
    ) in migration
    assert (
        "revoke all on table public.issue_steps, public.issue_etc_changes "
        "from anon"
    ) in migration
    assert (
        "revoke all on table public.issue_steps, public.issue_etc_changes "
        "from authenticated"
    ) in migration
    assert "drop " not in migration
    assert "delete " not in migration


def test_consolidated_supabase_sql_has_issue_detail_table_hardening():
    consolidated = (
        ROOT / "database" / "SUPABASE_RUN_THIS.sql"
    ).read_text(encoding="utf-8").lower()
    section = consolidated.split(
        "create index if not exists ix_issue_etc_changes_issue_changed_at", 1
    )[1].split("alter table issues add column if not exists fixed_on", 1)[0]

    assert "public.issue_steps enable row level security" in section
    assert "public.issue_etc_changes enable row level security" in section
    assert "from public" in section
    assert "from anon" in section
    assert "from authenticated" in section


# ── 073: register account links ─────────────────────────────────────────────────────────────
#
# Checked as TEXT, not by running it: migration 073 is Postgres (jsonb_set, DO $$ blocks,
# RAISE NOTICE) and the test database is SQLite, so running it here is not possible. These assert
# the properties a person applying it by hand is relying on -- that it only ever adds a user_id,
# that it is re-runnable, and that it leaves ambiguous names alone.

def _migration_073() -> str:
    return (
        ROOT / "database" / "migrations" / "073_security_contact_user_links.sql"
    ).read_text(encoding="utf-8")


def test_073_only_ever_adds_a_user_id_and_never_removes_register_data():
    sql = _migration_073().lower()
    # The ONE write into the register, and the only path it writes by.
    assert sql.count("update public.plants") == 1
    assert "jsonb_set(" in sql
    assert "'user_id'" in sql
    # Never a destructive statement against real data. (DROP TABLE is only ever applied to this
    # migration's own TEMP tables, which is checked separately below.)
    for forbidden in ("delete from public.", "truncate", "drop column", "alter table public.plants drop"):
        assert forbidden not in sql, forbidden
    # Guards are never read or written.
    assert "'guards'" not in sql


def test_073_is_idempotent():
    sql = _migration_073().lower()
    assert sql.strip().startswith("--")
    assert "begin;" in sql and sql.strip().endswith("commit;")
    assert "add column if not exists request_kind" in sql
    # The check constraint is added only if it is not already there.
    assert "conname = 'ck_plant_relocation_requests_kind'" in sql
    assert "if not exists (" in sql
    # The backfill writes only where the link is currently absent, so a second run is a no-op --
    # both when choosing the rows and again in the UPDATE's own WHERE clause.
    assert "coalesce(en.entry->>'user_id', '') = ''" in sql
    assert sql.count("'user_id'], '')") >= 1
    # Temp tables are dropped with IF EXISTS so a re-run is clean.
    assert sql.count("drop table if exists s91_073_") == 3


def test_073_leaves_ambiguous_names_unlinked():
    sql = _migration_073().lower()
    # Exactly one account normalizing to that name...
    assert "ac.account_count = 1" in sql
    # ...and that name appearing once in the plant's own array.
    assert "en.same_name_on_plant = 1" in sql
    # And it says so at the end rather than linking silently.
    assert "matching more than one account" in sql


def test_073_name_matching_mirrors_the_application():
    """The SQL and ``normalized_person_name`` must agree, or the backfill links rows the code
    would not match (or misses rows it would)."""
    sql = _migration_073()
    assert "s91_normalize_person_name" in sql
    assert "E'\\u00a0'" in sql          # the non-breaking space an Excel paste brings
    assert "'[.,]+'" in sql             # the dots and commas around an initial
    assert "lower(" in sql              # case folded
    assert "'\\s+'" in sql              # runs of whitespace collapsed


def test_073_defaults_request_kind_to_the_existing_meaning():
    """Every row written before this migration meant "add me to this plant as well", so the
    default has to be 'add' or existing pending requests change meaning under review."""
    sql = _migration_073().lower()
    assert "not null default 'add'" in sql
    assert "check (request_kind in ('add', 'transfer'))" in sql


def test_the_dry_run_script_exists_and_writes_nothing():
    script = (ROOT / "scripts" / "report_register_account_links.py").read_text(encoding="utf-8")
    assert "READ-ONLY" in script
    for forbidden in ("db.commit", "db.add", "db.delete", "UPDATE ", "INSERT "):
        assert forbidden not in script, forbidden
