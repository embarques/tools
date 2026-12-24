> Technical reference. The normal CLI now manages source snapshots automatically (legacy API or PostgreSQL for activity). Manual exports below are optional overrides for a previously frozen source or recovery. Follow [MIGRATION.md](../../MIGRATION.md) for the standard migration.

Normal imports now read PostgreSQL directly using your existing `db.toml`.
No legacy URL or manual JSON export is required. The importer automatically keeps
private source checkpoints for retries. File-based procedures below are optional
recovery/reference workflows; use [MIGRATION.md](../../MIGRATION.md) for normal commands.

# Tenares employee cutover

The sole employee writer is the **Go operations CLI from emsys-api**, not a
direct Mongo upsert and not the standalone Rust CLI. EMSYS assigns IDs,
normalizes contacts, resolves live branches and writes the employee and
`legacy_employee_id_mappings` record in one transaction. Portal edits survive
reruns. Do not run the previous Postgres employee upsert.

## Prepare

1. Provision the tenant, import branches, and ensure branch 1 has code NY and
   branch 2 RD. Use a replica set and a separate staging tenant first.
2. Retrieve every page of `GET /api/employees/list/?page=&start=&limit=`
   from the frozen Tenares source. Combine the `data` arrays into a single
   `{"success":true,"totalCount":187,"data":[...]}` envelope (187 is only an
   example; use the actual total). Keep the same total on every page; sort by
   ID, verify no omissions/duplicates, and retain the extract in private storage.
   No date or limit filter applies to employee master data.
3. Preserve trimmed title/department strings by default. Create/activate all
   distinct names via Portal employee title/department catalogs before import;
   alternatively apply an approved explicit remap to the frozen input.
   A preview lists missing names and never creates catalogs. Do not guess
   a remap or rename duplicate display names.
4. Prepare an existing tenant audit user (UID) before applying the employee
   import. Reconcile pre-existing unmapped employees explicitly; do not infer
   identity from name or legacy numeric ID. If the only unmapped records are
   known, distinct audit/admin or other reviewed employees, set
   `employee_reconciled_existing = true` after recording that review.
   Otherwise stop for manual reconciliation.
5. Build the operations binary from the API version supporting the contract:

   ```sh
   cd /path/to/emsys-api
   make build-cli
   ```

Add these values to the private importer TOML (keep existing Postgres and Mongo
connection settings):

```toml
[mongo]
# Existing uri, db, username, password remain here
company_id = "TARGET_COMPANY_OBJECT_ID"
registry_db = "clientdb"

[admin]
uid = "EXISTING_TENANT_ADMIN_UID"

[transfer]
upsert_key = "oldID"
employee_cli = "/absolute/path/to/emsys-api/bin/emsys-cli"
employee_extract = "/restricted/storage/employees.json"
# employee_actor_uid = "EXISTING_TENANT_USER_UID" # Optional override for a separate audit actor
employee_reconciled_existing = false
```

The configured administrator UID is the default employee audit actor; the optional
legacy actor setting overrides it. The company ID must resolve to exactly the configured tenant database. The subprocess
receives the same Mongo URI and registry as the importer through its environment;
its config-loading mode disables unrelated .env discovery. The configured URI
determines whether it is a staging or production target. It must point to staging
during rehearsal. Use the explicit Go binary path to avoid confusing it with the
Rust CLI. No credentials are written into reports or command arguments.

## Preview and apply

```sh
pg2mongo -c db.toml transfer employee --dry-run
pg2mongo -c db.toml transfer employee
```

Or override the input and report:

```sh
pg2mongo -c db.toml transfer employee --input /restricted/employees.json --dry-run \
  --report /restricted/employee-preview.json
```

Without `--report`, preview/apply each writes a separate JSON report beside the
extract. Review its totals, branch/catalog coverage, duplicate names and IDs,
normalization problems, missing mappings, unmapped target IDs and extract SHA256.
Errors stop the import. Applying performs a fresh API preview before writes,
using the same frozen bytes for both operations. Successful reports contain the
actual EMSYS ID mapping rows. On interruption, preserve the report and retry the
same input: complete rows report `existing`, with zero new employees on a clean
rerun. Back up the mapping collection with the tenant DB.

## Full import by date

```sh
pg2mongo -c db.toml transfer all --start-date 2022-01-01 --end-date 2026-12-23 -v
```

The date window remains unchanged for historical entities; employees use the
entire frozen extract. Alternatively pass `--employee-input FILE` and optionally
`--employee-report FILE` to override configured paths. A positive `--limit` on
`all` applies only to other entities; individual employee imports reject limits.
For a full read-only preview, prerequisite branches, customers, and employee
mappings must already exist in staging; previews cannot invent target IDs.

Deliveries, invoice supervisors/receivedBy and invoice-linked journal employee
references resolve through the company-scoped Tenares mapping. Missing mappings
or missing employee targets fail rather than silently using a coincident numeric
ID. Pickups still omit obsolete employee fields: the new API requires separate
daily-route attribution, which this import does not invent. Daily routes, loans,
complaints and inventory remain separate migrations. Do not post employee loan
balances or link users as part of this migration.

## Acceptance

Rehearse on a disposable replica set with a prepared audit user; review the
employee preview, apply, edit a mapped employee through the Portal, and rerun.
Confirm stable IDs, no duplicates, no employee cost/legacy ID field, expected
phone/address/branch shapes, and unchanged Portal edits. Import a delivery and
invoice referencing a mapped ID different from its source ID; verify both resolve
to the actual EMSYS employee. Verify missing mapping failures and interruption
recovery before the final offline cutover.
