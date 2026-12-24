"""Map a frozen Tenares SQL pickup list row to the offline appointment contract."""
from __future__ import annotations

from datetime import date, datetime, timezone
import re

from pg2mongo.contract import checked
from pg2mongo.phones import normalize_phone_number


def numeric_id(value, field, *, maximum=2**32 - 1, optional=False):
    if optional and value in (None, "", 0, "0"):
        return None
    if isinstance(value, str) and re.fullmatch(r"[0-9]+", value.strip()):
        value = int(value.strip())
    if type(value) is not int or not 0 < value <= maximum:
        raise ValueError(f"Invalid {field}: {value!r}")
    return value


def text(value):
    return "" if value is None else str(value)


def completed_value(value):
    if isinstance(value, bool):
        return value
    if type(value) is int and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in ("n", "no", "false", "0"):
            return False
        if normalized in ("y", "yes", "true", "1"):
            return True
    raise ValueError("Invalid or absent completed flag")


def pickup_date(value):
    """Dates represent source calendar days, not instants in a host timezone."""
    if type(value) is date:
        day = value
    elif isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value.strip()):
        day = date.fromisoformat(value.strip())
    else:
        raise ValueError("Missing or invalid pickup_date (required YYYY-MM-DD)")
    return datetime(day.year, day.month, day.day, tzinfo=timezone.utc)


def audit_timestamp(value):
    if value is None or value == "":
        return None
    try:
        dt = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).strip())
        return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
    except (ValueError, TypeError, OverflowError):
        return None


def archival_snapshot(row, prefix):
    identifier = numeric_id(row.get(f"{prefix}_id"), f"{prefix}_id", optional=True)
    name = text(row.get(f"{prefix}_name")).strip()
    if not identifier and not name:
        return None
    # The API LegacySnapshotRef uses BSON "id", not "_id".
    return {**({"id": identifier} if identifier else {}), **({"name": name} if name else {})}


def party_id(row, prefix):
    return numeric_id(row.get(f"{prefix}_id"), f"{prefix}_id", optional=True)


def address_snapshot(row, prefix, customer):
    fields = {"address1": "address1", "address2": "address2", "city": "city",
              "state": "state", "zipcode": "zipcode", "country": "country"}
    stem = f"{prefix}_address_"
    supplied = any(stem + key in row for key in (*fields, "apt", "apartment", "id"))
    if supplied:
        address = {target: text(row.get(stem + source)) for source, target in fields.items()}
        # Preserve all source address text exactly, including dirty address2.
        apartment = row.get(stem + "apartment", row.get(stem + "apt"))
        address["apartment"] = text(apartment)
        legacy = numeric_id(row.get(stem + "id"), f"{prefix}_address_id", optional=True)
        if legacy:
            address["legacyAddressId"] = legacy
        return address
    candidates = customer.get("addresses") or []
    primary = next((a for a in candidates if a.get("isPrimary")), candidates[0] if candidates else None)
    if primary:
        keep = (*fields.values(), "apartment", "legacyAddressId", "location", "verification")
        return {key: primary[key] for key in keep if key in primary}
    return None


def party_snapshot(row, prefix, customer):
    if customer is None:
        return None
    phones = customer.get("phones") or []
    if not phones:
        numbers = list(dict.fromkeys(n for slot in ("phone1", "phone2")
                       if (n := normalize_phone_number(row.get(f"{prefix}_{slot}")))))
        phones = [{"type": "other", "number": n, "isPrimary": i == 0} for i, n in enumerate(numbers)]
    party = {"_id": customer["_id"], "name": customer["name"],
             "customerType": customer["customerType"], "phones": phones,
             "email": text(customer.get("email")), "IDNumber": text(customer.get("IDNumber"))}
    address = address_snapshot(row, prefix, customer)
    if address is not None:
        party["address"] = address
    return party


@checked("pickup")
def build_pickup_doc(row, *, branch, sender, receiver=None, actor=None, now=None):
    now = now or datetime.now(timezone.utc)
    for field in ("purpose", "comment"):
        if row.get(field) is not None and not isinstance(row[field], str):
            raise ValueError(f"Pickup {field} must be free-text string")
    comment = text(row.get("comment")).strip()
    doc = {
        "legacyPickupId": numeric_id(row.get("id"), "pickup id"),
        "date": pickup_date(row.get("pickup_date")),
        "createdAt": audit_timestamp(row.get("pickup_created")) or now,
        "updatedAt": audit_timestamp(row.get("pickup_modified")) or now,
        "completed": completed_value(row.get("completed")),
        "branch": branch,
        "purpose": text(row.get("purpose")),
        "comments": [{"purpose": "comment", "unit": "", "quantity": 0, "description": comment}] if comment else [],
        "sender": party_snapshot(row, "sender", sender),
        "receivers": [party_snapshot(row, "receiver", receiver)] if receiver else [],
    }
    for prefix in ("sector", "driver"):
        if (snapshot := archival_snapshot(row, prefix)) is not None:
            doc[prefix] = snapshot
    if actor is not None:
        doc["createdBy"] = actor
    return doc
