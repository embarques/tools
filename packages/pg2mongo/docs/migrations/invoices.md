> Technical reference. For the complete operator workflow, use [MIGRATION.md](../../MIGRATION.md).

# Historical Tenares invoice migration

This is the historical PostgreSQL importer, not the API's recent live bridge.
Pause legacy sync and staff writes, preserve the source backup, and use a
disposable tenant first. Import branches, users, customer/employee mappings,
containers, deliveries, accounts and barcode statuses before invoices.
Install the API-managed unique invoice-number index before importing.

Choose and review the modification-date window (UTC, inclusive). This importer
selects non-void completed invoices only. Outside-window, void/pending records
and excluded journal types/account 19 are counted in the manifest, not silently
claimed as migrated. Use the authoritative `vwinvoice_details_api` source, not
barcode-status-derived line prices. All source reads use one repeatable-read,
read-only PostgreSQL transaction.

```bash
pg2mongo -c db.toml transfer invoice --start-date 2022-01-01 --end-date 2026-12-23 --dry-run --report /restricted/invoice-preview.json
pg2mongo -c db.toml transfer invoice --start-date 2022-01-01 --end-date 2026-12-23 --approve-scope --report /restricted/invoice-apply.json
```

Review the preview before approving. With `transfer all`, pass
`--approve-invoice-scope` and optionally `--invoice-report /restricted/invoices.json`.
Do not use a limited or incremental run to certify full history.
Default reports are private files under `~/.pg2mongo/reports`.

## Identity and ownership

- Invoice number remains as printed; invoice ObjectID and `legacyInvoiceId`
  persist. A number belonging to another source ID, native or reserved invoice
  is a blocking conflict.
- Detail ObjectIDs persist by parent invoice and `legacyDetailId`. Zero-label
  lines remain present. Missing price/amount is a conflict, distinct from zero.
  Available source timestamps are copied; missing ones are counted, not invented.
  Requested label counts differing from issued pieces are reported.
- Each embedded piece retains its numeric source ID and printed number.
  Embedded and catalog copies share a stable `barcodeId`; the catalog gets
  its own numeric row ID. No destructive delete/reinsert. Conflicting ownership,
  missing prior source lines/pieces, duplicate numbers and separate live logistics
  assignments block apply.
- Resolve each piece container by its own ID/name; fall back to the header only
  with no piece evidence. Status name is preferred; translations are recorded.
  Delivery references must agree with the piece container.
- Resolve supervisor from employee mappings; digitizer from Users, branch from
  the tenant catalog and parties from canonical customer aliases. No new daily
  route or redundant receivedBy.

## Finance and acceptance

The header copies source amounts/paid state; discrepancies against the API balance
invariant block writes. A missing paid state uses the API balance-based default.
Selected journal rows are grouped/balanced without replaying payments or loans.
Overlapping API bridge journal history requires reconciliation. The manifest
reports selected debits/credits by currency and rate and compares receipts only
when header currency/rate evidence is comparable. Other receipt amounts require
manual review; the importer does not certify full financial or clearance history.

Each header, detail rows, catalog pieces and selected journals commit together
with readback checks. Earlier transactions remain committed if a later invoice
fails. Retry the same approved frozen window. Manifest includes source checksum,
scope/counts, exclusions, identity crosswalk, pending histories, errors and
committed counts.

Separate imports are required for comments, complete journal/loan/settlement
history, document bytes/checksums, package tracking and activity. Verify each
resource independently in Portal and compare an untouched tenant. Re-run in
a rehearsal tenant and prove no duplicate identities; test mixed-container
pieces, scanner, permissions and delivery completion with disposable records.
Keep a recovery point and disable legacy sync before opening live writes.
The CLI does not perform Portal acceptance automatically.
