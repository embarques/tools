from __future__ import annotations

from pg2mongo.contract import checked

from typing import Any, Dict

from pg2mongo.utils import to_utc, decimal_to_float


@checked("container")
def build_container_doc(row: Dict[str, Any]) -> Dict[str, Any]:
    """
    Map a Postgres container row into the MongoDB container document.

    Expected row keys (from SQL):
      id, designation, booking_number, seal_number, container_number,
      broker, trans_company, cost, departure_date, arrival_date,
      time_created, time_modified
    """
    seal = row.get("seal_number") or row.get("seal") or ""
    return {
        "_id": row["id"],
        "name": row.get("designation") or "",
        "booking": row.get("booking_number") or "",
        "seal": seal,
        "containerNumber": row.get("container_number") or "",
        "sealNumber": seal,
        "broker": row.get("broker") or "",
        "company": row.get("trans_company") or "",
        "sender_doc_type": row.get("sender_doc_type") or "SA13-TID",
        "receiver_doc_type": row.get("receiver_doc_type") or "SA13-TID",
        "cost": decimal_to_float(row.get("cost")) if row.get("cost") is not None else 0.0,
        "departureDate": to_utc(row.get("departure_date")),
        "arrivalDate": to_utc(row.get("arrival_date")),
        "createdAt": to_utc(row.get("time_created")),
        "updatedAt": to_utc(row.get("time_modified")),
    }
