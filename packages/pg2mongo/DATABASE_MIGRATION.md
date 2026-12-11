# Database migration

A start-to-finish operator guide for onboarding one company, importing its legacy
PostgreSQL data into its own MongoDB tenant, and beginning work in the new system.

Run this process in staging first. The examples use an isolated local replica set
and `emsys_codex_test`. Repeat the verified process for the approved final company
destination only after reviewing the staging results. Writing this guide does not
perform a migration.

## 1. Confirm the migration scope and year range

Complete this worksheet before running commands:

| Setting | Example / value to record |
| --- | --- |
| Company name | Example Shipping |
| First year | 2022 |
| Last year | 2025 |
| Source copy | Frozen PostgreSQL backup restored to a separate database |
| Source freeze/cutoff timestamp | Record exact timestamp and timezone |
| Earliest dependency date/year | Earliest customer/container/delivery history, potentially before 2022 |
| Target MongoDB connection | Dedicated rehearsal replica set; approved final cluster later |
| Target tenant database | `emsys_codex_test` for rehearsal; unique company database for final migration |
| Registry database | Separate company registry, e.g. `emsys_codex_registry` for rehearsal |
| Company ObjectID | Filled in after tenant creation |
| Administrator | Firebase UID, email, intended role and imported branch |
| Operator / reviewer | Names and migration date |
| API and tools revisions | Record exact tested Git commits |

**What the importer includes:** branches, employees, users, customers, containers,
deliveries, income statements, completed non-void invoices, invoice details,
barcodes, selected invoice-linked journals, and pickups. Cities and invoice
descriptions are separate lookup-table imports covered below.

**What is not included automatically:** voided/pending invoices, standalone
journals, journal types outside the current selection, account 19 journal lines,
loans, inventory, current daily-route records, attachments/signature files and
bank settlement evidence. Materialized daily reporting summaries are not rebuilt.
`transfer all` means all supported transfer steps, not every table or all accounting
history in the old system. Record which excluded categories exist and whether the
company needs them available before launch. Required missing data needs an added,
reviewed mapping; do not assume it migrated.

### Understand what the years select

For 2022 through 2025, the explicit window is `2022-01-01` through `2025-12-31`,
inclusive UTC dates. The importer currently applies these dates as follows:

| Entity | Date used for selection |
| --- | --- |
| Customers / containers | Source `time_modified` |
| Income statements | Source `time_modified`; referenced statements may also be loaded by ID |
| Invoices | Source `time_modified`, plus completed/non-void restrictions |
| Invoice details / barcodes / journals | Follow selected parent invoices and the journal query filters |
| Pickups | Source `pickup_modified` |
| Deliveries | Year of `delivery_date` |
| Branches / employees / users / lookup tables | Full source catalog; no year filter |

An invoice dated in 2021 but modified in 2023 can be included. An invoice dated
in 2025 but modified in 2026 can be excluded by a 2025 modification cutoff.
**If you require exactly invoices issued during the chosen years, this CLI does
not express that selection today. Stop and obtain a reviewed business-date filter
before migration. Do not describe a modification-date import as an invoice-year
archive.** A year-end historical window also does not include subsequent business
activity needed to operate a company today; explicitly decide whether to extend
the final window through the actual source freeze date.

## 2. Prepare the source and backup

1. Agree when staff will stop writing to the old system for final cutover.
2. Have the database operator take a verified PostgreSQL backup, including source
   tables and view definitions, and restore it to a separate migration database.
3. Test that the backup restores successfully. Keep the original backup unchanged.
4. Give the importer a read-only PostgreSQL account on that restored copy.
5. Confirm the views exist: `vwcustomer_api`, `vwinvoice_api`,
   `vwinvoice_details_api`, `vwgeneral_journal`, `vwpickup_api`, and `vwdelivery_api`.
   Branch, employee, user/profile, container, statement and lookup tables must also
   be available. The source schema must be on PostgreSQL's search path: the SQL
   uses unqualified table/view names; do not rely on the TOML schema label alone.
6. Record the snapshot timestamp, source timezone conventions, counts, and the
   earliest prerequisite record date. Naive source timestamps are treated as UTC
   by the importer; resolve a different source timezone before running it.

