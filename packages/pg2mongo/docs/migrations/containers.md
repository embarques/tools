> Technical reference. The normal CLI now manages source snapshots automatically (legacy API or PostgreSQL for activity). Manual exports below are optional overrides for a previously frozen source or recovery. Follow [MIGRATION.md](../../MIGRATION.md) for the standard migration.

Normal imports now read PostgreSQL directly using your existing `db.toml`.
No legacy URL or manual JSON export is required. The importer automatically keeps
private source checkpoints for retries. File-based procedures below are optional
recovery/reference workflows; use [MIGRATION.md](../../MIGRATION.md) for normal commands.

# Tenares container migration

Freeze the source and pause EMSYS writes and legacy sync. Export every page of
`GET /api/containers/list/paginated/` into one private JSON file:
`{"success": true, "totalCount": N, "data": [...]}`. Set
`transfer.container_extract` in the tenant's config or supply `--input`.
The company ID must resolve to the configured tenant database.

```bash
pg2mongo -c db.toml transfer container --dry-run
pg2mongo -c db.toml transfer container
```

Review the private report (override its path with `--report`).
Duplicate IDs or case-insensitive designations, mismatched target identities,
invalid dates/designations/sequence values, and unreviewed sequence ambiguity
block the import. Missing booking numbers are listed for staff review; such
historical records can be imported but must receive a booking number to be
editable through the current API. No target container is deleted or rekeyed.

The importer preserves each source `id` as BSON `_id`, copies the historical
designation into `name`, writes `bookingNumber` and `transportCompany`, and
keeps `seal` and `sealNumber` synchronized. Customs defaults are SA13-TID;
existing ITN, customs choices and audit fields are preserved. Null dates are
omitted. Non-null business dates are stored at midnight UTC.

## Sequence evidence

The complete date-independent scan reads PostgreSQL `barcode` and `delivery`
records directly, including records whose original invoice/detail no longer
exists. It uses each record's own `container_id` and stored per-container
`gen_num`. These are the source's generated sequences, not global row IDs or
record counts. Unprinted rows with a reserved `gen_num` also protect that counter.

Printed numbers are checked against known source branch prefixes and container
names. When a label or delivery retains an old name/prefix after reassignment,
the importer reserves the printed sequence in that original namespace as well
as respecting the assigned container's source sequence. Historical formatting is
reported without treating a valid stored `gen_num` as missing evidence. If both
stored and decoded evidence exist, the higher observed value is retained.

Out-of-range stored sequences still block writes. A number with neither a valid
stored sequence nor a recognized printed namespace still requires a reviewed
source high-water mark; this check is not removed. No printed label or delivery
number is changed. Reads use the configured PostgreSQL schema and bounded cursors.

A richer source extract may include documented, reviewed high-water marks in
`barcodeSequence` and `deliverySequence` (snake_case aliases accepted). These
are particularly important for deleted/omitted labels or historical numbering
formats which cannot be decoded. Include a reviewed source high-water mark if
the report identifies unrecognized issued numbers. It must be at least the
observed maximum. Observed records alone cannot prove that deleted or otherwise
unavailable numbers were never issued.

Writes use MongoDB `$max` on both counters and on the container ID counter, so
reruns do not decrease them. With no known issued numbers or source seeds,
existing counters are retained and new containers start at zero.

## After the dependent imports

Use the native Rust EMSYS CLI installed with `make install-cli`.
The unlimited `pg2mongo transfer all` runs the Rust tenant migration automatically after
all records are transferred. Standalone and limited imports require this step
after importing the rest of the dependent records:

```bash
emsys-cli --config ./db.toml db migrate --company <companyObjectID>
```

This promotes remaining aliases, installs the API-managed indexes and reconciles
counters using the loaded records. Re-run it to confirm idempotency. Before
reopening writes, verify invoice, barcode and delivery links by container ID;
verify historical names, next IDs and next sequences in a disposable tenant.
The importer does not rewrite already-existing foreign IDs or rebuild catalogs.
