# Migrate a company

## Quick start — existing setup

Use your existing `db.toml` and Python environment with the updated Rust CLI. The company
must already be registered; the setup commands also work after recreating its tenant
database. First-time installation and configuration are explained below.

From your current workstation, run:

```bash
cd /Users/hectorm/Workspace/emsys-cli
git switch dev
git pull --ff-only
make install-cli

cd /Users/hectorm/Workspace/tools/packages/pg2mongo
git switch dev
git pull --ff-only
source .venv/bin/activate
export PATH="/usr/local/bin:$PATH"

pg2mongo transfer branch
pg2mongo transfer user
pg2mongo prepare-admin

pg2mongo transfer all \
  --start-date 2026-11-01 \
  --end-date "$(date +%F)"

pg2mongo check-target
```

This imports November 1 through today, with progress displayed automatically.
The full run imports only customers referenced by its invoices and pickups.
Use `pg2mongo transfer customer` separately when you want the entire customer catalog.
For a retry, keep the same date window and snapshot directory. For a new source
cutoff, choose a fresh `transfer.snapshot_dir` in the same private `db.toml`.
Tools checks the Rust activity source capability before starting writes; an older
binary stops immediately with `make install-cli` instructions.

For an exact retry, retain the original end date rather than expanding it to a
new day. See [rerun safety by importer](RERUN_SAFETY.md): identities are reused,
existing financial values are preserved, and conflicts stop for reconciliation.
The [validation report](IMPORT_VALIDATION.md) records the complete local import,
unlimited replay, source-total checks and regression results for this workflow.

## Detailed setup

Rehearse on a disposable tenant first. Freeze and back up the source and target; keep legacy sync and staff writes off until validated.
Replace the company ID, Firebase UID/email and dates with your actual values.

### 1. Install

From **emsys-cli** (the separate Rust repository):

```bash
git switch dev
git pull --ff-only
make install-cli
```

The Make target installs `/usr/local/bin/emsys-cli`, matching the old Go location.
Existing `PREFIX`, `BINDIR`, and `SUDO` overrides remain available.

From **tools/packages/pg2mongo**:

```bash
git switch dev
git pull --ff-only
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
```

No deployed EMSYS API, API URL, bearer token, auth login or Go helper is required.
The Rust executable connects directly using your existing MongoDB/Firebase credentials.
For an already registered company, keep its ObjectID in the existing db.toml.
For a fresh company, use `emsys-cli --config ./db.toml tenant create --name COMPANY_NAME --db-name COMPANY_DB`.

### 2. Configure db.toml once

From **tools/packages/pg2mongo**, keep your existing `db.toml`. If you don't
have one, copy `db.example.toml`. Use your existing PostgreSQL and MongoDB
credentials. Set or add the relevant fields below to their existing sections:

```toml
[mongo]
db = "COMPANY_DB"
company_id = "COMPANY_OBJECT_ID"
registry_db = "clientdb"

[admin]
name = "ADMIN_NAME"
uid = "ADMIN_FIREBASE_UID"
email = "ADMIN_EMAIL"
branch_id = 1
service_account = "/private/firebase-adminsdk.json"
```

Keep your existing PostgreSQL, MongoDB and local Firebase service-account settings.
Every migration source is read from PostgreSQL; no legacy server URL or session is needed.
Set `[transfer] employee_cli = "/usr/local/bin/emsys-cli"`. Tools passes the selected
existing db.toml to Rust, so no duplicate credentials/configuration are needed.
The Firebase credential needs the same IAM authority as the former Go workflow.
The configured audit user must be active in the selected tenant. API URL/token
fields are ignored by the migration path.

You do **not** need to set extract paths or create export files; remove old
placeholder `*_extract` settings, or keep real frozen file overrides if desired.

```bash
pg2mongo test-connection
pg2mongo init-indexes
```

### 3. Prepare the administrator

From the importer directory:

