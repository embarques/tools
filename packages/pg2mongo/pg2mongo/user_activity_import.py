"""Orchestrate the EMSYS-owned user-activity import; never write audit records here."""
from __future__ import annotations

from pg2mongo.transfer.progress import progress_items

from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
import json
import math
from pathlib import Path
import subprocess
import tempfile

from bson import ObjectId

from pg2mongo import collections as cols
from pg2mongo.employee_import import operations_arguments, operations_environment, write_report

MAX_ROWS = 1000
MAX_BYTES = 16 << 20
ANOMALIES = ("missingDescription", "missingEntityId", "unresolvedActor")
BLOCKING_ANOMALIES = ("missingDescription", "unresolvedActor")


class JsonInteger(int):
    def __new__(cls, token):
        item = int.__new__(cls, token)
        item.raw = token
        return item


def decode_rows(raw):
    # Keep numeric amount lexemes, not Python float-rounded representations.
    rows = json.loads(raw, parse_int=JsonInteger, parse_float=str)
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_ROWS:
        raise ValueError("Expected a JSON array of 1 to 1000 activity rows")
    previous = 0
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Activity rows must be JSON objects")
        key = row.get("id")
        if not isinstance(key, int) or isinstance(key, bool) or not previous < key <= 2**63 - 1:
            raise ValueError("Activity IDs must be positive, strictly ascending int64 values")
        previous = key
    return rows


@dataclass(frozen=True)
class ActivityBatch:
    path: Path
    rows: int
    first_id: int
    last_id: int
    checksum: str
    size: int

    @classmethod
    def read(cls, path):
        if path.stat().st_size > MAX_BYTES:
            raise ValueError(f"Activity batch exceeds 16 MiB: {path.name}")
        raw = path.read_bytes()
        if len(raw) > MAX_BYTES:
            raise ValueError(f"Activity batch exceeds 16 MiB: {path.name}")
        rows = decode_rows(raw)
        return cls(path, len(rows), int(rows[0]["id"]), int(rows[-1]["id"]), sha256(raw).hexdigest(), len(raw))

    def metadata(self):
        return {"file": self.path.name, "rows": self.rows, "firstId": self.first_id,
                "lastId": self.last_id, "sha256": self.checksum, "bytes": self.size}

    def immutable_bytes(self):
        raw = self.path.read_bytes()
        if len(raw) != self.size or sha256(raw).hexdigest() != self.checksum:
            raise ValueError(f"Frozen activity batch changed: {self.path.name}")
        return raw


def load_activity_export(path):
    """Require an explicit manifest for multi-batch exports; single arrays are one batch."""
    path = Path(path).expanduser().resolve()
    manifest_path = path / "manifest.json" if path.is_dir() else path
    if path.is_file() and path.name != "manifest.json":
        batch = ActivityBatch.read(path)
        return [batch], {"sourceCount": batch.rows, "scope": "single frozen batch",
                         "batches": [batch.metadata()]}
    if not manifest_path.is_file():
        raise ValueError("Supply a batch JSON array or an export directory containing manifest.json")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict) or not isinstance(manifest.get("batches"), list):
        raise ValueError("Invalid activity export manifest")
    batches = []
    previous = 0
    seen_names = set()
    for declared in manifest["batches"]:
        if not isinstance(declared, dict):
            raise ValueError("Invalid activity batch manifest entry")
        name = declared.get("file")
        if not isinstance(name, str) or Path(name).name != name or name in seen_names or name == "manifest.json":
            raise ValueError("Activity batch names must be unique relative filenames")
        seen_names.add(name)
        candidate = manifest_path.parent / name
        if candidate.is_symlink():
            raise ValueError("Activity manifests cannot reference symbolic links")
        batch = ActivityBatch.read(candidate)
        actual = batch.metadata()
        for field in ("rows", "firstId", "lastId", "sha256"):
            if declared.get(field) != actual[field]:
                raise ValueError(f"Frozen activity manifest mismatch: {name}/{field}")
        if "bytes" in declared and declared["bytes"] != batch.size:
            raise ValueError(f"Frozen activity batch size changed: {name}")
        if batch.first_id <= previous:
            raise ValueError("Activity batch ID ranges must be disjoint and strictly ascending")
        previous = batch.last_id
        batches.append(batch)
    total = sum(batch.rows for batch in batches)
    if type(manifest.get("sourceCount")) is not int or manifest["sourceCount"] != total:
        raise ValueError("Activity manifest source count does not match all batches")
    return batches, manifest


