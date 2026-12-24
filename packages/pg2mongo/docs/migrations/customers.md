# Tenares customer migration

Normal commands read PostgreSQL using your existing `db.toml`; no legacy URL
or manual JSON export is required. Freeze the source and stop destination writes
while importing. The importer keeps private, checksummed source checkpoints.
Import users before customers so audit identities can resolve.

`pg2mongo transfer all` limits customers to the senders/receivers referenced by
its eligible invoices and pickups. It pins the invoice date window once, respects
the invoice limit and pickup scope, and freezes that dependency set in a separate
customer snapshot. The standalone commands below intentionally import **all**
customers; use them only for a full customer-catalog import. Neither action deletes
customers already in the target.

```bash
pg2mongo transfer customer --dry-run
pg2mongo transfer customer
```

Each PostgreSQL customer ID remains a separate EMSYS customer. Customers with
the same name or phone are never merged. Each record keeps its own source
balance, type, phones and address. Duplicate contact groups remain informational
in the report and do not block import or combine financial values.

Missing/null names are stored as empty strings, matching the old mapper.
Whitespace and placeholder names are preserved as supplied. The report lists
these source-quality findings without blocking historical imports; names are
never invented and records are not dropped. Normal record validation still
requires a nonblank name outside this explicitly identified legacy import path.

Invalid IDs, amounts, types, references and inconsistent existing mappings still
block all customer writes during preflight. If a prior import already merged
source IDs, the importer stops for explicit reconciliation rather than splitting
existing customer or invoice history automatically.

Each customer and its one-to-one entry in the tenant-local
`legacy_customer_id_mappings` collection commit in the same MongoDB transaction.
Back up both collections. Invoices and pickups resolve each original source ID
through its own mapping. Reruns reuse the existing customer ObjectID and preserve
customer type; they do not match customers by contact details.

Source balances use the existing API numeric storage representation; they are
neither summed nor replaced by another customer's balance. Numeric strings are
accepted. Distinct address IDs and source timestamps are preserved; dates
without a timezone are interpreted as UTC.

Use `--report /private/customer-review.json` for an explicit private report path.
Optional existing frozen sources remain supported through `--input` or
`transfer.customer_extract`; no export step is needed for the normal workflow.
The standalone customer action has no date filter; the full run selects customer
IDs through its invoice date window and pickup scope.
