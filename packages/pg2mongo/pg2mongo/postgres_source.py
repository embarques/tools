"""Read migration source rows directly from the configured PostgreSQL schema."""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
import json

import click
from psycopg import Error as PostgresError, sql

from pg2mongo.clients import connect_postgres


QUERIES = {
    "employee": """
        SELECT id, name, title, department, date_hire, address, city, region,
               zipcode, phone, email, country, branch_id
        FROM {employee} ORDER BY id
    """,
    "customer": """
        SELECT c.id, c.name, c.c_type, c.phone1, c.phone2, c.email, c.active,
               c.id_number, c.time_created, c.time_modified, c.notes, c.account_bal,
               c.branch_id, c.address_id, c.created_by_id, c.user_modified_id,
               a.id AS _source_address_id, a.address1, a.address2, a.apt,
               a.city, a.state, a.zipcode, a.country
        FROM {customer} c
        LEFT JOIN {customer_address} a ON a.id = c.address_id AND a.customer_id = c.id
        ORDER BY c.id
    """,
    "container": """
        SELECT id, designation, booking_number, seal_number, container_number,
               broker, trans_company, cost, departure_date, arrival_date,
               time_created, time_modified
        FROM {container} ORDER BY id
    """,
    "predefined_route": "SELECT id, name, cities FROM {pickup_route} ORDER BY id",
    "invoice_description": """
        SELECT id, description, price, time_created
        FROM {invoice_description} ORDER BY id
    """,
    "pickup": """
        SELECT p.id, p.pickup_date, p.pickup_created, p.pickup_modified, p.completed,
               p.branch_id, b.name AS branch_name, b.code AS branch_code,
               p.user_id AS created_by_id, p.user_modified_id,
               p.driver_id, e.name AS driver_name, p.sector_id, s.name AS sector_name,
               p.purpose, p.comment, p.sender_id, p.receiver_id,
               p.sender_address_id, p.receiver_address_id,
               sa.id AS _source_sender_address_id, ra.id AS _source_receiver_address_id,
               sa.address1 AS sender_address_address1, sa.address2 AS sender_address_address2,
               sa.apt AS sender_address_apt, sa.city AS sender_address_city,
               sa.state AS sender_address_state, sa.zipcode AS sender_address_zipcode,
               sa.country AS sender_address_country,
               ra.address1 AS receiver_address_address1, ra.address2 AS receiver_address_address2,
               ra.apt AS receiver_address_apt, ra.city AS receiver_address_city,
               ra.state AS receiver_address_state, ra.zipcode AS receiver_address_zipcode,
               ra.country AS receiver_address_country
        FROM {pickup} p
        LEFT JOIN {branch} b ON b.id = p.branch_id
        LEFT JOIN {employee} e ON e.id = p.driver_id
        LEFT JOIN {pickup_sector} s ON s.id = p.sector_id
        LEFT JOIN {customer_address} sa ON sa.id = p.sender_address_id AND sa.customer_id = p.sender_id
        LEFT JOIN {customer_address} ra ON ra.id = p.receiver_address_id AND ra.customer_id = p.receiver_id
        WHERE (%s OR p.completed IS DISTINCT FROM TRUE)
        ORDER BY p.id
    """,
}
TABLES = (
    "employee", "customer", "customer_address", "container", "pickup_route",
    "invoice_description", "pickup", "branch", "pickup_sector",
)


def source_row(entity, row):
    """Keep dates and numeric values lossless in the private source checkpoint."""
    row = dict(row)
    for prefix in (("",) if entity == "customer" else ("sender_", "receiver_") if entity == "pickup" else ()):
        requested = row.get(prefix + "address_id")
        matched = row.pop("_source_" + prefix + "address_id")
        if requested is not None and requested != matched:
            raise ValueError(f"PostgreSQL {entity} {row['id']}: unresolved {prefix}address_id {requested}")
    for key, value in row.items():
        if isinstance(value, (datetime, date)):
            row[key] = value.isoformat()
        elif isinstance(value, Decimal):
            if not value.is_finite():
                raise ValueError(f"PostgreSQL {entity} {row['id']}: nonfinite {key}")
            row[key] = str(value)
    return row


def fetch_postgres_rows(settings, entity, *, include_completed=False, customer_ids=None):
    if entity not in QUERIES:
        raise ValueError(f"Unsupported PostgreSQL migration source: {entity}")
    schema = settings.postgres.schema_name
    query_text = QUERIES[entity]
    if customer_ids is not None:
        if entity != "customer":
            raise ValueError("Customer dependency filters apply only to the customer source")
        query_text = query_text.replace("ORDER BY c.id", "WHERE c.id = ANY(%s) ORDER BY c.id")
    query = sql.SQL(query_text).format(**{
        table: sql.Identifier(schema, table) for table in TABLES
    })
    rows, previous_id, size = [], 0, 0
    maximum = (16 if entity in {"employee", "predefined_route", "invoice_description"} else 256) * 1024 * 1024
    try:
        with connect_postgres(settings) as connection:
            with connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                cursor.execute("SET LOCAL statement_timeout = '60s'")
            with connection.cursor(name="migration_source") as cursor:
                params = (list(customer_ids),) if customer_ids is not None else (include_completed,) if entity == "pickup" else None
                cursor.execute(query, params)
                while batch := cursor.fetchmany(1000):
                    for raw in batch:
                        row = source_row(entity, raw)
                        identifier = row.get("id")
                        if type(identifier) is not int or identifier <= previous_id:
                            raise ValueError(f"PostgreSQL {entity}: invalid, duplicate or unordered source ID")
                        previous_id = identifier
                        size += len(json.dumps(row, ensure_ascii=False).encode("utf-8")) + 2
                        if size > maximum - 4096:
                            raise ValueError(f"PostgreSQL {entity} source exceeds the {maximum // (1024 * 1024)} MiB import limit")
                        rows.append(row)
                    click.echo(f"  PostgreSQL source rows: {len(rows):,}")
    except PostgresError:
        raise ValueError(f"Cannot read PostgreSQL {entity} source; check [postgres] credentials, schema and table access") from None
    return rows
