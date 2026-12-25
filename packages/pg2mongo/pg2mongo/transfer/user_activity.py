from pathlib import Path
from tempfile import TemporaryDirectory

import click

from pg2mongo.clients import connect_mongo, connect_postgres
from pg2mongo.cli.context import resolve_verbose, verbose_option
from pg2mongo.dates import parse_user_date
from pg2mongo.employee_import import operations_cli
from pg2mongo.employee_mapping import resolve_company
from pg2mongo.transfer.common import resolve_settings_from_ctx
from pg2mongo.source_snapshot import snapshot_directory
from pg2mongo.user_activity_export import export_user_activities
from pg2mongo.user_activity_import import import_user_activities, load_activity_export


def activity_input(settings, input_path, *, validate=True, start_date=None, end_date=None, verbose=False):
    operations_cli(settings)
    if input_path and (start_date or end_date):
        raise ValueError("Choose a frozen --input or a PostgreSQL date window, not both")
    value = input_path or (settings.transfer.user_activity_extract if not (start_date or end_date) else "")
    if value:
        path = Path(value).expanduser().resolve()
        click.echo(f"Using frozen user activity source: {path}")
    else:
        start = parse_user_date(start_date).isoformat() if start_date else None
        end = parse_user_date(end_date).replace(hour=23, minute=59, second=59, microsecond=999999).isoformat() if end_date else None
        if start and end and start > end:
            raise ValueError("Activity start date must precede end date")
        directory = snapshot_directory(settings, {"resource": "user_activity", "from": start, "to": end})
        path = directory / "user-activities"
        if path.exists():
            click.echo(f"Reusing frozen PostgreSQL activity snapshot: {path}")
        else:
            click.echo(f"Reading PostgreSQL user_activity: {start or 'all history'} through {end or 'source cutoff'}")
            with TemporaryDirectory(dir=directory, prefix=".activity-") as stage:
                staged = Path(stage) / "user-activities"
                with connect_postgres(settings, verbose=verbose) as pg:
                    result = export_user_activities(pg, staged, source_database=settings.postgres.db, source_schema=settings.postgres.schema_name, start=start, end=end)
                load_activity_export(staged)
                staged.rename(path)
            click.echo(f"Captured {result['sourceCount']:,} activities in {len(result['batches'])} batches: {path}")
    if validate:
        load_activity_export(path)
    return path


@click.command("user-activity")
@click.option("--input", "input_path", type=click.Path(), help="Frozen activity export directory or JSON batch.")
@click.option("--start-date", help="First PostgreSQL activity date (UTC).")
@click.option("--end-date", help="Last PostgreSQL activity date (inclusive UTC).")
@click.option("--report", "report_path", type=click.Path(dir_okay=False), help="Private migration reconciliation report.")
@click.option("--approve-anomalies", is_flag=True, help="Accept reviewed unresolved actors or absent descriptions; entity-less legacy events are informational.")
@click.option("--dry-run", is_flag=True, help="Run native Rust previews for every frozen batch; no writes.")
@verbose_option
@click.pass_context
def user_activity_cmd(ctx, input_path, report_path, approve_anomalies, dry_run, verbose, start_date=None, end_date=None):
    """Import Tenares User Activity through the native Rust operations CLI."""
    verbose = resolve_verbose(ctx, verbose)
    settings = resolve_settings_from_ctx(ctx, verbose=verbose)
    try:
        path = activity_input(settings, input_path, validate=False, start_date=start_date, end_date=end_date, verbose=verbose)
        batches, manifest = load_activity_export(path)
        mode = "preview" if dry_run else "apply"
        report = Path(report_path).expanduser().resolve() if report_path else path.with_name(f"{path.stem}.{mode}.activity-report.json")
        if report == path or any(report == batch.path for batch in batches) or (
            path.is_dir() and report == path / "manifest.json"
        ):
            raise ValueError("Activity report cannot overwrite the frozen export")
        click.echo(f"User Activity {mode} report: {report}")
        with connect_mongo(settings, verbose=verbose) as client:
            company_id = resolve_company(client, settings)
            result = import_user_activities(client[settings.mongo.db], settings, company_id, batches, manifest, report,
                dry_run=dry_run, approve_anomalies=approve_anomalies)
        click.echo(f"User Activity: {result['counts']}")
    except (ValueError, OSError, TimeoutError) as exc:
        raise click.ClickException(str(exc)) from exc


@click.command("export-user-activities")
@click.option("--output-dir", required=True, type=click.Path(file_okay=False),
              help="New private export directory; existing files are never overwritten.")
@click.option("--start-date", help="Optional first activity date (UTC).")
@click.option("--end-date", help="Optional last activity date (inclusive UTC).")
@verbose_option
@click.pass_context
def export_user_activity_cmd(ctx, output_dir, start_date, end_date, verbose):
    """Export one repeatable-read Postgres activity snapshot into numbered batches."""
    verbose = resolve_verbose(ctx, verbose)
    settings = resolve_settings_from_ctx(ctx, verbose=verbose)
    try:
        start = parse_user_date(start_date).isoformat() if start_date else None
        end = parse_user_date(end_date).replace(hour=23, minute=59, second=59, microsecond=999999).isoformat() if end_date else None
        with connect_postgres(settings, verbose=verbose) as pg:
            result = export_user_activities(pg, output_dir, source_database=settings.postgres.db, source_schema=settings.postgres.schema_name, start=start, end=end)
        click.echo(f"Exported {result['sourceCount']} activities in {len(result['batches'])} batches; manifest at {Path(output_dir).expanduser().resolve() / 'manifest.json'}")
    except (ValueError, OSError) as exc:
        raise click.ClickException(str(exc)) from exc
