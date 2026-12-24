> Historical engineering report; for the current operator workflow, use [MIGRATION.md](../../MIGRATION.md).

# Current model alignment

The [December 10 model alignment report](model-alignment.md) supersedes
the earlier bank-application defaults and validation limits recorded below.
The historical audit remains as context.

# December 10 merge validation

Resolved conflicts with dev while retaining lookup-table imports, shared contact
helpers, container seal mapping, insert-only users and immutable pickup IDs.
Explicit legacy IDs and strict customer resolution remain the import identity
contract; natural-key helpers remain available for existing callers.

Reviewed the API invoice-comments additions at revision
96eeac8972eb81f9b069d7bd5073ba4474ffabd8 and refreshed the bundled BSON snapshot.
Comments are optional for historical invoices and resync does not set/unset them.
Added tests for comment BSON shape and the pickup immutable-ID update.
The combined suite passed 101 tests; 2 database integration tests were skipped.
Adjusted the older natural-key test to assert retained resume metadata, the
employee fixture to include shared address fields, and the pickup fixture to
provide its source identity. No tests were skipped or removed to resolve conflicts.
Financial completeness, settlement evidence and reporting limits below remain.

# Fresh-tenant follow-up audit

Reviewed against API `365f587` and the current working tree. The contract now
extracts the actual `user.User` model, BSON inline fields and declarations outside
model.go. The snapshot is accompanied by mapping and real transaction tests.

New findings fixed: conflicting API complaint index options blocked fresh tenant
creation; the Administrator seed lacked system-role protection; initial users
could not select a branch; source timestamps were overwritten on invoice/customer
import; invoice digitizers were used as financial responsibility; historical
uniqueness constraints differed from API indexes; dependent transfers continued
after failures; journal lifecycle defaults were missing and could reset on retry.

The initial user CLI now supports tenant-resolved `--branch-id` and explains
Firebase linking recovery after a partial external failure. Administrator grants
were verified by provisioning a fresh local tenant from the actual API seed.

Journal identity now uses the explicit `pg2mongo` namespace to avoid pretending
numeric transaction IDs equal the API bridge's transaction-number identity.
Do not mix these workflows without source identity reconciliation.

Read [MIGRATION.md](../../MIGRATION.md) for scope, commands, and unresolved launch
gates. In particular, the source query does not import a complete ledger or bank
settlement evidence. Automated fixtures do not certify actual Tenares data,
source completeness, account equivalence, report totals, or Firebase access.

---

The earlier audit below describes the inherited importer work. Where its setup,
identity, user model or readiness statements differ, this follow-up takes precedence.

# Import model audit

Reviewed against `../emsys-api`, revision
`21fd0dd6d8546f99da9c7b726cdc1d783c537649`. The bundled
`pg2mongo/api_contract.json` records exact hashes of the reviewed models, shared
BSON types, module services/repositories, and collection constants. These hashes
also cover uncommitted contents in those files at audit time.

## Findings and changes

