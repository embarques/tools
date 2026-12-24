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

The complete date-independent scan uses the frozen Postgres invoice-detail
barcode and delivery views. For issued barcode numbers, it uses the issuing
invoice's container and branch prefix plus the container-prefix and piece-number
format used by the API. Delivery numbers must match `<sequence>-<designation>`.
The highest recognized issued sequence is used, never the row count or a
global barcode/delivery ID.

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

Use the EMSYS Go operations CLI version with the delivered-barcode delete guard.
The unlimited `pg2mongo transfer all` runs the API migration automatically after
all records are transferred. Standalone and limited imports require this step
after importing the rest of the dependent records:

```bash
emsys-cli db migrate --company <companyObjectID>
```

This promotes remaining aliases, installs the API-managed indexes and reconciles
counters using the loaded records. Re-run it to confirm idempotency. Before
reopening writes, verify invoice, barcode and delivery links by container ID;
verify historical names, next IDs and next sequences in a disposable tenant.
The importer does not rewrite already-existing foreign IDs or rebuild catalogs.
