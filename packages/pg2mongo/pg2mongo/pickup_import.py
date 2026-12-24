"""Read-only review and stable, transactional Tenares appointment upserts."""
from __future__ import annotations

from pg2mongo.transfer.progress import progress_items

from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from pg2mongo import collections as cols
from pg2mongo.builders.pickup_build import (
    audit_timestamp, build_pickup_doc, completed_value, numeric_id, party_id, pickup_date,
)
from pg2mongo.contract import validate_record
from pg2mongo.customer_mapping import resolve_customer_ids
from pg2mongo.employee_import import write_report
from pg2mongo.references import validate_reference_batch

BRANCH_CODES = {1: "NY", 2: "RD"}
LEGACY_KEY = "legacyPickupId"
LEGACY_INDEX = "unique_legacy_pickup_id"
LEGACY_PARTIAL = {LEGACY_KEY: {"$gt": 0}}


def read_pickup_extract(path):
    raw = Path(path).read_bytes()
    payload = json.loads(raw)
    if not isinstance(payload, dict) or payload.get("success") is not True:
        raise ValueError("Expected successful Tenares pickup/sql/list_paginated response")
    rows = payload.get("data")
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ValueError("Expected pickup extract data array")
    if type(payload.get("totalCount")) is not int or payload["totalCount"] != len(rows):
        raise ValueError("Pickup extract is incomplete: totalCount must equal data length")
    return rows, sha256(raw).hexdigest()


def branch_snapshot(row, branches):
    key = numeric_id(row.get("branch_id"), "branch_id", maximum=65535)
    target = branches.get(key)
    expected = BRANCH_CODES.get(key)
    source_code = str(row.get("branch_code") or "").strip()
    if not expected or not target or str(target.get("code") or "").strip().upper() != expected:
        raise ValueError(f"Tenares branch {key} does not match tenant NY/RD branch registry")
    if source_code and source_code.upper() != expected:
        raise ValueError(f"Source branch code {source_code!r} conflicts with branch {key}/{expected}")
    return {"_id": key, "code": source_code or target["code"],
            "name": str(row.get("branch_name") or target.get("name") or "").strip()}


def source_actor_id(row):
    for field in ("created_by_id", "created_by"):
        value = row.get(field)
        if value not in (None, "", 0, "0"):
            try:
                return numeric_id(value, field, maximum=65535), value
            except ValueError:
                return None, value
    return None, None


def resolve_actor(db, uid):
    if not uid:
        return None
    actors = list(db[cols.USERS].find({"uid": uid}, {"_id": 1, "name": 1}))
    if len(actors) != 1 or not actors[0].get("name"):
        raise ValueError("Configured pickup_actor_uid must identify exactly one tenant User")
    actor = actors[0]
    return {"_id": numeric_id(actor["_id"], "actor id", maximum=65535), "name": actor["name"]}


def lookup_existing(coll, legacy, *, session=None, candidates=None):
    matches = list(coll.find({LEGACY_KEY: legacy}, session=session)) if candidates is None else candidates.get(legacy, [])
    if len(matches) > 1:
        raise ValueError(f"Duplicate existing legacy pickup identity {legacy}")
    if not matches:
        return None
    item = matches[0]
    if item.get(LEGACY_KEY) != legacy:
        raise ValueError(f"Pickup {legacy} has only an obsolete oldID; reconcile canonical identity before import")
    if item.get("oldID") not in (None, legacy):
        raise ValueError(f"Pickup {legacy} has conflicting historical identity")
    numeric_id(int(item["_id"]) if isinstance(item["_id"], int) and not isinstance(item["_id"], bool)
               else item["_id"], "target pickup ID")
    return item


def unique_identity_index(coll):
    """Only positive bridge IDs are unique; native appointments have no legacy key."""
    for index in coll.list_indexes():
        if (list(index["key"].items()) == [(LEGACY_KEY, 1)] and index.get("unique")
            and index.get("partialFilterExpression") == LEGACY_PARTIAL):
            return
    coll.create_index([(LEGACY_KEY, 1)], name=LEGACY_INDEX, unique=True,
                      partialFilterExpression=LEGACY_PARTIAL)


