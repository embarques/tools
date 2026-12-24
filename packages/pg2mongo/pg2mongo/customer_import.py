"""Plan the complete customer extract before writing any customer or alias."""
from __future__ import annotations

from collections import defaultdict
import json
from pathlib import Path

from bson import ObjectId

from pg2mongo import collections as cols
from pg2mongo.builders.customer_build import (
    account_balance, build_customer_doc, customer_type, legacy_id, source_phones,
)
from pg2mongo.customer_mapping import MAPPINGS, SOURCE_SYSTEM, resolve_customer_ids
from pg2mongo.employee_import import write_report
from pg2mongo.contract import validate_record
from pg2mongo.phones import normalize_phone_number

PLACEHOLDERS = {"", "unknown", "n/a", "na", "none", "null", "sin nombre", "no name", "?", "-"}


def read_customer_extract(path):
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or payload.get("success") is not True:
        raise ValueError("Expected successful Tenares customers/list JSON response")
    rows = payload.get("data")
    if not isinstance(rows, list) or not rows or any(not isinstance(row, dict) for row in rows):
        raise ValueError("Customer extract must contain a nonempty data array")
    if type(payload.get("totalCount")) is not int or payload["totalCount"] != len(rows):
        raise ValueError("Customer extract is incomplete: totalCount must equal data length")
    return rows


def contact_keys(name, phones):
    name = str(name or "").strip().casefold()
    if name not in PLACEHOLDERS:
        return [(name, number) for phone in phones if (number := normalize_phone_number(phone))]
    return []


def customer_groups(rows):
    """Connected components of same-name, shared-phone matches across both slots."""
    parents = {key: key for key in rows}

    def root(key):
        while parents[key] != key:
            parents[key] = parents[parents[key]]
            key = parents[key]
        return key

    owners = {}
    for key, row in rows.items():
        for contact in contact_keys(row.get("name"), source_phones(row)):
            prior = owners.setdefault(contact, key)
            a, b = root(key), root(prior)
            if a != b:
                parents[max(a, b)] = min(a, b)
    groups = defaultdict(list)
    for key in sorted(rows):
        groups[root(key)].append(rows[key])
    return list(groups.values())


def audit_users(db, rows, report):
    requested = set()
    for row in rows:
        for field in ("created_by_id", "user_modified_id"):
            value = row.get(field)
            if value is not None:
                if type(value) is int and 0 < value <= 65535:
                    requested.add(value)
                else:
                    report["unresolvedUsers"].append({"legacyCustomerId": row["id"], "field": field, "legacyUserId": value})
    users = {}
    ordered = sorted(requested)
    for start in range(0, len(ordered), 500):
        for user in db[cols.USERS].find({"_id": {"$in": ordered[start:start + 500]}}, {"_id": 1, "name": 1}):
            if isinstance(user.get("name"), str) and user["name"].strip():
                users[user["_id"]] = {"_id": user["_id"], "name": user["name"]}
    for row in rows:
        for field in ("created_by_id", "user_modified_id"):
            value = row.get(field)
            if type(value) is int and 0 < value <= 65535 and value not in users:
                report["unresolvedUsers"].append({"legacyCustomerId": row["id"], "field": field, "legacyUserId": value})
    return users


