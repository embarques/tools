"""Review all legacy containers and historical sequence evidence before upserts."""
from __future__ import annotations

from pg2mongo.transfer.progress import progress_items

from collections import defaultdict
import json
from pathlib import Path
import re

from pymongo import UpdateOne
from psycopg import sql

from pg2mongo import collections as cols
from pg2mongo.builders.container_build import (
    SEQUENCE_FIELDS, build_container_doc, sequence_value,
)
from pg2mongo.contract import validate_record
from pg2mongo.employee_import import write_report

# No time window or completed/void filters: old issued labels matter too.
BARCODE_USAGE_SQL = """
SELECT container_id, gen_num AS source_sequence, barcode AS number
FROM {barcode}
WHERE container_id = ANY(%s)
  AND ((barcode IS NOT NULL AND barcode <> '') OR gen_num IS NOT NULL)
"""
DELIVERY_USAGE_SQL = """
SELECT container_id, gen_num AS source_sequence, delivery_number AS number
FROM {delivery}
WHERE container_id = ANY(%s)
"""
OBSOLETE_FIELDS = (
    "designation", "designation_pre", "year", "booking", "booking_number", "company",
    "trans_company", "container_number", "seal_number", "departure_date", "arrival_date",
    "number",
)


def read_container_extract(path):
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or payload.get("success") is not True:
        raise ValueError("Expected successful Tenares containers/list/paginated JSON response")
    rows = payload.get("data")
    if not isinstance(rows, list) or not rows or any(not isinstance(row, dict) for row in rows):
        raise ValueError("Expected a nonempty container data array")
    if type(payload.get("totalCount")) is not int or payload["totalCount"] != len(rows):
        raise ValueError("Container extract is incomplete: totalCount must equal data length")
    return rows


def barcode_namespaces(documents, branch_prefixes):
    namespaces = defaultdict(set)
    for key, doc in documents.items():
        prefix, year = doc["name"].split("-")
        if prefix.isascii() and prefix.isdigit():
            for branch in branch_prefixes:
                namespaces[f"{branch}{int(prefix):03d}{year}"].add(key)
    return namespaces


def printed_sequence_owners(field, number, namespaces, namespace_lengths, delivery_names):
    number = str(number or "").strip()
    candidates = []
    if field == "barcodeSequence":
        for length in namespace_lengths:
            owners = namespaces.get(number[:length])
            suffix = number[length:]
            if owners and re.fullmatch(r"[0-9]{4,5}", suffix):
                try:
                    sequence = sequence_value(int(suffix))
                except ValueError:
                    continue
                candidates.extend((owner, sequence) for owner in owners)
    else:
        match = re.fullmatch(r"([0-9]+)-(.+)", number)
        if match and match[2].casefold() in delivery_names:
            try:
                candidates.append((delivery_names[match[2].casefold()], sequence_value(int(match[1]))))
            except ValueError:
                pass
    return candidates


def record_sequence_evidence(usage, row, field, namespaces, namespace_lengths, delivery_names):
    key = row["container_id"]
    stats = usage[key][field]
    stats["observedCount"] += 1
    candidates = printed_sequence_owners(field, row.get("number"), namespaces, namespace_lengths, delivery_names)
    stored = row.get("source_sequence")
    if stored is not None:
        try:
            stored = sequence_value(stored)
        except ValueError:
            stats["invalidSourceSequenceCount"] += 1
            return
        stats["sourceSequenceCount"] += 1
    elif not candidates:
        stats["unrecognizedCount"] += 1
        return
    # gen_num is the per-container source sequence, never the global barcode or
    # delivery row ID. Printed numbers also reserve their original namespaces
    # when records have moved since printing, so neither counter can reuse them.
    observed = [value for _, value in candidates]
    if stored is not None:
        observed.append(stored)
    stats["observedMax"] = max(stats["observedMax"], *observed)
    if not any(owner == key and (stored is None or value == stored) for owner, value in candidates):
        stats["historicalFormatCount"] += 1
    for owner, value in set(candidates):
        if owner != key:
            original = usage[owner][field]
            original["observedMax"] = max(original["observedMax"], value)
            original["namespaceReservedCount"] += 1


