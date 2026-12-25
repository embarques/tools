"""Select only customer identities needed by the full migration's invoices/pickups."""
from __future__ import annotations

from hashlib import sha256
import json

from psycopg import Error as PostgresError, sql

from pg2mongo.builders.customer_build import legacy_id
from pg2mongo.builders.pickup_build import completed_value, party_id, pickup_date
from pg2mongo.clients import connect_postgres
from pg2mongo.dates import parse_user_date
from pg2mongo.pickup_import import read_pickup_extract
from pg2mongo.transfer.progress import progress_items

INVOICE_CUSTOMERS_SQL = """
SELECT v.id, v."sender.id" AS sender_id, v."receiver.id" AS receiver_id
FROM {invoices} v
WHERE v.is_void = FALSE AND v.registration = 'completed'
  AND v.time_modified BETWEEN %s AND %s
ORDER BY v.time_modified ASC, v.id ASC
"""


def invoice_delivery_ids(settings, invoice_window, *, limit=0):
    """Include actual delivery dependencies even when their dates follow cutoff."""
    if invoice_window is None:
        return []
    query = sql.SQL('''SELECT DISTINCT d."barcode.delivery_id" AS id FROM {details} d
        JOIN (SELECT id FROM {invoices} WHERE is_void=FALSE AND registration='completed'
              AND time_modified BETWEEN %s AND %s ORDER BY time_modified,id LIMIT %s) i
          ON d.invoice_id=i.id WHERE d."barcode.delivery_id" IS NOT NULL''').format(
        details=sql.Identifier(settings.postgres.schema_name, 'vwinvoice_details_api'),
        invoices=sql.Identifier(settings.postgres.schema_name, 'vwinvoice_api'))
    with connect_postgres(settings) as connection:
        connection.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        connection.execute("SET LOCAL statement_timeout='60s'")
        with connection.cursor() as cursor:
            cursor.execute(query, (*invoice_window, limit or None))
            return sorted({legacy_id(row['id']) for row in cursor if row['id']})


def pickup_customer_ids(rows, *, include_completed=False, start=None, end=None):
    if start and end and start > end:
        raise ValueError("Pickup start date must not follow end date")
    ids = set()
    for row in progress_items(rows, label="Pickup customer dependencies"):
        if completed_value(row.get("completed")) and not include_completed:
            continue
        try:
            day = pickup_date(row.get("pickup_date")).date()
        except ValueError:
            # The pickup importer also skips/reports invalid source dates.
            continue
        if (start and day < start) or (end and day > end):
            continue
        sender = party_id(row, "sender")
        if sender is None:
            raise ValueError(f"Pickup {row.get('id')} has no sender customer")
        ids.add(sender)
        receiver = party_id(row, "receiver")
        if receiver is not None:
            ids.add(receiver)
    return ids


def full_customer_scope(settings, invoice_window, pickup_path, *, invoice_limit=0,
                        include_completed=False, pickup_start=None, pickup_end=None):
    invoice_ids, invoice_count = set(), 0
    if invoice_window is not None:
        query = sql.SQL(INVOICE_CUSTOMERS_SQL).format(
            invoices=sql.Identifier(settings.postgres.schema_name, "vwinvoice_api"))
        params = list(invoice_window)
        if invoice_limit:
            query += sql.SQL(" LIMIT %s")
            params.append(invoice_limit)
        try:
            with connect_postgres(settings) as connection:
                connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                connection.execute("SET LOCAL statement_timeout = '60s'")
                with connection.cursor(name="customer_invoice_dependencies") as cursor:
                    cursor.execute(query, tuple(params))
                    while batch := cursor.fetchmany(1000):
                        for row in batch:
                            legacy_id(row["id"])
                            invoice_count += 1
                            sender = row.get("sender_id")
                            if sender in (None, 0):
                                raise ValueError(f"Invoice {row['id']} has no sender customer")
                            invoice_ids.add(legacy_id(sender))
                            if row.get("receiver_id") not in (None, 0):
                                invoice_ids.add(legacy_id(row["receiver_id"]))
        except PostgresError:
            raise ValueError("Cannot read invoice customer dependencies; check [postgres] schema and view access") from None
    pickup_ids, pickup_checksum = set(), None
    start = parse_user_date(pickup_start).date() if pickup_start else None
    end = parse_user_date(pickup_end).date() if pickup_end else None
    if pickup_path is not None:
        rows, pickup_checksum = read_pickup_extract(pickup_path)
        pickup_ids = pickup_customer_ids(rows, include_completed=include_completed, start=start, end=end)
    ids = sorted(invoice_ids | pickup_ids)
    scope = {
        "selection": "invoice-and-pickup-customers", "invoiceWindow": list(invoice_window) if invoice_window else None,
        "invoiceLimit": invoice_limit, "invoiceCount": invoice_count,
        "invoiceCustomers": len(invoice_ids), "pickupCustomers": len(pickup_ids),
        "pickupSnapshotSHA256": pickup_checksum, "includeCompletedPickups": include_completed,
        "pickupFrom": start.isoformat() if start else None, "pickupTo": end.isoformat() if end else None,
        "customerCount": len(ids), "customerIdsSHA256": sha256(json.dumps(ids).encode()).hexdigest(),
    }
    return ids, scope