def legacy_source(row):
    """Verify raw API storage fields, not derived classification or actor matching."""
    def source_text(field):
        value = row.get(field)
        if value is None:
            return ""
        if not isinstance(value, str):
            raise ValueError(f"Activity {row['id']} has invalid {field}")
        return value

    amount = row.get("amount")
    if amount is None:
        amount = ""
    elif isinstance(amount, JsonInteger):
        amount = amount.raw
    elif not isinstance(amount, str):
        raise ValueError(f"Activity {row['id']} has invalid amount")
    creator = row.get("created_by_id")
    if creator is None:
        creator = 0
    if not isinstance(creator, int) or isinstance(creator, bool) or not 0 <= creator <= 2**63 - 1:
        raise ValueError(f"Activity {row['id']} has invalid created_by_id")
    return {"description": source_text("description"), "descriptionForUser": source_text("description_for_user"),
            "origin": source_text("origin"), "amount": amount, "timeCreated": source_text("time_created"),
            "user": source_text("user"), "createdBy": source_text("created_by"), "createdById": int(creator)}


def existing_activities(db, rows):
    """Read-only target reconciliation; stop if an immutable source row changed."""
    wanted = {int(row["id"]): row for row in rows}
    existing = {}
    for item in db[cols.ACTIVITY_LOG].find({"legacyActivityId": {"$in": list(wanted)}},
            {"legacyActivityId": 1, "legacySource": 1, "quantity": 1, "createdAt": 1}):
        key = int(item["legacyActivityId"])
        if key in existing or not isinstance(item["_id"], ObjectId) or key not in wanted:
            raise ValueError(f"Ambiguous activity identity for source ID {key}")
        expected = legacy_source(wanted[key])
        if item.get("legacySource") != expected:
            raise ValueError(f"Imported activity {key} differs from frozen source; reconcile before proceeding")
        raw_amount = expected["amount"].strip()
        if raw_amount:
            quantity = float(raw_amount)
            if not math.isfinite(quantity) or "quantity" not in item or item["quantity"] != quantity:
                raise ValueError(f"Activity {key} quantity readback differs from source")
        elif "quantity" in item:
            raise ValueError(f"Activity {key} absent amount unexpectedly has a stored quantity")
        stamp = datetime.fromisoformat(expected["timeCreated"].strip())
        if stamp.tzinfo is None:
            raise ValueError(f"Activity {key} is missing a source timestamp offset")
        stamp = stamp.astimezone(timezone.utc)
        stamp = stamp.replace(microsecond=(stamp.microsecond // 1000) * 1000)
        actual = item.get("createdAt")
        if not isinstance(actual, datetime) or (actual.replace(tzinfo=timezone.utc) if actual.tzinfo is None
                else actual.astimezone(timezone.utc)) != stamp:
            raise ValueError(f"Activity {key} UTC millisecond timestamp differs from source")
        existing[key] = item["_id"]
    return existing


def run_activity_operations(settings, company_id, raw, *, apply):
    """Rust forwards the immutable batch to the local MongoDB migration engine."""
    env = operations_environment(settings)
    with tempfile.TemporaryDirectory(prefix="pg2mongo-activity-") as directory:
        path = Path(directory) / "batch.json"
        path.write_bytes(raw)
        args = operations_arguments(settings) + ["db", "import-legacy-user-activities", "--company", company_id, "--input", str(path)]
        if apply:
            args.append("--apply")
        try:
            result = subprocess.run(args, env=env, capture_output=True, text=True, check=False, timeout=330)
        except subprocess.TimeoutExpired as exc:
            raise ValueError("EMSYS activity command timed out; if applying, replay the same immutable batch") from exc
    try:
        report = json.loads(result.stdout)
    except ValueError:
        report = None
    return result.returncode, report


def validate_operations_report(company_id, batch, result, *, apply):
    if not isinstance(result, dict) or result.get("companyId") != company_id or result.get("apply") is not apply:
        raise ValueError(f"Unexpected EMSYS activity report for {batch.path.name}")
    if result.get("rows") != batch.rows:
        raise ValueError(f"EMSYS activity report count differs from {batch.path.name}")
    for field in ("existing", "inserted", *ANOMALIES):
        if type(result.get(field)) is not int or not 0 <= result[field] <= batch.rows:
            raise ValueError(f"Invalid EMSYS activity report count {field}")
    if apply:
        if result["existing"] + result["inserted"] != batch.rows:
            raise ValueError("EMSYS activity apply did not account for all source rows")
    elif result["inserted"] != 0:
        raise ValueError("EMSYS activity preview reported writes")


def snapshot_checksum(batches):
    payload = json.dumps([batch.metadata() for batch in batches], sort_keys=True, separators=(",", ":"))
    return sha256(payload.encode()).hexdigest()


def identity_checksum(identities):
    digest = sha256()
    for key in sorted(identities):
        digest.update(f"{key}:{identities[key]}\n".encode())
    return digest.hexdigest()


def import_user_activities(db, settings, company_id, batches, source_manifest, report_path,
                           *, dry_run, approve_anomalies, on_progress=None):
    report_path = Path(report_path)
    checksum = snapshot_checksum(batches)
    if report_path.exists():
        prior = json.loads(report_path.read_text(encoding="utf-8"))
        if not isinstance(prior, dict) or prior.get("companyId") != company_id or prior.get("sourceChecksumSHA256") != checksum:
            raise ValueError("Existing activity report belongs to a different tenant or snapshot; use a new report")
        prior_identities = {entry["file"]: entry.get("identityChecksumSHA256") for entry in prior.get("batches", [])}
    else:
        prior_identities = {}
    report = {"companyId": company_id, "dryRun": dry_run, "sourceChecksumSHA256": checksum,
              "sourceScope": source_manifest.get("scope"), "sourceCount": sum(batch.rows for batch in batches),
              "approveAnomalies": approve_anomalies, "batches": [], "errors": [],
              "counts": {"previewed": 0, "existingBefore": 0, "inserted": 0, "existingOnApply": 0,
                         "verified": 0, **{field: 0 for field in ANOMALIES}}}
    counts = report["counts"]
    native = db[cols.ACTIVITY_LOG].find_one({"legacyActivityId": {"$exists": False}})
    if native:
        report["nativeControlActivityId"] = str(native["_id"])
    try:
        # Preview all source files before the first apply. Keep the original
        # input and report separate, including partial commits on API error.
        for index, batch in enumerate(progress_items(batches, label="User activity validation",
                total=report["sourceCount"], weight=lambda batch: batch.rows), 1):
            entry = batch.metadata()
            report["batches"].append(entry)
            raw = batch.immutable_bytes()
            rows = decode_rows(raw)
            existing = existing_activities(db, rows)
            if len(existing) == batch.rows:
                digest = identity_checksum(existing)
                if prior_identities.get(batch.path.name) and prior_identities[batch.path.name] != digest:
                    raise ValueError(f"Stable activity identities changed: {batch.path.name}")
                entry["identityChecksumSHA256"] = digest
            status, preview = run_activity_operations(settings, company_id, raw, apply=False)
            entry["preview"] = preview
            if status:
                raise ValueError(f"EMSYS activity preview failed for {batch.path.name} (exit {status})")
            validate_operations_report(company_id, batch, preview, apply=False)
            if preview["existing"] != len(existing):
                raise ValueError(f"Tenant activity identity count differs from API preview: {batch.path.name}")
            counts["previewed"] += batch.rows
            counts["existingBefore"] += len(existing)
            for field in ANOMALIES:
                counts[field] += preview[field]
            if on_progress:
                on_progress(f"Preview activity batch {index}/{len(batches)}")
        # Legacy login, status and free-text events do not always identify a
        # document. Preserve them without fabricating links or dropping history.
        report["requiresAnomalyApproval"] = any(counts[field] for field in BLOCKING_ANOMALIES)
        report["informationalFindings"] = {"missingEntityId": counts["missingEntityId"]}
        write_report(report_path, report)
        if dry_run:
            return report
        if report["requiresAnomalyApproval"] and not approve_anomalies:
            raise ValueError("Review missing descriptions or unresolved source actors; then pass --approve-anomalies")
        # Recheck the whole frozen snapshot before the first write.
        for batch in batches:
            batch.immutable_bytes()
        # Sequential: API index creation finishes in the first apply.
        for index, (batch, entry) in enumerate(progress_items(zip(batches, report["batches"]),
                label="User activity import", total=report["sourceCount"], weight=lambda pair: pair[0].rows), 1):
            raw = batch.immutable_bytes()
            rows = decode_rows(raw)
            before = existing_activities(db, rows)
            status, result = run_activity_operations(settings, company_id, raw, apply=True)
            entry["apply"] = result
            if status:
                entry["status"] = "applyFailedOrPartial"
                raise ValueError(f"EMSYS activity apply failed for {batch.path.name} (exit {status}); replay same frozen input")
            validate_operations_report(company_id, batch, result, apply=True)
            after = existing_activities(db, rows)
            if len(after) != batch.rows or any(after.get(key) != value for key, value in before.items()):
                raise ValueError(f"Activity identity or exact source-set readback failed: {batch.path.name}")
            if result["existing"] < len(before):
                raise ValueError("Activity apply existing count lost previously recorded identities")
            entry["identityChecksumSHA256"] = identity_checksum(after)
            entry["status"] = "verified"
            counts["inserted"] += result["inserted"]
            counts["existingOnApply"] += result["existing"]
            counts["verified"] += len(after)
            if index % 25 == 0:
                write_report(report_path, report)
            if on_progress:
                on_progress(f"Applied activity batch {index}/{len(batches)}")
        report["sameSnapshotReplay"] = (counts["inserted"] == 0 and counts["existingOnApply"] == report["sourceCount"])
        report["nativeControlUnchanged"] = (
            native is None or db[cols.ACTIVITY_LOG].find_one({"_id": native["_id"]}) == native)
        if not report["nativeControlUnchanged"]:
            raise ValueError("Native activity control row changed during import; investigate concurrent writes")
        return report
    except Exception as exc:
        report["errors"].append({"reason": str(exc)})
        raise
    finally:
        write_report(report_path, report)