def plan_customers(db, company_id, source, report):
    rows = {}
    errors = report["errors"]
    for row in source:
        try:
            key = legacy_id(row.get("id"))
            if key in rows:
                raise ValueError("Repeated source ID")
            rows[key] = row
        except ValueError as exc:
            errors.append({"legacyCustomerId": row.get("id"), "reason": str(exc)})
            continue
        if str(row.get("name") or "").strip().casefold() in PLACEHOLDERS:
            report["placeholderNames"].append(key)
        if type(row.get("active")) is not bool:
            errors.append({"legacyCustomerId": key, "reason": "active must be boolean"})
        try:
            customer_type(row)
        except ValueError:
            report["unmappedCustomerTypes"].append({"legacyCustomerId": key, "c_type": row.get("c_type")})
        try:
            account_balance(row)
        except ValueError as exc:
            errors.append({"legacyCustomerId": key, "reason": str(exc)})

    users = audit_users(db, rows.values(), report)
    targets, direct, contacts = {}, defaultdict(set), defaultdict(set)
    for target in db[cols.CUSTOMERS].find({}, {"_id": 1, "legacyCustomerId": 1, "customerType": 1,
                                              "name": 1, "phones": 1, "addresses": 1}):
        target_id = target["_id"]
        targets[target_id] = target
        if target.get("legacyCustomerId"):
            direct[target["legacyCustomerId"]].add(target_id)
        for contact in contact_keys(target.get("name"), [p.get("number") for p in target.get("phones", [])]):
            contacts[contact].add(target_id)

    mappings = {}
    for alias in db[MAPPINGS].find({}):
        if alias.get("sourceSystem") != SOURCE_SYSTEM or alias.get("companyId") != company_id:
            errors.append({"reason": "Customer mapping belongs to another source or tenant", "legacyCustomerId": alias["_id"]})
            continue
        mappings[alias["_id"]] = alias

    plan, claimed = [], {}
    invalid_types = {entry["legacyCustomerId"] for entry in report["unmappedCustomerTypes"]}
    for group in customer_groups(rows):
        ids = [row["id"] for row in group]
        group_ids = set(ids)
        canonical = ids[0]
        entry = {"legacyCustomerIds": ids, "canonicalLegacyCustomerId": canonical}
        if len(group) > 1:
            report["duplicateGroups"].append(entry)
        # Report source conflicts even when another reconciliation issue exists.
        if not group_ids & invalid_types:
            try:
                types = {customer_type(row) for row in group}
                balances = {account_balance(row) for row in group}
                if len(types) > 1 or len(balances) > 1:
                    report["mergeConflicts"].append({**entry, "values": [
                        {"legacyCustomerId": row["id"], "customerType": customer_type(row),
                         "accountBalance": str(account_balance(row))} for row in group]})
                    continue
            except ValueError:
                continue
        group_targets = set()
        contact_targets = set()
        for row in group:
            key = row["id"]
            group_targets.update(direct[key])
            alias = mappings.get(key)
            if alias:
                group_targets.add(alias.get("emsysCustomerId"))
                target = targets.get(alias.get("emsysCustomerId"))
                if not target or target.get("legacyCustomerId") != alias.get("canonicalLegacyCustomerId"):
                    errors.append({**entry, "reason": f"Stale or invalid mapping for {key}"})
            for contact in contact_keys(row.get("name"), source_phones(row)):
                contact_targets.update(contacts[contact])
        if len(group_targets) > 1 or contact_targets - group_targets:
            errors.append({**entry, "reason": "Multiple existing customers or unmapped matching customer; reconcile manually",
                           "targetIds": sorted(map(str, group_targets | contact_targets))})
            continue
        existing = targets.get(next(iter(group_targets))) if group_targets else None
        if group_targets and (existing is None or not isinstance(existing["_id"], ObjectId)
                              or existing.get("legacyCustomerId") not in group_ids):
            errors.append({**entry, "reason": "Existing canonical identity is missing or outside the source group"})
            continue
        if existing:
            canonical = existing["legacyCustomerId"]
            entry["canonicalLegacyCustomerId"] = canonical
            target_id = existing["_id"]
            if target_id in claimed:
                errors.append({**entry, "reason": "Existing merged customer now belongs to separate source groups"})
                continue
            claimed[target_id] = canonical
            entry["emsysCustomerId"] = str(target_id)
        if group_ids & invalid_types:
            continue
        try:
            if existing and existing.get("customerType") != next(iter(types)):
                report["mergeConflicts"].append({**entry, "reason": "Existing customerType is immutable",
                                                  "existingCustomerType": existing.get("customerType")})
                continue
            doc = build_customer_doc(rows[canonical], users, members=group, existing=existing)
            validate_record("customer", doc)
        except (ValueError, TypeError, KeyError) as exc:
            errors.append({**entry, "reason": str(exc)})
            continue
        plan.append((entry, doc, existing))
    return plan


