"""Durable tenant-local aliases for Tenares customer identities."""
from bson import ObjectId

from pg2mongo import collections as cols

MAPPINGS = "legacy_customer_id_mappings"
SOURCE_SYSTEM = "tenares"


def resolve_customer_ids(db, ids, *, company_id=None, session=None, on_progress=None):
    ids = set(ids)
    found = {}
    ordered = sorted(ids)
    for offset in range(0, len(ordered), 500):
        chunk = ordered[offset:offset + 500]
        aliases = {}
        for alias in db[MAPPINGS].find({"_id": {"$in": chunk}}, session=session):
            if alias.get("sourceSystem") != SOURCE_SYSTEM or (
                company_id is not None and alias.get("companyId") != company_id
            ):
                raise ValueError(f"Customer mapping outside configured tenant: {alias['_id']}")
            aliases[alias["_id"]] = alias
        canonical_ids = set(chunk) | {a["canonicalLegacyCustomerId"] for a in aliases.values()}
        canonical = {}
        for item in db[cols.CUSTOMERS].find(
            {"legacyCustomerId": {"$in": list(canonical_ids)}},
            {"_id": 1, "legacyCustomerId": 1}, session=session,
        ):
            key = item["legacyCustomerId"]
            if not isinstance(item["_id"], ObjectId) or key in canonical:
                raise ValueError(f"Invalid or ambiguous canonical customer: {key}")
            canonical[key] = item["_id"]
        for legacy in chunk:
            alias = aliases.get(legacy)
            if alias:
                target = canonical.get(alias["canonicalLegacyCustomerId"])
                if target is None or target != alias.get("emsysCustomerId") or (
                    legacy in canonical and canonical[legacy] != target
                ):
                    raise ValueError(f"Invalid canonical mapping for legacy customer {legacy}")
            else:
                target = canonical.get(legacy)
            if target is not None:
                found[legacy] = target
        if on_progress:
            on_progress(len(chunk))
    missing = ids - found.keys()
    if missing:
        raise ValueError(f"Import customers first; unresolved customer IDs: {sorted(missing)}")
    return found
