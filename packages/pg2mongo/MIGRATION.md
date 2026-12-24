# Migrate one company

Example: **Tenares** / **tenaresdb** / administrator **elk** /
**2026-11-01 to 2026-11-30**. Change the dates, paths, company ID and Firebase
identity to your actual values.

Use a frozen PostgreSQL copy and MongoDB replica set or Atlas. Back up both
databases; rehearse on a disposable tenant with a test Firebase identity.
Disable staff writes and legacy sync. Stop on errors; review every dry run before apply.

## 1. Install the tools

In the API repository:

```bash
git switch dev
git pull --ff-only
make install-cli
emsys-cli --help
```

The Go CLI is installed in `/usr/local/bin`. If necessary, add that directory
to your shell profile's PATH. Use this binary, not the standalone Rust CLI.

In the tools repository:

```bash
git switch dev
git pull --ff-only
cd packages/pg2mongo
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
pg2mongo --version
```

## 2. Create the company

From the **API repository**, with your existing API `.env` (MongoDB, registry
and Firebase Admin credentials) configured for the intended environment:

```bash
emsys-cli db ping
emsys-cli tenant create --name "Tenares" --db-name tenaresdb
```

Save the returned company ObjectID. The CLI creates and seeds the database;
do not create it manually. If the database already exists or is registered,
stop and resolve ownership before proceeding.

## 3. Configure db.toml

Return to `tools/packages/pg2mongo`. If you already have `db.toml`, edit it;
otherwise create it once from the example:

```bash
if [ ! -f db.toml ]; then cp db.example.toml db.toml; fi
chmod 600 db.toml
```

Set these fields in your existing TOML (keep your actual connection credentials):

| Section | Fields |
| --- | --- |
| `postgres` | Server, port, frozen source database, username, password, schema |
| `mongo` | URI, credentials, `db = "tenaresdb"`, `company_id` = returned ObjectID, `registry_db` = your registry |
| `transfer` | `employee_cli = "/usr/local/bin/emsys-cli"`, employee actor UID, extract paths |
| `api` | `base_url` = target API URL including `/v1` (e.g. `https://api-dev.embarqueros.com/v1` for dev) |

Use `db.example.toml` for exact fields and absolute extract paths. Keep credentials out of Git.

**pg2mongo uses db.toml, not connection environment variables.** Search order:
current directory, home directory, then optional `-c /path/to/db.toml` fallback.
The Go CLI reads the API configuration separately. Only the temporary Firebase
ID token (Step 6) is required as an importer environment variable.

```bash
pg2mongo -v test-connection
pg2mongo check-target --setup-only
pg2mongo init-indexes
pg2mongo audit-source
```

Verify both database names before continuing. If the audit reports excluded
records, review and record their disposition before approving the scoped import.

## 4. Prepare the extracts

Export all pages from the frozen **legacy** API into private JSON files.
Each extract must have `success: true`, the actual `totalCount`, and the
complete `data` array. Reconcile counts and IDs; keep the original files.

| TOML field in `[transfer]` | Legacy endpoint |
| --- | --- |
| `employee_extract` | `/api/employees/list/` |
| `customer_extract` | `/api/customers/list/` |
| `container_extract` | `/api/containers/list/paginated/` |
| `predefined_route_extract` | `/api/pickup/list_routes/` |
| `invoice_description_extract` | `/api/invoices/list_descriptions_paginated/` |
| `pickup_extract` | `/api/pickup/sql/list_paginated/?completed=n` |

Export the month's user activity directly from PostgreSQL to a **new** private
directory and set `transfer.user_activity_extract` to that same directory:

```bash
pg2mongo export-user-activities --output-dir /absolute/private/user-activities \
  --start-date 2026-11-01 --end-date 2026-11-30
```

## 5. Import branches, cities and users

Run from the directory containing your `db.toml`, with the Python venv active.

```bash
pg2mongo transfer branch --dry-run
pg2mongo transfer branch
pg2mongo transfer tables --tables city --dry-run
pg2mongo transfer tables --tables city
pg2mongo transfer user --dry-run
pg2mongo transfer user
```

Verify the imported branch IDs and existing users before creating the administrator.

## 6. Create the administrator

From the **API repository**, with elk's existing enabled Firebase UID and email
and the correct imported branch ID (1 is an example):

