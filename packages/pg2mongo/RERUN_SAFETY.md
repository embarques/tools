# Rerunning a full migration

Use the same tenant, PostgreSQL source, explicit date window and private snapshot
folder. Keep source and target staff writes frozen until reconciliation. Reports
are outcomes, not checkpoints: deleting a report does not delete or reset target
identities. Do not delete mappings or counters to force a replay.

Each record or invoice transaction commits independently. An interrupted command
can leave earlier records committed. Retrying resolves those identities again;
it does not assume that a previous report reached its final write. Conflicting
ownership or financial/lifecycle changes stop for review instead of being reset.
Existing source metadata can still be refreshed by the importers listed below.

| Step | Identity and replay behavior |
| --- | --- |
| Branch | Numeric source `_id` upsert; same source does not create another branch. Source metadata/settings are refreshed. |
| City | Numeric source `_id` upsert; counter synchronization uses `$max`. |
| User | Numeric source `_id`, `$setOnInsert`; prepared administrator/authentication data is preserved. |
| Employee | Tenant/source/legacy-ID mapping; employee, new catalog labels, mapping and audit commit together. Mapped employees are reused without allocating IDs or repeating creation audits. |
| Predefined route | Source numeric ID; unchanged coverage is skipped. Existing operator ZIP coverage is preserved; other changes require approval and preview-state checks. |
| Invoice description | Source numeric ID; unchanged name/price is skipped without a mutation or repeat audit. Price changes retain the existing explicit catalog update behavior. |
| Customer | One ObjectID and durable mapping per source ID, committed together. Similar contacts stay separate. Existing account balances must match the frozen source in preview and again inside the write transaction; replay never writes the balance or creation audit. |
| Container | Numeric source `_id`; source sequence evidence and existing sequences are combined with `$max`. Replays cannot lower barcode/delivery sequences. |
| Delivery | Numeric source `_id` upsert, mapped employee references. Full migration includes selected invoices' delivery dependencies even after the cutoff. No payment, stock movement or journal posting is performed. |
| Income statement | Numeric source `_id`; summary totals and closeout documents are insert-only. Existing totals, state and financial context must match the source; replays cannot reopen or reset them. Invoice dependency synchronization follows the same rule. |
| Invoice | Source ID plus exact unique source number, checked before and inside the transaction. Whitespace variants are preserved separately. Existing financial values, lifecycle and party/branch ownership must match; replay does not write monetary values or creation audit fields. |
| Invoice details/barcodes/journals | Existing detail, printed-piece, shared barcode and journal source identities are reused. Detail amounts/quantities and piece status/container/delivery changes block replay. New numeric barcode IDs reserve one counter block above both persisted rows and reserved IDs in the invoice transaction; exact replay reserves none. Catalog updates preserve unrelated fields. Balanced historical journals are insert-only by unique source key and carry `invoicePaymentApplied`; replay never reposts receipts or resets lifecycle/application flags. |
| Pickup | Legacy pickup identity with a unique index; counter allocation and insert are in one transaction. Existing numeric IDs are reused, completed/voided pickups remain unchanged, and creation audit fields are preserved. |
| User activity | Unique `legacyActivityId` and `$setOnInsert`; repeated batches do not append duplicate history or apply their recorded amounts. |
| Final Rust tenant migration | Indexes/seeds/backfills reuse their existing keys. Account seeding excludes balances; numeric counters only advance with `$max`. Already converted loan IDs are not converted or audited again. |

Financial discrepancies require reconciliation. A replay is not a way to refresh
balances after staff activity or silently accept a changed financial source.
Legacy journal groups may contain a business row such as `PAYMENT` and a
`SYSTEM` counter-entry. Both remain in the same balanced journal, with all source
line IDs retained. The business row determines the transaction type; `SYSTEM`
does not create a second journal or additional receipt. Groups with conflicting
business types, only `SYSTEM` rows, or unequal debits and credits still stop.
Without explicit dates the command may select a later window based on target
resume timestamps; that changes coverage, not the identity keys above. Keep the
original end date fixed for an exact retry; expanding “today” selects new work.

Historical invoice validation preserves independently entered line totals,
overpayment balances, legacy paid statuses, missing quantities and blank line
descriptions. Normal record validation remains strict; exceptions require a
positive legacy source identity. Subsequent financial changes still block replay.
The three reviewed chart crosswalks are documented in MIGRATION.md; ambiguous
posting accounts are never chosen by fuzzy matching. Custom accounts used by a
journal are marked posted in the same transaction as the invoice and journal.

See [the validation report](IMPORT_VALIDATION.md) for the completed unrestricted
import/replay rehearsal, unchanged collection fingerprints and test coverage.
