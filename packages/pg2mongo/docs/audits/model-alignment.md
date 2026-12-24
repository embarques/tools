> Historical engineering report; for the current operator workflow, use [MIGRATION.md](../../MIGRATION.md).

# Import model alignment report — December 10, 2026

## Result and scope

The PostgreSQL-to-MongoDB importer now validates its output against the current
API's BSON storage models and checks the fields, references and accounting
invariants needed to use those records. Historical origin, route attribution,
Firebase setup and approval evidence are not prerequisites for model alignment.

Source of truth: `emsys-api` revision
`96eeac8972eb81f9b069d7bd5073ba4474ffabd8`. Implementation starts from tools `dev`
after PR #2 (`7b000a8`). No API source, dependency versions, live databases,
Firebase identities or production infrastructure were changed.

## Changes by object

| Object | Result |
| --- | --- |
| Customers | `addresses[]` with stable ObjectIDs, `phones[]` with a primary phone even when only the second legacy phone exists, email/notes selected from the source, initialized receiver arrays on insert. Existing API receiver links survive resync. Singular legacy address/phone fields are removed on resync. |
| Invoice/pickup parties | Singular address snapshots with resolved customer ObjectIDs. Optional email/ID number and pickup receiver zipcode now reach the builders. |
| Employees | Legacy active/inactive state and state/address fields are retained when available. Optional source fields use PostgreSQL JSON projection so older views/tables do not need new columns. |
| Users | Insert-only behavior remains; existing identities, permissions, schedules and profiles are preserved. Branch references are checked in the target tenant. |
| Containers | Existing customs/seal mappings retained; monetary values normalize to cents. |
| Deliveries | Employee DTO `id` tags remain distinct from other BSON `_id` references. Containers/employees resolve in the same tenant. Delivery import now precedes statements and invoice barcodes that reference it. |
| Invoices | Required operational fields checked before writing. `paidStatus` follows API OPEN/CLOSED values; `balance = cost - discount - payment`, with no negative totals. Source surcharge remains a separate field, matching the API balance formula. |
| Details/barcodes | Strict numeric parsing, line-total checks, required label status/catalog references, stable IDs, invoice numbers/descriptions and source barcode modification timestamps. Full batch validates before replacing stored details/labels. |
| Journals | Balanced cent amounts, valid account lines, consistent transaction grouping, no duplicate source lines, supported lifecycle/method values, canonical target chart snapshots and tenant-local references. Corrected the chart lookup from obsolete `chart_accounts` to the API collection `accounts`. Receipt amount excludes receivable/discount turnover in INITIAL-PAYMENT entries. |
| Income statements | Current BSON summary names and source totals retained and normalized to cents. Status normalization and tenant reference checks added. Missing historical summaries/approvals are not fabricated. |
| Cities/invoice descriptions | Added to the generated API contract and the same builder/write validation as other imports; invalid ID widths, prices and unknown BSON fields fail. |

Optional zero references are omitted rather than stored as `{_id: 0}`. Source-owned
optional references absent on resync are unset where applicable. Required
references fail closed. No new customer receivable balance is invented.

## Accounting behavior

Imported invoice `payment`/`balance` represent already-posted historical totals.
Historical receipt journals therefore explicitly record `invoicePaymentApplied:
true`, `clearingRequired: false` and `clearanceStatus: NOT_REQUIRED`. Importing
these records does not invoke payment posting or add their amounts to invoices.
Reconciliation remains OUTSTANDING; no cleared/reconciled actor or date is
invented. Already-cleared/reconciled, changed, deferred or otherwise protected
journals cannot be overwritten by offline resync.

For example, an initial invoice with cost 100, discount 10, payment 30 and balance
60 can have total balanced debits/credits of 110. Its `transactionAmount` is 30,
not 110. Tests cover that case. Imported selected receipts cannot exceed the
payment already stored on the invoice. Conflicting source transaction metadata,
invalid lines, unbalanced entries, absent/nonposting accounts and mismatched
account names/types are rejected rather than guessed or silently posted.

Assumption: this workflow imports posted historical balances, not pending bank
receipts from the new application's deferred-clearing workflow. A genuinely
unapplied legacy receipt needs a separate explicit mapping; do not use this
workflow to turn it into an applied payment. No settlement approval is implied.

## Verification

Run from `packages/pg2mongo` with `EMSYS_API_PATH` pointing at the reviewed API:

```sh
python -m pg2mongo.contract
python -m pytest -q -p no:cacheprovider tests
```

The full opt-in verification additionally sets `APP_ENV=codex`,
`RUN_INTEGRATION_TESTS=true`, `RUN_GO_CONTRACT_TESTS=true`, and
`EMSYS_BOOTSTRAP_TEST_URI=mongodb://127.0.0.1:27219/?directConnection=true`.
Tests refuse other integration endpoints. The Go harness uses an isolated child
module and the local dependency cache with network resolution disabled.

**Final full run: 140 passed, no skipped tests**, including 5 isolated MongoDB
integration tests and the actual Go-model decoder. Contract fingerprint and
`git diff --check` checks also passed.

Verification includes:

- All 14 importer object types decoded through actual Go API models, including
  nested ObjectID/numeric references and the differing DTO BSON tags.
- Real MongoDB 7 replica-set transactions: repeat imports preserve identities and
  payments; invalid target accounts and conflicting barcode ownership roll back
  the invoice, details, labels and journals together.
- Tenant isolation: records in a second disposable tenant do not satisfy the
  first tenant's customer/account references.
- A synthetic 1,200-customer-reference batch used 3 projected `find` queries,
  bounded to 500 IDs each. Mongo explain confirmed the `_id` index; measured
  lookup time was 15.43 ms on the local fixture. This is a correctness/query-budget
  measurement, not a production throughput claim or a before/after speedup.
- Regression coverage for missing fields, invalid enums/ID widths, rounding,
  invalid monetary input, line balance, duplicate/conflicting transaction lines,
  receiver-link preservation and dependency order.

## Checking stored objects

```sh
pg2mongo -c <staging-config> check-target --models-only
```

This checks BSON shapes across all 14 output collections and tenant references
without requiring administrator/Firebase readiness or historical origin records.
It also checks journal balance. The existing full target check remains available
for a launch-readiness review. A stored-model check is read-only.

## Remaining limits

These changes affect subsequent imports and explicit resync windows; they do not
silently repair untouched records. Rehearse a representative frozen source window
in staging and run the model check before using the resulting tenant.

The existing source query's date/type/invoice filters are unchanged. This work
aligns objects selected by those queries; it does not add standalone ledger,
loan, inventory or route importers, rebuild materialized daily reports, or prove
source completeness. Source totals and partial ledger coverage are preserved,
not replaced with invented balancing entries. Account IDs with different meanings
must be mapped explicitly before import; matching a number alone is insufficient.

No real business PostgreSQL dataset or production tenant was read or written.
The original checkout's uncommitted backfill command and local documents remain
untouched and are outside this PR. No deployment or live import is included.
