# Database migration

Follow these steps in order. Example: migrate **Example Shipping**, importing
**2022 through 2025**. Replace the example names, paths, dates and credentials.
Start with a copied PostgreSQL database and an empty MongoDB tenant on a replica set.

## 1. Install the import tool

From the tools repository:

```sh
cd packages/pg2mongo
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[test]'
export EMSYS_API_PATH='/absolute/path/to/emsys-api'
pg2mongo check-models
```

Use the importer version containing PR #3 or its merged changes.

## 2. Build the API command-line tool

In a second terminal, from the API repository:

```sh
go build -o /tmp/emsys-cli ./cmd/cli
export APP_ENV=codex
```

Configure the API's private `.env.codex` with your staging MongoDB connection,
company registry database and Firebase credentials. The API and importer must use
the same MongoDB server. Keep the registry separate from the company database.

## 3. Create the company

In the API terminal:

```sh
/tmp/emsys-cli tenant create --name 'Example Shipping' --db-name emsys_codex_test
```

This creates the company, permissions, roles, accounts, statuses and indexes.
**Save the company ObjectID printed by the command.**

## 4. Create the import configuration

Save this as a private file outside Git, for example `/tmp/company-migration.toml`:

```toml
[postgres]
server = "127.0.0.1"
port = 5432
db = "company_postgres_copy"
username = "migration_reader"
password = "REPLACE_ME"
schema_name = "public"

[mongo]
uri = "mongodb://127.0.0.1:27017/?replicaSet=rs0"
db = "emsys_codex_test"
username = ""
password = ""

[transfer]
upsert_key = "oldID"
```

Replace the connection details. `mongo.db` must match the company database from
Step 3, **not** the registry database. Use your existing source views/schema.

## 5. Set the years and check connections

Back in the tools terminal:

```sh
export MIGRATION_CONFIG='/tmp/company-migration.toml'
export START_YEAR=2022
export END_YEAR=2025
export START_DATE="${START_YEAR}-01-01"
export END_DATE="${END_YEAR}-12-31"

pg2mongo -c "$MIGRATION_CONFIG" test-connection
pg2mongo -c "$MIGRATION_CONFIG" check-target --setup-only
pg2mongo -c "$MIGRATION_CONFIG" init-indexes
```

## 6. Import the company data

Run each command separately. If one fails, fix the error before continuing.

First load the catalogs and older records that your selected invoices may reference:

```sh
pg2mongo -c "$MIGRATION_CONFIG" transfer branch
pg2mongo -c "$MIGRATION_CONFIG" transfer employee
pg2mongo -c "$MIGRATION_CONFIG" transfer user
pg2mongo -c "$MIGRATION_CONFIG" transfer tables --tables city,invoice_description
pg2mongo -c "$MIGRATION_CONFIG" transfer customer --start-date 1900-01-01 --end-date "$END_DATE"
pg2mongo -c "$MIGRATION_CONFIG" transfer container --start-date 1900-01-01 --end-date "$END_DATE"
pg2mongo -c "$MIGRATION_CONFIG" transfer delivery --start-year 1900 --end-year "$END_YEAR"
```

Then import all supported company records for your selected range:

```sh
pg2mongo -c "$MIGRATION_CONFIG" transfer all --start-date "$START_DATE" --end-date "$END_DATE" -v
```

This runs the domain imports, including income statements, invoices, invoice
details, barcodes, selected invoice-linked accounting journals and pickups.
It repeats the prerequisite domain steps safely while the tenant remains offline.
Do not enter new business transactions during the migration.

## 7. Validate and finish the database setup

In the tools terminal:

```sh
pg2mongo -c "$MIGRATION_CONFIG" check-target --models-only
```

In the API terminal, replace the ObjectID with the value from Step 3:

```sh
export COMPANY_ID='YOUR_COMPANY_OBJECTID'
/tmp/emsys-cli db migrate --company "$COMPANY_ID"
```

Compare invoice counts, payments and balances with the source for the same selected
population. Imported historical payments are already included; **do not post them again**.

## 8. Create the administrator

After legacy users have been imported, use an existing Firebase user's UID/email.
Replace branch `1` with the correct imported branch ID:

```sh
/tmp/emsys-cli user create --company "$COMPANY_ID" --uid 'FIREBASE_UID' --email 'admin@example.com' --role-name Administrador --branch-id 1
```

If the tenant user was created but Firebase linking failed, recover it with:

```sh
/tmp/emsys-cli user sync-firebase --company "$COMPANY_ID" --uid 'FIREBASE_UID'
```

Restart/reload the API using your normal deployment procedure, then log in.

## 9. Link the administrator to an employee

In the portal, link the administrator's tenant user to the correct active employee.
The API equivalent is:

```sh
curl -X PUT 'https://YOUR_API_HOST/v1/employees/EMPLOYEE_ID/user-link' \
  -H 'Authorization: Bearer YOUR_TOKEN' \
  -H 'X-Company-ID: YOUR_COMPANY_OBJECTID' \
  -H 'Content-Type: application/json' \
  -d '{"userId": 123}'
```

Replace `123` with the administrator's **numeric tenant user ID**, not the Firebase UID.

In the tools terminal, finish the check:

```sh
pg2mongo -c "$MIGRATION_CONFIG" check-target --admin-uid 'FIREBASE_UID'
```

## 10. Start working

1. Verify the company's branch settings, label prefixes and default label statuses.
2. Open today's closeout through the application.
3. Configure any vehicles/routes/inventory the company will use and assign staff roles.
4. Verify an imported customer and invoice, then test a new invoice, label and payment in staging.
5. Once staging passes, repeat this process against the approved final company
   destination using a fresh source copy taken after legacy writes stop. Use the
   final cutoff date, verify the results, then let staff into the new system.

### Three things to know

- The year window uses **last-modified dates** for most records, not invoice issue
  dates. Deliveries use delivery year. Extend the window if you need activity
  through today's cutover; a 2025 cutoff does not include 2026 activity. If a
  dependency was modified after the cutoff, import that prerequisite through the
  source-copy date before retrying the transaction import.
- `transfer all` covers the supported imports. It does **not** migrate standalone
  journals, all journal types, voided/pending invoices, loans, inventory, new-system
  daily routes or files, and does not rebuild materialized daily reports. Run
  `pg2mongo -c "$MIGRATION_CONFIG" audit-source` to identify excluded source data;
  resolve any categories the company needs before going live.
- If a command fails, fix the cause and rerun its **same explicit date range**
  while the new tenant is still offline. Keep source backups. Do not resync over
  new business writes or bypass accounting validation to finish an import.