def apply_group(db, company_id, entry, doc, existing, session):
    customers = db[cols.CUSTOMERS]
    aliases = db[MAPPINGS]
    canonical = entry["canonicalLegacyCustomerId"]
    target = existing["_id"] if existing else ObjectId()
    if existing:
        fields = {key: value for key, value in doc.items() if key != "receivers"}
        # Keep existing portal metadata; remove obsolete import-only fields.
        result = customers.update_one(
            {"_id": target, "legacyCustomerId": canonical, "customerType": doc["customerType"]},
            {"$set": fields, "$unset": {field: "" for field in (
                "oldID", "phone1", "phone2", "createdByID", "address", "address1",
                "address2", "apt", "city", "state", "zipcode", "country",
            )}}, session=session,
        )
        if result.matched_count != 1:
            raise ValueError(f"Customer changed since review: {canonical}")
    else:
        if customers.find_one({"legacyCustomerId": {"$in": entry["legacyCustomerIds"]}}, session=session):
            raise ValueError(f"Customer appeared since review: {canonical}")
        customers.insert_one({"_id": target, **doc}, session=session)
    for legacy in entry["legacyCustomerIds"]:
        mapping = {"_id": legacy, "companyId": company_id, "sourceSystem": SOURCE_SYSTEM,
                   "canonicalLegacyCustomerId": canonical, "emsysCustomerId": target}
        # Unique _id prevents concurrent or accidental reassignment.
        aliases.update_one(mapping, {"$setOnInsert": mapping}, upsert=True, session=session)
    return target


def import_customers(db, company_id, path, report_path, *, dry_run):
    source = read_customer_extract(path)
    report = {"companyId": company_id, "sourceCount": len(source), "dryRun": dry_run,
              "duplicateGroups": [], "mergeConflicts": [], "unresolvedUsers": [],
              "unmappedCustomerTypes": [], "placeholderNames": [], "errors": [], "committed": 0}
    plan = plan_customers(db, company_id, source, report)
    report["groups"] = [entry for entry, _, _ in plan]
    report["counts"] = {"wouldInsert": sum(existing is None for _, _, existing in plan),
                        "wouldUpdate": sum(existing is not None for _, _, existing in plan),
                        "duplicateGroups": len(report["duplicateGroups"]),
                        "mergeConflicts": len(report["mergeConflicts"]),
                        "unresolvedUsers": len(report["unresolvedUsers"]),
                        "unmappedCustomerTypes": len(report["unmappedCustomerTypes"]),
                        "placeholderNames": len(report["placeholderNames"]), "errors": len(report["errors"])}
    report["blocked"] = any(report[key] for key in (
        "mergeConflicts", "unmappedCustomerTypes", "placeholderNames", "errors"))
    write_report(report_path, report)
    if dry_run:
        return report
    if report["blocked"]:
        raise ValueError("Customer import blocked by review findings; address the report before applying")
    # Ensure mapping collection exists before transactions (including first import).
    from pymongo.errors import CollectionInvalid
    try:
        db.create_collection(MAPPINGS)
    except CollectionInvalid:
        pass
    try:
        with db.client.start_session() as session:
            for entry, doc, existing in plan:
                target = session.with_transaction(
                    lambda txn: apply_group(db, company_id, entry, doc, existing, txn))
                entry["emsysCustomerId"] = str(target)
                report["committed"] += 1
        expected = {legacy: ObjectId(entry["emsysCustomerId"])
                    for entry, _, _ in plan for legacy in entry["legacyCustomerIds"]}
        if resolve_customer_ids(db, expected, company_id=company_id) != expected:
            raise ValueError("Post-import customer mapping verification failed")
        report["verifiedAliases"] = len(expected)
    finally:
        write_report(report_path, report)
    return report
