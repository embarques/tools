from __future__ import annotations

from datetime import datetime, timezone

import click
from pymongo.errors import PyMongoError

from pg2mongo import collections as cols
from pg2mongo.cli.context import get_config_path, resolve_verbose, verbose_option
from pg2mongo.transfer.common import (
    resolve_settings,
    connect_postgres_and_mongo,
    close_connections_safe,
)
from pg2mongo.utils import create_unique_index
from pg2mongo.sequences import ensure_counters


@click.command("init-indexes")
@verbose_option
@click.pass_context
def init_indexes_cmd(ctx: click.Context, verbose: int):
    """
    Initialize Mongo indexes and seed counters collection.
    """
    verbose = resolve_verbose(ctx, verbose)
    config_path = get_config_path(ctx)

    settings = resolve_settings(config_path, verbose)
    pg_conn = None
    mongo_client = None

    try:
        pg_conn, mongo_client = connect_postgres_and_mongo(settings, verbose)
        db = mongo_client[settings.mongo.db]

        click.secho(f"Initializing counters on db={settings.mongo.db}", fg="cyan")

        created = ensure_counters(db)
        if verbose and created:
            click.secho(f"[counters] Created {created} new counter(s)", fg="cyan")

        # Collection setup must preserve existing imported documents.
        from pg2mongo.admin import _create_collection_if_missing
        for name in (cols.ACTIVITY_LOGS, cols.INVOICE_DETAILS, cols.JOURNALS, cols.BARCODES):
            _create_collection_if_missing(db, name)

        click.secho(f"Initializing indexes on db={settings.mongo.db}", fg="cyan")

        from pg2mongo.admin import ensure_business_indexes
        ensure_business_indexes(db)

        click.secho("✅ Mongo index initialization complete.", fg="green")

    except PyMongoError as exc:
        click.secho("❌ Error while initializing indexes:", fg="red", bold=True)
        click.secho(str(exc), fg="red")
        raise
    finally:
        close_connections_safe(pg_conn, mongo_client)
