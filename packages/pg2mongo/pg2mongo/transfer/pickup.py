from pathlib import Path

import click

from pg2mongo.clients import connect_mongo
from pg2mongo.cli.context import resolve_verbose, verbose_option
from pg2mongo.dates import parse_user_date
from pg2mongo.employee_mapping import resolve_company
from pg2mongo.pickup_import import import_pickups, read_pickup_extract
from pg2mongo.transfer.common import resolve_settings_from_ctx
from pg2mongo.source_snapshot import postgres_input


def pickup_input(settings, input_path, *, include_completed=False):
    path = postgres_input(settings, "pickup", input_path, settings.transfer.pickup_extract, include_completed=include_completed)
    read_pickup_extract(path)
    return path


@click.command("pickup")
@click.option("--input", "input_path", type=click.Path(dir_okay=False), help="Complete frozen Tenares pickup extract.")
@click.option("--report", "report_path", type=click.Path(dir_okay=False), help="Private JSON migration report.")
@click.option("--include-completed", is_flag=True, help="Include historical completed appointments in addition to open pickups.")
@click.option("--start-date", help="Optional first pickup calendar date (YYYY-MM-DD or MM-DD-YYYY).")
@click.option("--end-date", help="Optional last pickup calendar date (inclusive).")
@click.option("--limit", type=click.IntRange(min=0), default=0, help="Partial review/import only; 0 includes every scoped row.")
@click.option("--dry-run", is_flag=True, help="Read-only preview of complete source and target mappings.")
@verbose_option
@click.pass_context
def pickup_cmd(ctx, input_path, report_path, include_completed, start_date, end_date, limit, dry_run, verbose):
    """Import open pickup backlog (and optionally completed history) from a frozen extract."""
    verbose = resolve_verbose(ctx, verbose)
    settings = resolve_settings_from_ctx(ctx, verbose=verbose)
    try:
        path = pickup_input(settings, input_path, include_completed=include_completed)
        mode = "preview" if dry_run else "apply"
        report = Path(report_path).expanduser().resolve() if report_path else path.with_suffix(f".{mode}.report.json")
        if report == path:
            raise ValueError("Report must not overwrite frozen source")
        start = parse_user_date(start_date).date() if start_date else None
        end = parse_user_date(end_date).date() if end_date else None
        click.echo(f"Pickup {mode} report: {report}")
        with connect_mongo(settings, verbose=verbose) as client:
            company_id = resolve_company(client, settings)
            result = import_pickups(client[settings.mongo.db], company_id, path, report,
                                    dry_run=dry_run, include_completed=include_completed,
                                    start_date=start, end_date=end, limit=limit,
                                    actor_uid=settings.transfer.pickup_actor_uid)
        click.echo(f"Pickups: {result['counts']}")
        if result["blocked"]:
            raise click.ClickException("Review findings block pickup writes.")
    except (ValueError, OSError) as exc:
        raise click.ClickException(str(exc)) from exc
