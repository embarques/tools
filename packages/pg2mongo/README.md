
# pg2mongo

For a new company, follow [MIGRATION.md](MIGRATION.md), the single end-to-end operator guide. Normal imports automatically capture private source snapshots directly from the configured PostgreSQL database; manual extracts are optional overrides.
The existing transfer scope is not a complete accounting migration. Run
`audit-source`, `check-target --setup-only`, and the final administrator check.


Small, focused tool to transfer data from **Postgres** to **MongoDB** in a
clean, incremental, and developer-friendly way.

## Supported entities

| Command | Postgres source | Mongo collection |
|---------|----------------|------------------|
| `transfer all` | All entities (see below) | All collections |
| `transfer branch` | `branch` | `branches` |
| `transfer customer` | Complete frozen legacy customer extract | `customers`, `legacy_customer_id_mappings` |
| `transfer container` | Complete frozen legacy container extract and source sequence evidence | `containers` |
| `transfer delivery` | `vwdelivery_api` | `deliveries` |
| `transfer employee` | Frozen Tenares employee list JSON | `employees`, `legacy_employee_id_mappings` |
| `transfer income-statement` | `income_statement` | `income_statements` |
| `transfer invoice` | `vwinvoice_api` + `vwinvoice_details_api` + journals | `invoices`, `invoice_details`, `journals` |
| `transfer user-activity` | Frozen Tenares user_activities batches via EMSYS operations CLI | `activity_log` |
| `transfer predefined-route` | Frozen Tenares pickup-route catalog via EMSYS API | `predefined_routes` |
| `transfer pickup` | Frozen Tenares pickup list extract | `pickups` |
| `transfer user` | `auth_user` + `user_profile` | `users` |

## Collection naming

Multi-word MongoDB collection names use **snake_case**. Constants live in `pg2mongo/collections.py`:

| Collection / field | Name |
|------------|------|
| Invoice line items (collection) | `invoice_details` |
| Invoice detail refs (field on invoice doc) | `invoiceDetails` |
| Activity logs | `activity_log` |
| Income statements | `income_statements` |

Single-word collections (`invoices`, `customers`, `pickups`, etc.) stay lowercase without underscores.

---

## Features

- Reads config from **`db.toml`** (single config file)
- Supports **MongoDB replica sets** (`mongodb://`) and **MongoDB Atlas** (`mongodb+srv://`)
- Initializes Mongo indexes and counter sequences for a new database
- Transfers data using **date windows** (or year ranges for deliveries)
- Uses `updatedAt` in Mongo to **resume where it left off**
- `test-connection` command to verify Postgres and Mongo connectivity

---

## 1. Setup

```bash
git clone <your-repo-url> pg2mongo
cd pg2mongo

python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\Activate.ps1

pip install -e .
```

Verify installation:

```bash
pg2mongo --version
```

---

## 2. Configuration

pg2mongo uses **one config file**: `db.toml`. There is no `.env` support.

```bash
cp db.example.toml db.toml
# edit db.toml with your Postgres and Mongo credentials
```

| File | Purpose |
|------|---------|
| `db.example.toml` | Sample config → copy to `db.toml` |
| `db.toml` | Your real credentials (git-ignored) |

### How it is loaded

1. `./db.toml` — current working directory.
2. `~/db.toml` — user home directory.
3. `-c /path/to/db.toml` — explicit fallback if neither default exists.

A different explicit path is rejected when a higher-priority file exists, so a migration cannot silently use the wrong database. Run from the intended configuration directory (or remove the conflicting default after reviewing it). Use `pg2mongo -v test-connection` to see the selected file and database names. The package/project directory is no longer searched implicitly.

```bash
# Auto-discover db.toml (most common)
pg2mongo test-connection

# Explicit path (useful when running from another directory)
pg2mongo -c packages/pg2mongo/db.toml test-connection
```

---

### Option A — Replica set (default in example file)

Use a base URI **without** credentials. Set `username` and `password` separately — they are injected automatically.

