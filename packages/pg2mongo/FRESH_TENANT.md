# Tenares: PostgreSQL copy to a fresh MongoDB tenant

This is an offline cutover workflow. The operator creates the PostgreSQL copy.
Do not point development tests at the live PostgreSQL or MongoDB databases.
Use a frozen source or agree a final write cutoff and repeat an explicit source
window before opening the new application. Keep the source backup intact.

## Scope and current blockers

`transfer all` imports predefined routes, invoice descriptions, branches, employees, users, customers, containers, income
statements, completed non-void invoices with details/barcodes and selected linked
journals, pickups, deliveries, and User Activity. It is **not a complete accounting migration**:
standalone journals, other transaction types, account 19, voided invoices, pending
registrations, loans, bank clearing evidence, inventory, and daily route records
are not imported. Legacy account IDs are not automatically translated into a
new chart. A same-number account is not proof of accounting equivalence.

Run `pg2mongo -c <staging-config> audit-source` on the copied source. It exits
nonzero if the current invoice/journal filters exclude data. Decide and document
the disposition of every excluded category; add reviewed mappings if historical
coverage is required. Do not launch while these decisions remain unresolved.
This command checks scope filters across all dates, not source/target equality.

Historical receipts imported by this workflow are already reflected in the
source invoice payment/balance. They are recorded as applied, non-deferred
historical entries and are not replayed through new payment posting. No
clearance/reconciliation approval is invented. See
[MODEL_ALIGNMENT_REPORT.md](MODEL_ALIGNMENT_REPORT.md) for the exact assumption
and accounting checks. Pending/unapplied legacy receipts require a separate
explicit mapping.

## 1. Prepare and validate code

Use matching reviewed API and tools branches. In `packages/pg2mongo`:

```sh
python -m pytest -q tests
pg2mongo check-models
```

The API checkout is required for the explicit model audit. Employee transfers also require the Go API operations binary.
Set `EMSYS_API_PATH` if it is outside the default sibling location. Do not refresh
the bundled contract to silence drift without inspecting mappings and tests.

## 2. Provision the empty target using the API CLI

First rehearse with `APP_ENV=codex`, `.env.codex`, an isolated local MongoDB replica
set, tenant `emsys_codex_test`, and a separate test registry. The API CLI loads
`.env.codex`; verify both Mongo URI aliases and registry aliases resolve to the
isolated destination. Do not use production config for a rehearsal.

```sh
emsys-cli tenant create --name 'Tenares staging' --db-name emsys_codex_test
```

Save the resulting **company ObjectID**. The Mongo database name and company
ObjectID are different values. Default `--seed-auth=true` creates the permissions
and roles; tenant creation also creates application indexes, the master chart,
barcode statuses, employee catalogs and report definitions. `pg2mongo init-db`
alone does not provision these or register the company.

Configure the importer's explicit TOML file with the copied PostgreSQL source and
this exact Mongo target. The company ID and registry must resolve to the configured tenant database; API-backed catalog imports send it as `X-Company-ID`. Follow [employee migration](EMPLOYEE_MIGRATION.md) for the frozen extract, catalogs, audit actor and Go API operations binary.

```sh
pg2mongo -c <staging-config> check-target --setup-only
pg2mongo -c <staging-config> init-indexes
```

Importer setup adds only resume indexes/counters. Application indexes belong to
`emsys-cli db migrate`. Legacy customer-name/phone, userName, pickup-address and
closeout-date uniqueness is no longer introduced. `init-db --drop-existing` is
disabled; do not drop application indexes to get an import through.

## 3. Import the complete agreed historical window

Choose the earliest source date for transaction history. `2022-01-01` is only the tool's historical default, not proof of
complete Tenares coverage. All customers and containers are imported from complete frozen extracts, independently of that window. Specify an end date representing the frozen source cutoff.

```sh
pg2mongo -c <staging-config> audit-source
pg2mongo -c <staging-config> transfer branch
# Prepare the existing tenant audit user and employee catalogs before this preview.
# Configure predefined route, invoice-description, customer, container, pickup and user activity frozen extracts before transfer all.
pg2mongo -c <staging-config> transfer predefined-route --dry-run
pg2mongo -c <staging-config> transfer invoice-description --dry-run
pg2mongo -c <staging-config> transfer employee --dry-run
pg2mongo -c <staging-config> transfer user
pg2mongo -c <staging-config> transfer customer --dry-run
pg2mongo -c <staging-config> transfer container --dry-run
# Review the customer and container reports before applying.
pg2mongo -c <staging-config> transfer all --approve-invoice-scope --start-date <earliest-source-date> --end-date <cutoff-date> -v
```