def scan_usage(pg, documents, *, source_schema="public"):
    """Read stored per-container sequences and reserve printed namespaces."""
    usage = defaultdict(lambda: {
        field: {"observedMax": 0, "observedCount": 0, "unrecognizedCount": 0,
                "sourceSequenceCount": 0, "invalidSourceSequenceCount": 0,
                "historicalFormatCount": 0, "namespaceReservedCount": 0}
        for field in SEQUENCE_FIELDS
    })
    if not documents:
        return usage
    with pg.cursor() as cursor:
        cursor.execute(sql.SQL("SELECT DISTINCT prefix FROM {} WHERE prefix IS NOT NULL AND prefix <> ''")
                       .format(sql.Identifier(source_schema, "branch")))
        prefixes = [row["prefix"] for row in cursor]
    namespaces = barcode_namespaces(documents, prefixes)
    lengths = sorted({len(value) for value in namespaces})
    delivery_names = {doc["name"].casefold(): key for key, doc in documents.items()}
    ids = list(documents)
    for field, query_text in (("barcodeSequence", BARCODE_USAGE_SQL), ("deliverySequence", DELIVERY_USAGE_SQL)):
        query = sql.SQL(query_text).format(barcode=sql.Identifier(source_schema, "barcode"),
                                           delivery=sql.Identifier(source_schema, "delivery"))
        with pg.cursor(name=f"pg2mongo_{field}_usage") as cursor:
            cursor.itersize = 1000
            cursor.execute(query, (ids,))
            for row in progress_items(cursor, label=f"Containers {field} source scan"):
                record_sequence_evidence(usage, row, field, namespaces, lengths, delivery_names)
    return usage


def plan_containers(db, rows, pg, report, *, source_schema="public"):
    documents = {}
    names = {}
    for row in progress_items(rows, label="Containers validation"):
        try:
            doc = build_container_doc(row)
            validate_record("container", doc)
            key = doc["_id"]
            name = doc["name"].casefold()
            if key in documents or name in names:
                raise ValueError("Duplicate source ID or case-insensitive designation")
            documents[key] = doc
            names[name] = key
            if not doc["bookingNumber"]:
                report["missingBookingNumbers"].append(key)
        except (ValueError, TypeError, KeyError) as exc:
            report["errors"].append({"legacyContainerId": row.get("id"), "reason": str(exc)})

    targets = {}
    target_names = {}
    fields = {"name": 1, "designation": 1, "barcodeSequence": 1, "deliverySequence": 1,
              "sender_doc_type": 1, "receiver_doc_type": 1}
    for target in db[cols.CONTAINERS].find({}, fields):
        key = target["_id"]
        targets[key] = target
        canonical = str(target.get("name") or "").strip().casefold()
        alias = str(target.get("designation") or "").strip().casefold()
        if canonical and alias and canonical != alias:
            report["errors"].append({"targetContainerId": str(key), "reason": "Conflicting stored name and designation"})
        name = canonical or alias
        if name:
            if name in target_names:
                report["errors"].append({"targetContainerIds": [str(target_names[name]), str(key)],
                                         "reason": "Case-insensitive target designation collision"})
            target_names[name] = key

    usage = scan_usage(pg, documents, source_schema=source_schema)
    plan = []
    for key, doc in progress_items(documents.items(), label="Containers sequence review"):
        target = targets.get(key)
        name = doc["name"].casefold()
        entry = {"legacyContainerId": key, "name": doc["name"],
                 "action": "update" if target is not None else "insert", "sequences": {}}
        report["rows"].append(entry)
        if target is not None:
            target_name = str(target.get("name") or target.get("designation") or "").strip().casefold()
            if target_name != name or not isinstance(target["_id"], int) or isinstance(target["_id"], bool):
                report["errors"].append({**entry, "reason": "Existing ID belongs to a different or unidentified container"})
        if name in target_names and target_names[name] != key:
            report["errors"].append({**entry, "reason": "Designation already belongs to another ID",
                                     "targetContainerId": str(target_names[name])})
        maxima = {}
        for field in SEQUENCE_FIELDS:
            stats = usage[key][field]
            source_seed = doc.pop(field, None)
            try:
                existing = sequence_value(target.get(field, 0)) if target else 0
            except ValueError as exc:
                report["errors"].append({**entry, "reason": str(exc), "field": field})
                continue
            if source_seed is not None and source_seed < stats["observedMax"]:
                report["errors"].append({**entry, "reason": "Reviewed source seed below observed maximum", "field": field})
            if stats["invalidSourceSequenceCount"]:
                report["errors"].append({**entry, "reason": "Stored source sequence is outside the uint16 range", "field": field})
            if stats["unrecognizedCount"] and source_seed is None:
                report["errors"].append({**entry, "reason": "Unrecognized issued numbers require a reviewed source high-water mark", "field": field})
            maxima[field] = max(existing, stats["observedMax"], source_seed or 0)
            entry["sequences"][field] = {**stats, "sourceSeed": source_seed, "existing": existing,
                                         "planned": maxima[field]}
        plan.append((doc, target, maxima))
    return plan