```toml
[postgres]
server = "embserver.embarques.net"
port = 5432
db = "carmencargodb"
username = "your_pg_user"
password = "your_pg_password"
schema_name = "public"

[mongo]
uri = "mongodb://mongo1:27017,mongo2:27017,mongo3:27017/?replicaSet=rs0&connectTimeoutMS=10000&authSource=admin&authMechanism=SCRAM-SHA-256"
db = "emsysdb"
username = "your_mongo_user"
password = "your_mongo_password"

[transfer]
upsert_key = "oldID"
```

---

### Option B — MongoDB Atlas

Put the **full connection string with embedded credentials** in the URI.
Leave `username` and `password` empty.

```toml
[mongo]
uri = "mongodb+srv://your_user:your_password@cluster0.example.mongodb.net/?retryWrites=true&w=majority&authSource=admin"
db = "emsysdb"
username = ""
password = ""
```

> **Tip:** If you copy a URI from Studio 3T, pg2mongo automatically strips unsupported `3t.*` query parameters.

> **Tip:** If the URI already contains `user:password@`, separate `username` / `password` fields are ignored.

---

## 3. Test connections (do this first)

Always verify connectivity before running transfers.

```bash
pg2mongo test-connection
```

Verbose output:

```bash
pg2mongo -v test-connection
```

### Expected output

```
🔌 Testing database connections…

Postgres:
  ✓ Connected successfully
  • Host: embserver.embarques.net:5432
  • Database: carmencargodb
  • Schema: public
  • Ping Result: 1

MongoDB:
  ✓ Connected successfully
  • Database: emsysdb

Done.
```

If either side fails, the error is printed under that section (bad credentials, timeout, unreachable host, etc.).

---

## 4. Initialize a new Mongo database

Provision and seed the tenant with `emsys-cli tenant create` first. Importer setup only creates resume indexes and counters; application indexes are owned by `emsys-cli db migrate`.

Configure the tenant administrator under `[admin]` in db.toml. After importing branches and users, run `pg2mongo prepare-admin`; `pg2mongo check-target` reads the same configured UID. See [MIGRATION.md](MIGRATION.md) for the complete sequence.

### Standard init (idempotent)

```bash
pg2mongo init-indexes
```

### Collection and index initialization (non-destructive)

```bash
pg2mongo init-db  # --drop-existing is disabled
pg2mongo init-db --dry-run    # preview only
```

Both commands:

1. Create importer resume indexes
2. Seed the `counters` collection (`pickup_id`, `delivery_id`, etc.)
3. Ensure required collections exist

> Pickups require the `pickup_id` counter. Run `init-indexes` or `init-db` before `transfer pickup`.

---

## 5. Transfer commands

All transfers follow this pattern:

```bash
pg2mongo [-c db.toml] [-v] transfer <entity> [options]
```

If `db.toml` is in the current directory or user home, `-c` is optional. Otherwise pass `-c` with the fallback file.

### Entities

`all` · `branch` · `customer` · `container` · `delivery` · `employee` · `invoice` · `pickup` · `user`

### Transfer all

Run every entity in dependency order:

**branch → city → user → employee → predefined-route → invoice-description → customer → container → delivery → income-statement → invoice → pickup → user-activity**

Keep the PostgreSQL, MongoDB, local Firebase credentials and target company in your existing db.toml. The full import requires a prepared audit user and the native Rust CLI; no legacy URL, API URL/token or login is needed. Source files are captured automatically; optional frozen file overrides are supported.

#### Examples

```bash
# Full backfill from a start date through today
pg2mongo transfer all --start-date 2022-01-01

# Start date only → end defaults to today
pg2mongo transfer all --start-date 2026-01-01

# Explicit date range
pg2mongo transfer all --start-date 2026-01-01 --end-date 2026-05-30

# Incremental (no dates → date-based entities resume from Mongo updatedAt)
pg2mongo transfer all

# Dry-run first (recommended before a large backfill)
pg2mongo transfer all --start-date 2026-01-01 --limit 50 --dry-run

# Verbose output (per-record progress; useful for invoice)
pg2mongo transfer all --start-date 2026-01-01 -v

# Global verbose also works (must appear before subcommands)
pg2mongo -v transfer all --start-date 2026-01-01

# From another directory with no default config — pass the fallback explicitly
pg2mongo -c packages/pg2mongo/db.toml transfer all --start-date 2026-01-01
```

