> Technical reference. The normal CLI now manages source snapshots automatically (legacy API or PostgreSQL for activity). Manual exports below are optional overrides for a previously frozen source or recovery. Follow [MIGRATION.md](../../MIGRATION.md) for the standard migration.

Normal imports now read PostgreSQL directly using your existing `db.toml`.
No legacy URL or manual JSON export is required. The importer automatically keeps
private source checkpoints for retries. File-based procedures below are optional
recovery/reference workflows; use [MIGRATION.md](../../MIGRATION.md) for normal commands.

# Tenares predefined route migration

Predefined routes are reusable appointment city/ZIP coverage filters, not crews,
daily routes, stop assignments, or barcode routes. Import them through the EMSYS
API; never write derived arrays, copy from `legacy_routes`, or create placeholder
IDs.

## Prepare

1. Deploy the EMSYS API version supporting explicit IDs, derived
   `zipcodeRanges`, and `predefinedRoute.id` pickup filter expansion. Reconcile
   tenant permissions (seed IDs 190–193) and refresh the session permission cache.
2. Export the **complete actual** Tenares `GET /api/pickup/list_routes/` response
   to a private JSON file, with `success: true`, `totalCount`, and the full
   `data` array containing numeric `id`, string `name` and string `cities`.
   Do not use sample or browser-only rows.
3. Point `mongo.company_id`, `mongo.db` and `api.base_url` at the same
   disposable tenant and set `EMSYS_API_TOKEN` to an authorized bearer token
   (view/create and, for reviewed changes, update grants).
   Keep portal writes disabled while importing.
4. Configure `transfer.predefined_route_extract` in `db.toml`, or pass `--input`.

## Preview, apply, repeat

```sh
pg2mongo -c db.toml transfer predefined-route --dry-run
pg2mongo -c db.toml transfer predefined-route
pg2mongo -c db.toml transfer predefined-route --dry-run
```

The alias `transfer predefined-routes` is equivalent. The importer checks the
frozen source against the nine reviewed Tenares routes (IDs 2, 3, 4, 5, 6, 7, 9,
10, 13). Review unexpected or missing rows, names, or coverage before changing
the reviewed map. Source spelling and order are retained; whitespace is
collapsed and duplicate cities are removed case-insensitively.

A private JSON report (source SHA-256, company, normalized payloads, target
snapshots, conflicts, decisions and readback) is written alongside the extract
unless `--report` is supplied. A dry run performs GET requests only. Any
unreconciled collision or invalid row blocks **all** writes in this catalog.
Exact matches are skipped rather than written again. A different target name is
an identity collision and must be reconciled manually. Same-name city
differences require explicit per-ID operator confirmation after reviewing the
report:

```sh
pg2mongo -c db.toml transfer predefined-route --approve-update 7 --dry-run
pg2mongo -c db.toml transfer predefined-route --approve-update 7
```

Only send `id`, `name`, `content` on create; updates send only `name` and
`content` to the explicit ID. The API computes the derived fields. Routes with
matching cities and added ZIP coverage are preserved and reported separately.
A target containing ZIP coverage and changed cities must be reconciled manually
so no ZIPs or ranges are erased. Apply re-reads each target before writing and
verifies the API response by ID afterward. The API does not offer a conditional
update endpoint, so keep the tenant quiescent. Partial failures stop the import;
inspect the report and repeat the same frozen extract.

`transfer all` includes predefined routes before the dependent pickup import;
`--route-input`, `--route-report` and repeatable `--approve-route-update ID`
override the route options independently of the invoice window. Dates and
`--limit` do not restrict this catalog.

## Portal signoff (disposable tenant)

- Verify the nine original numeric IDs, names, and normalized city lists.
- Confirm no unused IDs appear, no `legacy_routes` documents were copied,
  and the initial ZIP column is empty in a fresh tenant.
- Create a disposable route without an ID using Portal or the API. The API
  allocates above both the highest existing ID and its counter: ID 14 in a
  fresh tenant with these nine routes, or higher in a nonempty tenant. The CLI
  does not manufacture a dummy route or write the counter.
- Filter appointments by each route. Verify mixed-case city matches. Add an
  exact ZIP and a range (e.g. `10001-10040`) through the normal Portal form,
  then verify both inclusive boundaries, ZIP+4 within the range, exclusion of
  malformed ZIPs, and correct city OR ZIP OR range semantics. This is API
  behavior; pg2mongo does not implement pickup filtering.
- Rerun the source extract and confirm stable IDs, no duplicates, and continued
  operator-added ZIP coverage. Check another tenant remains untouched.
