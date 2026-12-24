# Migrate one company to EMSYS

Follow these steps in order. This guide uses **Tenares**, target database
**tenaresdb**, administrator **elk**, and **November 1–30, 2026** as an example
one-month import. Replace the dates, credentials and paths with your own values.
The date window is inclusive UTC and selects invoice and income-statement
**modification dates**, not invoice issue dates. Delivery import accepts years
only. Master data and the open pickup backlog are imported independently of the
invoice window. The Tenares-specific route and employee contracts require
review before use with another legacy company.

Use a frozen PostgreSQL copy, complete legacy API extracts, and a transaction-capable
MongoDB replica set or Atlas. Rehearse on an isolated target (e.g.
`emsys_codex_test`, separate registry, test Firebase identity) before applying
to the final company. Never run development tests against live databases.
Keep backups of the source, registry, and target. Stop ordinary staff writes and
legacy sync during the import; only the authorized migration operator should
write. Do not clear or repurpose an existing database/company to start fresh.

## 1. Install both tools

Run in Bash (Linux/macOS). Set the paths to your local checkouts.

```bash
export API_DIR="$HOME/projects/emsys-api"
export TOOLS_DIR="$HOME/projects/tools"

cd "$API_DIR"
git switch dev
git pull --ff-only
make install-cli
export PATH="/usr/local/bin:$PATH"
command -v emsys-cli
emsys-cli db prepare --help

cd "$TOOLS_DIR"
git switch dev
git pull --ff-only
cd packages/pg2mongo
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[test]'
export EMSYS_API_PATH="$API_DIR"
pg2mongo --version
pg2mongo check-models
python -m pytest -q tests
```

Use Python 3.11+ and the Go toolchain required by the API. Add
`export PATH="/usr/local/bin:$PATH"` once to your shell profile (e.g. `~/.profile`
or `~/.zprofile`) if needed. Use the **Go operations CLI** installed at
`/usr/local/bin/emsys-cli`, not the standalone Rust CLI. If the API contract
check fails, stop and reconcile the API revision rather than refreshing the
snapshot to bypass the check. Skipped opt-in tests are not a migration rehearsal.

## 2. Configure and provision the target

In the API checkout, configure the correct environment file and Firebase Admin
service account. Start from `.env.example` when needed; keep credentials private.
Set at least `MONGO_URI`, `MONGO_CLIENT_DATABASE` (usually `clientdb`) and
`FIREBASE_SERVICE_ACCOUNT_JSON`. In isolated codex rehearsals use
`APP_ENV=codex` and `.env.codex`; verify all Mongo/registry aliases point to
the disposable server. Use the matching API deployment/configuration for HTTP
imports. Verify the Mongo target before provisioning and both connections before importing.

Set the run parameters once in the migration shell:

```bash
export COMPANY_NAME="Tenares"
export TENANT_DB="tenaresdb"
export START_DATE="2026-11-01"
export END_DATE="2026-11-30"
export ADMIN_NAME="elk"
export ADMIN_UID="REPLACE_WITH_ELK_FIREBASE_UID"
export ADMIN_EMAIL="REPLACE_WITH_ELK_FIREBASE_EMAIL"
export MIGRATION_DIR="$HOME/migrations/tenares"
umask 077
mkdir -p "$MIGRATION_DIR"/{extracts,reports}

# Run the Go CLI from the directory containing its configured environment.
api_cli() { (cd "$API_DIR" && /usr/local/bin/emsys-cli "$@"); }
api_cli db ping
api_cli tenant create --name "$COMPANY_NAME" --db-name "$TENANT_DB"
```

Save the **company ObjectID** returned by `tenant create`:
```bash
export COMPANY_ID="REPLACE_WITH_NEW_COMPANY_OBJECT_ID"
```

Tenant creation registers the company and seeds roles, permissions, chart
accounts, barcode statuses, employee catalogs, reports and indexes. You do
not need to create the Mongo database manually in Studio 3T. If the name/database
is already registered or populated, stop and verify ownership and backups;
do not create a duplicate or drop it. For a rehearsal replace the name/database,
Firebase identity, and configuration before provisioning.

## 3. Create the private importer configuration

In the same shell:
```bash
cd "$MIGRATION_DIR"
# Only on a new run; do not overwrite an existing configured file.
if [ ! -e db.toml ]; then
  cp "$TOOLS_DIR/packages/pg2mongo/db.example.toml" db.toml
fi
chmod 600 db.toml
```

Edit `db.toml` to match this example, substituting actual values and absolute
paths. The source account should be read-only. The Mongo URI and registry
must match the API configuration and newly registered target.

