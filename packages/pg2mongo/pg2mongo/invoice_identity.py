"""Tenant-scoped historic invoice, detail and printed-label ownership."""
from __future__ import annotations

from copy import deepcopy
import re

from bson import ObjectId
from pymongo import ReturnDocument

from pg2mongo import collections as cols
from pg2mongo.contract import validate_record
from pg2mongo.references import validate_reference_batch
from pg2mongo.replay import require_same_fields, require_same_money


def review_invoice_finances(current, header):
    require_same_money(current, header, ("cost", "payment", "discount", "balance", "surcharge"), "Invoice")
    require_same_fields(current, header, ("registration", "isVoid", "isArchive", "paidStatus"), "Invoice")
    for field in ("sender", "receiver", "branch"):
        if (current.get(field) or {}).get("_id") != (header.get(field) or {}).get("_id"):
            raise ValueError(f"Invoice {field} ownership differs from frozen source; reconcile before replay")


def printed_key(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Printed identifier is missing")
    return value.strip().casefold()


def number_pattern(value):
    return re.compile(r"^\s*" + re.escape(value.strip()) + r"\s*$", re.IGNORECASE)


def existing_invoice(db, legacy_id, number, *, session=None):
    matches = list(db[cols.INVOICES].find(
        {"$or": [{"legacyInvoiceId": legacy_id}, {"oldID": legacy_id},
                 {"number": number_pattern(number)}]},
        {key: 1 for key in ("_id", "legacyInvoiceId", "oldID", "number", "invoiceDetails", "receivedBy",
                            "supervisor", "dailyRoute", "dailyRouteId", "receiverSignatures", "receiverSignature",
                            "cost", "payment", "discount", "balance", "surcharge", "registration", "isVoid",
                            "isArchive", "paidStatus", "sender", "receiver", "branch")},
        session=session,
    ))
    if len(matches) > 1:
        raise ValueError(f"Conflicting invoice identities for {legacy_id}/{number}")
    if not matches:
        return None
    found = matches[0]
    stored = found.get("legacyInvoiceId") or found.get("oldID")
    if stored != legacy_id or found.get("number") != number or not isinstance(found["_id"], ObjectId):
        raise ValueError(f"Invoice number {number} belongs to a different or native/reserved invoice")
    if found.get("oldID") not in (None, legacy_id):
        raise ValueError(f"Conflicting obsolete invoice identity: {legacy_id}")
    if found.get("dailyRoute") or found.get("dailyRouteId") or found.get("receiverSignature") or found.get("receiverSignatures"):
        raise ValueError(f"Invoice {number} contains day-forward logistics or signature history")
    received = found.get("receivedBy") or {}
    if received and (received.get("type") != "employee" or not received.get("employee")
                     or received["employee"].get("_id") != (found.get("supervisor") or {}).get("_id")):
        raise ValueError(f"Invoice {number} contains a separate receivedBy assignment; reconcile first")
    return found


class SnapshotDirectory:
    def __init__(self, db):
        self.data = {}
        self.status_translations = set()
        for collection in (cols.CONTAINERS, cols.BARCODE_STATUSES, cols.DELIVERIES,
                           cols.BRANCHES, cols.USERS, cols.EMPLOYEES):
            self.data[collection] = list(db[collection].find({}, {"_id": 1, "name": 1, "code": 1,
                                                                  "designation": 1, "container._id": 1}))
        self.ids = {key: {row["_id"]: row for row in rows} for key, rows in self.data.items()}
        self.names = {}
        for key, rows in self.data.items():
            self.names[key] = {}
            for row in rows:
                name = str(row.get("name") or row.get("designation") or "").strip().casefold()
                if name:
                    self.names[key].setdefault(name, []).append(row)

    def resolve(self, collection, reference, *, name_first=False):
        reference = reference or {}
        key, name = reference.get("_id"), str(reference.get("name") or "").strip()
        direct = self.ids[collection].get(key) if key else None
        named = self.names[collection].get(name.casefold(), []) if name else []
        if name_first and name:
            if len(named) != 1:
                raise ValueError(f"Unmapped or ambiguous {collection} name {name!r}")
            selected = named[0]
        else:
            if key and not direct:
                raise ValueError(f"Unmapped {collection} ID {key}")
            if name and (len(named) != 1 or (direct and named[0]["_id"] != direct["_id"])):
                raise ValueError(f"Unmapped or conflicting {collection} designation {name!r}/{key}")
            selected = direct or (named[0] if named else None)
        if not selected:
            raise ValueError(f"Unresolved {collection} reference")
        actual_name = selected.get("name") or selected.get("designation")
        if not actual_name:
            raise ValueError(f"Missing canonical name in {collection} ID {selected['_id']}")
        return {"_id": int(selected["_id"]), "name": actual_name}

    def actor(self, collection, key):
        return self.resolve(collection, {"_id": key})

    def header(self, doc):
        branch = self.actor(cols.BRANCHES, doc["branch"].get("_id"))
        stored = self.ids[cols.BRANCHES][branch["_id"]]
        source_code = doc["branch"].get("code")
        if stored.get("code"):
            if source_code and source_code.strip().casefold() != stored["code"].strip().casefold():
                raise ValueError("Source branch code conflicts with tenant branch ID")
            branch["code"] = stored["code"]
        doc["branch"] = branch
        if doc.get("container"):
            doc["container"] = self.resolve(cols.CONTAINERS, doc["container"])
        for field, collection in (("createdBy", cols.USERS), ("supervisor", cols.EMPLOYEES)):
            if doc.get(field):
                doc[field] = self.actor(collection, doc[field]["_id"])

    def pieces(self, details, header):
        for detail in details:
            for piece in detail["barcodes"]:
                if piece.get("container"):
                    piece["container"] = self.resolve(cols.CONTAINERS, piece["container"])
                elif header.get("container"):
                    piece["container"] = dict(header["container"])
                else:
                    raise ValueError(f"Barcode {piece['number']} has no container evidence")
                source_status = piece.get("status") or {}
                piece["status"] = self.resolve(cols.BARCODE_STATUSES, source_status, name_first=True)
                if source_status.get("_id") != piece["status"]["_id"]:
                    self.status_translations.add((source_status.get("_id"), source_status.get("name"),
                                                  piece["status"]["_id"], piece["status"]["name"]))
                if piece.get("delivery"):
                    delivery = self.resolve(cols.DELIVERIES, piece["delivery"])
                    target = self.ids[cols.DELIVERIES][delivery["_id"]]
                    target_container = (target.get("container") or {}).get("_id")
                    if target_container and target_container != piece["container"]["_id"]:
                        raise ValueError(f"Barcode {piece['number']} delivery belongs to another container")
                    piece["delivery"] = delivery


def bind_details(db, invoice_id, number, details, *, session=None):
    """Review all owners and allocate stable object identities; perform no writes."""
    details = deepcopy(details)
    detail_coll, catalog = db[cols.INVOICE_DETAILS], db[cols.BARCODES]
    ownership = {"$or": [{"invoice._id": invoice_id}, {"invoice.id": invoice_id}]}
    prior_details = {}
    for item in detail_coll.find(ownership, session=session):
        legacy = item.get("legacyDetailId") or item.get("oldID")
        if not legacy or legacy in prior_details or not isinstance(item["_id"], ObjectId):
            raise ValueError("Existing invoice has unidentified or duplicate detail ownership")
        prior_details[legacy] = item
    source_ids = {detail["legacyDetailId"] for detail in details}
    if set(prior_details) - source_ids:
        raise ValueError("Existing invoice contains details outside the frozen source; no destructive cleanup")
    for item in detail_coll.find({"$or": [{"legacyDetailId": {"$in": list(source_ids)}},
                                        {"oldID": {"$in": list(source_ids)}}]},
                                 {"_id": 1, "invoice": 1}, session=session):
        owner = item.get("invoice") or {}
        if (owner.get("_id") or owner.get("id")) != invoice_id:
            raise ValueError("Legacy detail ID belongs to another invoice")
    numbers = [b["number"] for d in details for b in d["barcodes"]]
    keys = {printed_key(n) for n in numbers}
    if len(keys) != len(numbers):
        raise ValueError("Duplicate printed barcode in invoice")
    # Check catalog and embedded copies, including other owners and old importer rows.
    prior_catalog = {}
    catalog_filter = {"$or": [{"invoice._id": invoice_id}, {"number": {"$in": [number_pattern(n) for n in numbers]}}]}
    for item in catalog.find(catalog_filter, session=session):
        key = printed_key(item.get("number"))
        if (item.get("invoice") or {}).get("_id") != invoice_id or key in prior_catalog or key not in keys:
            raise ValueError(f"Barcode {item.get('number')} has conflicting catalog ownership or is outside the source")
        prior_catalog[key] = item
    if numbers:
        for item in detail_coll.find({"barcodes.number": {"$in": [number_pattern(n) for n in numbers]}},
                                     {"invoice": 1}, session=session):
            owner = item.get("invoice") or {}
            if (owner.get("_id") or owner.get("id")) != invoice_id:
                raise ValueError("Printed barcode already belongs to another invoice detail")
    refs, pieces = [], []
    for detail in details:
        legacy = detail["legacyDetailId"]
        previous = prior_details.get(legacy) or {}
        if previous:
            require_same_money(previous, detail, ("price", "total"), f"Detail {legacy}")
            require_same_fields(previous, detail, ("quantity", "labels"), f"Detail {legacy}")
        detail["_id"] = previous.get("_id") or detail.get("_id") or ObjectId()
        detail["invoice"] = {"_id": invoice_id, "number": number}
        old_pieces = {}
        for piece in previous.get("barcodes", []):
            key = printed_key(piece.get("number"))
            if key in old_pieces:
                raise ValueError("Existing detail has duplicate printed pieces")
            old_pieces[key] = piece
        incoming = {printed_key(p["number"]) for p in detail["barcodes"]}
        if old_pieces.keys() - incoming:
            raise ValueError("Existing detail contains labels outside the frozen source")
        for piece in detail["barcodes"]:
            key = printed_key(piece["number"])
            old, cat = old_pieces.get(key, {}), prior_catalog.get(key, {})
            for stored in (old, cat):
                if stored:
                    require_same_fields(stored, piece, ("status", "container", "delivery"),
                                        f"Barcode {piece['number']}")
            if old and (old.get("_id") != piece["_id"] or old.get("number") != piece["number"]):
                raise ValueError(f"Conflicting source provenance for barcode {piece['number']}")
            if cat and (not isinstance(cat["_id"], int) or isinstance(cat["_id"], bool)
                        or not 0 < cat["_id"] <= 2**32 - 1):
                raise ValueError("Invalid existing barcode catalog ID")
            if cat and cat.get("number") != piece["number"]:
                raise ValueError(f"Printed barcode spelling changed: {piece['number']}")
            ids = {p.get("barcodeId") for p in (old, cat) if isinstance(p.get("barcodeId"), ObjectId)}
            if len(ids) > 1:
                raise ValueError(f"BarcodeId mismatch for {piece['number']}")
            piece["barcodeId"] = next(iter(ids), piece.get("barcodeId") or ObjectId())
            for field in ("createdAt", "updatedAt", "scanDate"):
                if field not in piece and field in old:
                    piece[field] = old[field]
            if old.get("route") or cat.get("route") or old.get("tripNumber") or cat.get("tripNumber"):
                raise ValueError(f"Barcode {piece['number']} has day-forward logistics activity")
            piece["invoice"] = {"_id": invoice_id, "number": number}
            piece["invoiceNumber"] = number
            piece["description"] = detail["description"]
            validate_record("barcode", piece)
            pieces.append((piece, cat.get("_id")))
        for field in ("createdAt", "updatedAt"):
            if field not in detail and field in previous:
                detail[field] = previous[field]
        validate_record("detail", detail)
        refs.append({"_id": detail["_id"]})
    piece_ids = [p["barcodeId"] for p, _ in pieces]
    if len(set(piece_ids)) != len(piece_ids):
        raise ValueError("Duplicate stable barcodeId within invoice")
    for item in catalog.find({"barcodeId": {"$in": piece_ids}}, {"invoice": 1, "number": 1}, session=session):
        if (item.get("invoice") or {}).get("_id") != invoice_id or printed_key(item.get("number")) not in keys:
            raise ValueError("Stable barcodeId belongs to a different printed piece or invoice")
    validate_reference_batch(db, "barcode", [p for p, _ in pieces], session=session)
    return details, pieces, refs


def reserve_barcode_ids(db, count, *, session):
    """Reserve one block inside the parent invoice transaction; replay reserves none."""
    if not count:
        return 0
    catalog = db[cols.BARCODES]
    highest = catalog.find_one({"_id": {"$type": "number"}}, sort=[("_id", -1)],
                               projection={"_id": 1}, session=session)
    next_id = int(highest["_id"]) if highest else 0
    counters = db[cols.COUNTERS]
    counters.update_one({"_id": "barcodes_id"}, {"$max": {"sequenceValue": next_id}},
                        upsert=True, session=session)
    counter = counters.find_one_and_update({"_id": "barcodes_id"},
        {"$inc": {"sequenceValue": count}}, return_document=ReturnDocument.AFTER, session=session)
    ceiling = counter["sequenceValue"]
    if not isinstance(ceiling, int) or isinstance(ceiling, bool) or ceiling > 2**32 - 1:
        raise ValueError("Catalog barcode numeric IDs exhausted or counter invalid")
    return ceiling - count


def write_details(db, invoice_id, number, details, *, session):
    details, pieces, refs = bind_details(db, invoice_id, number, details, session=session)
    detail_coll, catalog = db[cols.INVOICE_DETAILS], db[cols.BARCODES]
    missing = sum(catalog_id is None for _, catalog_id in pieces)
    next_id = reserve_barcode_ids(db, missing, session=session)
    mappings = []
    for piece, catalog_id in pieces:
        if catalog_id is None:
            next_id += 1
            if next_id > 2**32 - 1:
                raise ValueError("Catalog barcode numeric IDs exhausted")
            catalog_id = next_id
        catalog_doc = {**piece, "_id": catalog_id}
        validate_record("barcode", catalog_doc)
        # Preserve the catalog's own row ID, not the legacy embedded numeric ID.
        catalog.update_one({"_id": catalog_id, "invoice._id": invoice_id},
                           {"$set": {key: value for key, value in catalog_doc.items() if key != "_id"}},
                           upsert=True, session=session)
        mappings.append({"sourceBarcodeId": piece["_id"], "number": piece["number"],
                         "barcodeId": str(piece["barcodeId"]), "catalogId": catalog_id})
    for detail in details:
        detail_coll.update_one({"_id": detail["_id"]},
                               {"$set": {k: v for k, v in detail.items() if k != "_id"},
                                "$unset": {"oldID": ""}}, upsert=True, session=session)
    db[cols.INVOICES].update_one({"_id": invoice_id}, {"$set": {"invoiceDetails": refs}}, session=session)
    saved_refs = db[cols.INVOICES].find_one({"_id": invoice_id}, {"invoiceDetails": 1}, session=session)
    if (saved_refs or {}).get("invoiceDetails") != refs:
        raise ValueError("Invoice detail link readback failed")
    # Verify the actual stored piece IDs and shared catalog identities.
    for detail in details:
        saved = detail_coll.find_one({"_id": detail["_id"]}, session=session)
        if not saved or saved.get("legacyDetailId") != detail["legacyDetailId"] or [
            (p["_id"], p["number"], p["barcodeId"]) for p in saved.get("barcodes", [])
        ] != [(p["_id"], p["number"], p["barcodeId"]) for p in detail["barcodes"]]:
            raise ValueError("Detail/embedded piece readback failed")
    if mappings:
        catalog_rows = {row["_id"]: row for row in catalog.find(
            {"_id": {"$in": [m["catalogId"] for m in mappings]}},
            {"number": 1, "barcodeId": 1, "invoice": 1}, session=session)}
        for mapping in mappings:
            row = catalog_rows.get(mapping["catalogId"], {})
            if row.get("number") != mapping["number"] or str(row.get("barcodeId")) != mapping["barcodeId"] or (
                row.get("invoice") or {}).get("_id") != invoice_id:
                raise ValueError("Barcode catalog readback failed")
    return {"details": [{"legacyDetailId": d["legacyDetailId"], "detailId": str(d["_id"])} for d in details],
            "barcodes": mappings}
