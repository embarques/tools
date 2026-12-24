> Technical reference. The normal CLI now manages source snapshots automatically (legacy API or PostgreSQL for activity). Manual exports below are optional overrides for a previously frozen source or recovery. Follow [MIGRATION.md](../../MIGRATION.md) for the standard migration.

Normal imports now read PostgreSQL directly using your existing `db.toml`.
No legacy URL or manual JSON export is required. The importer automatically keeps
private source checkpoints for retries. File-based procedures below are optional
recovery/reference workflows; use [MIGRATION.md](../../MIGRATION.md) for normal commands.

# Tenares customer migration

1. Freeze the source and stop writes in the destination during migration.
2. Export **all** rows from `GET /api/customers/list/` to a private JSON file
   with `success: true`, `totalCount`, and the complete `data` array.
   Keep the extract and reports outside Git.
3. Configure `mongo.company_id`, the tenant database, and
   `transfer.customer_extract` in the private configuration.
4. Import users first. Review their legacy numeric identities against any
   pre-existing tenant users. Audit actors are resolved in `users`, not employees.

```bash
pg2mongo -c db.toml transfer user
pg2mongo -c db.toml transfer customer --dry-run
pg2mongo -c db.toml transfer customer
```

Use `--input /restricted/customers.json` to override the configured extract and
`--report /restricted/customer-review.json` to set the review path. The default
preview and apply reports are stored beside the source extract. No customer
writes are performed on dry runs.

Same trimmed, case-insensitive name plus at least one common normalized phone
links rows (including opposite phone slots and connected duplicate groups).
The smallest legacy ID is canonical unless an existing canonical mapping must
be preserved. Canonical source scalar values are used; all distinct source
phones and addresses are retained, with the first phone and address primary.
Distinct legacy address IDs are kept even when the address text matches.
Dates without a timezone are interpreted as UTC. Numeric balance strings are
accepted and stored in the API's float64 representation.

Conflicting types/balances, unmapped types, placeholder names, invalid rows and
ambiguous existing identities block the entire apply before customer writes.
Reconcile these findings explicitly; the importer never deletes or combines
multiple already-existing EMSYS customers. Missing audit users are reported and
omitted on new customers, not resolved through employees. Existing audit actors
are preserved if the corresponding source actor cannot be resolved.

Each canonical customer and its aliases in the tenant-local
`legacy_customer_id_mappings` collection commit together in a MongoDB
transaction. Back up this collection along with customers; it is required for
resolving merged legacy IDs in invoices and pickups. Reruns preserve canonical
ObjectIDs and do not change customer type. The migration requires a
transaction-capable MongoDB replica set and an offline cutover.

`transfer all --start-date YYYY-MM-DD --end-date YYYY-MM-DD` passes dates only
to date-based entities. Customers, containers, employees, and invoice descriptions always
use their complete configured extracts. Do not run downstream imports before
the prerequisite customer and user imports have succeeded.