```toml
[postgres]
server = "REPLACE_WITH_SOURCE_COPY_HOST"
port = 5432
db = "REPLACE_WITH_POSTGRES_COPY_DATABASE"
username = "migration_reader"
password = "REPLACE_ME"
schema_name = "public"

[mongo]
uri = "mongodb://REPLACE_WITH_MONGO_HOST:27017/?replicaSet=rs0&authSource=admin"
db = "tenaresdb"
company_id = "REPLACE_WITH_NEW_COMPANY_OBJECT_ID"
registry_db = "clientdb"
username = "REPLACE_ME"
password = "REPLACE_ME"

[transfer]
upsert_key = "oldID"
employee_cli = "/usr/local/bin/emsys-cli"
employee_actor_uid = "REPLACE_WITH_BOOTSTRAP_ADMIN_FIREBASE_UID"
employee_reconciled_existing = false
employee_extract = "/absolute/path/to/migrations/tenares/extracts/employees.json"
customer_extract = "/absolute/path/to/migrations/tenares/extracts/customers.json"
container_extract = "/absolute/path/to/migrations/tenares/extracts/containers.json"
pickup_extract = "/absolute/path/to/migrations/tenares/extracts/pickups.json"
predefined_route_extract = "/absolute/path/to/migrations/tenares/extracts/predefined-routes.json"
invoice_description_extract = "/absolute/path/to/migrations/tenares/extracts/invoice-descriptions.json"
user_activity_extract = "/absolute/path/to/migrations/tenares/extracts/user-activities"

[api]
base_url = "https://REPLACE_WITH_TARGET_API_HOST/v1"
```

For Atlas, use its full URI and leave separate username/password blank if
the URI already contains credentials. TOML does not interpolate shell variables; use literal values and absolute paths. The importer
searches `./db.toml`, then `~/db.toml`, then the `-c FILE` fallback.
A conflicting explicit path fails rather than silently selecting another tenant.
Run all `pg2mongo` commands below from `"$MIGRATION_DIR"`.

```bash
pg2mongo -v test-connection
pg2mongo check-target --setup-only
pg2mongo init-indexes
pg2mongo audit-source
```

If `audit-source` exits nonzero, review excluded categories and document
their disposition before authorizing the scoped import. It audits all dates,
not just the selected month. If setup-only fails, resolve seeds/indexes via
the API CLI for this company; never remove required uniqueness indexes.

## 4. Freeze the source extracts

From the same frozen legacy source, use an authorized legacy API session
to export every page. Do not export from the new EMSYS API. Save the following
files in `"$MIGRATION_DIR/extracts"`:

| File | Legacy endpoint / source | Scope |
|---|---|---|
| `employees.json` | `GET /api/employees/list/` | Complete catalog |
| `customers.json` | `GET /api/customers/list/` | Complete catalog |
| `containers.json` | `GET /api/containers/list/paginated/` | Complete catalog |
| `predefined-routes.json` | `GET /api/pickup/list_routes/` | Complete catalog |
| `invoice-descriptions.json` | `GET /api/invoices/list_descriptions_paginated/` | Complete catalog |
| `pickups.json` | `GET /api/pickup/sql/list_paginated/?completed=n` | Complete open backlog |

Combine paginated responses into one JSON object per resource
(`{"success": true, "totalCount": N, "data": [...]}`, with the actual numeric
count, not the literal N). Keep source IDs, fields, row counts, timestamps
and checksums. Verify pages contain no missing/duplicate IDs and the final
array matches the reported total. Retain complete source bytes outside Git.
Use source-proven container sequence high-water marks if old printed numbering
cannot be decoded. For user activity, export from the copied PostgreSQL source:

```bash
pg2mongo export-user-activities \
  --output-dir "$MIGRATION_DIR/extracts/user-activities" \
  --start-date "$START_DATE" --end-date "$END_DATE"
```

The output directory must be new. The exporter creates ordered JSON batches
and a manifest. Omit the activity dates only if you want all activity history.
Do not change exports between previews and apply.

## 5. Import branches, cities and legacy users

Import these before the administrator so that original numeric IDs exist and
the new user does not collide with them. Review each preview before applying it.

```bash
pg2mongo transfer branch --dry-run
pg2mongo transfer branch
pg2mongo transfer tables --tables city --dry-run
pg2mongo transfer tables --tables city
pg2mongo transfer user --dry-run
pg2mongo transfer user
```

