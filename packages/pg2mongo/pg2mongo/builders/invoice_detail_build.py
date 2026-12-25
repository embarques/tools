"""Authoritative historical invoice lines and piece snapshots."""
from __future__ import annotations

from datetime import datetime
import json

from bson import ObjectId

from pg2mongo.money import amount
from pg2mongo.utils import pg_row_to_dict, to_utc


def source_id(value, field):
    if type(value) is not int or not 0 < value <= 2**32 - 1:
        raise ValueError(f"Invalid {field}: {value!r}")
    return value


def timestamp(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    return to_utc(value)


def source_timestamp(doc, row, source, target):
    if row.get(source):
        doc[target] = timestamp(row[source])


def build_invoice_detail_doc(detail_id, rec):
    for field in ("labels", "price", "amount"):
        if rec.get(field) is None:
            raise ValueError(f"Detail {detail_id} missing {field}; reconcile the authoritative line")
    labels = rec["labels"]
    if type(labels) is not int or not 0 <= labels <= 255:
        raise ValueError(f"Detail {detail_id} has invalid labels")
    doc = {
        "legacyDetailId": source_id(detail_id, "detail ID"),
        "name": str(rec.get("description") or ""),
        "description": str(rec.get("description") or ""),
        "labels": labels,
        "price": amount(rec["price"]),
        "total": amount(rec["amount"]),
        "barcodes": [],
    }
    if rec.get("quantity") is not None:
        doc["quantity"] = float(rec["quantity"])
    source_timestamp(doc, rec, "detail_created", "createdAt")
    source_timestamp(doc, rec, "detail_updated", "updatedAt")
    return doc


def build_barcode_doc(rec):
    number = rec.get("barcode.number")
    raw_id = rec.get("barcode.id") or rec.get("barcode.gen_num")
    if not number:
        if raw_id:
            raise ValueError("Barcode source ID without printed number")
        return None
    if not isinstance(number, str) or not number.strip() or number == "barcode.number":
        raise ValueError("Invalid printed barcode number")
    barcode = {"_id": source_id(raw_id, "barcode source ID"), "number": number}
    for prefix, id_field, name_field in (
        ("status", "barcode.status_id", "barcode.status_name"),
        ("container", "barcode.container_id", "barcode.container_name"),
        ("delivery", "barcode.delivery_id", "barcode.delivery_name"),
    ):
        value, name = rec.get(id_field), str(rec.get(name_field) or "").strip()
        if value or name:
            barcode[prefix] = {}
            if value:
                barcode[prefix]["_id"] = source_id(value, f"barcode {prefix} ID")
            if name:
                barcode[prefix]["name"] = name
    source_timestamp(barcode, rec, "barcode.scandate", "scanDate")
    source_timestamp(barcode, rec, "barcode.time_created", "createdAt")
    source_timestamp(barcode, rec, "barcode.time_modified", "updatedAt")
    return barcode


DETAIL_SQL = """
SELECT id, quantity, labels, description, price, amount, invoice_id,
       "barcode.number", "barcode.container_id", "barcode.container_name",
       "barcode.delivery_id", "barcode.delivery_name", "barcode.status_id",
       "barcode.status_name", "barcode.invoice_detail_id", "barcode.scandate",
       "barcode.time_modified", "barcode.id",
       COALESCE(to_jsonb(d)->>'time_created', to_jsonb(d)->>'created_at') AS detail_created,
       COALESCE(to_jsonb(d)->>'time_modified', to_jsonb(d)->>'updated_at') AS detail_updated,
       to_jsonb(d)->>'barcode.time_created' AS "barcode.time_created"
FROM vwinvoice_details_api d
WHERE invoice_id = %s
ORDER BY id, "barcode.id", "barcode.number"
"""


def group_invoice_details(records, *, digest=None):
    """Group the original flattened rows without recomputing billed amounts."""
    details = {}
    for rec in records:
        if digest is not None:
            digest.update(json.dumps(rec, sort_keys=True, default=str).encode() + b"\n")
        detail_id = source_id(rec.get("id"), "detail ID")
        doc = build_invoice_detail_doc(detail_id, rec)
        prior = details.setdefault(detail_id, doc)
        if {k: v for k, v in prior.items() if k != "barcodes"} != {k: v for k, v in doc.items() if k != "barcodes"}:
            raise ValueError(f"Conflicting flattened records for detail {detail_id}")
        barcode = build_barcode_doc(rec)
        if barcode is not None:
            if rec.get("barcode.invoice_detail_id") != detail_id:
                raise ValueError(f"Barcode {barcode['number']} has incorrect detail join")
            prior["barcodes"].append(barcode)
    return list(details.values())


def load_invoice_details(pg_conn, invoice_old_id, verbose=False, *, digest=None, rows=None):
    """Group flattened authoritative lines, including lines with zero labels."""
    if rows is not None:
        return group_invoice_details(rows, digest=digest)
    with pg_conn.cursor() as cur:
        cur.execute(DETAIL_SQL, (invoice_old_id,))
        columns = [desc[0] for desc in cur.description]
        return group_invoice_details((pg_row_to_dict(row, columns) for row in cur), digest=digest)


def invoice_source_batches(pg_conn, headers, *, limit=0):
    """At most 100 headers and 16 MiB of related source rows per batch."""
    remaining = limit or None
    query = DETAIL_SQL.replace('WHERE invoice_id = %s', 'WHERE invoice_id = ANY(%s)')
    query = query.replace('ORDER BY id,', 'ORDER BY invoice_id, id,')
    while remaining is None or remaining > 0:
        batch = headers.fetchmany(min(100, remaining) if remaining else 100)
        if not batch:
            return
        ids = [source_id(row['id'], 'invoice ID') for row in batch]
        grouped, size = {}, 0
        with pg_conn.cursor(name='pg2mongo_invoice_detail_batch') as cursor:
            cursor.itersize = 500
            cursor.execute(query, (ids,))
            columns = [desc[0] for desc in cursor.description]
            for row in cursor:
                record = pg_row_to_dict(row, columns)
                size += len(json.dumps(record, default=str).encode())
                if size > 16 * 1024 * 1024:
                    raise ValueError('Invoice source detail batch exceeds 16 MiB; review oversized history')
                grouped.setdefault(record['invoice_id'], []).append(record)
        for row in batch:
            yield row, grouped.get(row['id'], [])
        if remaining is not None:
            remaining -= len(batch)
