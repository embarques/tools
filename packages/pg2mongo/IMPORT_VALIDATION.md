# Historical migration validation

The import workflow was exercised with an enforced read-only PostgreSQL source
and a disposable localhost MongoDB 7 replica set. The live tenant, Firebase
profiles, installed CLI and normal working checkouts were not modified.

Validation covered every full-transfer stage, native employee/catalog/activity
operations and the final Rust tenant migration. The unrestricted import and full
replay completed. Canonical data/mapping/counter hashes remained unchanged on
replay, and activity replay inserted no records. Source and target invoice and
currency/rate-grouped journal totals matched. Individual customer balances and
unique source journal-line coverage were verified independently.

An all-stage dry-run smoke check with an explicit `--limit 1` also passed and
left persisted documents and counters unchanged. This is limited preview
coverage; the unrestricted write and replay runs cover the complete window.

The Python suite passed **274 tests**, with real local MongoDB integration and
actual API BSON decoding enabled and no skipped tests. Coverage includes
transaction rollback, custom-account posting locks, replay, tenant isolation,
integer bounds, immutable source verification and strict normal validation.
The Rust suite passed **82 tests**. Formatting and Clippy checks for all
targets/features passed with warnings denied.

Historical cases retained their source values: independent billed amounts,
overpayment balances, legacy paid statuses, absent quantities, blank detail
descriptions, invoice-number whitespace variants and moved barcode references.
Anonymous activity remains unattributed, and entity-less history retains its
original text. Missing descriptions or unresolved supplied actors still block
without explicit review.

Invoice detail reads are bounded to 100 headers and 16 MiB per source batch. A
synthetic regression verifies 205 headers use three detail queries without lost
or duplicated coverage. These checks do not predict Atlas throughput.

Detailed tenant-specific counts, source identifiers, dates, amounts and hashes
remain in the operator's private rehearsal notes. Committed regression fixtures
are synthetic. The documented import scope excludes standalone journals, loans,
documents and inventory; source reconciliation and Portal login verification
remain separate checks.

Update both repositories and rebuild the native Rust CLI with `make install-cli`.
Tools rejects a binary without activity source capability version 1 before writes.