Verify branch IDs/codes against the source (Tenares usually 1/NY, 2/RD).
Confirm the legacy users have their expected IDs and email addresses.
Legacy user import is insert-only; it does not link Firebase identities or
assign administrator permissions.

## 6. Prepare the administrator before dependent imports

Use an existing, enabled Firebase identity in the correct Firebase project.
If elk already exists in Firebase, reuse the verified UID/email; do not create
a duplicate account or reset the password. If it does not exist, an authorized
Firebase administrator must create the identity first (for example through
Firebase Console). Rehearse with a separate identity: relinking a live UID
changes its portal company profile/claim.

**If the imported legacy user already has elk's email, do not use that email
with `db prepare`.** It intentionally refuses to create a duplicate identity.
Instead, use a distinct authorized bootstrap administrator UID/email for the
following command and the import audit token. Keep elk's existing numeric user
ID and link it after employee import (Step 9). If elk's email is not already
present in the target, use elk directly.

```bash
# Select an actual imported branch, not a newly invented branch.
export BRANCH_ID=1
export BOOTSTRAP_UID="$ADMIN_UID"
export BOOTSTRAP_EMAIL="$ADMIN_EMAIL"
export BOOTSTRAP_NAME="$ADMIN_NAME"
# For the existing-email case, replace the three BOOTSTRAP_* values with
# the distinct authorized bootstrap identity before executing.
api_cli db prepare --name "$COMPANY_NAME" --db-name "$TENANT_DB" \
  --resume --branch-id "$BRANCH_ID" \
  --admin-uid "$BOOTSTRAP_UID" --admin-email "$BOOTSTRAP_EMAIL" \
  --admin-name "$BOOTSTRAP_NAME"
```

This scopes migrations to the registered company and creates the protected
`Administrador`, its active linked employee and Firebase company profile.
Record the returned numeric user/employee IDs and `firebaseLinked: true`.
On a partial failure, fix the cause and retry the same command with the same
flags. Do not use `user create` as a substitute or create a second admin to
recover from a failed Firebase link.

Restart the target API so registry and authorization caches reload. Sign in as
the bootstrap administrator on the target Portal. Verify the correct company,
branch, and complete permissions. Create/activate any missing employee title
and department names from the frozen employee extract in the Portal catalogs.
Obtain an authorized Firebase **ID token** for this logged-in tenant user
using your approved authentication flow (not a refresh token or service-account
credential). The API-backed imports require it:

```bash
read -rsp "Paste the tenant Firebase ID token: " EMSYS_API_TOKEN
echo
export EMSYS_API_TOKEN
```

Update `transfer.employee_actor_uid` in db.toml to the actual bootstrap UID.
The employee importer intentionally reports the native bootstrap employee as
unmapped. If it is the only unmapped target employee, record that review and
set `employee_reconciled_existing = true`. If there are other unmapped
employees, reconcile them before proceeding. Check the target company identity
before each write independently of the token.

## 7. Import master data

Execute each preview, inspect its private report, then apply the paired command.
Do not execute the next command if the previous command fails or the report has
unresolved findings. Reports default beside the extracts.

```bash
pg2mongo transfer employee --dry-run
pg2mongo transfer employee

pg2mongo transfer predefined-route --dry-run
pg2mongo transfer predefined-route

pg2mongo transfer invoice-description --dry-run
pg2mongo transfer invoice-description

pg2mongo transfer customer --dry-run
pg2mongo transfer customer

pg2mongo transfer container --dry-run
pg2mongo transfer container
```

Preserve the source-to-target employee/customer mapping collections. Review
duplicate customer identities, employee mappings, container sequence high-water
marks and catalog conflicts. The Tenares route catalog expects the nine reviewed
IDs 2, 3, 4, 5, 6, 7, 9, 10 and 13. Same-name route coverage updates require explicit
reviewed IDs (`--approve-update ID` on the route commands); do not guess.
Refresh an expired bearer token before retrying an API-backed transfer.

## 8. Import transactions and historical activity

Deliveries use entire years, not month filters. Import the older delivery
dependencies through the selected cutoff year; adjust the first year to the
earliest required legacy delivery (1900 below intentionally includes all
historical years up to the cutoff year, including later dates from the cutoff
year if present in the frozen source).

```bash
pg2mongo transfer delivery --start-year 1900 --end-year "${END_DATE%%-*}" --dry-run
pg2mongo transfer delivery --start-year 1900 --end-year "${END_DATE%%-*}"

pg2mongo transfer income-statement --start-date "$START_DATE" --end-date "$END_DATE" --dry-run
pg2mongo transfer income-statement --start-date "$START_DATE" --end-date "$END_DATE"

pg2mongo transfer invoice --start-date "$START_DATE" --end-date "$END_DATE" \
  --dry-run --report "$MIGRATION_DIR/reports/invoice-preview.json"
```

