from __future__ import annotations

import click

from pg2mongo.version import __version__
from pg2mongo.cli.context import admin_options, admin_overrides
from pg2mongo.prepare_admin import prepare_admin_cmd
from pg2mongo.readiness import check_target_cmd
from pg2mongo.source_audit import audit_source_cmd
from pg2mongo.transfer.customer import customer_cmd
from pg2mongo.transfer.invoice import invoice_cmd
from pg2mongo.transfer.invoice_description import invoice_description_cmd
from pg2mongo.transfer.pickup import pickup_cmd
from pg2mongo.transfer.predefined_route import predefined_route_cmd
from pg2mongo.actions.init_indexes import init_indexes_cmd
from pg2mongo.actions.test_connection import test_connection_cmd
from pg2mongo.init_db import init_db_cmd
from pg2mongo.transfer.container import container_cmd
from pg2mongo.transfer.employee import employee_cmd
from pg2mongo.transfer.user import user_cmd
from pg2mongo.transfer.user_activity import user_activity_cmd, export_user_activity_cmd
from pg2mongo.transfer.delivery import delivery_cmd
from pg2mongo.transfer.branch import branch_cmd
from pg2mongo.transfer.income_statement import income_statement_cmd
from pg2mongo.transfer.tables import tables_cmd
from pg2mongo.transfer.all import all_cmd






@click.group(
    context_settings={"help_option_names": ["-h", "--help"]},
)
@click.version_option(version=__version__, prog_name="pg2mongo")
@click.option(
    "-c",
    "--config",
    "config_path",
    type=click.Path(dir_okay=False),
    help="Fallback path to db.toml (search order: current directory, user home, then this flag).",
)
@click.option(
    "-v",
    "--verbose",
    count=True,
    help="Increase verbose output. Repeat for more detail, e.g. -vvvv.",
)
@admin_options
@click.pass_context
def cli(ctx: click.Context, config_path: str | None, verbose: int, **admin_flags):
    """
    Postgres → MongoDB transfer toolkit.
    """
    ctx.ensure_object(dict)
    ctx.obj["config_path"] = config_path
    ctx.obj["verbose"] = verbose
    ctx.obj["admin_overrides"] = admin_overrides(**admin_flags)


@cli.command("version")
def version_cmd():
    """Show pg2mongo version."""
    click.secho(f"pg2mongo {__version__}", fg="cyan")


@cli.group("transfer")
@click.pass_context
def transfer_group(ctx: click.Context):
    """Transfer commands per entity, or all at once."""
    pass


# Transfer subcommands
transfer_group.add_command(branch_cmd, name="branch")
transfer_group.add_command(employee_cmd, name="employee")
transfer_group.add_command(user_cmd, name="user")
transfer_group.add_command(user_activity_cmd, name="user-activity")
transfer_group.add_command(user_activity_cmd, name="user-activities")
transfer_group.add_command(customer_cmd, name="customer")
transfer_group.add_command(container_cmd, name="container")
transfer_group.add_command(income_statement_cmd, name="income-statement")
transfer_group.add_command(invoice_cmd, name="invoice")
transfer_group.add_command(invoice_description_cmd, name="invoice-description")
transfer_group.add_command(pickup_cmd, name="pickup")
transfer_group.add_command(predefined_route_cmd, name="predefined-route")
transfer_group.add_command(predefined_route_cmd, name="predefined-routes")
transfer_group.add_command(delivery_cmd, name="delivery")
transfer_group.add_command(tables_cmd, name="tables")
transfer_group.add_command(all_cmd, name="all")


# Admin / utility
cli.add_command(export_user_activity_cmd)
cli.add_command(check_target_cmd)
cli.add_command(prepare_admin_cmd)
cli.add_command(audit_source_cmd)
cli.add_command(init_indexes_cmd, name="init-indexes")
cli.add_command(init_db_cmd, name="init-db")
cli.add_command(test_connection_cmd, name="test-connection")


def main():
    cli(prog_name="pg2mongo")


@cli.command("check-models")
def check_models_cmd():
    """Verify the reviewed import contract against the current local Emsys API."""
    from pg2mongo.contract import check_api_contract, contract
    try:
        check_api_contract()
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"API BSON contract matches reviewed revision {contract()['api_revision'][:12]}")


if __name__ == "__main__":
    main()
