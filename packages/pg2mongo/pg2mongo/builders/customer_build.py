from __future__ import annotations

from pg2mongo.contract import checked

from typing import Dict, Any
from hashlib import sha256
from bson import ObjectId

from pg2mongo.customer_types import mongo_customer_type
from pg2mongo.phones import phone_doc
from pg2mongo.builders.contacts import normalize_address_fields, primary_phone_number
from pg2mongo.utils import to_utc


@checked("customer")
def build_customer_doc(row: Dict[str, Any]) -> Dict[str, Any]:
    """
    Map a Postgres row from vwcustomer_api to the current Mongo customer shape.
    """
    created_at = to_utc(row.get("time_created"))
    updated_at = to_utc(row.get("time_modified") or row.get("time_created"))
    phones = []
    phone1 = row.get("phone1") or ""
    phone2 = row.get("phone2") or ""
    if phone1:
        phones.append(phone_doc("mobile", phone1, is_primary=True))
    if phone2:
        phones.append(phone_doc("business", phone2))

    doc: Dict[str, Any] = {
        "oldID": int(row["id"]),
        "legacyCustomerId": int(row["id"]),
        "name": row.get("name") or "",
        "customerType": mongo_customer_type(row.get("cus_type")),
        "phones": phones,
        "email": row.get("email") or "",
        "createdAt": created_at,
        "updatedAt": updated_at,
        "branch": {
            "_id": int(row.get("branch_id") or 0),
            "code": row.get("branch_code") or "",
            "name": row.get("branch_name") or "",
        },
        "IDNumber": row.get("id_number") or "",
        "notes": row.get("notes") or "",
        "addresses": [{
            "_id": ObjectId(sha256(f"pg2mongo:customer-address:{row['id']}".encode()).digest()[:12]),
            "address1": row.get("address.address1") or "",
            "city": row.get("address.city") or "",
            "state": row.get("address.state") or "",
            "zipcode": row.get("address.zipcode") or "",
            "country": row.get("address.country") or "",
            "address2": row.get("address.address2") or "",
            "apartment": row.get("address.apt") or "",
            "isPrimary": True,
            "active": True,
        }],
        "active": bool(row.get("active", True)),
    }
    address = doc["addresses"][0]
    address.update(normalize_address_fields(address))
    address["label"] = "Primary"
    phone = primary_phone_number(phones)
    if phone:
        address["phone"] = phone
    return doc