#### First-time full import

Follow [MIGRATION.md](MIGRATION.md). Fresh tenants need imported branches/users,
a prepared audit administrator, frozen extracts, and an authorized tenant token
before running the dependent imports.

#### Behavior by entity

| Entity type | Behavior in `transfer all` |
|-------------|---------------------------|
| branch, user | Full sync (no date filter) |
| employee | Complete frozen Tenares extract; API-owned employee IDs (no date or limit filter) |
| predefined-route | Complete nine-route frozen Tenares catalog; preserve IDs and existing ZIP additions (no date or limit filter) |
| invoice-description | Complete frozen Tenares merchandise catalog; API preserve-ID upserts (no date or limit filter) |
| customer | Complete frozen Tenares customer extract; duplicate review and durable legacy aliases (no date or limit filter) |
| container | Complete frozen Tenares container extract; ID and sequence review (no date or limit filter) |
| pickup | Frozen open backlog (optional completed history and independent pickup dates) |
| user-activity | Automatically captured PostgreSQL date window; API-owned import after users (optional file override) |
| invoice, income-statement | Uses `--start-date` / `--end-date` (same as individual commands) |
| delivery | Imports historical delivery dependencies through the end date |

If an entity fails, the batch stops immediately and exits nonzero; dependent entities do not run. Each entity header shows step position (e.g. `Transfer: invoice (6/8)`); invoice shows a total count and progress bar.

### Common options

| Option | Applies to | Meaning |
|--------|-----------|---------|
| `--start-date` | invoice, income-statement, **all** | Start date (`YYYY-MM-DD` or `MM-DD-YYYY`) |
| `--end-date` | invoice, income-statement, **all** | End date; defaults to today 23:59:59 UTC |
| `--start-year` | delivery | Start year (default: 2022) |
| `--end-year` | delivery | End year (default: current year) |
| `--dry-run` | all | Preview actions without writing to Mongo |
| `--limit N` | all | Limit records per date-based/testable entity (`0` = no limit); complete extracts are never limited |
| `-v / --verbose` | **all**, global | Per-record progress and debug output |

---

## 6. Date window logic

For entities that use `--start-date` (invoice, income-statement):

1. If `--start-date` is provided → use it
2. Else → read the latest `updatedAt` from the Mongo collection
3. Else → default to **2022-01-01**

If `--end-date` is omitted, the window ends at **today 23:59:59 UTC**.

This makes transfers **incremental** — ideal for daily automation.

Deliveries use `--start-year` / `--end-year` instead of date windows.

---

## 7. Transfer examples

### Transfer all

