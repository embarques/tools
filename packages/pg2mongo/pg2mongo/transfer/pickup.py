from __future__ import annotations

from typing import Optional

import click
from pymongo import UpdateOne
from pymongo.errors import PyMongoError

from pg2mongo.references import validate_reference_batch
from pg2mongo import collections as cols
from pg2mongo.references import customer_ids_for_rows
from pg2mongo.contract import validate_document, validate_record
from pg2mongo.cli.context import resolve_verbose, verbose_option
from pg2mongo.transfer.common import (
    resolve_settings_from_ctx,
    connect_postgres_and_mongo,
    get_date_window,
    close_connections_safe,
)
from pg2mongo.transfer.progress import TransferProgress, count_sql_rows
from pg2mongo.builders.pickup_build import build_pickup_doc, format_pickup_verbose
from pg2mongo.sequences import ensure_counters
from pg2mongo.utils import get_next_sequence


_BATCH_SIZE = 200

PICKUP_COUNT_SQL = """
SELECT COUNT(*)::bigint AS cnt
FROM vwpickup_api
WHERE pickup_modified BETWEEN SYMMETRIC %s AND %s
"""


PICKUP_SELECT_SQL = """
        SELECT id,
               pickup_date,
               pickup_created,
               pickup_modified,
               completed,
               "user.id",
               "user.name",
               "employee.id",
               "employee.name",
               "branch.id",
               "branch.code",
               sector_id,
               sector_name,
               purpose,
               comment,
               "sender.id",
               "sender.name",
               COALESCE(to_jsonb(p)->>'sender.email', '') AS "sender.email",
               COALESCE(to_jsonb(p)->>'sender.id_number', '') AS "sender.id_number",
               "sender.phone1",
               "sender.phone2",
               "sender.address.address1",
               "sender.address.apt",
               "sender.address.address2",
               "sender.address.city",
               "sender.address.state",
               "sender.address.zipcode",
               "sender.address.country",
               "receiver.id",
               "receiver.name",
               COALESCE(to_jsonb(p)->>'receiver.email', '') AS "receiver.email",
               COALESCE(to_jsonb(p)->>'receiver.id_number', '') AS "receiver.id_number",
               "receiver.phone1",
               "receiver.phone2",
               "receiver.address.address1",
               "receiver.address.apt",
               "receiver.address.address2",
               "receiver.address.city",
               "receiver.address.state",
               COALESCE(to_jsonb(p)->>'receiver.address.zipcode', '') AS "receiver.address.zipcode",
               "receiver.address.country"
        FROM vwpickup_api p
        WHERE pickup_modified BETWEEN SYMMETRIC %s AND %s
        ORDER BY pickup_modified ASC, id ASC
        """

@click.command("pickup")
@click.option(
    "--start-date",
    help="Start date (YYYY-MM-DD or MM-DD-YYYY). If omitted, auto from Mongo updatedAt.",
)
@click.option(
    "--end-date",
    help="End date (YYYY-MM-DD or MM-DD-YYYY). Defaults to today 23:59:59 UTC.",
)
@click.option(
    "--dry-run",
    is_flag=True,
    help="Do not write to Mongo, only simulate and report.",
)
@click.option(
    "--limit",
    type=int,
    default=0,
    help="Limit number of records processed (0 = no limit).",
)
@verbose_option
@click.pass_context
def pickup_cmd(
    ctx: click.Context,
    start_date: Optional[str],
    end_date: Optional[str],
    dry_run: bool,
    limit: int,
    verbose: int,
):
    """
    Transfer pickups from Postgres vwpickup_api to Mongo pickups collection.
    """
    verbose = resolve_verbose(ctx, verbose)
    settings = resolve_settings_from_ctx(ctx, verbose=verbose)
    pg_conn = None
    mongo_client = None

    try:
        pg_conn, mongo_client = connect_postgres_and_mongo(settings, verbose)
        coll = mongo_client[settings.mongo.db][cols.PICKUPS]

        start_iso, end_iso = get_date_window(
            coll,
            start_date,
            end_date,
            verbose,
        )



        if verbose:
            click.secho(
                f"Running pickup query between {start_iso} and {end_iso}",
                fg="cyan",
            )

        total = count_sql_rows(pg_conn, PICKUP_COUNT_SQL, (start_iso, end_iso))
        progress = TransferProgress(
            label="Pickups",
            total=total,
            limit=limit,
            verbose=verbose,
        )
        progress.announce()

        db = mongo_client[settings.mongo.db]
        coll = db[cols.PICKUPS]
        if not dry_run:
            ensure_counters(db)

        batch_docs = []
        batch_rows = []

        with pg_conn.cursor() as cur:
            cur.execute(PICKUP_SELECT_SQL, (start_iso, end_iso))

            with progress:
                for row in cur:
                    if limit and progress.current >= limit:
                        break

                    doc = build_pickup_doc(row)
                    sender = doc.get("sender") or {}
                    hint = f"oldID={doc.get('oldID')} sender={sender.get('name', '')}"
                    if progress.enabled(2):
                        branch = doc.get("branch") or {}
                        sector = doc.get("sector") or {}
                        hint += f" branch={branch.get('code', '')} sector={sector.get('name', '')}"
                    progress.step(hint, emit=verbose)

                    if progress.enabled(4):
                        progress.secho(f"[pickup] doc={doc!r}", fg="white")

                    batch_docs.append(doc)
                    batch_rows.append(row)

                    if len(batch_docs) >= _BATCH_SIZE:
                        _flush_pickup_batch(
                            db, coll, batch_docs, dry_run, progress.current, verbose=verbose, source_rows=batch_rows
                        )
                        batch_docs.clear()
                        batch_rows.clear()

            if batch_docs:
                _flush_pickup_batch(
                    db, coll, batch_docs, dry_run, progress.current, verbose=verbose, source_rows=batch_rows
                )
                batch_docs.clear()

        click.secho(
            f"✅ Pickup transfer complete. {progress.summary(dry_run=dry_run)}, dry_run={dry_run}",
            fg="green",
        )

    finally:
        close_connections_safe(pg_conn, mongo_client)


