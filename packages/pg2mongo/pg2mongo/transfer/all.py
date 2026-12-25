from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional

import click

from pg2mongo.cli.context import resolve_verbose, verbose_option
from pg2mongo.dates import parse_user_date
from pg2mongo.transfer.branch import branch_cmd
from pg2mongo.transfer.container import container_cmd, container_input
from pg2mongo.transfer.customer import customer_cmd, customer_input
from pg2mongo.transfer.delivery import delivery_cmd
from pg2mongo.transfer.employee import employee_cmd, employee_input
from pg2mongo.transfer.common import resolve_settings_from_ctx, get_date_window
from pg2mongo.customer_scope import full_customer_scope, invoice_delivery_ids
from pg2mongo.clients import connect_mongo
from pg2mongo.employee_mapping import resolve_company
from pg2mongo.transfer.income_statement import income_statement_cmd
from pg2mongo.transfer.invoice import invoice_cmd
from pg2mongo.invoice_import import warn_invoice_scope
from pg2mongo.transfer.invoice_description import invoice_description_cmd, invoice_description_input
from pg2mongo.invoice_description_import import InvoiceDescriptionAPI
from pg2mongo.transfer.pickup import pickup_cmd, pickup_input
from pg2mongo.transfer.predefined_route import predefined_route_cmd, predefined_route_input
from pg2mongo.predefined_route_import import PredefinedRouteAPI
from pg2mongo.transfer.user import user_cmd
from pg2mongo.transfer.tables import tables_cmd
from pg2mongo.transfer.user_activity import user_activity_cmd, activity_input


def _limit_for_optional(limit: int) -> Optional[int]:
    return limit if limit > 0 else None


def _build_invoke_kwargs(
    entity: str,
    *,
    start_date: Optional[str],
    end_date: Optional[str],
    dry_run: bool,
    limit: int,
    verbose: int,
) -> dict[str, Any]:
    optional_limit = _limit_for_optional(limit)
    # Subcommands inherit verbosity from this Click context. Passing the
    # effective level again would double-count parent + child verbosity.
    base = {"dry_run": dry_run, "verbose": 0}

    if entity in {"employee", "invoice-description", "customer", "container", "pickup", "user-activity", "predefined-route"}:
        return {**base}

    if entity == "city":
        return {"tables": "city", "limit": optional_limit, **base}

    if entity in {"branch", "user"}:
        return {"limit": optional_limit, **base}

    if entity in {"income-statement", "invoice"}:
        return {
            "start_date": start_date,
            "end_date": end_date,
            "limit": limit,
            **base,
        }

    if entity == "delivery":
        # Prior deliveries may be referenced by invoices in the requested window.
        return {"start_date": "1900-01-01", "end_date": end_date,
                "limit": optional_limit, **base}

    raise ValueError(f"Unknown entity: {entity}")


# Reference data first, then entities that depend on them.
TRANSFER_STEPS: list[tuple[str, click.Command]] = [
    ("branch", branch_cmd),
    ("city", tables_cmd),
    ("user", user_cmd),
    ("employee", employee_cmd),
    ("predefined-route", predefined_route_cmd),
    ("invoice-description", invoice_description_cmd),
    ("customer", customer_cmd),
    ("container", container_cmd),
    ("delivery", delivery_cmd),
    ("income-statement", income_statement_cmd),
    ("invoice", invoice_cmd),
    ("pickup", pickup_cmd),
    ("user-activity", user_activity_cmd),
]


