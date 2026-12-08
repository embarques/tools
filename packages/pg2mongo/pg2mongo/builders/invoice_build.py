from __future__ import annotations

from pg2mongo.contract import checked

from typing import Dict, Any

from pg2mongo import collections as cols
from pg2mongo.customer_types import SENDER, RECEIVER, mongo_customer_type
from pg2mongo.phones import phone_doc
from pg2mongo.utils import to_utc, decimal_to_float


def _safe_int(value: Any) -> int | None:
    try:
        if value is None:
            return None
        parsed = int(value)
    except Exception:
        return None
    return parsed if parsed > 0 else None


def _ref_with_id(value: Any, **extra: Any) -> Dict[str, Any]:
    ref: Dict[str, Any] = {}
    parsed_id = _safe_int(value)
    if parsed_id is not None:
        ref["_id"] = parsed_id
    for key, val in extra.items():
        if val not in (None, ""):
            ref[key] = val
    return ref


def _party_doc(
    row: Dict[str, Any],
    prefix: str,
    primary_phone_type: str,
    default_customer_type: int,
) -> Dict[str, Any] | None:
    party_id = _safe_int(row.get(f"{prefix}.id"))
    if party_id is None:
        return None

    phone1 = row.get(f"{prefix}.phone1") or ""
    phone2 = row.get(f"{prefix}.phone2") or ""
    phones = []
    if phone1:
        phones.append(phone_doc(primary_phone_type, phone1, is_primary=True))
    if phone2:
        phones.append(phone_doc("business", phone2))

    party: Dict[str, Any] = {

        "name": row.get(f"{prefix}.name") or "",
        "customerType": mongo_customer_type(
            row.get(f"{prefix}.cus_type"),
            default=default_customer_type,
        ),
        "phones": phones,
        "IDNumber": row.get(f"{prefix}.id_number") or "",
        "address": {
            "city": row.get(f"{prefix}.address.city") or "",
            "state": row.get(f"{prefix}.address.state") or "",
            "zipcode": row.get(f"{prefix}.address.zipcode") or "",
        },
    }

    party["address"]["address2"] = row.get(f"{prefix}.address.address2") or ""
    party["address"]["apartment"] = row.get(f"{prefix}.address.apt") or ""
    party["email"] = row.get(f"{prefix}.email") or ""

    address1 = row.get(f"{prefix}.address.address1") or ""
    country = row.get(f"{prefix}.address.country") or ""
    if address1:
        party["address"]["address1"] = address1
    if country:
        party["address"]["country"] = country

    return party


@checked("invoice")
def build_invoice_doc(row: Dict[str, Any], customer_ids: dict | None = None) -> Dict[str, Any]:
    """
    Build a Mongo invoice document from a vwinvoice_api row.
    """
    doc: Dict[str, Any] = {
        "oldID": int(row["id"]),
        "legacyInvoiceId": int(row["id"]),
        "registration": "COMPLETED",
        "isVoid": bool(row.get("is_void", False)),
        "isArchive": bool(row.get("is_archive", False)),
        "number": row.get("number") or "",
        "createdAt": to_utc(row.get("time_created")),
        "updatedAt": to_utc(row.get("time_modified")),
        "date": to_utc(row.get("invoice_date")),
        "paidRegion": row.get("paid_region") or "",
        "paidStatus": row.get("paid_status") or "",
        "branch": _ref_with_id(
            row.get("branch_id"),
            code=row.get("branch_code") or "",
        ),
        "cost": decimal_to_float(row.get("cost") or 0),
        "container": _ref_with_id(
            row.get("container_id"),
            name=row.get("container_designation") or "",
        ),
        "discount": decimal_to_float(row.get("discount") or 0),
        "payment": decimal_to_float(row.get("payment") or 0),
        "balance": decimal_to_float(row.get("balance") or 0),
        "surcharge": decimal_to_float(row.get("recharge") or 0),
        cols.INVOICE_DETAILS_FIELD: [],
    }

    # The digitizer is a user; responsibility belongs to the source supervisor.
    user_id = _safe_int(row.get("user_id"))
    if user_id:
        doc["createdBy"] = {"_id": user_id, "name": row.get("user.name") or ""}
    driver_id = _safe_int(row.get("driver_id"))
    if driver_id:
        name = row.get("driver.name") or ""
        doc["supervisor"] = {"_id": driver_id, "name": name}
        doc["receivedBy"] = {
            "type": "employee", "_id": str(driver_id), "name": name,
            "employee": {"_id": driver_id, "name": name},
        }

    sender = _party_doc(row, "sender", "business", SENDER)
    if sender:
        doc["sender"] = sender

    receiver = _party_doc(row, "receiver", "mobile", RECEIVER)
    if receiver:
        doc["receiver"] = receiver

    if customer_ids is not None:
        from pg2mongo.references import assign_party_ids
        assign_party_ids(doc, row, customer_ids)
    return doc
