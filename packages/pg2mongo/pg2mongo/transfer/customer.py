from pathlib import Path

import click

from pg2mongo.clients import connect_mongo
from pg2mongo.cli.context import resolve_verbose, verbose_option
from pg2mongo.customer_import import import_customers, read_customer_extract
from pg2mongo.employee_mapping import resolve_company
from pg2mongo.transfer.common import resolve_settings_from_ctx


def customer_input(settings, input_path):
    input_path = input_path or settings.transfer.customer_extract
    if not input_path:
        raise click.ClickException("Supply --input or transfer.customer_extract (complete frozen Tenares customer JSON)")
    path = Path(input_path).expanduser().resolve()
    read_customer_extract(path)
    return path


@click.command("customer")
@click.option("--input", "input_path", type=click.Path(dir_okay=False), help="Complete Tenares customer extract.")
@click.option("--report", "report_path", type=click.Path(dir_okay=False), help="Private JSON review report.")
@click.option("--start-date", hidden=True)
@click.option("--end-date", hidden=True)
@click.option("--limit", type=int, hidden=True)
@click.option("--dry-run", is_flag=True, help="Review duplicate groups and conflicts without writing.")
@verbose_option
@click.pass_context
def customer_cmd(ctx, input_path, report_path, start_date, end_date, limit, dry_run, verbose):
    """Import customers and durable aliases using the complete Tenares extract."""
    if start_date or end_date or limit not in (None, 0):
        raise click.UsageError("Customer deduplication requires all rows; date filters and --limit are not supported")
    verbose = resolve_verbose(ctx, verbose)
    settings = resolve_settings_from_ctx(ctx, verbose=verbose)
    try:
        path = customer_input(settings, input_path)
        mode = "preview" if dry_run else "apply"
        report = Path(report_path).expanduser().resolve() if report_path else path.with_suffix(f".{mode}.report.json")
        if report == path:
            raise ValueError("Report must not overwrite the frozen source extract")
        click.echo(f"Customer {mode} report: {report}")
        with connect_mongo(settings, verbose=verbose) as client:
            company_id = resolve_company(client, settings)
            result = import_customers(client[settings.mongo.db], company_id, path, report, dry_run=dry_run)
        click.echo(f"Customers: {result['counts']}; committed={result['committed']}")
        if result["blocked"]:
            raise click.ClickException("Review findings block customer writes.")
    except (ValueError, OSError) as exc:
        raise click.ClickException(str(exc)) from exc
