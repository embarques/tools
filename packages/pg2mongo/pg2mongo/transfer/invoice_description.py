from __future__ import annotations

from pathlib import Path

import click

from pg2mongo.clients import connect_mongo
from pg2mongo.cli.context import resolve_verbose, verbose_option
from pg2mongo.employee_import import read_extract
from pg2mongo.employee_mapping import resolve_company
from pg2mongo.invoice_description_import import InvoiceDescriptionAPI, import_invoice_descriptions
from pg2mongo.transfer.common import resolve_settings_from_ctx


def invoice_description_input(settings, input_path):
    value = input_path or settings.transfer.invoice_description_extract
    if not value:
        raise ValueError("Supply --input or transfer.invoice_description_extract (complete frozen Tenares JSON)")
    path = Path(value).expanduser().resolve()
    read_extract(path)
    return path


@click.command("invoice-description")
@click.option("--input", "input_path", type=click.Path(dir_okay=False),
              help="Complete frozen Tenares invoice-description extract (or config).")
@click.option("--report", "report_path", type=click.Path(dir_okay=False),
              help="Private JSON report; defaults alongside the extract.")
@click.option("--dry-run", is_flag=True, help="Read-only preview; do not upsert catalog rows.")
@verbose_option
@click.pass_context
def invoice_description_cmd(ctx, input_path, report_path, dry_run, verbose):
    """Import invoice merchandise shortcuts, preserving legacy IDs via EMSYS API."""
    verbose = resolve_verbose(ctx, verbose)
    settings = resolve_settings_from_ctx(ctx, verbose=verbose)
    try:
        path = invoice_description_input(settings, input_path)
        mode = "preview" if dry_run else "apply"
        report = Path(report_path).expanduser().resolve() if report_path else path.with_suffix(f".{mode}.report.json")
        if report == path:
            raise ValueError("The report path must not overwrite the frozen source extract")
        click.echo(f"Invoice-description {mode} report: {report}")
        with connect_mongo(settings, verbose=verbose) as client:
            company_id = resolve_company(client, settings)
        api = InvoiceDescriptionAPI.from_settings(settings, company_id)
        result = import_invoice_descriptions(api, path, report, dry_run=dry_run,
                                              exclusions=settings.transfer.invoice_description_exclusions)
        click.echo(f"Invoice descriptions: {result['counts']}")
    except (ValueError, OSError) as exc:
        raise click.ClickException(str(exc)) from exc