Keep the new tenant closed to business writes throughout import and retry work.
Do not enable both the API legacy-sync bridge and `pg2mongo` for the same data.
Their source identities differ and can duplicate financial history.

## 3. Prepare the tools and API CLI

Use the reviewed importer containing the model-alignment changes and a compatible
API revision. Check out approved versions; do not automatically pull or switch a
checkout containing someone else's uncommitted work.

From the tools repository:

```sh
cd packages/pg2mongo
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[test]'
export EMSYS_API_PATH='/absolute/path/to/emsys-api'
pg2mongo check-models
python -m pytest -q -p no:cacheprovider tests
```

The standard test run skips opt-in database/Go compilation tests. See
[MODEL_ALIGNMENT_REPORT.md](MODEL_ALIGNMENT_REPORT.md) for full verification.
If `check-models` reports drift, review the changed API models and mappings; do
not refresh the contract simply to silence the failure.

In a separate terminal, from the API repository:

```sh
go build -o /tmp/emsys-migration-cli ./cmd/cli
export EMSYS_CLI='/tmp/emsys-migration-cli'
export APP_ENV=codex
```

Configure the API CLI's private `.env.codex` for the isolated MongoDB replica set,
registry database, Firebase project and approved credential files. For example,
`MONGO_CLIENT_DATABASE=emsys_codex_registry` identifies the registry, **not** the
company's data database. In codex mode `MONGODB_URI` and `DATABASE_NAME` take
precedence when set; ensure aliases and inherited environment variables point to
the same isolated Mongo connection and registry. Never commit environment files
or credentials. Use the same Firebase project expected by the API and portal.

A MongoDB replica set is required for invoice transactions. A standalone MongoDB
server is insufficient. Use a separate local/staging instance rather than an
existing company's database for rehearsal.

## 4. Create the company and empty tenant

In the API terminal, still using the verified rehearsal configuration:

```sh
"$EMSYS_CLI" db ping
"$EMSYS_CLI" tenant create --name 'Example Shipping staging' --db-name emsys_codex_test
```

Save the returned company ObjectID as `COMPANY_ID`. Tenant creation registers the
company and provisions indexes, baseline accounts, barcode statuses, employee
catalogs, reports, permissions and roles; auth seeding defaults to enabled.

```sh
export COMPANY_ID='replace-with-returned-company-objectid'
```

The company ObjectID selects the company in API requests and CLI `--company`
flags. `emsys_codex_test` is the MongoDB tenant database name. They are different
identifiers. Check both before proceeding. If tenant creation fails, inspect the
reported partial state before retrying; do not drop a database or create another
company record blindly.

For a legacy import, create the first administrator **after importing legacy
users**, as shown later. Avoid a preparation shortcut that creates users/branches
before you have checked for collisions with legacy numeric IDs.

## 5. Configure the importer for this one company

Back in the tools terminal, create a private TOML configuration outside Git, e.g.
`/absolute/private/path/company-migration.toml`. Use the real copied source and
exact tenant destination. A minimal local rehearsal example is:

```toml
[postgres]
server = "127.0.0.1"
port = 5432
db = "company_migration_copy"
username = "migration_reader"
password = "REPLACE_LOCALLY"
schema_name = "public"

[mongo]
uri = "mongodb://127.0.0.1:27017/?replicaSet=rs0"
db = "emsys_codex_test"
username = ""
password = ""

[transfer]
upsert_key = "oldID"
```

Use your actual replica-set endpoint/port and authentication. Atlas or remote
staging needs its approved TLS URI and credentials. The importer writes directly
to `mongo.db`; it does not use an API company header. Never set `mongo.db` to the
registry database. Keep the config and logs private.

Set reusable values in this terminal:

```sh
export MIGRATION_CONFIG='/absolute/private/path/company-migration.toml'
export START_YEAR=2022
export END_YEAR=2025
export START_DATE="${START_YEAR}-01-01"
export END_DATE="${END_YEAR}-12-31"
export HISTORY_START_DATE='1900-01-01'
export HISTORY_START_YEAR=1900
```

