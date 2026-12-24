> Technical reference. The normal CLI now manages source snapshots automatically (legacy API or PostgreSQL for activity). Manual exports below are optional overrides for a previously frozen source or recovery. Follow [MIGRATION.md](../../MIGRATION.md) for the standard migration.

Normal imports now read PostgreSQL directly using your existing `db.toml`.
No legacy URL or manual JSON export is required. The importer automatically keeps
private source checkpoints for retries. File-based procedures below are optional
recovery/reference workflows; use [MIGRATION.md](../../MIGRATION.md) for normal commands.

# Tenares invoice-description catalog

Use the EMSYS invoice-description preserve-ID HTTP API. This catalog contains
optional invoice merchandise shortcuts, not inventory SKUs, barcode labels or
invoice details. Existing invoice details are not modified.

## Prepare the source and target

- Freeze all pages from `GET /api/invoices/list_descriptions_paginated/?page=&start=&limit=`.
  Record timestamp, offsets and total count. Merge the data arrays into one
  `{"success":true,"totalCount":47,"data":[...]}` envelope; 47 is an example,
  not a required total. Sort by ID; retain the immutable extract privately.
- Configure the target company ID in `[mongo]` and ensure the API deployment
  points to the same tenant/database. It must support preserved-ID POST.
- Use a tenant bearer token authorized for settings view/create/update.
  No branch or employee master data is needed by the catalog import.
- Configure your private TOML:

  ```toml
  [transfer]
  invoice_description_extract = "/restricted/invoice-descriptions.json"

  [api]
  base_url = "https://YOUR_API_HOST/v1"
  ```

  Set `EMSYS_API_TOKEN` in the environment from your authorized login. Do not
  commit the token or include it in reports. Use HTTPS except local development.

## Run

```sh
pg2mongo -c db.toml transfer invoice-description --dry-run
pg2mongo -c db.toml transfer invoice-description
```

Override the configured paths with `--input FILE` and `--report FILE`. Preview
and apply save private JSON reports beside the extract by default. Full transfer
also imports this catalog independently of the date window:

```sh
pg2mongo -c db.toml transfer all --start-date 2022-01-01 --end-date 2026-12-23 -v
```

Full transfer accepts `--invoice-description-input FILE` and
`--invoice-description-report FILE`. The existing
`transfer tables --tables invoice_description` spelling delegates to the same
API implementation. The catalog always requires all source rows.

## Validation and recovery

The importer preserves numeric IDs, trims names, defaults null prices to zero,
and rejects invalid/nonfinite prices, duplicate IDs, incomplete extracts and
different target names on the same ID. IDs 22 (RECHARGE) and 27 (RECARGO) are
excluded. Other fee-like names require review; add explicitly approved IDs and
reasons to `transfer.invoice_description_exclusions` before applying. Existing
excluded IDs in the target require manual reconciliation, not automatic deletion.
Similar names are informational, never merged or rewritten.

The preview records coverage, source SHA256, proposed inserts/price updates,
unchanged rows, existing prices, exclusions and similarity groups. Apply repeats
the preview before any POST. The API sets timestamps and enforces permissions:
201 creates, 200 replays or updates a matching name, 403/409 stop the batch.
Each accepted POST is recorded and verified by GET by ID; retain the report
if interrupted and rerun the same frozen extract. Review prior/current prices
and status before rollback. Never delete unrelated native records.
