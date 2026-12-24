> Technical reference. The normal CLI now manages source snapshots automatically (legacy API or PostgreSQL for activity). Manual exports below are optional overrides for a previously frozen source or recovery. Follow [MIGRATION.md](../../MIGRATION.md) for the standard migration.

# Tenares User Activity migration

Use the EMSYS API operations CLI built with the User Activity importer from
API PR #439 or later. The Python migration CLI only exports, previews,
orchestrates the official Go command and verifies readback; it never creates
or classifies activity records directly. Verify the selected tenant and its
backup. Import users first and verify their stored usernames. The API matches
exact unique usernames, never a numeric legacy actor ID alone.

## Freeze the source

Preferred source is the PostgreSQL `user_activity` table in the configured `[postgres].schema_name`. The exporter
takes a repeatable-read read-only snapshot, counts the selected source before
export and produces ascending JSON batches (at most 1,000 rows / 16 MiB)
with a manifest. Export into a new restricted directory, outside Git:

```bash
pg2mongo -c db.toml export-user-activities --output-dir /restricted/activities
# Optional explicitly approved history window:
pg2mongo -c db.toml export-user-activities --output-dir /restricted/activities-2026 --start-date 2026-01-01 --end-date 2026-12-23
```

A timestamp without an offset is rejected, not assigned an invented timezone.
If both actor label columns are absent/blank, the PG exporter retains the
source auth_user username where available. Amount is exported as source
decimal text, not rounded or converted to another currency.

Alternatively use the frozen Tenares `GET /api/users/user_activities/list/`
export. Verify every page succeeds, sort and split the row arrays by ascending
numeric ID, and reconcile the count from the same snapshot. A single JSON
array may be passed for a one-batch import. For multiple batches supply a
directory with `manifest.json`, containing `sourceCount`, optional `scope`,
and ordered `batches` entries with `file`, `rows`, `firstId`, `lastId`,
and `sha256` (optional `bytes`). Use the exporter manifest shape.
Files must have disjoint ascending ID ranges; gaps are allowed.

Set `transfer.user_activity_extract` in db.toml. The existing
`transfer.employee_cli` setting supplies the shared EMSYS Go operations CLI
executable (with `db import-legacy-user-activities`).

## Preview and apply

```bash
pg2mongo -c db.toml transfer user-activity --dry-run
pg2mongo -c db.toml transfer user-activity
# Only after review, when missing descriptions/entity IDs/unresolved actors exist:
pg2mongo -c db.toml transfer user-activity --approve-anomalies
```

Use `--input` to override the frozen directory or single batch, and
`--report` for a private JSON report. The command verifies all file hashes,
counts, and nonoverlapping ID ranges; runs the API preview for every batch
before the first apply; then executes API apply sequentially. The API owns
index creation, actor resolution, classification, timestamps and writes.

For an existing source ID, validate stored original `legacySource`, UTC
millisecond timestamp and explicit zero vs absent amount. Never replace
existing historical records. Reconcile altered sources before proceeding.
Apply may partially commit a batch on an API error; keep the report and
replay the same immutable export. The importer checks each stored source-ID
set, previously recorded ObjectIDs, per-batch identity checksums and the
native control activity. Rerun the same source: the report should show
zero inserts and `existingOnApply == sourceCount`.

`transfer all` includes User Activity after users and dependent histories.
Activity uses its own frozen export scope, independent of the invoice date
window and the batch limit. Use `--activity-input`, `--activity-report`
and, only after review, `--approve-activity-anomalies`.

## Portal acceptance (manual rehearsal)

- In a disposable tenant verify Users → User Activity with the view grant;
  compare a create, edit, delete and bulk completion to original source rows.
- Compare source number vs the separate stable API activity ObjectID, actor
  display/fallback, exact description, normalized origin, and UTC date.
- Confirm numeric zero remains zero and absent quantity remains absent.
- Filter by entity, origin, date, actor, quantity and severity, including
  server-side paging. Verify native activity and tenant isolation, and deny
  access to an account lacking the view grant.
- Verify source and target counts, rerun reconciliation and recovery point
  before cutover. This importer does not execute Portal acceptance or migrate
  separate invoice activity/tracking histories without the corresponding source.

The API runbook is `docs/contracts/legacy-to-new-user-activity-migration.md`.
