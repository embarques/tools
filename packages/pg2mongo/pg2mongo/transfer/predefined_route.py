from pathlib import Path

import click

from pg2mongo.clients import connect_mongo
from pg2mongo.cli.context import resolve_verbose, verbose_option
from pg2mongo.employee_import import read_extract
from pg2mongo.employee_mapping import resolve_company
from pg2mongo.predefined_route_import import PredefinedRouteAPI, import_predefined_routes
from pg2mongo.transfer.common import resolve_settings_from_ctx


def predefined_route_input(settings, input_path):
    value = input_path or settings.transfer.predefined_route_extract
    if not value:
        raise ValueError("Supply --input or transfer.predefined_route_extract (complete frozen Tenares routes JSON)")
    path = Path(value).expanduser().resolve()
    read_extract(path, label="predefined route")
    return path


@click.command("predefined-route")
@click.option("--input", "input_path", type=click.Path(dir_okay=False), help="Complete frozen Tenares routes extract.")
@click.option("--report", "report_path", type=click.Path(dir_okay=False), help="Private JSON reconciliation report.")
@click.option("--approve-update", "approved_updates", multiple=True, type=int,
              help="Repeat for each reviewed same-name route ID with conflicting cities; never overwrites ZIP coverage.")
@click.option("--dry-run", is_flag=True, help="Preview all nine routes without writing.")
@verbose_option
@click.pass_context
def predefined_route_cmd(ctx, input_path, report_path, approved_updates, dry_run, verbose):
    """Import reusable appointment coverage routes through EMSYS, preserving IDs."""
    verbose = resolve_verbose(ctx, verbose)
    settings = resolve_settings_from_ctx(ctx, verbose=verbose)
    try:
        path = predefined_route_input(settings, input_path)
        mode = "preview" if dry_run else "apply"
        report = Path(report_path).expanduser().resolve() if report_path else path.with_suffix(f".{mode}.routes-report.json")
        if report == path:
            raise ValueError("The report path must not overwrite the frozen source extract")
        click.echo(f"Predefined routes {mode} report: {report}")
        with connect_mongo(settings, verbose=verbose) as client:
            company_id = resolve_company(client, settings)
        api = PredefinedRouteAPI.from_settings(settings, company_id)
        result = import_predefined_routes(api, path, report, dry_run=dry_run, approved_updates=approved_updates)
        click.echo(f"Predefined routes: {result['counts']}")
    except (ValueError, OSError) as exc:
        raise click.ClickException(str(exc)) from exc
