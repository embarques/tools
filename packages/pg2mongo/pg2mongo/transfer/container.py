from pathlib import Path

import click

from pg2mongo.clients import connect_mongo, connect_postgres
from pg2mongo.cli.context import resolve_verbose, verbose_option
from pg2mongo.container_import import import_containers, read_container_extract
from pg2mongo.employee_mapping import resolve_company
from pg2mongo.transfer.common import resolve_settings_from_ctx


def container_input(settings, input_path):
    value = input_path or settings.transfer.container_extract
    if not value:
        raise click.ClickException("Supply --input or transfer.container_extract (complete frozen Tenares JSON)")
    path = Path(value).expanduser().resolve()
    read_container_extract(path)
    return path


@click.command("container")
@click.option("--input", "input_path", type=click.Path(dir_okay=False),
              help="Complete frozen Tenares container extract.")
@click.option("--report", "report_path", type=click.Path(dir_okay=False),
              help="Private JSON identity and sequence review report.")
@click.option("--start-date", hidden=True)
@click.option("--end-date", hidden=True)
@click.option("--limit", type=int, hidden=True)
@click.option("--dry-run", is_flag=True, help="Review identity collisions and sequence evidence without writes.")
@verbose_option
@click.pass_context
def container_cmd(ctx, input_path, report_path, start_date, end_date, limit, dry_run, verbose):
    """Import all containers, preserve IDs and reconcile historical sequence seeds."""
    if start_date or end_date or limit not in (None, 0):
        raise click.UsageError("Container cutover requires the complete frozen extract; date filters and --limit are not supported")
    verbose = resolve_verbose(ctx, verbose)
    settings = resolve_settings_from_ctx(ctx, verbose=verbose)
    try:
        path = container_input(settings, input_path)
        mode = "preview" if dry_run else "apply"
        report_path = Path(report_path).expanduser().resolve() if report_path else path.with_suffix(f".{mode}.report.json")
        if report_path == path:
            raise ValueError("Report cannot overwrite the frozen extract")
        click.echo(f"Container {mode} report: {report_path}")
        with connect_mongo(settings, verbose=verbose) as client:
            company_id = resolve_company(client, settings)
            with connect_postgres(settings, verbose=verbose) as pg:
                result = import_containers(client[settings.mongo.db], company_id, pg, path,
                                           report_path, dry_run=dry_run)
        click.echo(f"Containers: {result['counts']}; committed={result['committed']}")
        if result["blocked"]:
            raise click.ClickException("Review findings block container writes.")
        elif not dry_run:
            click.echo(f"After all dependent imports: emsys-cli db migrate --company {company_id}")
    except (ValueError, OSError) as exc:
        raise click.ClickException(str(exc)) from exc