Replace the history start with the verified earliest source date/year. Its
purpose is to include referenced master records created before the selected
transaction window. Confirm `START_YEAR <= END_YEAR` and that the dates correspond
to the agreed snapshot/cutoff.

```sh
pg2mongo -c "$MIGRATION_CONFIG" test-connection
pg2mongo -c "$MIGRATION_CONFIG" check-target --setup-only
pg2mongo -c "$MIGRATION_CONFIG" init-indexes
pg2mongo -c "$MIGRATION_CONFIG" audit-source
```

`audit-source` exits nonzero when existing query filters exclude records. Review
its categories against Step 1; it audits all dates, not only your selected window.
Resolve required exclusions before continuing. Importer index setup preserves
data; do not use index dropping to bypass duplicate or validation errors.

## 6. Import prerequisite records in order

Run each command separately and continue only after it exits successfully.
Explicitly importing these first avoids missing older dependencies when the
transaction window starts years after a customer/container was created.

```sh
pg2mongo -c "$MIGRATION_CONFIG" transfer branch -v
pg2mongo -c "$MIGRATION_CONFIG" transfer employee -v
pg2mongo -c "$MIGRATION_CONFIG" transfer user -v
pg2mongo -c "$MIGRATION_CONFIG" transfer tables --tables city,invoice_description -v
pg2mongo -c "$MIGRATION_CONFIG" transfer customer --start-date "$HISTORY_START_DATE" --end-date "$END_DATE" -v
pg2mongo -c "$MIGRATION_CONFIG" transfer container --start-date "$HISTORY_START_DATE" --end-date "$END_DATE" -v
pg2mongo -c "$MIGRATION_CONFIG" transfer delivery --start-year "$HISTORY_START_YEAR" --end-year "$END_YEAR" -v
pg2mongo -c "$MIGRATION_CONFIG" transfer income-statement --start-date "$HISTORY_START_DATE" --end-date "$END_DATE" -v
```

These prerequisite imports intentionally cover more history than the selected
transaction window. Users are insert-only: existing Mongo user records are left
unchanged. Imported users are not automatically linked to Firebase or granted
roles. Other source-owned records can be updated on repeat imports.

A dependency whose last modification is after `END_DATE` can still be absent,
even if it existed earlier. If a selected invoice references such a record,
inspect the copied source and import the prerequisite with an explicitly approved
wider window through the snapshot date. Apply the same rule to older deliveries
and any unresolved statement references. Do not replace unresolved IDs with zero,
create fake customers, or disable reference checks.

## 7. Import transactions for the selected window

After prerequisites exist, you may preview the selected invoice/pickup mapping:

```sh
pg2mongo -c "$MIGRATION_CONFIG" transfer invoice --start-date "$START_DATE" --end-date "$END_DATE" --dry-run
pg2mongo -c "$MIGRATION_CONFIG" transfer pickup --start-date "$START_DATE" --end-date "$END_DATE" --dry-run
```

A dry run is a preview, not proof of successful writes or complete journal/account
validation. Do not use a whole `transfer all --dry-run` on an empty target as your
acceptance test: its simulated customers cannot satisfy later reference lookups.

Run the actual imports:

```sh
pg2mongo -c "$MIGRATION_CONFIG" transfer invoice --start-date "$START_DATE" --end-date "$END_DATE" -v
pg2mongo -c "$MIGRATION_CONFIG" transfer pickup --start-date "$START_DATE" --end-date "$END_DATE" -v
```

The invoice command includes its details, barcodes and selected linked journals;
do not replay those payments separately. Each invoice and these dependent writes
commit together or roll back together. Income statements referenced by journals
can also be loaded by ID. Statement synchronization is separate from the
per-invoice transaction, and the whole migration is not one atomic transaction.

**Short alternative:** after prerequisites are loaded, the following runs all
supported domain steps for the window, including invoices/pickups. It does not
include the separate city/invoice-description table step. Choose this or the two
actual commands above, rather than doing both unnecessarily.

```sh
pg2mongo -c "$MIGRATION_CONFIG" transfer all --start-date "$START_DATE" --end-date "$END_DATE" -v
```

