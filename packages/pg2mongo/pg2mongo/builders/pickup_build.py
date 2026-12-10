from __future__ import annotations

from pg2mongo.contract import checked
from pg2mongo.builders.contacts import primary_phone_number

from typing import Dict, Any

from pg2mongo.customer_types import SENDER, RECEIVER, mongo_customer_type
from pg2mongo.phones import phone_doc
from pg2mongo.utils import to_utc


def _party_doc(row: Dict[str, Any], prefix: str) -> Dict[str, Any] | None:
    party_id = row.get(f"{prefix}.id")
    if not party_id:
        return None

    phone1 = row.get(f"{prefix}.phone1") or ""
    phone2 = row.get(f"{prefix}.phone2") or ""
    phones = []
    if phone1:
        phones.append(phone_doc("mobile", phone1, is_primary=True))
    if phone2:
        phones.append(phone_doc("business", phone2))

    default_customer_type = SENDER if prefix == "sender" else RECEIVER

    customer_type = row.get(f"{prefix}.customerType")
    if customer_type is not None:
        customer_type = int(customer_type)
    else:
        customer_type = mongo_customer_type(
            row.get(f"{prefix}.cus_type"),
            default=default_customer_type,
        )

    return {

        "name": row.get(f"{prefix}.name") or "",
        "customerType": customer_type,
        "phones": phones,
        "email": row.get(f"{prefix}.email") or "",
        "IDNumber": row.get(f"{prefix}.id_number") or "",
        "address": {
            "address1": row.get(f"{prefix}.address.address1") or "",
            "city": row.get(f"{prefix}.address.city") or "",
            "state": row.get(f"{prefix}.address.state") or "",
            "zipcode": row.get(f"{prefix}.address.zipcode") or "",
            "country": row.get(f"{prefix}.address.country") or "",
            "address2": row.get(f"{prefix}.address.address2") or "",
            "apartment": row.get(f"{prefix}.address.apt") or "",
        },
    }


@checked("pickup")
def build_pickup_doc(row: Dict[str, Any], customer_ids: dict | None = None) -> Dict[str, Any]:
    """
    Build the pickup Mongo doc, matching the shape you described.
    """
    doc: Dict[str, Any] = {
        "oldID": int(row["id"]),
        "legacyPickupId": int(row["id"]),
        "date": to_utc(row.get("pickup_date")),
        "createdAt": to_utc(row.get("pickup_created")),
        "updatedAt": to_utc(row.get("pickup_modified")),
        "completed": bool(row.get("completed", False)),
        "branch": {
            "_id": int(row.get("branch.id") or 0),
            "code": row.get("branch.code") or "",
        },
        "purpose": row.get("purpose") or "",
        "comments": [],

    }

    sender = _party_doc(row, "sender")
    if sender:
        doc["sender"] = sender

    receiver = _party_doc(row, "receiver")
    if receiver:
        doc["receivers"] = [receiver]

    doc.setdefault("receivers", [])

    # Comments
    comment_text = row.get("comment") or ""
    if comment_text:
        doc["comments"].append(
            {
                "purpose": "comment",
                "unit": "",
                "quantity": 0,
                "description": comment_text,
            }
        )

    if customer_ids is not None:
        from pg2mongo.references import assign_party_ids
        assign_party_ids(doc, row, customer_ids)
    return doc


def format_pickup_date(value) -> str:
    if value is None:
        return ""
    if hasattr(value, "strftime"):
        return value.strftime("%Y-%m-%d")
    return str(value)


def _party_address_city(party: dict) -> str:
    address = party.get("address") or {}
    if address.get("city"):
        return address["city"]
    for entry in party.get("addresses") or []:
        if entry.get("isPrimary"):
            return entry.get("city") or ""
    addresses = party.get("addresses") or []
    if addresses:
        return addresses[0].get("city") or ""
    return ""


def format_pickup_verbose(doc: dict, *, action: str) -> str:
    """One-line summary for verbose pickup transfer output."""
    pickup_id = doc.get("_id", "?")
    sender = doc.get("sender") or {}
    name = sender.get("name") or ""
    phone = primary_phone_number(sender.get("phones") or [])
    city = _party_address_city(sender)
    date_str = format_pickup_date(doc.get("date"))
    return (
        f"[pickup] {action} id={pickup_id} name={name} "
        f"tel={phone} city={city} date={date_str}"
    )
