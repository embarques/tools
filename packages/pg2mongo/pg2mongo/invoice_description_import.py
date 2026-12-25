"""Tenares merchandise catalog migration through the EMSYS preserve-ID API."""
from __future__ import annotations

from pg2mongo.transfer.progress import progress_items

from collections import Counter
from difflib import SequenceMatcher
import hashlib
import math
from decimal import Decimal, InvalidOperation
import re

from pg2mongo.employee_import import read_extract, write_report
from pg2mongo.local_catalog import LocalCatalog
from pg2mongo.money import amount

EXCLUSIONS = {22: "RECHARGE surcharge/fee", 27: "RECARGO surcharge/fee"}
FEE_PATTERN = re.compile(r"\b(?:recharge|recargo|surcharge|fee|cargo adicional)\b", re.IGNORECASE)


class InvoiceDescriptionAPI(LocalCatalog):
    resource = "invoice-descriptions"

    def get(self, item_id):
        status, payload = self.request("GET", item_id)
        if status == 404:
            return None
        if status != 200:
            raise ValueError(f"GET invoice-description {item_id}: HTTP {status}")
        item = payload.get("data") if isinstance(payload, dict) else None
        if (not isinstance(item, dict) or item.get("id") != item_id
                or not isinstance(item.get("name"), str)):
            raise ValueError(f"Invalid EMSYS invoice-description response for ID {item_id}")
        price = item.get("price", 0)
        if type(price) not in (int, float) or not math.isfinite(price) or price < 0:
            raise ValueError(f"Invalid target price for ID {item_id}")
        return item


def source_item(row):
    item_id = row.get("id")
    name = row.get("description")
    price = row.get("price")
    if type(item_id) is not int or not 1 <= item_id <= 65535:
        raise ValueError("ID must be an integer from 1 to 65535")
    if not isinstance(name, str) or not name.strip():
        raise ValueError("Description must be nonempty after trimming")
    if price is None:
        price = 0
    if type(price) not in (int, float, str, Decimal):
        raise ValueError("Price must be a finite nonnegative number")
    try:
        decimal_price = Decimal(str(price))
        if not decimal_price.is_finite() or decimal_price < 0:
            raise ValueError("Price must be a finite nonnegative number")
    except InvalidOperation:
        raise ValueError("Price must be a finite nonnegative number") from None
    # Reuse the import boundary's established cent normalization.
    return {"id": item_id, "name": name.strip(), "price": amount(decimal_price)}


def similarity_groups(entries):
    """Report likely duplicates without treating names as identities."""
    # Catalogs normally have tens of entries; cap informational comparisons.
    entries = entries[:1000]
    groups = []
    for i, first in enumerate(entries):
        a = first["name"].casefold()
        similar = [first["id"]]
        for second in entries[i + 1:]:
            b = second["name"].casefold()
            if SequenceMatcher(None, a, b).ratio() >= 0.80:
                similar.append(second["id"])
        if len(similar) > 1:
            groups.append(similar)
    return groups


def plan_import(rows, api, additional_exclusions):
    exclusions = {**additional_exclusions, **EXCLUSIONS}
    if any(type(key) is not int or not 1 <= key <= 65535
           or not isinstance(reason, str) or not reason.strip()
           for key, reason in exclusions.items()):
        raise ValueError("Additional exclusions must be reviewed numeric IDs with nonempty reasons")

    ids = Counter(row.get("id") for row in rows if type(row.get("id")) is int)
    report = {"companyId": api.company_id, "sourceSystem": "tenares", "sourceCount": len(rows),
              "sourceTotalCount": len(rows), "pageCoverageVerified": True,
              "identityMode": "preserveId", "rows": [], "errors": []}
    merchandise = []
    for row in progress_items(sorted(rows, key=lambda row: row["id"] if type(row.get("id")) is int else 0), label="Invoice descriptions validation"):
        raw_id = row.get("id")
        entry = {"id": raw_id if type(raw_id) is int else repr(raw_id), "status": "invalid", "errors": []}
        report["rows"].append(entry)
        try:
            item = source_item(row)
            entry.update(item)
            item_id = item["id"]
            if ids[item_id] != 1:
                raise ValueError("Duplicate source ID")
            if item_id in exclusions:
                entry.update(status="excluded", reason=exclusions[item_id])
                continue
            if FEE_PATTERN.search(item["name"]):
                raise ValueError("Possible surcharge/fee: review and explicitly configure exclusion")
            merchandise.append(item)
            existing = api.get(item_id)
            if existing is None:
                entry["status"] = "wouldCreate"
            elif existing["name"].strip() != item["name"]:
                entry.update(status="collision", targetName=existing["name"])
                entry["errors"].append("Target ID belongs to a different trimmed name")
            else:
                entry["previousPrice"] = existing.get("price", 0)
                entry["status"] = "unchanged" if entry["previousPrice"] == item["price"] else "wouldUpdatePrice"
        except (ValueError, OverflowError) as exc:
            entry["errors"].append(str(exc))

    # Never delete or silently accept an excluded fee that already exists in EMSYS.
    for item_id in sorted(exclusions):
        try:
            if api.get(item_id) is not None:
                report["errors"].append(f"Excluded fee ID {item_id} already exists in target; reconcile manually")
        except ValueError as exc:
            report["errors"].append(str(exc))

    report["similarityGroups"] = similarity_groups(merchandise)
    report["similarityCoverage"] = min(len(merchandise), 1000)
    report["counts"] = dict(Counter(entry["status"] for entry in report["rows"]))
    report["wouldUpsertCount"] = sum(report["counts"].get(status, 0)
                                     for status in ("wouldCreate", "wouldUpdatePrice", "unchanged"))
    return report


def import_invoice_descriptions(api, input_path, report_path, *, dry_run, exclusions):
    content, rows = read_extract(input_path)
    report = plan_import(rows, api, exclusions)
    report["sourceSHA256"] = hashlib.sha256(content).hexdigest()
    report["mode"] = "preview" if dry_run else "apply"
    write_report(report_path, report)
    if report["errors"] or any(entry["errors"] for entry in report["rows"]):
        raise ValueError("Invoice-description preview requires reconciliation; see the report")
    if dry_run:
        return report

    for entry in progress_items(report["rows"], label="Invoice descriptions import"):
        if entry["status"] in {"excluded", "unchanged"}:
            continue
        payload = {key: entry[key] for key in ("id", "name", "price")}
        try:
            status, _ = api.request("POST", payload=payload)
            entry["httpStatus"] = status
            if status not in (200, 201):
                entry["status"] = "failed"
                raise ValueError(f"POST invoice-description {entry['id']}: HTTP {status}")
            entry["previewStatus"] = entry["status"]
            entry["status"] = "created" if status == 201 else (
                "updatedPrice" if entry["previewStatus"] == "wouldUpdatePrice" else "replayed"
            )
            # Persist the outcome even if the subsequent verification is interrupted.
            write_report(report_path, report)
            item = api.get(entry["id"])
            if (item is None or item["name"].strip() != entry["name"]
                    or item.get("price", 0) != entry["price"]):
                raise ValueError(f"Read-back mismatch for invoice-description {entry['id']}")
            entry["verified"] = True
        except (ValueError, OSError) as exc:
            entry["errors"].append(str(exc))
            report["counts"] = dict(Counter(row["status"] for row in report["rows"]))
            write_report(report_path, report)
            raise ValueError("Invoice-description import stopped; see the report and retry the same extract") from exc
        report["counts"] = dict(Counter(row["status"] for row in report["rows"]))
        write_report(report_path, report)
    return report
