from __future__ import annotations

from typing import Any

def customer_match_filter(doc: dict[str, Any]) -> dict[str, Any]:
    """Canonical lookup only; use customer_mapping for merged legacy aliases."""
    return {"legacyCustomerId": doc["legacyCustomerId"]}


def pickup_match_filter(doc: dict[str, Any]) -> dict[str, Any]:
    """Mongo filter to find a pickup without storing Postgres ``oldID``."""
    sender = doc.get("sender") or {}
    address = sender.get("address") or {}
    address1 = address.get("address1") or ""
    if not address1:
        for entry in sender.get("addresses") or []:
            if entry.get("isPrimary"):
                address1 = entry.get("address1") or ""
                break
        if not address1:
            addresses = sender.get("addresses") or []
            if addresses:
                address1 = addresses[0].get("address1") or ""

    filt: dict[str, Any] = {
        "date": doc.get("date"),
        "sender.name": sender.get("name") or "",
    }
    if address1:
        filt["sender.address.address1"] = address1
    return filt


def invoice_match_filter(doc: dict[str, Any]) -> dict[str, Any]:
    """Mongo filter to find an invoice by business number."""
    return {"number": doc.get("number") or ""}