Review the manifest: scope, invoice/customer/employee links, exact printed
numbers, piece containers/status translations, detail money, journal account
semantics, balances, and excluded categories. Ensure historical closeouts
referenced by journals exist; if an older statement is missing, import its
reviewed modification-date window first and repeat the invoice preview.
Only after accepting the recorded non-void completed invoice and selected
journal scope:

```bash
pg2mongo transfer invoice --start-date "$START_DATE" --end-date "$END_DATE" \
  --approve-scope --report "$MIGRATION_DIR/reports/invoice-apply.json"

pg2mongo transfer pickup --dry-run
pg2mongo transfer pickup

pg2mongo transfer user-activity --dry-run
pg2mongo transfer user-activity
```

Pickups default to all open appointments. To import completed history as well,
supply an extract containing that history and add `--include-completed` plus
optional `--start-date/--end-date` to both pickup commands. Activity uses
the frozen activity export, not the invoice date window; inspect missing
descriptions/entity IDs and unresolved actors. The activity importer matches
exact unique usernames; imported users without those usernames need explicit
identity review, not guessed attribution. Only after review may you add
`--approve-anomalies` to the activity apply command.

The one-month import is not a complete historical cutover. It does not import
standalone journals, excluded transaction/account categories, void/pending
invoices, loans, inventory, daily routes, documents or all invoice comments/
activity/tracking history. Historical balances already include recorded
payments; never replay those payments. Do not invent bank clearance,
settlement or reconciliation approvals. Document required separate migrations
before go-live. The explicit commands above are preferred on a fresh tenant:
`transfer all` requires its prerequisites to exist and cannot simulate IDs
allocated by dry-run-only customer/employee imports.

## 9. Finish, verify elk and release the company

```bash
api_cli db migrate --company "$COMPANY_ID"
pg2mongo check-target --models-only
pg2mongo check-target --admin-uid "$BOOTSTRAP_UID"
api_cli db audit-quality --database "$TENANT_DB"
```

Migration is company-scoped and reconciles fields/indexes and container
sequences after the dependent imports. Restart the target API again.

If elk was the bootstrap administrator, the required employee link is already
created. If you used a separate bootstrap identity because elk was a legacy
user, sign in as that authorized operator. Preserve elk's imported numeric
user ID: explicitly update the existing user through the authorized Portal
or Users API with the verified Firebase UID, correct email, active status,
imported branch and `Administrador` role. Link exactly one active employee
to that user (review the employee's legacy mapping; don't assume matching
numeric IDs). The employee-link endpoint is
`PUT /v1/employees/{employeeId}/user-link` with
`{"userId": <numeric tenant user ID>}`, authorized for this tenant. Then:

```bash
api_cli user sync-firebase --company "$COMPANY_ID" --uid "$ADMIN_UID"
pg2mongo check-target --admin-uid "$ADMIN_UID"
```

Log out and sign in as elk to refresh the Firebase claim. Verify the actual
tenant profile and role in the Portal (or `GET /v1/users/me`), not only the
database check. Do not expose data to the old company or remove the distinct
bootstrap user without reviewing the audit history and operator access.

Before releasing staff:

- Compare source/target counts with the same scope; verify invoice amounts,
  balances, details, mixed-container labels/statuses, journal source keys and
  per-account totals, closeouts, customers and employee mappings. Reconcile
  skipped items and verify replay in staging.
- Verify branch label prefixes/default statuses, container sequences, role
  grants, login, tenant isolation and readback in Portal. Check that another
  tenant cannot access the data.
- Establish today's closeout through the application. Review historical open
  closeouts; do not fabricate settlement or assign old journals to today.
- Configure vehicles, daily routes, staff permissions and inventory as needed;
  those separate setups are not performed automatically. In staging, verify
  a new invoice, reservation, scan/status change and payment eligibility.
- Keep the final pre-import backup, manifests and crosswalks. Resolve every
  blocking report and required scope exclusion before allowing business writes.

If a step fails, retain the report, correct the issue, and rerun that step
with the same frozen extract and explicit dates while the tenant is offline.
Earlier steps may already be committed. Do not restore over live staff writes.
Only after staging succeeds should you repeat this workflow with the approved
final target and source cutoff. No command in this guide automatically
performs the live cutover.

Technical references: [migration contracts](docs/migrations/) and
[historical audit reports](docs/audits/).
