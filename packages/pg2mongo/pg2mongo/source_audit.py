"""Report legacy data excluded by the existing transfer scope, without writes."""
import click
from pg2mongo.clients import connect_postgres
from pg2mongo.transfer.common import resolve_settings_from_ctx

# These are the same tables and filters used by the active invoice/journal transfer.
SOURCE_SCOPE_SQL = """
SELECT 'voided invoices' AS category, COUNT(*) AS count FROM invoice WHERE is_void = TRUE
UNION ALL
SELECT 'non-completed invoices', COUNT(*) FROM invoice WHERE registration IS DISTINCT FROM 'completed'
UNION ALL
SELECT 'journal rows excluded from invoice transfer', COUNT(*)
FROM vwgeneral_journal gj LEFT JOIN invoice inv ON inv.id = gj.invoice_id
WHERE gj.transaction_type_id IS NULL OR gj.transaction_type_id NOT IN (2,3,4,8)
   OR gj.account_chart_id IS NULL OR gj.account_chart_id = 19
   OR inv.id IS NULL OR inv.is_void IS DISTINCT FROM FALSE
   OR inv.registration IS DISTINCT FROM 'completed'
"""


@click.command('audit-source')
@click.pass_context
def audit_source_cmd(ctx):
    """Report excluded historical data; nonzero results require a cutover decision."""
    pg = connect_postgres(resolve_settings_from_ctx(ctx))
    try:
        excluded = 0
        with pg.cursor() as cursor:
            cursor.execute(SOURCE_SCOPE_SQL)
            for row in cursor:
                category, count = row['category'], int(row['count'])
                click.echo(f'{category}: {count}')
                excluded += count
        if excluded:
            raise click.ClickException('Source data exists outside the transfer scope. Reconcile it before approving a full migration.')
        click.echo('No rows excluded by these scope filters. Compare date coverage and financial totals separately.')
    finally:
        pg.close()
