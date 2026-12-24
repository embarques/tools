from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from math import isfinite
import re

from pg2mongo.contract import checked


DEFAULT_DOC_TYPE = "SA13-TID"
SEQUENCE_FIELDS = {"barcodeSequence": "barcode_sequence", "deliverySequence": "delivery_sequence"}


def container_id(value):
    if type(value) is not int or not 0 < value <= 2**32 - 1:
        raise ValueError(f"Invalid legacy container ID: {value!r}")
    return value


def designation(row):
    name = str(row.get("designation") or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9]+-[0-9]{2}", name):
        raise ValueError("designation must have an alphanumeric prefix and two-digit year")
    prefix, suffix = name.split("-")
    for key, expected in (("designation_pre", prefix), ("year", suffix)):
        value = row.get(key)
        if value is not None and str(value).strip() and str(value).strip() != expected:
            raise ValueError(f"{key} does not match designation {name}")
    return name


def sequence_value(value):
    if type(value) is not int or not 0 <= value <= 65535:
        raise ValueError(f"Invalid uint16 container sequence: {value!r}")
    return value


def source_sequence(row, field):
    values = [sequence_value(row[key]) for key in (field, SEQUENCE_FIELDS[field])
              if row.get(key) is not None]
    return max(values) if values else None


def business_date(value):
    if value is None or value == "":
        return None
    if isinstance(value, str):
        value = date.fromisoformat(value)
    if isinstance(value, datetime):
        value = value.date()
    if not isinstance(value, date):
        raise ValueError("Expected a business date (YYYY-MM-DD)")
    return datetime(value.year, value.month, value.day, tzinfo=timezone.utc)


def source_cost(value):
    if value is None:
        return 0.0
    if type(value) not in (int, float, str, Decimal):
        raise ValueError("cost must be numeric")
    try:
        number = float(Decimal(str(value)))
    except (InvalidOperation, ValueError, OverflowError) as exc:
        raise ValueError("cost must be numeric") from exc
    if not isfinite(number):
        raise ValueError("cost must be finite")
    return number


@checked("container")
def build_container_doc(row):
    """Canonical container registry BSON, not the embedded snapshot schema."""
    seal = str(row.get("seal_number") or "").strip()
    doc = {
        "_id": container_id(row.get("id")),
        "name": designation(row),
        "bookingNumber": str(row.get("booking_number") or "").strip(),
        "seal": seal,
        "sealNumber": seal,
        "containerNumber": str(row.get("container_number") or "").strip().upper(),
        "broker": str(row.get("broker") or "").strip(),
        "transportCompany": str(row.get("trans_company") or "").strip(),
        "sender_doc_type": DEFAULT_DOC_TYPE,
        "receiver_doc_type": DEFAULT_DOC_TYPE,
        "cost": source_cost(row.get("cost")),
    }
    for source, target in (("departure_date", "departureDate"), ("arrival_date", "arrivalDate")):
        if (value := business_date(row.get(source))) is not None:
            doc[target] = value
    for field in SEQUENCE_FIELDS:
        if (value := source_sequence(row, field)) is not None:
            doc[field] = value
    return doc
