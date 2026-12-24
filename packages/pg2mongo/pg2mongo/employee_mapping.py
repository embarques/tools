"""Tenant-scoped employee identities owned exclusively by the EMSYS API importer."""
from __future__ import annotations

from bson import ObjectId

from pg2mongo import collections as cols

SOURCE_SYSTEM = "tenares"


def resolve_company(client, settings):
    company_id = settings.mongo.company_id.strip()
    if not ObjectId.is_valid(company_id) or not int(company_id, 16):
        raise ValueError("Set mongo.company_id to the target company's ObjectID")
    company_id = str(ObjectId(company_id))
    registry = settings.mongo.registry_db
    if settings.mongo.db in {registry, "admin", "local", "config"}:
        raise ValueError("Employee migration requires a tenant database, not a registry/system database")
    company = client[registry]["companies"].find_one({"_id": ObjectId(company_id)})
    if not company or company.get("dbName") != settings.mongo.db:
        raise ValueError("mongo.company_id does not resolve to the configured mongo.db")
    return company_id


def employee_mappings(db, company_id):
    """Read the durable mapping, rejecting ambiguous and invalid target identities."""
    found = {}
    targets = set()
    for item in db[cols.LEGACY_EMPLOYEE_MAPPINGS].find(
        {"_id.companyId": company_id, "_id.sourceSystem": SOURCE_SYSTEM}
    ):
        legacy_id = item["_id"]["legacyEmployeeId"]
        target_id = item.get("emsysEmployeeId")
        if (not isinstance(legacy_id, int) or isinstance(legacy_id, bool) or legacy_id <= 0
                or not isinstance(target_id, int) or isinstance(target_id, bool)
                or not 1 <= target_id <= 65535
                or legacy_id in found or target_id in targets):
            raise ValueError(f"Invalid or conflicting employee mapping for legacy ID {legacy_id}")
        found[legacy_id] = target_id
        targets.add(target_id)
    return found


def existing_employee_ids(db, ids):
    return {item["_id"] for item in db[cols.EMPLOYEES].find(
        {"_id": {"$in": list(ids)}}, {"_id": 1}
    )} if ids else set()


def map_employee_rows(db, company_id, rows, fields):
    """Replace only explicit source employee IDs; never fall back to numeric equality."""
    rows = list(rows)
    ids = set()
    for row in rows:
        for field in fields:
            value = row.get(field)
            if value is None or value == 0:
                continue
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise ValueError(f"Invalid legacy employee reference: {field}={value!r}")
            ids.add(value)
    if not ids:
        return [dict(row) for row in rows]
    mappings = employee_mappings(db, company_id)
    missing = ids - mappings.keys()
    if missing:
        raise ValueError(f"Import employees first; unresolved legacy employee IDs: {sorted(missing)}")
    targets = {mappings[legacy_id] for legacy_id in ids}
    missing_targets = targets - existing_employee_ids(db, targets)
    if missing_targets:
        raise ValueError(f"Employee mappings point to missing target IDs: {sorted(missing_targets)}")
    return [
        {**row, **{field: mappings[row[field]] for field in fields if row.get(field)}}
        for row in rows
    ]
