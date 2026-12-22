"""Report which Site Engineer register entries migration 073 would link to an account. READ-ONLY.

The Site Engineer & Security register is ~90 hand-typed rows; the portal holds ~86 Site Engineer
accounts. Those two sets overlap but are not the same people, and nothing in the data says which
row is which account. Migration 073 links them by exact normalized-name match, and ONLY where the
answer is unambiguous -- but a wrong link is worse than no link, because the reconciler then
carries that entry (and its mobile number) to whatever plants the account covers.

So this script proposes and never writes. It prints the same three groups the migration reports,
before anything has happened, for a person to read and accept:

  1. **Would be linked**     -- exactly one active Site Engineer account normalizes to that name,
                               and that name appears once in the plant's array.
  2. **Left unlinked**       -- no account, or an ambiguous one. These stay free-text entries,
                               which is a valid state; the register has always held people with
                               no login.
  3. **Ambiguous**           -- a name matching more than one account, or listed twice on one
                               plant. The migration deliberately leaves these alone; link them by
                               hand from the register's "Link to account" control.

It opens no transaction and issues no UPDATE. Guards are not read.

Usage::

    python scripts/report_register_account_links.py            # grouped report
    python scripts/report_register_account_links.py --json     # machine-readable

Needs DATABASE_URL in the environment.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from typing import Any

from sqlalchemy import select

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))

from app.core.database import SessionLocal  # noqa: E402
from app.core.models import Plant, User  # noqa: E402
from app.plants.service import entry_user_id, normalized_person_name, site_engineer_rows  # noqa: E402


def build_report(plants: list[Plant], engineers: list[User]) -> dict[str, Any]:
    """Group every register entry by what the backfill would do with it. Pure; no I/O."""
    accounts: dict[str, list[User]] = defaultdict(list)
    for person in engineers:
        key = normalized_person_name(person.display_name)
        if key:
            accounts[key].append(person)

    linkable: list[dict[str, Any]] = []
    unlinked: list[dict[str, Any]] = []
    ambiguous: list[dict[str, Any]] = []
    already: list[dict[str, Any]] = []

    for plant in sorted(plants, key=lambda row: row.site_code):
        rows = site_engineer_rows(plant.custom_fields)
        names_here = Counter(
            normalized_person_name(row.get("name")) for row in rows if isinstance(row, dict)
        )
        for index, row in enumerate(rows):
            if not isinstance(row, dict):
                continue
            name = str(row.get("name") or "").strip()
            key = normalized_person_name(name)
            item = {
                "siteCode": plant.site_code,
                "index": index,
                "name": name,
                "mobileNo": str(row.get("mobile_no") or ""),
            }
            existing = entry_user_id(row)
            if existing:
                already.append({**item, "userId": existing})
                continue
            matches = accounts.get(key, [])
            if len(matches) == 1 and names_here[key] == 1:
                linkable.append({**item, "userId": str(matches[0].id),
                                 "accountName": matches[0].display_name,
                                 "accountEmail": matches[0].email or ""})
            elif len(matches) > 1 or names_here[key] > 1:
                ambiguous.append({
                    **item,
                    "reason": ("listed twice on this plant" if names_here[key] > 1
                               else f"{len(matches)} accounts share this name"),
                    "candidates": [{"userId": str(m.id), "email": m.email or ""} for m in matches],
                })
            else:
                unlinked.append({**item, "reason": "no active Site Engineer account with this name"})

    return {
        "registerEntries": sum(len(site_engineer_rows(p.custom_fields)) for p in plants),
        "activeSiteEngineerAccounts": len(engineers),
        "alreadyLinked": already,
        "wouldLink": linkable,
        "leftUnlinked": unlinked,
        "ambiguous": ambiguous,
    }


def _print_report(report: dict[str, Any]) -> None:
    print("Register account links — DRY RUN. Nothing was written.")
    print()
    print(f"  Register entries (site engineers): {report['registerEntries']}")
    print(f"  Active Site Engineer accounts:     {report['activeSiteEngineerAccounts']}")
    print(f"  Already linked:                    {len(report['alreadyLinked'])}")
    print(f"  Would be linked by migration 073:  {len(report['wouldLink'])}")
    print(f"  Left unlinked (no account):        {len(report['leftUnlinked'])}")
    print(f"  Ambiguous (left unlinked):         {len(report['ambiguous'])}")
    print()

    if report["wouldLink"]:
        print("1. WOULD BE LINKED")
        print(f"   {'SITE':<8} {'#':<3} {'REGISTER NAME':<28} ACCOUNT")
        for row in report["wouldLink"]:
            print(f"   {row['siteCode']:<8} {row['index']:<3} {row['name'][:28]:<28} "
                  f"{row['accountEmail'] or row['accountName']}")
        print()

    if report["ambiguous"]:
        print("2. AMBIGUOUS — left unlinked on purpose; link these by hand")
        for row in report["ambiguous"]:
            print(f"   {row['siteCode']:<8} {row['index']:<3} {row['name'][:28]:<28} {row['reason']}")
            for candidate in row["candidates"]:
                print(f"            candidate: {candidate['email'] or candidate['userId']}")
        print()

    if report["leftUnlinked"]:
        print("3. LEFT UNLINKED — free-text entries, which is a valid state")
        for row in report["leftUnlinked"]:
            print(f"   {row['siteCode']:<8} {row['index']:<3} {row['name'][:28]:<28} {row['reason']}")
        print()

    print("Next: review the list above, then run database/migrations/073_security_contact_user_links.sql")
    print("in Supabase -> SQL Editor. It only ever ADDS a user_id to an entry that has none.")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    args = parser.parse_args()

    with SessionLocal() as db:
        plants = list(db.scalars(select(Plant).order_by(Plant.site_code)))
        engineers = list(db.scalars(
            select(User).where(User.role == "Site Engineer", User.is_active.is_(True))
            .order_by(User.display_name)
        ))
        report = build_report(plants, engineers)

    if args.json:
        print(json.dumps(report, indent=2, default=str))
    else:
        _print_report(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
