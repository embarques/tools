from __future__ import annotations

import click
from pathlib import Path

from pg2mongo.clients import connect_mongo, connect_postgres
from pg2mongo.cli.context import resolve_verbose, verbose_option
from pg2mongo.employee_mapping import resolve_company
from pg2mongo.invoice_import import import_invoices, default_invoice_report
from pg2mongo.transfer.common import resolve_settings_from_ctx, get_date_window


INVOICE_COUNT_SQL = """
SELECT COUNT(*)::bigint AS cnt
FROM vwinvoice_api v
WHERE v.is_void = FALSE
  AND v.registration = 'completed'
  AND v.time_modified BETWEEN %s AND %s
"""

INVOICE_SELECT_SQL = """
SELECT v.id,
       v.number,
       v.time_created,
       v.time_modified,
       v.is_void,
       COALESCE((to_jsonb(v)->>'is_archive')::boolean, FALSE) AS is_archive,
       v.invoice_date,
       v.branch_id,
       COALESCE(b.code, ''::character varying) AS branch_code,
       v.container_id,
       v.container_designation,
       v.driver_id,
       v.user_id,
       COALESCE(u.username, ''::character varying) AS "user.name",
       COALESCE(driver.name, ''::character varying) AS "driver.name",
       v.cost,
       v.paid_status,
       v.paid_region,
       to_jsonb(v)->>'currency' AS source_currency,
       to_jsonb(v)->>'rate' AS source_rate,
       v.balance,
       v.payment,
       v.discount,
       v.recharge,

       v."sender.id",
       v."sender.cus_type",
       v."sender.branch_id",
       v."sender.name",
       COALESCE(to_jsonb(v)->>'sender.email', '') AS "sender.email",
       COALESCE(to_jsonb(v)->>'sender.id_number', '') AS "sender.id_number",
       v."sender.phone1",
       v."sender.phone2",
       v."sender.address.address1",
       v."sender.address.apt",
       v."sender.time_created",
       v."sender.created_by_id",
       v."sender.address.address2",
       v."sender.address.city",
       v."sender.address.state",
       v."sender.address.zipcode",
       v."sender.address.country",

       v."receiver.id",
       v."receiver.cus_type",
       v."receiver.branch_id",
       v."receiver.name",
       COALESCE(to_jsonb(v)->>'receiver.email', '') AS "receiver.email",
       COALESCE(to_jsonb(v)->>'receiver.id_number', '') AS "receiver.id_number",
       v."receiver.phone1",
       v."receiver.phone2",
       v."receiver.address.address1",
       v."receiver.address.apt",
       v."receiver.time_created",
       v."receiver.created_by_id",
       v."receiver.address.address2",
       v."receiver.address.city",
       v."receiver.address.state",
       v."receiver.address.zipcode",
       v."receiver.address.country"
FROM vwinvoice_api v
LEFT JOIN branch b ON b.id = v.branch_id
LEFT JOIN auth_user u ON u.id = v.user_id
LEFT JOIN employee driver ON driver.id = v.driver_id
WHERE v.is_void = FALSE
  AND v.registration = 'completed'
  AND v.time_modified BETWEEN %s AND %s
ORDER BY v.time_modified ASC, v.id ASC
"""


@click.command("invoice")
@click.option("--start-date", help="Start of source modification window (YYYY-MM-DD or MM-DD-YYYY).")
@click.option("--end-date", help="End of source modification window (inclusive UTC).")
@click.option("--report", "report_path", type=click.Path(dir_okay=False), help="Private source/target migration manifest.")
@click.option("--approve-scope", is_flag=True, help="Approve the recorded non-void completed invoice and selected-journal scope.")
@click.option("--dry-run", is_flag=True, help="Review the frozen source snapshot and target ownership; no writes.")
@click.option("--limit", type=click.IntRange(min=0), default=0, help="Limit invoice count; partial coverage only.")
@verbose_option
@click.pass_context
def invoice_cmd(ctx, start_date, end_date, dry_run, limit, verbose, report_path=None, approve_scope=False):
    """Historical invoice, authoritative lines, printed pieces and selected journal import."""
    if not dry_run and not approve_scope:
        raise click.UsageError("Review invoice --dry-run first, then pass --approve-scope to acknowledge the historical scope")
    verbose = resolve_verbose(ctx, verbose)
    settings = resolve_settings_from_ctx(ctx, verbose=verbose)
    try:
        with connect_mongo(settings, verbose=verbose) as client:
            company_id = resolve_company(client, settings)
            db = client[settings.mongo.db]
            start, end = get_date_window(db["invoices"], start_date, end_date, verbose)
            path = Path(report_path).expanduser().resolve() if report_path else default_invoice_report(company_id, dry_run)
            click.echo(f"Invoice migration manifest: {path}")
            with connect_postgres(settings, verbose=verbose) as pg:
                # Pin every header, detail, journal and scope query to one immutable snapshot.
                pg.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                result = import_invoices(pg, db, company_id, start, end, path, INVOICE_SELECT_SQL,
                                         dry_run=dry_run, limit=limit, approved=approve_scope, verbose=verbose)
            click.echo(f"Invoices: {result['counts']}; committed={result['committed']}")
            if result["errors"]:
                raise click.ClickException("Invoice review contains blocking findings; see the manifest")
    except (ValueError, OSError) as exc:
        raise click.ClickException(str(exc)) from exc