def closed(existing):
    return bool(existing and (existing.get("completed") or existing.get("voidedAt")))


def allocate_pickup_id(db, session):
    coll = db[cols.PICKUPS]
    highest = coll.find_one({"_id": {"$type": "number"}}, sort=[("_id", -1)],
                            projection={"_id": 1}, session=session)
    counters = db[cols.COUNTERS]
    floor = int(highest["_id"]) if highest else 0
    counters.update_one({"_id": "pickup_id"}, {"$max": {"sequenceValue": floor}}, upsert=True, session=session)
    counter = counters.find_one_and_update({"_id": "pickup_id"},
        {"$inc": {"sequenceValue": 1}}, return_document=ReturnDocument.AFTER, session=session)
    return numeric_id(int(counter["sequenceValue"]), "allocated pickup ID")


def write_pickup(db, doc, row, *, session):
    coll = db[cols.PICKUPS]
    legacy = doc[LEGACY_KEY]
    current = lookup_existing(coll, legacy, session=session)
    if closed(current):
        return int(current["_id"]), "unchangedClosed"
    if current:
        fields = {key: value for key, value in doc.items()
                  if key not in ("createdAt", "createdBy", LEGACY_KEY)}
        # Preserve previously recorded audit timestamps if legacy time is unreliable.
        if not audit_timestamp(row.get("pickup_modified")) and current.get("updatedAt"):
            fields["updatedAt"] = current["updatedAt"]
        if not current.get("createdAt"):
            fields["createdAt"] = doc["createdAt"]
        if doc.get("createdBy") and not current.get("createdBy"):
            fields["createdBy"] = doc["createdBy"]
        # Source absence does not erase historical sector/driver snapshots on reruns.
        result = coll.update_one({"_id": current["_id"], LEGACY_KEY: legacy,
                                  "completed": {"$ne": True}, "voidedAt": None},
            {"$set": fields, "$unset": {"oldID": "", "user": "", "employee": "", "receiver": ""}},
            session=session)
        if result.matched_count != 1:
            raise ValueError(f"Pickup {legacy} changed during import")
        target_id, action = int(current["_id"]), "updated"
    else:
        target_id = allocate_pickup_id(db, session)
        coll.insert_one({"_id": target_id, **doc}, session=session)
        action = "inserted"
    readback = coll.find_one({"_id": target_id, LEGACY_KEY: legacy}, session=session)
    if not readback or readback.get("purpose") != doc["purpose"] or readback.get("comments") != doc["comments"] or (
        (readback.get("sender") or {}).get("_id") != doc["sender"]["_id"]
        or (readback.get("sender") or {}).get("address") != doc["sender"].get("address")
    ):
        raise ValueError(f"Pickup {legacy} failed purpose/comment/customer/address readback")
    return target_id, action