@click.command("all")
@click.option("--route-input", "route_input_path", type=click.Path(dir_okay=False), help="Complete frozen Tenares predefined routes extract (or config).")
@click.option("--route-report", type=click.Path(dir_okay=False), help="Private predefined routes reconciliation report.")
@click.option("--approve-route-update", "approved_route_updates", multiple=True, type=int, help="Repeat for each reviewed same-name route ID with conflicting cities.")
@click.option("--activity-input", "activity_input_path", type=click.Path(), help="Frozen user activity export directory or batch (or config).")
@click.option("--activity-report", type=click.Path(dir_okay=False), help="Private activity reconciliation report.")
@click.option("--approve-activity-anomalies", is_flag=True, help="Accept reviewed API activity preview anomalies.")
@click.option("--pickup-input", "pickup_input_path", type=click.Path(dir_okay=False), help="Complete frozen Tenares pickup extract (or config).")
@click.option("--pickup-report", type=click.Path(dir_okay=False), help="Private pickup review report path.")
@click.option("--include-completed-pickups", is_flag=True, help="Include completed appointment history.")
@click.option("--pickup-start-date", help="Optional first pickup calendar date; independent of invoice window.")
@click.option("--pickup-end-date", help="Optional last pickup calendar date; independent of invoice window.")
@click.option("--invoice-report", type=click.Path(dir_okay=False), help="Private invoice migration manifest path.")
@click.option("--approve-invoice-scope", is_flag=True, hidden=True)  # Backward compatibility.
@click.option("--container-input", "container_input_path", type=click.Path(dir_okay=False), help="Complete frozen Tenares container extract (or config).")
@click.option("--container-report", type=click.Path(dir_okay=False), help="Private container review report path.")
@click.option("--customer-input", "customer_input_path", type=click.Path(dir_okay=False), help="Complete frozen Tenares customer extract (or config).")
@click.option("--customer-report", type=click.Path(dir_okay=False), help="Private customer review report path.")
@click.option("--invoice-description-input", "invoice_description_input_path", type=click.Path(dir_okay=False), help="Frozen Tenares invoice-description extract (or config).")
@click.option("--invoice-description-report", type=click.Path(dir_okay=False), help="Private invoice-description report path.")
@click.option("--employee-input", "employee_input_path", type=click.Path(dir_okay=False), help="Frozen Tenares employee extract (or config).")
@click.option("--employee-report", type=click.Path(dir_okay=False), help="Private employee mapping report path.")
@click.option(
    "--start-date",
    help="Start date (YYYY-MM-DD or MM-DD-YYYY). If omitted, date-based entities resume from Mongo updatedAt.",
)
@click.option(
    "--end-date",
    help="End date (YYYY-MM-DD or MM-DD-YYYY). Defaults to today 23:59:59 UTC when start-date is set.",
)
@click.option(
    "--dry-run",
    is_flag=True,
    help="Preview actions without writing to Mongo.",
)
@click.option(
    "--limit",
    type=int,
    default=0,
    help="Limit records per entity except complete source snapshots (0 = no limit).",
)
@verbose_option
@click.pass_context
def all_cmd(
    ctx: click.Context,
    start_date: Optional[str],
    end_date: Optional[str],
    dry_run: bool,
    limit: int,
    verbose: bool,
    employee_input_path: str | None = None,
    employee_report: str | None = None,
    invoice_description_input_path: str | None = None,
    invoice_description_report: str | None = None,
    customer_input_path: str | None = None,
    customer_report: str | None = None,
    container_input_path: str | None = None,
    container_report: str | None = None,
    invoice_report: str | None = None,
    approve_invoice_scope: bool = False,
    pickup_input_path: str | None = None,
    pickup_report: str | None = None,
    include_completed_pickups: bool = False,
    pickup_start_date: str | None = None,
    pickup_end_date: str | None = None,
    activity_input_path: str | None = None,
    activity_report: str | None = None,
    approve_activity_anomalies: bool = False,
    route_input_path: str | None = None,
    route_report: str | None = None,
    approved_route_updates: tuple[int, ...] = (),
):
    """
    Transfer all entities from Postgres to MongoDB in dependency order.

    Date-based entities (invoice, income-statement) use the same
    start/end date window as individual transfer commands. Prior deliveries through the
    cutoff are included for dependencies. Customers are limited to the selected
    invoice and pickup parties; other master data is complete. PostgreSQL
    checkpoints are captured automatically. Pickups use the complete open backlog
    unless explicitly scoped.
    Users are insert-only (existing Mongo users are not updated or deleted).
    User Activity uses the same date window (or an explicitly supplied frozen input).
    """
    verbose = resolve_verbose(ctx, verbose)
    failed: list[str] = []
    invoice_window = None
    if limit < 0:
        raise click.UsageError("--limit must be nonnegative")
    if any(name == "invoice" for name, _ in TRANSFER_STEPS):
        warn_invoice_scope()
    if start_date and not end_date:
        end_date = datetime.now(timezone.utc).date().isoformat()
    if start_date and end_date and parse_user_date(start_date) > parse_user_date(end_date):
        raise click.UsageError("Start date must precede end date")
    # Fail before running any writes if contract prerequisites are absent.
    if any(name in {"employee", "invoice-description", "customer", "container", "pickup", "user-activity", "predefined-route"} for name, _ in TRANSFER_STEPS):
        settings = resolve_settings_from_ctx(ctx, verbose=verbose)
        try:
            click.echo(f"Preparing migration sources for {settings.mongo.db}")
            with connect_mongo(settings, verbose=verbose) as client:
                company_id = resolve_company(client, settings)
                if any(name == "customer" for name, _ in TRANSFER_STEPS) and any(name == "invoice" for name, _ in TRANSFER_STEPS):
                    invoice_window = get_date_window(client[settings.mongo.db]["invoices"], start_date, end_date, verbose)
            if any(name == "predefined-route" for name, _ in TRANSFER_STEPS):
                route_input_path = str(predefined_route_input(settings, route_input_path))
            if any(name == "employee" for name, _ in TRANSFER_STEPS):
                employee_input_path = str(employee_input(settings, employee_input_path, dry_run))
            if any(name == "invoice-description" for name, _ in TRANSFER_STEPS):
                invoice_description_input_path = str(invoice_description_input(settings, invoice_description_input_path))
            if any(name == "pickup" for name, _ in TRANSFER_STEPS):
                pickup_input_path = str(pickup_input(settings, pickup_input_path, include_completed=include_completed_pickups))
            if any(name == "customer" for name, _ in TRANSFER_STEPS):
                required, selection = full_customer_scope(settings, invoice_window, pickup_input_path,
                    invoice_limit=limit, include_completed=include_completed_pickups,
                    pickup_start=pickup_start_date, pickup_end=pickup_end_date)
                click.echo(f"Customer dependencies: {len(required):,} unique; "
                           f"{selection['invoiceCustomers']:,} from invoices, {selection['pickupCustomers']:,} from pickups")
                customer_input_path = str(customer_input(settings, customer_input_path,
                                                        required_ids=required, selection=selection))
            if any(name == "container" for name, _ in TRANSFER_STEPS):
                container_input_path = str(container_input(settings, container_input_path))
            if any(name == "user-activity" for name, _ in TRANSFER_STEPS):
                activity_input_path = str(activity_input(settings, activity_input_path,
                    start_date=None if activity_input_path else start_date,
                    end_date=None if activity_input_path else end_date, verbose=verbose))
            if any(name == "invoice-description" for name, _ in TRANSFER_STEPS):
                InvoiceDescriptionAPI.from_settings(settings, company_id)
            if any(name == "predefined-route" for name, _ in TRANSFER_STEPS):
                PredefinedRouteAPI.from_settings(settings, company_id)
        except (ValueError, OSError) as exc:
            raise click.ClickException(str(exc)) from exc

    click.secho("Starting full transfer (all entities)", fg="cyan", bold=True)
    if start_date or end_date:
        click.secho(
            f"  Date window: start={start_date or '(auto)'} end={end_date or '(today)'}",
            fg="cyan",
        )
    click.echo("  Customers: invoice/pickup dependencies; other master data: complete; deliveries: through cutoff; pickups: open backlog unless explicitly scoped")
    if dry_run:
        click.secho("  Mode: dry-run (dependent records must already exist in the target)", fg="yellow")
    if limit:
        click.secho(f"  Limit: {limit} records per entity", fg="cyan")
    if verbose:
        click.secho(f"  Verbose level: {verbose}", fg="cyan")

    total_steps = len(TRANSFER_STEPS)

    for step_num, (entity, command) in enumerate(TRANSFER_STEPS, start=1):
        click.secho(f"\n{'─' * 60}", fg="cyan")
        click.secho(
            f"Transfer: {entity} ({step_num}/{total_steps})",
            fg="cyan",
            bold=True,
        )
        click.secho(f"{'─' * 60}", fg="cyan")

        kwargs = _build_invoke_kwargs(
            entity,
            start_date=start_date,
            end_date=end_date,
            dry_run=dry_run,
            limit=limit,
            verbose=verbose,
        )

        if entity == "delivery":
            kwargs['required_ids'] = invoice_delivery_ids(settings, invoice_window, limit=limit)
        elif entity == "predefined-route":
            kwargs.update(input_path=route_input_path, report_path=route_report, approved_updates=approved_route_updates)
        elif entity == "employee":
            kwargs.update(input_path=employee_input_path, report_path=employee_report)
        elif entity == "invoice-description":
            kwargs.update(input_path=invoice_description_input_path, report_path=invoice_description_report)
        elif entity == "customer":
            kwargs.update(input_path=customer_input_path, report_path=customer_report)
        elif entity == "container":
            kwargs.update(input_path=container_input_path, report_path=container_report)
        elif entity == "invoice":
            kwargs.update(report_path=invoice_report)
            if invoice_window is not None:
                kwargs["resolved_window"] = invoice_window
        elif entity == "pickup":
            kwargs.update(input_path=pickup_input_path, report_path=pickup_report,
                          include_completed=include_completed_pickups,
                          start_date=pickup_start_date, end_date=pickup_end_date)
        elif entity == "user-activity":
            kwargs.update(input_path=activity_input_path, report_path=activity_report,
                          approve_anomalies=approve_activity_anomalies)
        try:
            ctx.invoke(command, **kwargs)
        except Exception as exc:
            failed.append(entity)
            click.secho(f"❌ {entity} transfer failed: {exc}", fg="red", bold=True)
            raise click.ClickException(f"Stopped after {entity} failed; dependent imports were not run") from exc

    click.secho(f"\n{'═' * 60}", fg="cyan", bold=True)
    if failed:
        click.secho(
            f"Transfer all finished with errors in: {', '.join(failed)}",
            fg="red",
            bold=True,
        )
        raise click.ClickException(
            f"Transfer all completed with failures: {', '.join(failed)}"
        )

    if not dry_run and any(name == "container" for name, _ in TRANSFER_STEPS):
        if limit:
            click.echo(f"Limited import: after completing all dependent records, run emsys-cli db migrate --company {company_id}")
        else:
            click.echo("Reconciling tenant fields, indexes and container sequences using the native Rust CLI")
            try:
                from pg2mongo.container_import import migrate_tenant
                migrate_tenant(settings, company_id)
            except (ValueError, OSError) as exc:
                raise click.ClickException(f"Records transferred but tenant migration failed: {exc}") from exc
    click.secho("✅ Transfer all complete.", fg="green", bold=True)
