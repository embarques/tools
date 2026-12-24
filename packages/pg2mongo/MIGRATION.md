# Migrate a company

Rehearse on a disposable tenant first. Freeze and back up the source and target; keep legacy sync and staff writes off until validated.
Replace the company ID, Firebase UID/email and dates with your actual values.

## 1. Install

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

Deploy the matching API revision before running these commands. The API image
no longer includes a Go CLI. Remove or replace any previously installed Go binary;
The importer rejects the retired executable before invoking migration work.

## 2. Create the company

Configure the target API and Firebase operator ID token in a private `.env` (or
export them in your shell). There is no separate CLI login or saved session:

```dotenv
EMSYS_API_URL=https://YOUR_TARGET_API_HOST/v1
EMSYS_API_TOKEN=YOUR_FIREBASE_OPERATOR_ID_TOKEN
```

Then run:

```bash
emsys-cli db ping
emsys-cli tenant create --name "COMPANY_NAME" --db-name COMPANY_DB
```

Save the company ObjectID. Do not create or drop a database manually.

## 3. Configure db.toml once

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

[legacy]
base_url = "https://YOUR_LEGACY_API_HOST"
# If required, use the actual authorized legacy session:
# authorization = "Bearer LEGACY_TOKEN"
# cookie = "sessionid=LEGACY_SESSION"

[api]
base_url = "https://YOUR_TARGET_API_HOST/v1"
access_token = "YOUR_FIREBASE_OPERATOR_ID_TOKEN"
```

Use the actual imported branch ID and URLs. Keep db.toml private. Firebase Admin SDK
credentials belong only on the deployed API host. No API checkout is needed.
In `[transfer]`, set `employee_cli = "emsys-cli"` (or the installed Rust path).
The same configured Firebase token authenticates tools' own HTTP requests and all
Rust migration subprocesses. Precedence is a nonempty exported `EMSYS_API_TOKEN`,
then `api.access_token` in db.toml, then `transfer.cli_env_file` or automatically
found `.env`. Set the optional `cli_env_file = "/private/emsys-cli.env"` only when
you already keep the token in a separate private environment file. No additional
file is required. `api.base_url` selects the subprocess API even if the file names
another URL. Tokens are passed through environment only, never argv or reports.
The Rust migration path does not need Firebase client keys/project ID or a saved
refresh token. Missing credentials stop before requests; for HTTP 401 replace the
expired/invalid configured token and retry with the same frozen snapshots. HTTP
403 means the configured identity lacks the exact operator grant.
You do **not** need to set extract paths or create export files; remove old
placeholder `*_extract` settings, or keep real frozen file overrides if desired.

```bash
pg2mongo test-connection
pg2mongo init-indexes
```

## 4. Prepare the administrator

From the importer directory:

```bash
pg2mongo transfer branch
pg2mongo transfer user
pg2mongo prepare-admin
```

Administrator preparation shows progress while Rust calls the deployed API.
The trusted operator requires the exact Firebase `emsysOperations` grants for
`db.prepare`, `db.migrate`, `db.import-legacy-employees` and
`db.import-legacy-user-activities`, plus `db.ping`, `tenant.create`, `db.seed` and
`user.sync-firebase` when used. Tenant Administrator roles do not grant platform
access. The employee import actor must also exist in the selected tenant.

Verify administrator access through the Portal. Keep the configured migration
token authorized for the platform operations and required tenant API imports.

```bash
pg2mongo check-target --setup-only
pg2mongo transfer employee --dry-run
```

Review the employee report. Add missing titles/departments if reported.
When the only unmapped employee is the prepared administrator, set
`employee_reconciled_existing = true` in the existing `[transfer]` section.

## 5. Import everything

From the importer directory, run:

```bash
pg2mongo transfer all --start-date 2026-11-01 --end-date 2026-11-30
```

Wait for the command to finish successfully. The CLI prints its progress and saves private reports automatically.

## 6. Start using the company

From the importer directory:

```bash
pg2mongo check-target
```

Restart the API, log in as the configured administrator, and verify the imported invoice totals, labels,
balances and journals against the source before releasing staff.

---

## Reference: What `pg2mongo transfer all` does

The CLI checks the tenant, captures the required legacy API data and activity
batches automatically, and runs these imports in order. Source snapshots and
reconciliation reports are saved privately by the CLI.

| Order | Import | What is imported |
| --- | --- | --- |
| 1 | Branches | All PostgreSQL branches used by the company. |
| 2 | Cities | PostgreSQL city reference catalog. |
| 3 | Users | PostgreSQL user records; existing users are not overwritten. |
| 4 | Employees | Legacy API employee catalog and durable identity mappings. |
| 5 | Predefined routes | Legacy pickup coverage routes (not daily routes). |
| 6 | Invoice descriptions | Legacy invoice-description shortcut catalog. |
| 7 | Customers | Legacy customer records and identity mappings. |
| 8 | Containers | Legacy container catalog, preserving source identities. |
| 9 | Deliveries | PostgreSQL delivery records through the end date, including older references needed by invoices. |
| 10 | Income statements | PostgreSQL income statements in the modification-date window; invoice-linked dependencies may also be imported. |
| 11 | Invoices | Completed, non-void invoices in the modification-date window, their authoritative details, printed pieces and selected balanced journal entries. |
| 12 | Pickups | All open appointments, including those outside the selected month. |
| 13 | User activity | PostgreSQL activity within the selected calendar month. |

After importing, the CLI runs the API's tenant migration to reconcile fields,
indexes and sequences. It stops at the first failed resource; earlier writes
may have committed. It prints invoice exclusions automatically and blocks
invalid identities, references, amounts or other preflight errors. It does not
replay payments, migrate unsupported histories or certify readiness on its own.

Always specify dates for a one-month migration. Without dates, invoices and income statements resume from their stored timestamps (or January 2022), deliveries include history through today, and user activity uses all history unless a frozen input is configured.

The one-month window is inclusive. Invoice and income statement filters use
source modification dates (UTC); activity uses its own date filter. Master
data and dependencies are not restricted to that month.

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
pg2mongo transfer customer
pg2mongo transfer container
pg2mongo transfer delivery --start-date 1900-01-01 --end-date 2026-11-30
pg2mongo transfer income-statement --start-date 2026-11-01 --end-date 2026-11-30
pg2mongo transfer invoice --start-date 2026-11-01 --end-date 2026-11-30
pg2mongo transfer pickup
pg2mongo transfer user-activity --start-date 2026-11-01 --end-date 2026-11-30
```

After individual imports, run `emsys-cli db migrate --company COMPANY_OBJECT_ID` using the Rust CLI.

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
Before applying employee imports, configure the Firebase token for that expected UID.
The API derives the actual audit actor from authentication and rejects a mismatch;
the importer cannot impersonate a configured UID. Historical pickup creator fallback stays opt-in through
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