See [section 5](#transfer-all) for the full reference. Quick examples:

```bash
# Backfill everything from 2022
pg2mongo transfer all --start-date 2022-01-01

# Daily incremental sync
pg2mongo transfer all

# Safe preview before a large run
pg2mongo transfer all --start-date 2026-01-01 --limit 50 --dry-run -v
```

### Customers

See [Customer migration](docs/migrations/customers.md). Import users first, then review
the complete frozen Tenares customers extract. Customer imports do not use dates
or limits, including when called by `transfer all`.

```bash
pg2mongo -c db.toml transfer user
pg2mongo -c db.toml transfer customer --input /restricted/customers.json --dry-run
pg2mongo -c db.toml transfer customer --input /restricted/customers.json
```

### Invoices

See [Invoice migration](docs/migrations/invoices.md). Review the frozen source snapshot
and private identity/financial manifest before cutover.
Invoice, detail, piece catalog and selected journal writes are atomic per invoice;
catalog row IDs are independent of embedded legacy IDs.

```bash
pg2mongo -c db.toml transfer invoice --start-date 2022-01-01 --dry-run
pg2mongo -c db.toml transfer invoice --start-date 2022-01-01
```

The CLI reports invoice scope and exclusions automatically. Comments, complete payment
history, documents, tracking and activity are separate migration resources.

### Pickups

See [Pickup migration](docs/migrations/pickups.md). Configure the complete frozen
open backlog; completed history is optional. The pickup calendar window is
independent of the invoice modification window.

```bash
pg2mongo -c db.toml transfer pickup --dry-run
pg2mongo -c db.toml transfer pickup
pg2mongo -c db.toml transfer pickup --include-completed --start-date 2022-01-01 --dry-run
```

### Containers

See [Container migration](docs/migrations/containers.md). Import the entire frozen
source extract; date filters apply only to dependent transaction history.

```bash
pg2mongo -c db.toml transfer container --input /restricted/containers.json --dry-run
pg2mongo -c db.toml transfer container --input /restricted/containers.json
```

The full, unlimited `transfer all` runs the EMSYS tenant migration after
dependent imports finish. For standalone or limited imports, run
`emsys-cli db migrate --company <companyObjectID>` after all dependent data
has been imported.

### Employees, users, branches (full sync)

Follow [Employee migration](docs/migrations/employees.md) to prepare the frozen extract,
active catalogs, configured tenant audit user, and native Rust CLI before running employee imports.

```bash
pg2mongo -c db.toml transfer employee
pg2mongo -c db.toml transfer employee --dry-run

pg2mongo -c db.toml transfer user
pg2mongo -c db.toml transfer user --limit 25 --dry-run

pg2mongo -c db.toml transfer branch
pg2mongo -c db.toml transfer branch --limit 5 --dry-run
```

### Deliveries (year range)

```bash
pg2mongo transfer delivery
pg2mongo transfer delivery --start-year 2023 --end-year 2024
pg2mongo transfer delivery --start-year 2023 --end-year 2024 --limit 50 --dry-run
```

---

## 8. Global CLI options

| Flag | Description |
|------|-------------|
| `-c / --config` | Fallback path to `db.toml` when neither default exists |
| `-v / --verbose` | Additional debug output |
| `--version` | Show version |
| `-h / --help` | Show help |

```bash
pg2mongo --help
pg2mongo transfer --help
pg2mongo transfer all --help
pg2mongo transfer invoice --help
pg2mongo --version
```

---

## 9. Typical daily workflow

```bash
source .venv/bin/activate

# 1. Verify connections
pg2mongo test-connection

# 2. One-shot incremental sync of everything
pg2mongo transfer all

# Or with verbose output
pg2mongo transfer all -v

# Or run entities individually:
pg2mongo transfer branch
pg2mongo transfer employee
pg2mongo transfer user
pg2mongo transfer customer
pg2mongo transfer container
pg2mongo transfer invoice
pg2mongo transfer pickup
pg2mongo transfer delivery
```

For a scheduled backfill of a specific date range:

```bash
pg2mongo transfer all --start-date 2026-01-01 --end-date 2026-05-30
```

---

## 10. Project structure

```
pg2mongo/
  pyproject.toml
  README.md
  db.example.toml

  pg2mongo/
    cli/main.py           # CLI entry point
    config.py             # Settings (TOML + env)
    mongo_uri.py          # URI builder (replica set + Atlas)
    clients.py            # Postgres / Mongo connections
    transfer/all.py         # transfer all command
    transfer/               # One module per entity
    builders/             # Row → Mongo document mappers
    actions/              # init-indexes, test-connection
    init_db.py            # init-db command
    admin.py              # Index + counter helpers
    utils.py              # Shared helpers (dates, sequences)
```

---

## 11. Troubleshooting

### Mongo authentication failed

- **Replica set:** check `username` / `password` in config match your Mongo user
- **Atlas:** ensure credentials are correct in the URI (or in separate fields if URI has no creds)
- Ensure the user has `readWrite` on the target database

### Mongo connection timeout / host not found

- **Replica set:** verify hostnames resolve from your machine (e.g. `mongo1`, `mongo2`)
- **Atlas:** use a `mongodb+srv://` URI; check IP allowlist in Atlas Network Access

### Missing counter: `pickup_id`

```bash
pg2mongo init-indexes
```

### `datetime.date has no tzinfo`

Handled by `utils.to_utc()`. If you see this, a field mapping likely needs normalization.

---

## 12. Version

```bash
pg2mongo --version
```

Version is defined in `pg2mongo/version.py`.


### Current API model compatibility

The active sibling `../emsys-api` is the storage contract. Run `pg2mongo check-models`
when auditing or updating import mappings. This explicit audit compares API source
fingerprints; it is not a requirement for running transfers. Set `EMSYS_API_PATH`
if the API checkout is elsewhere. If the audit detects changes, inspect the API
diff and update mappings/tests before refreshing the contract with
`python -m pg2mongo.contract --refresh`. Never refresh just to bypass a failure.
The bundled `api_contract.json` records the reviewed API revision and exact source
hashes, including local changes to those files.

Imports use PostgreSQL and frozen legacy extracts with the reviewed contract. Employees and User Activity use the Rust CLI calling authenticated platform endpoints; predefined routes and invoice descriptions use the tenant HTTP API.
Every active document builder checks BSON names, nested types, numeric ranges,
ObjectIDs, and date/array shapes against that contract. This is storage validation;
it does not replace all API service rules or a staging database import.

Customers use `addresses`; invoice/pickup parties retain one transaction `address`.
Import customers before invoices or pickups: source party IDs are resolved to actual
Mongo customer ObjectIDs. Missing or ambiguous mappings fail. Pickup resolution is
batched. Dry runs also resolve customer references, so their prerequisite customers
must already exist in the target; dry-running `all` does not create those customers.

See [the model audit](docs/audits/model-audit.md) for changed mappings and rollout limitations.

## Lookup table imports

The `transfer tables` command remains available for cities. Its invoice-description
option now delegates to the API-based catalog import; no direct Mongo catalog writes.
Follow [Invoice description migration](docs/migrations/invoice-descriptions.md) for the frozen extract, API URL and bearer token.

```sh
pg2mongo transfer tables --tables city --dry-run
pg2mongo transfer invoice-description --dry-run
pg2mongo transfer invoice-description
```

Legacy users are inserted only when missing; existing users and their Firebase identity, role, profile and schedule remain unchanged.

## Current API model alignment

Read the [historical alignment report](docs/audits/model-alignment.md) for prior mappings,
accounting assumptions and verification. Transfers now reject incomplete records,
unresolved tenant references and invalid financial invariants before writes.
Use `pg2mongo -c <staging-config> check-target --models-only` to inspect stored
objects without requiring administrator or historical origin evidence.
Historical receipts are already applied to the imported invoice balances; they
are not queued as new deferred receipts or replayed as payments.

For ordered company onboarding and a scoped import, follow
[MIGRATION.md](MIGRATION.md).

## User Activity

See [User Activity migration](docs/migrations/user-activity.md) for frozen batch
export, API preview/apply, source and stable identity reconciliation.

```bash
pg2mongo -c db.toml export-user-activities --output-dir /restricted/activities
pg2mongo -c db.toml transfer user-activity --dry-run
pg2mongo -c db.toml transfer user-activity --approve-anomalies
```

Only approve reviewed anomalies. A full transfer captures activity from PostgreSQL for the requested dates unless an explicit frozen input is supplied; use `--approve-activity-anomalies` after review if needed.

### Predefined route catalog

See [PREDEFINED_ROUTE_MIGRATION.md](docs/migrations/predefined-routes.md) for the frozen extract, explicit ID collision review, API grants and appointment filter verification.

```sh
pg2mongo -c db.toml transfer predefined-route --dry-run
pg2mongo -c db.toml transfer predefined-route
```

Migration authentication uses the existing private `[api] access_token` in db.toml
or `EMSYS_API_TOKEN` from the environment/.env. Tools and Rust share that token;
no separate `emsys-cli auth login`, saved session or Firebase client keys are
required. See [MIGRATION.md](MIGRATION.md) for precedence and the complete sequence.

During `pg2mongo transfer all`, customers are limited to senders and receivers
referenced by the selected invoices and pickups. Use the standalone
`pg2mongo transfer customer` action to import the full customer catalog. Scoped
customer snapshots are kept separate from full-catalog snapshots. Existing target
customers are never deleted automatically by either action.
