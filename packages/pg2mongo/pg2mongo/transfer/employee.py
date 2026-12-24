from __future__ import annotations

from pathlib import Path

import click

from pg2mongo.clients import connect_mongo
from pg2mongo.cli.context import resolve_verbose, verbose_option
from pg2mongo.employee_import import import_employees, operations_cli, read_extract, verify_operations_cli
from pg2mongo.employee_mapping import resolve_company
from pg2mongo.transfer.common import resolve_settings_from_ctx
from pg2mongo.source_snapshot import legacy_input


def employee_input(settings, input_path, dry_run):
    path = legacy_input(settings, "employee", input_path, settings.transfer.employee_extract)
    read_extract(path)
    verify_operations_cli(operations_cli(settings))
    if not dry_run and not settings.employee_actor_uid:
        raise click.ClickException("Set admin.uid (or transfer.employee_actor_uid for a separate audit user)")
    return path


@click.command("employee")
@click.option("--input", "input_path", type=click.Path(dir_okay=False),
              help="Complete frozen Tenares employee extract (or transfer.employee_extract).")
@click.option("--report", "report_path", type=click.Path(dir_okay=False),
              help="Private JSON report path; defaults alongside the extract.")
@click.option("--limit", type=int, hidden=True)
@click.option("--dry-run", is_flag=True, help="Read-only preview; do not create employees.")
@verbose_option
@click.pass_context
def employee_cmd(ctx, input_path, report_path, limit, dry_run, verbose):
    """Import all employees and durable identity mappings via EMSYS operations."""
    if limit not in (None, 0):
        raise click.UsageError("Employee import requires every source row; --limit is not supported")
    verbose = resolve_verbose(ctx, verbose)
    settings = resolve_settings_from_ctx(ctx, verbose=verbose)
    client = None
    try:
        path = employee_input(settings, input_path, dry_run)
        mode = "preview" if dry_run else "apply"
        report = Path(report_path).expanduser().resolve() if report_path else path.with_suffix(f".{mode}.report.json")
        if report == path:
            raise ValueError("The report path must not overwrite the frozen source extract")
        click.echo(f"Employee {mode} report: {report}")
        client = connect_mongo(settings, verbose=verbose)
        company_id = resolve_company(client, settings)
        result = import_employees(client[settings.mongo.db], settings, company_id, path, report, dry_run=dry_run)
        click.echo(f"Employees: {result['counts']}")
    except (ValueError, OSError) as exc:
        raise click.ClickException(str(exc)) from exc
    finally:
        if client is not None:
            client.close()