def container_operation(doc, target, sequences):
    key = doc["_id"]
    fields = {field: value for field, value in doc.items() if field != "_id"}
    # Customs settings are defaulted only when absent; preserve existing staff choices.
    for field in ("sender_doc_type", "receiver_doc_type"):
        if target and target.get(field):
            fields.pop(field, None)
    unset = {field: "" for field in OBSOLETE_FIELDS}
    for field in ("departureDate", "arrivalDate"):
        if field not in fields:
            unset[field] = ""
    # $max never lowers a counter even if a concurrent call advanced it.
    return UpdateOne({"_id": key}, {"$set": fields, "$max": sequences, "$unset": unset}, upsert=True)


def import_containers(db, company_id, pg, path, report_path, *, dry_run, source_schema="public"):
    rows = read_container_extract(path)
    report = {"companyId": company_id, "sourceCount": len(rows), "dryRun": dry_run,
              "rows": [], "errors": [], "missingBookingNumbers": [], "committed": 0}
    pg.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
    pg.execute("SET LOCAL statement_timeout = '60s'")
    plan = plan_containers(db, rows, pg, report, source_schema=source_schema)
    report["blocked"] = bool(report["errors"])
    report["counts"] = {"wouldInsert": sum(target is None for _, target, _ in plan),
                        "wouldUpdate": sum(target is not None for _, target, _ in plan),
                        "errors": len(report["errors"]), "missingBookingNumbers": len(report["missingBookingNumbers"])}
    write_report(report_path, report)
    if dry_run:
        return report
    if report["blocked"]:
        raise ValueError("Container import blocked; reconcile the review report before applying")
    # Source and target must remain frozen between preflight and these writes.
    coll = db[cols.CONTAINERS]
    try:
        for offset in progress_items(range(0, len(plan), 500), label="Containers import", total=len(plan),
                                     weight=lambda offset: min(500, len(plan) - offset)):
            batch = plan[offset:offset + 500]
            coll.bulk_write([container_operation(*entry) for entry in batch], ordered=True)
            report["committed"] += len(batch)
        highest = coll.find_one({"_id": {"$type": "number"}}, sort=[("_id", -1)], projection={"_id": 1})
        if highest:
            db[cols.COUNTERS].update_one({"_id": "container_id"},
                {"$max": {"sequenceValue": highest["_id"]}}, upsert=True)
    finally:
        write_report(report_path, report)
    return report


def migrate_tenant(settings, company_id):
    """After dependent records are loaded, reconcile through the local Rust operations CLI."""
    import subprocess
    from pg2mongo.employee_import import operations_arguments, operations_environment

    result = subprocess.run(operations_arguments(settings) + ["db", "migrate", "--company", company_id],
                            env=operations_environment(settings), capture_output=True, text=True, check=False, timeout=330)
    if result.returncode:
        raise ValueError(f"emsys-cli db migrate returned exit code {result.returncode}; rerun against the same tenant")
