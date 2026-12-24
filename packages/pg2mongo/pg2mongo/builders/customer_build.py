from __future__ import annotations

from datetime import datetime
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from math import isfinite

from bson import ObjectId

from pg2mongo.contract import checked
from pg2mongo.phones import normalize_phone_number
from pg2mongo.utils import to_utc

ADDRESS_FIELDS = {
    "address1": "address1", "address2": "address2", "apt": "apartment",
    "city": "city", "state": "state", "zipcode": "zipcode", "country": "country",
}


def legacy_id(value):
    if type(value) is not int or not 0 < value <= 2**32 - 1:
        raise ValueError(f"Invalid legacy numeric ID: {value!r}")
    return value


def customer_type(row):
    value = row.get("c_type")
    if type(value) is not int or value not in (0, 1):
        raise ValueError(f"Unmapped c_type: {value!r}")
    return value + 1


def account_balance(row):
    value = row.get("account_bal")
    if type(value) not in (int, float, str):
        raise ValueError("account_bal must be a finite numeric value")
    try:
        amount = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError("account_bal must be a finite numeric value") from exc
    if not amount.is_finite() or not isfinite(float(amount)):
        raise ValueError("account_bal must be a finite numeric value")
    return amount


def source_phones(row):
    return list(dict.fromkeys(number for key in ("phone1", "phone2")
                              if (number := normalize_phone_number(row.get(key)))))


def source_address(row):
    fields = {target: str(row.get(source) or "") for source, target in ADDRESS_FIELDS.items()}
    address_id = row.get("address_id")
    if address_id is not None:
        fields["legacyAddressId"] = legacy_id(address_id)
    if not any(fields.values()):
        return None
    fields["active"] = row["active"]
    return fields


def address_key(address):
    if address.get("legacyAddressId"):
        return ("legacy", address["legacyAddressId"])
    return ("fields", *(address.get(field, "") for field in ADDRESS_FIELDS.values()))


def timestamp(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    return to_utc(value)


@checked("customer")
def build_customer_doc(row, users=None, *, members=None, existing=None):
    """Build a canonical customer and preserve distinct source contacts."""
    users = users or {}
    existing = existing or {}
    members = [row, *(r for r in (members or []) if r["id"] != row["id"])]
    canonical = legacy_id(row["id"])
    unique_phones = dict.fromkeys(phone for member in members for phone in source_phones(member))
    addresses = {}
    current_addresses = {address_key(addr): addr for addr in existing.get("addresses", [])}
    for member in members:
        address = source_address(member)
        if address is None:
            continue
        key = address_key(address)
        if key in addresses:
            if any(address.get(field) != addresses[key].get(field) for field in ADDRESS_FIELDS.values()):
                raise ValueError(f"Conflicting source address {key}")
            continue
        prior = current_addresses.get(key, {})
        address["_id"] = prior.get("_id") or ObjectId(
            sha256(f"pg2mongo:customer-address:{canonical}:{key!r}".encode()).digest()[:12]
        )
        address["isPrimary"] = not addresses
        # Keep existing verification only if the source address itself is unchanged.
        if prior and all(prior.get(field, "") == address.get(field, "") for field in ADDRESS_FIELDS.values()):
            for field in ("location", "verification", "label", "phone"):
                if field in prior:
                    address[field] = prior[field]
        addresses[key] = address

    doc = {
        "legacyCustomerId": canonical,
        "name": str(row.get("name") or "").strip(),
        "email": str(row.get("email") or "").strip(),
        "customerType": customer_type(row),
        "IDNumber": "" if row.get("id_number") is None else str(row["id_number"]),
        "accountBalance": float(account_balance(row)),
        "active": row["active"],
        "notes": str(row.get("notes") or ""),
        "phones": [{"type": "other", "number": number, "isPrimary": index == 0}
                   for index, number in enumerate(unique_phones)],
        "addresses": list(addresses.values()),
        "receivers": [],
    }
    for source, target in (("time_created", "createdAt"), ("time_modified", "updatedAt")):
        if row.get(source):
            doc[target] = timestamp(row[source])
    for source, target in (("created_by_id", "createdBy"), ("user_modified_id", "updatedBy")):
        value = row.get(source)
        if type(value) is int and value in users:
            doc[target] = users[value]
    return doc