For year-by-year batches, run invoices and pickups for each calendar year in
ascending order, with explicit January 1 and December 31 dates. Validate and record
each batch before starting the next. Do not use `--limit` for the final import;
it limits each entity independently and can omit required records.

## 8. Handle an interrupted or rejected import

1. Stop dependent commands after any failure. Earlier successful records can
   already be committed; preserve logs and identify the failed source ID/window.
2. Correct the cause in the copied source or reviewed mapping: missing dependency,
   duplicate identity/number, invalid date/status, mismatched account, invalid
   invoice totals or unbalanced journal. Account lookups use the API's `accounts`
   collection; never assume equal numbers mean equivalent ledger accounts.
3. Rerun the failed entity with the **same explicit date range**. Do not rely on
   automatic latest-`updatedAt` resume after an unordered batch failure.
4. Recheck all objects and totals before continuing. Do not bypass a journal's
   application-lifecycle protection; offline import must not overwrite journals
   that have been changed, reconciled, cleared or made deferred in the new system.

Historical invoice balances already include their posted payments. The importer
records those receipts as applied/non-deferred, without inventing approval actors
or dates. Genuine unapplied legacy receipts require a separate explicit mapping.
Never settle or replay imported receipts merely to make a check pass.

## 9. Validate the imported company data

In the tools terminal:

```sh
pg2mongo -c "$MIGRATION_CONFIG" check-target --models-only
```

This read-only check covers model shapes, tenant references and journal balance.
A pass does not prove source completeness. Compare source and target using the
same date/inclusion filters and retain a signed comparison sheet:

| Check | What must agree |
| --- | --- |
| Coverage | Expected imported counts per entity/year/branch; documented exclusions |
| Customers | Address arrays, primary phone, email and sender/receiver identities |
| Invoices | Number, source identity, cost, discount, payment, balance and detail totals |
| Packages | Detail quantities, label counts, label status, container/delivery ownership |
| Accounting | Balanced journals, correct target accounts, receipts not counted twice |
| Receivables | Imported invoice balances and expected source balances for the same population |
| Closeouts/reports | Source totals and supported API reports; explain partial ledger/report coverage |

Inspect early/recent records, every branch, inactive contacts/employees, unpaid,
partly paid and paid invoices, and cash/bank receipts. A sample supplements count
and total reconciliation; it does not replace them.

In the API terminal, migrate this company only:

```sh
"$EMSYS_CLI" db migrate --company "$COMPANY_ID"
"$EMSYS_CLI" db audit-quality --database emsys_codex_test
```

`audit-quality` is explicitly for isolated non-production databases (`emsys_dev`
or `emsys_codex_test`); do not use that command against the final company database.
Migration can backfill fields/indexes but is not proof that all historical reports
were rebuilt. Verify reporting separately before accepting accounting cutover.

## 10. Create and link the first administrator

Use a Firebase identity from the project's intended authentication environment.
Record its UID/email. If an existing imported tenant user already has that UID,
inspect and use that record rather than creating a duplicate.

Find the correct imported branch's numeric ID in the new system or through an
authorized read of this tenant's `branches` collection. Then, in the API terminal:

```sh
export ADMIN_UID='replace-with-firebase-uid'
export ADMIN_EMAIL='replace-with-administrator-email'
export BRANCH_ID=1
"$EMSYS_CLI" user create --company "$COMPANY_ID" --uid "$ADMIN_UID" --email "$ADMIN_EMAIL" --role-name Administrador --branch-id "$BRANCH_ID"
```

Replace `BRANCH_ID`; do not assume branch 1 is correct. The command creates the
tenant user and links company information through Firebase. If Firebase linking
fails after the tenant record was inserted, recover the same record:

```sh
"$EMSYS_CLI" user sync-firebase --company "$COMPANY_ID" --uid "$ADMIN_UID"
```

Do not rerun user creation blindly after a partial external failure. Verify that
the Firebase profile/claims select this company. Switching an existing person's
company association affects where they enter the portal; use a test identity in
rehearsal.

Restart/reload the API through the deployment's normal procedure so the company
registry and authorization caches reflect the offline changes. Log in and link
exactly one active employee to the administrator through the authorized employee
user-link action:

```text
PUT /v1/employees/<employee-id>/user-link
Authorization: Bearer <administrator-token>
X-Company-ID: <company-objectid>
Content-Type: application/json

{"userId": <new-tenant-user-numeric-id>}
```

The employee ID, tenant user numeric ID and Firebase UID are different identifiers.
Do not infer the link from equal legacy numbers. Invoice/payment operations need
the employee link even for an administrator.

In the tools terminal, set the same administrator UID and run the full check:

```sh
export ADMIN_UID='replace-with-same-firebase-uid'
pg2mongo -c "$MIGRATION_CONFIG" check-target --admin-uid "$ADMIN_UID"
```

## 11. Finish company setup and test everyday work

Using the authorized portal/API:

1. Verify company selection, login and `/v1/users/me` with the company header.
2. Review branches, label prefixes, default label statuses and printing settings.
3. Confirm the chart of accounts and currency/rate settings used for new entries.
4. Establish today's correct open closeout using the current workflow. Do not
   reassign historical journals to today or bulk close/reconcile old records.
5. Configure vehicles, crews/routes and other new-system catalogs the company
   needs; legacy daily routes/inventory are not created by this importer.
6. Review each user's role, branch and employee linkage. Imported users must be
   onboarded explicitly; a legacy username is not a Firebase login or permission.
7. Open imported customers, invoices, details and labels; check balances/reports.
8. In staging, create a new invoice, generate labels, record a new payment and
   exercise its proper clearance/reconciliation workflow. Confirm numbering does
   not collide with imported records and that existing balances stay unchanged.
9. Verify a user from another company cannot access this company's data.

Record failures and rerun the relevant validation after fixes. Do not treat
administrator access as a bypass for financial lifecycle restrictions.

## 12. Final cutover and recovery plan

After successful rehearsal, schedule a company-specific final cutover:

1. Record the approved source window, exclusions, final tenant/registry destinations,
   code revisions, responsible operator and go/no-go reviewer.
2. Freeze legacy writes and take/verify a fresh source backup. Back up any existing
   target state and company registry before final changes.
3. Restore the final source copy and repeat Steps 4–9 against the approved final
   destination, using its unique company database and exact cutoff. If the chosen
   last year predates the freeze, explicitly account for all intervening activity.
4. Finish Firebase linking and company setup only after legacy users are imported.
5. Reload API caches, run model/full target checks, reconcile counts/totals, and
   complete the approved production smoke checks without replaying old payments.
6. Open the new company to staff only after the go/no-go review passes. Keep the
   legacy system read-only and retain backups, private logs and reconciliation.
7. Monitor login, invoice creation, labels, payments, closeouts and reports during
   the first operating period. Assign an owner for each unresolved discrepancy.

If a blocking problem occurs **before staff write to the new system**, keep it
closed and repair/retry the offline migration, or restore the reviewed backups
and company/Firebase association using the operator's recovery procedure.
**After new business writes begin, do not restore an old snapshot or rerun an
offline resync over those writes.** Stop affected work, preserve both datasets and
reconcile new activity before choosing a recovery path. Rollback must include
company registry and Firebase association changes, not just tenant documents.

## Completion checklist

- [ ] Company ObjectID and tenant database verified; no cross-company destination.
- [ ] Year/date semantics, dependencies and exclusions recorded and accepted.
- [ ] Backups restore successfully; source freeze/cutoff recorded.
- [ ] All supported imports and required separate lookup tables completed.
- [ ] Model/full target checks pass and counts/financial totals reconcile.
- [ ] Current report/closeout limitations have an explicit accepted disposition.
- [ ] Administrator, other users, branch scope and employee links work.
- [ ] New invoice/label/payment workflows verified; tenant isolation verified.
- [ ] API caches reloaded; staff opening time and monitoring owner recorded.
- [ ] Final report, private logs, backup locations and recovery owner retained.

See [MODEL_ALIGNMENT_REPORT.md](MODEL_ALIGNMENT_REPORT.md) for the exact storage
mappings and accounting assumptions, and [FRESH_TENANT.md](FRESH_TENANT.md) for the
shorter technical cutover reference.