def import_pickups(db, company_id, path, report_path, *, dry_run, include_completed,
                   start_date=None, end_date=None, limit=0, actor_uid=""):
    rows, checksum = read_pickup_extract(path)
    now = datetime.now(timezone.utc)
    if start_date and end_date and start_date > end_date:
        raise ValueError("Pickup start date must not follow end date")
    report = {"companyId": company_id, "dryRun": dry_run, "sourceChecksumSHA256": checksum,
              "scope": {"source": "/api/pickup/sql/list_paginated/", "includeCompleted": include_completed,
                        "dateField": "pickup_date", "from": str(start_date) if start_date else None,
                        "to": str(end_date) if end_date else None, "limit": limit},
              "counts": {"source": len(rows), "sourceOpen": 0, "sourceCompleted": 0,
                         "outsideScope": 0, "limited": 0, "skippedInvalidDates": 0,
                         "plannedInsert": 0, "plannedUpdate": 0, "alreadyClosed": 0,
                         "inserted": 0, "updated": 0, "unchangedClosed": 0},
              "errors": [], "missingCustomers": [], "skippedDates": [], "unresolvedUsers": [],
              "fallbackTimestamps": [], "rows": []}
    counts = report["counts"]
    plan, scoped, ids = [], [], set()
    branches = {item["_id"]: item for item in db[cols.BRANCHES].find({}, {"name": 1, "code": 1})}
    fallback_actor = resolve_actor(db, actor_uid)
    # Check all source identities and dates, before resolving any target.
    for row in progress_items(rows, label="Pickups source validation"):
        try:
            legacy = numeric_id(row.get("id"), "pickup id")
            if legacy in ids:
                raise ValueError(f"Duplicate source pickup ID {legacy}")
            ids.add(legacy)
            completed = completed_value(row.get("completed"))
            counts["sourceCompleted" if completed else "sourceOpen"] += 1
            if completed and not include_completed:
                counts["outsideScope"] += 1
                continue
            try:
                day = pickup_date(row.get("pickup_date")).date()
            except ValueError:
                counts["skippedInvalidDates"] += 1
                report["skippedDates"].append({"legacyPickupId": legacy, "pickupDate": row.get("pickup_date")})
                continue
            if (start_date and day < start_date) or (end_date and day > end_date):
                counts["outsideScope"] += 1
                continue
            if limit and len(scoped) >= limit:
                counts["limited"] += 1
                continue
            scoped.append((legacy, row))
        except (ValueError, TypeError) as exc:
            report["errors"].append({"legacyPickupId": row.get("id"), "reason": str(exc)})

    counts["scopedOpen"] = sum(not completed_value(row["completed"]) for _, row in scoped)
    counts["scopedCompleted"] = len(scoped) - counts["scopedOpen"]
    # Checked in bounded batches so merged customer groups use their canonical ObjectIDs.
    requested = set()
    for legacy, row in progress_items(scoped, label="Pickups customer references"):
        try:
            sender = party_id(row, "sender")
            if not sender:
                raise ValueError("Missing sender_id")
            requested.add(sender)
            receiver = party_id(row, "receiver")
            if receiver:
                requested.add(receiver)
        except ValueError as exc:
            report["errors"].append({"legacyPickupId": legacy, "reason": str(exc)})
    customer_ids, customer_errors = {}, {}
    ordered = sorted(requested)
    for start in range(0, len(ordered), 500):
        chunk = ordered[start:start + 500]
        try:
            customer_ids.update(resolve_customer_ids(db, chunk, company_id=company_id))
        except ValueError:
            for source in chunk:
                try:
                    customer_ids.update(resolve_customer_ids(db, [source], company_id=company_id))
                except ValueError as exc:
                    customer_errors[source] = str(exc)
    customers = {}
    target_ids = list(set(customer_ids.values()))
    for start in range(0, len(target_ids), 500):
        customers.update({item["_id"]: item for item in db[cols.CUSTOMERS].find(
            {"_id": {"$in": target_ids[start:start + 500]}},
            {"name": 1, "customerType": 1, "phones": 1, "email": 1, "IDNumber": 1, "addresses": 1})})
    actor_ids = sorted({actor for _, row in scoped if (actor := source_actor_id(row)[0]) is not None})
    users = {}
    for start in range(0, len(actor_ids), 500):
        users.update({int(user["_id"]): {"_id": int(user["_id"]), "name": user["name"]}
                      for user in db[cols.USERS].find({"_id": {"$in": actor_ids[start:start + 500]}}, {"name": 1})
                      if user.get("name")})
    coll = db[cols.PICKUPS]
    # A pre-existing duplicate anywhere in the tenant would prevent the unique index.
    existing_ids, candidates = set(), {}
    # One projected tenant scan also catches obsolete oldID-only collisions
    # without forcing an unindexed OR query for every source row.
    for item in coll.find({"$or": [{LEGACY_KEY: {"$gt": 0}}, {"oldID": {"$gt": 0}}]},
                          {LEGACY_KEY: 1, "oldID": 1, "completed": 1, "voidedAt": 1}):
        value = item.get(LEGACY_KEY)
        if value:
            if value in existing_ids:
                report["errors"].append({"legacyPickupId": value, "reason": "Duplicate target legacyPickupId"})
            existing_ids.add(value)
        for key in {value, item.get("oldID")} - {None, 0}:
            candidates.setdefault(key, []).append(item)
    for legacy, row in progress_items(scoped, label="Pickups validation"):
        try:
            existing = lookup_existing(coll, legacy, candidates=candidates)
            if closed(existing):
                counts["alreadyClosed"] += 1
                report["rows"].append({"legacyPickupId": legacy, "pickupId": int(existing["_id"]),
                                       "action": "unchangedClosed"})
                continue
            sender_id, receiver_id = party_id(row, "sender"), party_id(row, "receiver")
            if not sender_id:
                raise ValueError("Missing sender_id")
            parties = [(role, source) for role, source in (("sender", sender_id), ("receiver", receiver_id)) if source]
            missing = False
            for role, source in parties:
                if source not in customer_ids or customer_ids[source] not in customers:
                    report["missingCustomers"].append({"legacyPickupId": legacy, "role": role,
                        "legacyCustomerId": source, "reason": customer_errors.get(source, "Customer missing")})
                    missing = True
            if missing:
                continue
            sender = customers[customer_ids[sender_id]]
            receiver = customers[customer_ids[receiver_id]] if receiver_id else None
            if sender.get("customerType") != 1 or (receiver and receiver.get("customerType") != 2):
                raise ValueError("Canonical customer type does not match sender/receiver role")
            user_id, source_actor = source_actor_id(row)
            actor = users.get(user_id) or fallback_actor
            if source_actor is not None and user_id not in users:
                report["unresolvedUsers"].append({"legacyPickupId": legacy, "createdBy": source_actor})
            fallback = [field for field in ("pickup_created", "pickup_modified") if not audit_timestamp(row.get(field))]
            if fallback:
                report["fallbackTimestamps"].append({"legacyPickupId": legacy, "fields": fallback})
            branch = branch_snapshot(row, branches)
            doc = build_pickup_doc(row, branch=branch, sender=sender, receiver=receiver, actor=actor, now=now)
            validate_record("pickup", doc)
            entry = {"legacyPickupId": legacy, "pickupId": int(existing["_id"]) if existing else None,
                     "action": "update" if existing else "insert", "completed": doc["completed"],
                     "senderId": str(doc["sender"]["_id"]),
                     "receiverId": str(doc["receivers"][0]["_id"]) if doc["receivers"] else None,
                     "sector": doc.get("sector"), "driver": doc.get("driver")}
            counts["plannedUpdate" if existing else "plannedInsert"] += 1
            report["rows"].append(entry)
            plan.append((entry, doc, row))
        except (ValueError, TypeError, KeyError) as exc:
            report["errors"].append({"legacyPickupId": legacy, "reason": str(exc)})
    report["blocked"] = bool(report["errors"] or report["missingCustomers"])
    report["counts"]["plannedOpen"] = sum(not doc["completed"] for _, doc, _ in plan)
    write_report(report_path, report)
    if dry_run:
        return report
    if report["blocked"]:
        raise ValueError("Pickup review contains unresolved identities or missing customers; reconcile before applying")
    try:
        unique_identity_index(coll)
        with db.client.start_session() as session:
            for entry, doc, row in progress_items(plan, label="Pickups import"):
                validate_reference_batch(db, "pickup", [doc])
                try:
                    target, action = session.with_transaction(lambda txn: write_pickup(db, doc, row, session=txn))
                except DuplicateKeyError:
                    # A concurrent worker may have inserted the canonical pickup;
                    # a fresh transaction re-reads the unique bridge key.
                    target, action = session.with_transaction(lambda txn: write_pickup(db, doc, row, session=txn))
                entry["pickupId"], entry["action"] = target, action
                counts[action] += 1
        counts["targetOpenApplied"] = sum(e.get("completed") is False and e["action"] in ("inserted", "updated")
                                          for e in report["rows"])
    finally:
        write_report(report_path, report)
    return report