def _flush_pickup_batch(
    db,
    coll,
    docs,
    dry_run: bool,
    processed: int,
    *,
    verbose: bool = False,
    source_rows=None,
):
    if source_rows is not None:
        ids = customer_ids_for_rows(db, source_rows)
        docs = [build_pickup_doc(row, ids) for row in source_rows]
    for doc in docs:
        validate_record("pickup", doc)
    validate_reference_batch(db, "pickup", docs)
    if dry_run:
        if verbose:
            for doc in docs:
                old_id = doc.get("oldID")
                exists = (
                    coll.find_one({"$or": [{"legacyPickupId": old_id}, {"oldID": old_id}]}, {"_id": 1}) is not None
                    if old_id is not None
                    else False
                )
                action = "would update" if exists else "would new"
                click.secho(format_pickup_verbose(doc, action=action), fg="yellow")
        else:
            click.secho(
                f"[dry-run] Would upsert {len(docs)} pickups (processed so far: {processed})",
                fg="yellow",
            )
        return

    requests = []
    pending: list[dict] = []
    from datetime import datetime, timezone

    for doc in docs:
        old_id = doc.get("oldID")
        if old_id is None:
            click.secho("[warn] pickup missing oldID; skipping", fg="yellow")
            continue

        # Keep existing Mongo _id on re-sync; assign via counter only for new pickups
        existing = coll.find_one({"$or": [{"legacyPickupId": old_id}, {"oldID": old_id}]}, {"_id": 1})
        if existing:
            doc["_id"] = existing["_id"]
        else:
            try:
                doc["_id"] = get_next_sequence(db, "pickup_id")
            except Exception as exc:
                click.secho(
                    f"❌ Failed to get next pickup_id for oldID={old_id}: {exc}",
                    fg="red",
                )
                raise

        validate_document("pickup", doc)
        pending.append(doc)

        doc_id = doc["_id"]
        set_doc = {key: value for key, value in doc.items() if key != "_id"}
        requests.append(
            UpdateOne(
                {"$or": [{"legacyPickupId": old_id}, {"oldID": old_id}]},
                {
                    "$set": set_doc,
                    "$setOnInsert": {"_id": doc_id},
                    "$unset": {
                        "user": "",
                        "employee": "",
                        "sector": "",
                        "receiver": "",
                    },
                },
                upsert=True,
            )
        )

    if not requests:
        return

    try:
        result = coll.bulk_write(requests, ordered=False)
        if verbose:
            upserted_indices = set(result.upserted_ids or {})
            for i, doc in enumerate(pending):
                action = "new" if i in upserted_indices else "updated"
                click.secho(
                    format_pickup_verbose(doc, action=action),
                    fg="green" if action == "new" else "blue",
                )
            click.secho(
                f"[batch] new={result.upserted_count} "
                f"updated={result.matched_count} "
                f"modified={result.modified_count}",
                fg="cyan",
            )
        else:
            click.secho(
                f"[batch] pickups upserted={result.upserted_count} "
                f"matched={result.matched_count} modified={result.modified_count}",
                fg="blue",
            )
    except PyMongoError as exc:
        click.secho("❌ Error during pickup bulk_write:", fg="red", bold=True)
        click.secho(str(exc), fg="red")
        raise