| Import output | Current storage mapping |
| --- | --- |
| Customers | Complete frozen extract; normalized-phone/name duplicate groups, canonical `legacyCustomerId`, tenant alias mapping, embedded source addresses, account balance and user audit references. No branch or customer `oldID` imported. |
| Branches | Shared branch storage shape, existing phone arrays, secondary street preserved. |
| Employees | Numeric branch `_id`; preserve street/country from the existing source query. |
| Users | Canonical display `name`, numeric branch `_id`, source email and active status; preserve API-managed Firebase UID and role when the source does not supply them. |
| Containers | Preserve numeric IDs after full-extract designation collision review; canonical bookingNumber/transportCompany and synchronized seal fields, UTC business dates, monotonic sequence seeds, API tenant migration after dependent imports. |
| Employees | Frozen Tenares extract via Go operations CLI; API-allocated IDs, separate durable mapping, existing Portal edits preserved. |
| Deliveries | `employees` array of unique EmployeeDTOs. This DTO intentionally uses BSON `id`; the container reference uses `_id`. Removed old employee/helper fields during resync. |
| Pickups | `receivers` array of CustomerParty snapshots, resolved customer ObjectIDs, singular transaction addresses, `legacyPickupId`. Verbatim purpose and single comment blob, archival sector/driver snapshots (BSON id), stable numeric pickup ID, closed/route metadata preserved. |
| Invoices | `receivedBy` snapshot, completed registration, canonical branch/container references, resolved merged customer ObjectIDs, `legacyInvoiceId`, supervisor/digitizer and branch reference review. No new redundant receivedBy; private frozen scope/identity manifest. |
| Invoice details | ObjectID parent and detail references using BSON `_id`, `legacyDetailId`, numeric quantities; preserve existing detail identities across imports. |
| Barcodes | Canonical nested status/container/delivery `_id`, separate ObjectID `barcodeId`; write the global `barcodes` collection and embedded detail snapshots in the invoice transaction, preserving existing barcode identities. |
| Journals | Group source lines by transaction; require positive balanced cent totals; canonical `transactionId`, account/payment/statement `_id`, `createdBy`, source provenance and invoice/customer ObjectIDs. Use API-compatible `legacy-api` / `journal-transaction:<id>` identity. |
| Income statements | Lowercase status, BSON `accountsTransfer`, canonical reference IDs; remove obsolete supervisor snapshot. |
| Compatibility mappers | Delegate to the checked builders; removed the unused permissive legacy Pydantic model module. |
| Setup | Correct `activity_log`; index users by `userName` instead of obsolete `roles`; journal source identity index. Index setup no longer empties collections. |

Top-level `oldID` remains explicitly allowed importer metadata for existing resume
keys and migration of records from prior tool versions. Canonical API legacy ID
fields are written alongside it where those models define them. It is never used
as a replacement for a customer ObjectID inside embedded references.

## Enforcement and verification

- All active document builders reject fields absent from the reviewed BSON types,
  invalid nested reference types, numeric overflow, non-finite numbers, and wrong
  date/array shapes. Detail and journal documents are validated again after linking.
- `pg2mongo check-models` detects source changes or an unavailable API checkout
  during an explicit audit, without database access. Transfers use the bundled
  storage contract and do not depend on the API checkout at runtime.
- Tests cover the existing suite plus explicit audit drift detection, invalid shapes/types,
  customer resolution failures/ambiguity, transaction balance, and stable repeated
  detail/barcode imports and canonical journal writes using database test doubles.
- No live Postgres/Mongo import, migration, or API database integration test was run.

## Rollout and limits

1. Run the tests and `pg2mongo check-models`, then import representative data into
   a staging tenant and read it through the API before a full backfill.
2. Resync the required historical date range explicitly. The changes apply to
   documents processed by the importer; existing untouched records are not migrated.
3. Import prerequisite customers before invoices/pickups. Missing or duplicate
   legacy customer identities require correction rather than guessed ObjectIDs.
4. Legacy pickup employee/sector values cannot identify a current daily route.
   They are not converted into invented route records. Current route assignment
   requires a separate, explicit source-to-route mapping.
5. Journals that become unbalanced under the existing source filters are rejected;
   investigate their complete source transaction before changing those filters.
   Existing API records with a different transaction-number source identity require
   reconciliation before importing the same transaction through this tool.
6. Stored legacy statement totals are mapped for fields present in the source.
   New derived daily reporting summaries and API lifecycle side effects are not
   rebuilt by this importer. Verify/rebuild reporting through the API as needed.
7. Existing indexes and duplicates need staging review. The updated setup creates
   the current journal source identity index; it does not automatically drop old
   indexes. `oldID` is retained on imported journals for compatibility with prior
   importer indexes.
8. This audit covers every existing transfer command and its output. It does not
   add importers for newer API resources such as vehicles, routes, or inventory,
   or infer unavailable source fields. Structural validation is not a substitute
   for every API business rule, tenant migration review, or live integration test.