The batch now stops at the first failing dependency. Earlier entities and records can already
have committed; rerun the explicit window after correcting the cause. Automatic
max-timestamp resume cannot prove completion after unordered bulk-write failures. Each invoice
and its details/barcodes/journals commit together. A full `all` dry run cannot
resolve customers that it only simulates; seed prerequisites into staging before
dry-running dependent invoice/pickup commands. A limit on other entities can also omit required dependencies. Neither a dry run nor a small limit proves completeness.

Do not import over an application accepting writes. Journals with application
lifecycle activity are rejected, rolling back their parent invoice transaction. Numeric source user IDs can
overlap newly created application users. Prepare the required audit user before employee import, selecting a distinct, reviewed ID;
reconcile numeric user ID collisions before the legacy user import. Create/link the final administrator as described below. Legacy user import is insert-only: repeated runs leave existing user profiles,
Firebase UID, roles, schedules and employee links unchanged.

Journal source identity is `pg2mongo` / `journal-transaction:<numeric-id>`.
The API bridge can use a transaction-number identity under `legacy-api`, so do
not enable both import paths over the same transactions. Previously imported
`legacy-api` records require an explicit identity reconciliation before switching
versions; no automatic re-keying or deletion of financial history is performed.

## 4. Migrate and create the first administrator

```sh
emsys-cli db migrate --company <new-company-objectid>
emsys-cli user create --company <new-company-objectid> --uid <firebase-uid> --email <email> --role-name Administrador --branch-id <imported-branch-id>
```

Use an existing Firebase identity in the configured Firebase project. User create
writes the tenant record and then the Firestore company profile/Auth claim. If
Firebase linking fails after insertion, use `user sync-firebase` with the same
company/UID to recover; do not create a duplicate tenant user. Verify the profile
and claim select the new company, not the old company. A single Firebase profile
switch affects where that account opens in the portal; rehearse with a test UID.

The seeded `Administrador` has all seeded permissions and is a protected system
role. Importing legacy users does not grant them this role automatically. Keep
other users unlinked until their intended role and branch have been reviewed.

Through the authorized application, link exactly one active employee to the
administrator using `PUT /v1/employees/<id>/user-link` with `{"userId": <new-user-id>}`.
Do not assume legacy user and employee IDs identify the same person. This link is
required for invoice reservations and payment responsibility, even for admins.

## 5. Verify before launch

```sh
pg2mongo -c <staging-config> check-target --admin-uid <firebase-uid>
emsys-cli db audit-quality --database emsys_codex_test
```

`check-target` reads only. It checks baseline seeds/indexes, admin role grants,
branch and employee linkage, imported BSON shapes, tenant references, journal
balances and lifecycle fields. Use `--models-only` for object alignment without
login/origin prerequisites.
It checks each journal account reference, not just whether one account resolves.
It does not certify Firebase, all business rules, source completeness, semantic
account mappings, or the disposition of excluded resources.

Compare source/target counts **using identical date and inclusion filters**, each
invoice's totals and labels, total receivables, journals by transaction/method,
closeout totals, and account balances. Inspect old and recent invoices, multiple
branches, unpaid/part-paid/paid invoices, bank payments and customer addresses.
Review legacy open closeouts; use the application to establish today's current
closeout instead of assigning historical journals to today or synthesizing approvals.
New calendar metadata and derived daily reports are not rebuilt by the importer.

Start/restart the API after registering the company and after offline seed/import
changes, so company and authorization caches load the new tenant. In the portal,
verify login, `/v1/users/me`, branch scope, reports, customer/invoice reads, invoice
reservation and payment eligibility. Confirm a user from another company cannot
access this tenant. Permissions never bypass financial lifecycle checks.

Promote only after the staging evidence and excluded-data decisions are reviewed.
Actual Tenares source data and Firebase login were not exercised by the automated
fixture tests. Database copying and production cutover remain operator actions.
