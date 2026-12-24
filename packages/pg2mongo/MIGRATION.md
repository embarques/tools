# Migrate Tenares

Example: database `tenaresdb`, administrator `elk`, November 2026.
Use a frozen source, a disposable rehearsal tenant first, backups, and no
staff writes or legacy sync until validation passes. Substitute your actual
company ID, Firebase UID/email and dates. Stop on errors.

## 1. Install

From **emsys-api**:

```bash
git pull --ff-only
make install-cli
```

From **tools/packages/pg2mongo**:

```bash
git pull --ff-only
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
```

## 2. Create the company

From **emsys-api**, using the API's existing target `.env`:

```bash
emsys-cli db ping
emsys-cli tenant create --name "Tenares" --db-name tenaresdb
```

Save the company ObjectID. Do not create or drop a database manually.

## 3. Configure db.toml once

From **tools/packages/pg2mongo**, keep your existing `db.toml`. If you don't
have one, copy `db.example.toml`. Use your existing PostgreSQL and MongoDB
credentials. Set or add the relevant fields below to their existing sections:

```toml
[mongo]
db = "tenaresdb"
company_id = "COMPANY_OBJECT_ID"
registry_db = "clientdb"

[legacy]
base_url = "https://YOUR_LEGACY_API_HOST"
# If required, use the actual authorized legacy session:
# authorization = "Bearer LEGACY_TOKEN"
# cookie = "sessionid=LEGACY_SESSION"

[transfer]
employee_cli = "/usr/local/bin/emsys-cli"
employee_actor_uid = "ELK_FIREBASE_UID"

[api]
base_url = "https://api-dev.embarqueros.com/v1"
# access_token = "FIREBASE_ID_TOKEN"
```

Use the actual source URL and target API URL. Legacy authorization must match
the legacy server's authentication scheme. Keep secrets in private db.toml.
You do **not** need to set extract paths or create export files; remove old
placeholder `*_extract` settings, or keep real frozen file overrides if desired.

```bash
pg2mongo -v test-connection
pg2mongo check-target --setup-only
pg2mongo init-indexes
pg2mongo audit-source
```

Review scope exclusions from the audit before approving the import.

## 4. Create elk

From the importer directory:

```bash
pg2mongo transfer branch
pg2mongo transfer user
```

From **emsys-api**, using elk's verified existing Firebase identity and actual
imported branch ID (1 is an example):

```bash
emsys-cli db prepare --name "Tenares" --db-name tenaresdb --resume \
  --branch-id 1 --admin-uid ELK_FIREBASE_UID \
  --admin-email ELK_FIREBASE_EMAIL --admin-name elk
```

If elk's email already belongs to an imported user, prepare a distinct authorized
bootstrap administrator instead and use its UID as `employee_actor_uid`;
link elk's existing record and active employee before launch.

Restart the API. Log in to the target Portal. Add any missing employee titles
and departments as reported by the employee preview. Set `api.access_token`
in db.toml to the logged-in tenant's Firebase ID token (or use the optional
`EMSYS_API_TOKEN` environment variable). After reviewing that the only unmapped
target employee is the prepared administrator's employee, set
`transfer.employee_reconciled_existing = true`. Reconcile other unmapped
employees rather than bypassing the review.

## 5. Import everything

From the importer directory, run:

```bash
pg2mongo transfer all --start-date 2026-11-01 --end-date 2026-11-30 \
  --approve-invoice-scope
```

The CLI reads legacy API pages and PostgreSQL, manages private snapshots and
reports automatically, then imports each resource in dependency order. The
selected dates apply to invoice/statement modification dates and PostgreSQL
activity dates. Complete master data, older delivery dependencies through the
cutoff and open pickups are also included. The flag approves completed
non-void invoices and selected journal scope; review the excluded categories
before using it. A full apply rehearsed on a disposable tenant is the recommended
first run; a global `--dry-run` cannot simulate dependent IDs on an empty tenant.

To import only one resource or retry a failed step:

```bash
pg2mongo transfer employee
pg2mongo transfer customer
pg2mongo transfer container
pg2mongo transfer predefined-route
pg2mongo transfer invoice-description
pg2mongo transfer delivery --start-date 1900-01-01 --end-date 2026-11-30
pg2mongo transfer income-statement --start-date 2026-11-01 --end-date 2026-11-30
pg2mongo transfer invoice --start-date 2026-11-01 --end-date 2026-11-30 --approve-scope
pg2mongo transfer pickup
pg2mongo transfer user-activity --start-date 2026-11-01 --end-date 2026-11-30
```

Add `--dry-run` to any individual command to validate without target writes.
If an error occurs, correct it and retry using the same dates and snapshots.
Earlier steps may have committed. A new frozen cutoff requires a new
`transfer.snapshot_dir`; do not delete the old reconciliation evidence.
If the activity report shows reviewed anomalies, use `--approve-anomalies`
on that resource; never approve unexplained errors.

## 6. Start using the company

The full import runs the company index/sequence migration automatically. If
running individual imports, run this from **emsys-api**:

```bash
emsys-cli db migrate --company COMPANY_OBJECT_ID
```

Then:

```bash
emsys-cli db audit-quality --database tenaresdb
```

If a separate bootstrap identity was used, link elk's existing imported user
to its verified Firebase identity, Administrator role, branch and exactly one
active employee in the authorized Portal/API; preserve its legacy ID. Sync:

```bash
emsys-cli user sync-firebase --company COMPANY_OBJECT_ID --uid ELK_FIREBASE_UID
```

Restart the target API. From the importer directory:

```bash
pg2mongo check-target --models-only
pg2mongo check-target --admin-uid ELK_FIREBASE_UID
```

Log in as elk. Compare source/target invoice counts, labels, balances and
journals. Verify label/sequence settings, tenant isolation and new invoice
and payment workflows in rehearsal. Open today's closeout through the Portal.
Only release staff after validation and needed separate imports succeed.

**Scope:** this does not migrate all standalone journals, void/pending invoices,
loans, documents, inventory, daily routes or all invoice activity/tracking.
Do not replay historical payments or invent approvals. Review exclusions and
separate required imports before cutover.

[Technical reference and recovery procedures](docs/migrations/) ·
[Historical audits](docs/audits/)
