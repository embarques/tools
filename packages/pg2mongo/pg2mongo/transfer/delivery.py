from __future__ import annotations

from pg2mongo.contract import validate_record
from pg2mongo.references import validate_reference_batch
from pg2mongo.employee_mapping import resolve_company, map_employee_rows

from datetime import datetime
from typing import Optional

import click
from pymongo import UpdateOne

from pg2mongo.builders.delivery_build import build_delivery_doc
from pg2mongo import collections as cols
from pg2mongo.clients import connect_postgres, connect_mongo
from pg2mongo.cli.context import resolve_verbose, verbose_option
from pg2mongo.transfer.common import resolve_settings_from_ctx, close_connections_safe
from pg2mongo.transfer.progress import TransferProgress


DELIVERY_SQL = """
SELECT
    id,
    gen_num,
    delivery_date,
    delivery_number,
    container_id,
    container_designation,
    employee_id,
    employee_name,
    helper1_id,
    helper1_name,
    helper2_id,
    helper2_name
FROM vwdelivery_api
WHERE date_part('year', delivery_date) BETWEEN %s AND %s
ORDER BY id
"""


@click.command("delivery")
@click.option(
    "--start-year",
    type=int,
    default=2022,
    help="Start year for deliveries (delivery_date year). Defaults to 2022.",
)
@click.option(
    "--end-year",
    type=int,
    default=None,
    help="End year for deliveries (delivery_date year). Defaults to current year.",
)
@click.option(
    "--limit",
    type=int,
    default=None,
    help="Limit number of records processed (for testing).",
)
@click.option(
    "--dry-run",
    is_flag=True,
    help="Preview actions without writing to Mongo.",
)
@verbose_option
@click.pass_context
def delivery_cmd(
    ctx: click.Context,
    start_year: int,
    end_year: Optional[int],
    limit: Optional[int],
    dry_run: bool,
    verbose: int,
):
    """
    Transfer delivery records from Postgres → MongoDB (deliveries collection).
    """
    verbose = resolve_verbose(ctx, verbose)

    if end_year is None:
        end_year = datetime.utcnow().year

    settings = resolve_settings_from_ctx(ctx, verbose=verbose)

    pg_conn = None
    mongo_client = None

    try:
        # 1) Connect DBs
        pg_conn = connect_postgres(settings, verbose=verbose)
        mongo_client = connect_mongo(settings, verbose=verbose)

        company_id = resolve_company(mongo_client, settings)
        db = mongo_client[settings.mongo.db]
        coll = db[cols.DELIVERIES]

        if verbose:
            click.secho(
                f"[deliveries] Year range: {start_year} → {end_year}",
                fg="cyan",
            )
            click.secho(
                f"[deliveries] Querying Postgres vwdelivery_api…",
                fg="cyan",
            )

        # 2) Run query
        with pg_conn.cursor() as cur:
            cur.execute(DELIVERY_SQL, (start_year, end_year))
            rows = cur.fetchall()

        total_rows = len(rows)
        if total_rows == 0:
            click.secho(
                "[deliveries] No delivery records found for given year range.",
                fg="yellow",
            )
            return

        if limit is not None:
            rows = rows[:limit]

        if verbose:
            msg = f"[deliveries] Retrieved {len(rows)} rows from Postgres"
            if limit is not None:
                msg += f" (limit={limit})"
            click.secho(msg, fg="cyan")

        progress = TransferProgress(
            label="Deliveries",
            total=total_rows,
            limit=limit or 0,
            verbose=verbose,
        )
        progress.announce()

        rows = map_employee_rows(db, company_id, rows, ("employee_id", "helper1_id", "helper2_id"))

        # 3) Build bulk upsert operations
        ops: list[UpdateOne] = []
        documents = []
        with progress:
            for row in rows:
                doc = build_delivery_doc(row)
                validate_record("delivery", doc)
                documents.append(doc)
                doc_id = doc["_id"]
                set_doc = {k: v for k, v in doc.items() if k != "_id"}
                hint = f"id={doc_id} name={doc.get('name')}"
                if progress.enabled(2):
                    employees = doc.get("employees") or []
                    employee_names = ", ".join(
                        e.get("name", "") for e in employees if e.get("name")
                    )
                    container = doc.get("container") or {}
                    hint += f" employees=[{employee_names}] container={container.get('name', '')}"
                progress.step(hint, emit=verbose)

                if progress.enabled(4):
                    progress.secho(f"[delivery] doc={doc!r}", fg="white")

                ops.append(
                    UpdateOne(
                        {"_id": doc_id},
                        {
                            "$set": set_doc,
                            "$unset": {
                                "employee": "",
                                "helper1": "",
                                "helper2": "",
                                **({"container": ""} if "container" not in doc else {}),
                            },
                        },
                        upsert=True,
                    )
                )

        validate_reference_batch(db, "delivery", documents)
        if dry_run:
            click.secho(
                f"[DRY-RUN] would upsert {len(ops)} documents into "
                f"{cols.qualified(settings.mongo.db, cols.DELIVERIES)}",
                fg="yellow",
            )
            return

        # 4) Execute bulk_write
        result = coll.bulk_write(ops, ordered=False)

        click.secho(
            (
                f"[deliveries] Upsert complete → "
                f"matched={result.matched_count}, "
                f"modified={result.modified_count}, "
                f"upserted={len(result.upserted_ids)}"
            ),
            fg="green",
        )

    finally:
        close_connections_safe(pg_conn, mongo_client)
