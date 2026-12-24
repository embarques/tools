> Technical reference. The normal CLI now manages source snapshots automatically (legacy API or PostgreSQL for activity). Manual exports below are optional overrides for a previously frozen source or recovery. Follow [MIGRATION.md](../../MIGRATION.md) for the standard migration.

Normal imports now read PostgreSQL directly using your existing `db.toml`.
No legacy URL or manual JSON export is required. The importer automatically keeps
private source checkpoints for retries. File-based procedures below are optional
recovery/reference workflows; use [MIGRATION.md](../../MIGRATION.md) for normal commands.

# Tenares appointment migration

Freeze every page of `GET /api/pickup/sql/list_paginated/` for the complete
open backlog (`completed=n`), or export both open and completed history.
Combine pages into a successful response with `totalCount` matching the
complete `data` array. A single-day live preview cannot establish backlog
coverage. Configure the private extract in `transfer.pickup_extract`.
Verify the tenant company, branches 1/NY and 2/RD, users, and canonical
customer mappings first. Pause day-forward writes and legacy sync.

```bash
pg2mongo -c db.toml transfer pickup --dry-run
pg2mongo -c db.toml transfer pickup
# Include completed history only when its frozen extract was supplied:
pg2mongo -c db.toml transfer pickup --include-completed --start-date 2022-01-01 --end-date 2026-12-23 --dry-run
```

Use `--input` to override the extract and `--report` for a private review path.
Optional date filters apply to pickup calendar days, not modification time.
Open backlog is the default, with **no implicit date filter**.
`transfer all` uses the complete open backlog independently of invoice dates;
use `--include-completed-pickups`, `--pickup-start-date` and
`--pickup-end-date` for a deliberately scoped appointment import.
Check invalid-date skips, unresolved customers/users, branch mismatches, counts
and planned identities in the report. Invalid dates skip rows; duplicate or
ambiguous identities and unresolved customers block apply before pickup writes.

## Stored contract

- `legacyPickupId` is the unique positive source key; native pickups without
  this field are not subject to that uniqueness rule. Allocate a tenant numeric
  pickup ID from the existing high-water counter only on first insert. A unique
  partial index and transactional counter/upserts prevent duplicates on repeats
  or simultaneous import workers. Old-only identities require reconciliation.
- Keep each purpose string verbatim. A nonblank comment becomes exactly one row,
  `{purpose: "comment", unit: "", quantity: 0, description: <trimmed whole blob>}`.
  No NLP, splitting, inferred quantities, or conversion of CHARGE to PAYMENT.
- Resolve customer parties through canonical merged legacy customer mappings.
  Use current customer contact fields and the source appointment address
  snapshot, preserving dirty address2 text exactly.
- Keep historical sector and driver IDs/names using the API's BSON `id` field.
  No employee/sector catalog lookup or route assignment.
- Copy valid audit timestamps, otherwise use the import clock. Resolve source
  numeric creator IDs only in tenant Users. Optionally configure
  `transfer.pickup_actor_uid` to attribute unresolved creators to a verified
  import operator; absent either, omit the actor and review the report.

Existing routes, stop order, completed/voided records and native sync metadata
are not reset. Existing completed or voided appointments remain closed and
are reported separately. No invoices or routes are created and no legacy API
write-back is attempted.

Rehearse the open counts, original comments, sector/driver snapshots and CHARGE
display in Portal. Re-run with the same extract and verify stable pickup IDs.