```bash
pg2mongo transfer branch
pg2mongo transfer user
pg2mongo prepare-admin
```

Administrator preparation uses the local Firebase Admin SDK credential file and
MongoDB directly. Verify the prepared administrator through the Portal separately.

```bash
pg2mongo check-target --setup-only
pg2mongo transfer employee --dry-run
```

Review the employee report and its `catalogActions`. Existing title/department names
are reused when only capitalization differs. Missing source labels are preserved
and added to the tenant catalogs during apply; inactive or ambiguous catalog
entries still block import. No role or permission remapping is performed.
When the only unmapped employee is the prepared administrator, set
`employee_reconciled_existing = true` in the existing `[transfer]` section.

### 4. Import everything

From the importer directory, run:

```bash
pg2mongo transfer all --start-date 2026-11-01 --end-date "$(date +%F)"
```

Every transfer step shows progress. Validation and import have separate labels;
record counts advance as rows complete, and bulk/activity counts advance after
the corresponding batch succeeds. Scans without a known total show a processed
count. The CLI saves private reports automatically.

Rebuild the Rust CLI with `make install-cli` after updating it: tools consumes
its live employee progress on stderr while keeping the final JSON report separate.
An already-running migration keeps its loaded code; do not restart it merely to
change the display. The new progress appears on the next invocation.

### 5. Start using the company

From the importer directory:

```bash
pg2mongo check-target
```

Restart the API, log in as the configured administrator, and verify the imported invoice totals, labels,
balances and journals against the source before releasing staff.

---

## Reference: What `pg2mongo transfer all` does

The CLI checks the tenant, reads PostgreSQL, and captures private source checkpoints
and activity batches automatically, and runs these imports in order. Source snapshots and
reconciliation reports are saved privately by the CLI.

| Order | Import | What is imported |
| --- | --- | --- |
| 1 | Branches | All PostgreSQL branches used by the company. |
| 2 | Cities | PostgreSQL city reference catalog. |
| 3 | Users | PostgreSQL user records; existing users are not overwritten. |
| 4 | Employees | PostgreSQL employees and durable identity mappings. |
| 5 | Predefined routes | PostgreSQL pickup coverage routes (not daily routes). |
| 6 | Invoice descriptions | PostgreSQL invoice-description shortcut catalog. |
| 7 | Customers | Only senders/receivers referenced by the selected invoices and pickups, preserving each original balance and name. |
| 8 | Containers | PostgreSQL containers, preserving source identities. |
| 9 | Deliveries | PostgreSQL delivery records through the end date, plus every delivery referenced by the selected invoices, including scheduled future deliveries. |
| 10 | Income statements | PostgreSQL income statements in the modification-date window; invoice-linked dependencies may also be imported. |
| 11 | Invoices | Completed, non-void invoices in the modification-date window, their authoritative details, printed pieces and selected balanced journal entries. |
| 12 | Pickups | All open appointments, including those outside the selected month. |
| 13 | User activity | PostgreSQL activity within the selected calendar month. |

The full run imports only customers needed by its invoices and pickups. Invoice
customers use the exact modification-date window and invoice limit selected for
this run; pickup customers follow the pickup scope (the complete open backlog
by default, including appointments outside the invoice date window). Full-catalog
customer snapshots are never reused for this scoped step. Use the standalone
`pg2mongo transfer customer` command when you intentionally want every customer.

Customer duplicates remain separate, even when names or phones match. Missing
names are preserved as empty strings as in the old importer; blank/placeholder
names and duplicate contact groups are informational report findings. Previously
merged target identities require explicit reconciliation before any customer writes.

Historical invoice lines preserve the original billed `amount` as `total`, even
when unit price is zero or `quantity × price` differs. Missing quantities remain
absent and blank descriptions stay blank. Original overpayment balances and
legacy paid statuses (including `CHECK`) are preserved; invoice arithmetic and
balanced journal checks still apply. Moved barcodes retain their actual container
and historical delivery references, even when those containers differ.