```bash
emsys-cli db prepare --name "Tenares" --db-name tenaresdb \
  --resume --branch-id 1 \
  --admin-uid "ELK_FIREBASE_UID" --admin-email "ELK_FIREBASE_EMAIL" \
  --admin-name "elk"
```

This prepares the company, Administrator role, linked employee and Firebase
profile. If elk is not registered in Firebase, create the identity in Firebase
first. If elk's email is already on an imported legacy user, use a separate
authorized bootstrap administrator here, then link elk's existing record in
Step 9. Never create a duplicate user or repoint a production Firebase identity
during a rehearsal. Retry a partial preparation with the same command.

Restart the target API and log in to the Portal as the prepared administrator.
Verify the correct company. Create/activate any missing employee title and
department catalog entries from your extract.

In `db.toml`, set `transfer.employee_actor_uid` to the prepared administrator's
Firebase UID. Review the bootstrap employee (the expected native, unmapped
employee); if it is the only unmapped target employee, set
`employee_reconciled_existing = true`. Reconcile any other unmapped records.

Return to the importer directory. Paste an authorized tenant Firebase ID token
from the logged-in account (not a refresh token or service account key):

```bash
read -rsp "Firebase ID token: " EMSYS_API_TOKEN; echo
export EMSYS_API_TOKEN
```

## 7. Import master data

Review each dry-run report before executing the apply command immediately below.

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

Resolve identity, catalog and sequence conflicts first. Refresh an expired
Firebase token before retrying a catalog import.

## 8. Import the history

Dates filter invoice and statement modification timestamps (inclusive UTC).
Deliveries import whole years for dependencies, master data is complete,
and pickups use the open backlog. Activity uses its own export.

```bash
pg2mongo transfer delivery --start-year 1900 --end-year 2026 --dry-run
pg2mongo transfer delivery --start-year 1900 --end-year 2026

pg2mongo transfer income-statement --start-date 2026-11-01 --end-date 2026-11-30 --dry-run
pg2mongo transfer income-statement --start-date 2026-11-01 --end-date 2026-11-30

pg2mongo transfer invoice --start-date 2026-11-01 --end-date 2026-11-30 --dry-run
```

Review the invoice manifest (including account mappings, amounts, label
ownership and exclusions). If older statements are referenced, import their
reviewed date ranges before retrying. Only after approving the scope:

```bash
pg2mongo transfer invoice --start-date 2026-11-01 --end-date 2026-11-30 --approve-scope

pg2mongo transfer pickup --dry-run
pg2mongo transfer pickup

pg2mongo transfer user-activity --dry-run
pg2mongo transfer user-activity
```

If completed pickups are required, supply the complete relevant extract and
use `--include-completed` on both pickup commands. Activity anomalies require
review before applying with `--approve-anomalies`. Do not guess actor identity.

## 9. Finalize and start using the company

From the **API repository**:

```bash
emsys-cli db migrate --company COMPANY_OBJECT_ID
emsys-cli db audit-quality --database tenaresdb
```

Restart the API. If a separate bootstrap administrator was needed, use the
authorized Portal/Users API to link elk's imported user to the verified
Firebase UID, active imported branch, Administrator role and exactly one active
employee; preserve the existing numeric user ID. Then run from the API repo:

```bash
emsys-cli user sync-firebase --company COMPANY_OBJECT_ID --uid ELK_FIREBASE_UID
```

(The sync command is only necessary for the separate-link case.)

From the importer directory:

```bash
pg2mongo check-target --models-only
pg2mongo check-target --admin-uid ELK_FIREBASE_UID
unset EMSYS_API_TOKEN
```

Before opening the company to staff:

- Log in as elk and verify company, branch, permissions and employee link.
- Reconcile source/target counts, payments, balances, journals, labels and
  container sequences; test invoice, scan and payment workflow in staging.
- Open today's closeout in the Portal. Configure daily routes, vehicles,
  inventory and staff permissions as required.
- Keep the backups, reports and mapping collections. Resolve every required
  scope exclusion before releasing the company.

**Coverage:** Completed non-void invoices, lines/labels and selected invoice
journals only; review exclusions (other journals, void/pending invoices, loans,
documents, inventory, routes and invoice history) before launch. Never replay
historical payments, invent approvals, or resync over staff writes.

If an import fails, fix the reported issue and repeat the same command with
the same frozen source and dates. Earlier imports may already be committed.
For field-level contracts or unusual conflicts, see [technical references](docs/migrations/).