Legacy chart identities are mapped to the seeded posting chart explicitly:
`CASH` (1) → `CASH ON HAND` (1), `SALES` (6) → `SALES` (4), and
`SALES DISCOUNTS` (18, revenue) → `SALES DISCOUNTS` (3, contra-revenue).
Amounts and source journal line IDs are retained; receivable and discount debits
are excluded from the cash-receipt amount. Other account matches require a
unique posting name/type. Ambiguous or missing accounts still block the import.

Invoice numbers retain their exact source spelling. Whitespace variants with
different source IDs remain separate, matching the exact unique-number index;
an exact duplicate number or conflicting source ownership still blocks import.

Activity actors resolve through the imported numeric user IDs. Source-owned
events without an actor ID remain unattributed; they are never assigned to the
administrator. Events without a document ID retain their original text and are
reported as informational findings. Missing descriptions or genuinely unresolved
source actors still require review. Raw source metadata and decimal amount text
are retained and verified after import, and repeated batches reuse their IDs.

After importing, the importer runs the Rust CLI tenant migration to reconcile fields,
indexes and sequences. It stops at the first failed resource; earlier writes
may have committed. It prints invoice exclusions automatically and blocks
invalid identities, references, amounts or other preflight errors. It does not
replay payments, migrate unsupported histories or certify readiness on its own.

Always specify dates for a one-month migration. Without dates, invoices and income statements resume from their stored timestamps (or January 2022), deliveries include history through today, and user activity uses all history unless a frozen input is configured.

The one-month window is inclusive. Invoice and income statement filters use
source modification dates (UTC); activity uses its own date filter. Master
data other than invoice customers, and necessary pickup customers, are not restricted to that month.

Unsupported histories include standalone journals, void/pending invoices, loans, documents, inventory, daily routes and historical invoice activity/tracking. Review exclusions and complete any required separate imports before cutover.

Run first against a disposable tenant. A global dry run cannot resolve
dependent records that do not exist yet on a fresh target.

## Reference: Individual imports and recovery

Run these only when importing an individual resource or retrying a failed step:

```bash
pg2mongo transfer branch
pg2mongo transfer tables --tables city
pg2mongo transfer user
pg2mongo transfer employee
pg2mongo transfer predefined-route
pg2mongo transfer invoice-description
pg2mongo transfer customer  # Standalone action: imports ALL customers.
pg2mongo transfer container
pg2mongo transfer delivery --start-date 1900-01-01 --end-date 2026-11-30
pg2mongo transfer income-statement --start-date 2026-11-01 --end-date 2026-11-30
pg2mongo transfer invoice --start-date 2026-11-01 --end-date 2026-11-30
pg2mongo transfer pickup
pg2mongo transfer user-activity --start-date 2026-11-01 --end-date 2026-11-30
```

After individual imports, run `emsys-cli --config ./db.toml db migrate --company COMPANY_OBJECT_ID` using the Rust CLI.

Add `--dry-run` to any individual command to validate without target writes.
If an error occurs, correct it and retry using the same dates and snapshots.
Earlier steps may have committed. A new frozen cutoff requires a new
`transfer.snapshot_dir`; do not delete the old reconciliation evidence.
If the activity report shows reviewed anomalies, use `--approve-anomalies`
on that resource; never approve unexplained errors. For a separate whole-source coverage audit, use `pg2mongo audit-source`. It reports excluded rows and exits nonzero if there are exclusions.

## Reference: Administrator recovery

If the configured administrator email already belongs to an imported user,
preparation stops rather than silently relinking it. Reconcile the original
identity using the authorized API/Portal identity workflow, preserving its
legacy ID, branch, role and active employee link. Retry with the same verified
identity. If a distinct authorized bootstrap administrator is needed, configure
that identity under `[admin]` for preparation; don't rename an existing user or
grant another company's identity access. After explicit reconciliation, using the Rust CLI:

```bash
emsys-cli user sync-firebase --company COMPANY_OBJECT_ID --uid ADMIN_FIREBASE_UID
```

Reconcile other unmapped employees instead of bypassing the employee review.
Verify label/sequence settings, tenant isolation and new invoice and payment
workflows in rehearsal. Open today's closeout through the Portal before launch.

## Reference: Administrator preparation recovery

Use the current `dev` revisions of the API, Rust CLI and tools repositories and rebuild `emsys-cli`
as shown in step 1 before retrying a failed preparation. The command checks the
registered company ID, verifies the Firebase UID/email, and merges the existing
Firestore profile without deleting unrelated fields. A profile or Auth claim
linked to another company is rejected before tenant preparation.

If the command reports an invalid result, it may already have written records.
Verify the target and existing administrator before retrying with the same
configuration. Older CLI versions may have replaced the Firestore profile:
compare it to a trusted backup and reconcile missing fields explicitly. The
updated command restores a missing UID from the verified identity, not other
previously deleted profile data.

## Reference: Administrator overrides

The normal commands read `[admin]` from db.toml. Optional flags override values
for that invocation only:

```bash
pg2mongo prepare-admin --admin-name ADMIN_NAME --admin-uid ADMIN_FIREBASE_UID --admin-email ADMIN_EMAIL --admin-branch-id 1
pg2mongo --admin-uid ADMIN_FIREBASE_UID transfer all --start-date 2026-11-01 --end-date 2026-11-30
pg2mongo check-target --admin-uid ADMIN_FIREBASE_UID
```

The configured administrator UID is the default expected employee migration audit
actor. `transfer.employee_actor_uid` can assert a distinct authorized audit user.
The Rust CLI resolves the configured audit UID to an active user in the selected
tenant; an explicit actor flag must match that configuration. No ID token is required.
Historical pickup creator fallback stays opt-in through
`transfer.pickup_actor_uid`; the CLI does not attribute unknown legacy actions
to the administrator automatically.

## Example: Tenares

Use the same workflow above with these tenant-specific settings:

```toml
[mongo]
db = "tenaresdb"
company_id = "TENARES_COMPANY_OBJECT_ID"

[admin]
name = "elk"
uid = "ELK_FIREBASE_UID"
email = "ELK_FIREBASE_EMAIL"
branch_id = 1
```

Use the actual Firebase identity and imported branch, not placeholder values.
The administrator and database name are not global defaults. Existing migration
mappers are based on the legacy Tenares source contracts (including branch and
source-system mappings); other companies must satisfy those contracts or have
their mappings reviewed before import.

[Technical reference and recovery procedures](docs/migrations/) ·
[Historical audits](docs/audits/)

## Native Rust port limitations

Native Rust now converts existing target loan/loan-transaction ObjectIDs to numeric
IDs and updates transaction/journal references, counters and audit records atomically.
Amounts, timestamps and financial lifecycle fields are preserved. This converts
existing target history; it does not add PostgreSQL loan imports to `transfer all`.

From this importer directory, preview the conversion using the same db.toml:

```bash
emsys-cli --config ./db.toml db migrate-loan-ids --company COMPANY_OBJECT_ID
```

After reviewing its ID mapping, add `--apply` to commit it. Normal `db migrate`
also performs the conversion, including the final migration used by tools.
Keep staff and legacy writes stopped during preview/apply. Apply rebuilds its
mapping from a fresh transaction snapshot. Invalid identities/dangling references
and exhausted uint32 sequences block the conversion before writes. The rewrite
is bounded to 20,000 source/reference records, 32 MiB and 45 seconds per atomic
attempt. Already numeric histories use a counter-only path.

Old route/crew references remain blocked before general migration writes.
Do not treat a successful connection check as migration/cutover certification.
The implementation was compile-checked only; no tests or live migrations were run.
