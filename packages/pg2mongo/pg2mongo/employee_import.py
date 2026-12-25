"""Validate a frozen Tenares extract and delegate all writes to EMSYS operations."""
from __future__ import annotations

from pg2mongo.transfer.progress import progress_items, TransferProgress

from collections import Counter
from datetime import date, datetime
import hashlib
import json
import os
import selectors
from contextlib import ExitStack
from time import monotonic
from pathlib import Path
import shutil
import subprocess
import tempfile

from pg2mongo import collections as cols
from pg2mongo.employee_mapping import SOURCE_SYSTEM, employee_mappings, existing_employee_ids
from pg2mongo.phones import normalize_phone_number

MAX_EXTRACT_BYTES = 16 * 1024 * 1024
BRANCH_CODES = {1: "NY", 2: "RD"}


def read_extract(path, *, label="employee"):
    with Path(path).open("rb") as stream:
        content = stream.read(MAX_EXTRACT_BYTES + 1)
    if len(content) > MAX_EXTRACT_BYTES:
        raise ValueError(f"{label.capitalize()} extract exceeds 16 MiB")
    extract = json.loads(content)
    if not isinstance(extract, dict) or extract.get("success") is not True:
        raise ValueError(f"Expected a successful Tenares {label} extract")
    rows = extract.get("data")
    count = extract.get("totalCount")
    if (not isinstance(rows, list) or type(count) is not int or count <= 0
            or count != len(rows) or any(not isinstance(row, dict) for row in rows)):
        raise ValueError(f"Expected all totalCount {label} rows in one nonempty JSON extract")
    return content, rows


def text_value(row, key):
    value = row.get(key)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError(f"{key} must be a string or null")
    return value.strip()


def preview_report(db, company_id, rows):
    report = {
        "companyId": company_id, "sourceSystem": SOURCE_SYSTEM,
        "sourceCount": len(rows), "catalogStrategy": "preserve-or-approved-remap",
        "rows": [], "catalogs": {}, "catalogActions": {}, "branches": {}, "duplicateNames": {},
        "errors": [],
    }
    try:
        mappings = employee_mappings(db, company_id)
    except ValueError as exc:
        report["errors"].append(str(exc))
        mappings = {}
    existing = existing_employee_ids(db, mappings.values())
    missing = set(mappings.values()) - existing
    if missing:
        report["errors"].append(f"Mappings point to missing employees: {sorted(missing)}")
    ids = Counter(row["id"] for row in rows if type(row.get("id")) is int)
    names = Counter(row["name"].strip() for row in rows
                    if isinstance(row.get("name"), str) and row["name"].strip())
    report["duplicateNames"] = {name: count for name, count in names.items() if count > 1}
    catalogs = {}
    for key, collection in (("title", cols.EMPLOYEE_TITLES), ("department", cols.EMPLOYEE_DEPARTMENTS)):
        names = {}
        for item in db[collection].find({}, {"name": 1, "active": 1}).limit(65536):
            name = str(item.get("name") or "").strip()
            names.setdefault(name.lower(), []).append((name, item.get("active") is True))
        if "" in names or any(len(items) != 1 for items in names.values()):
            report["errors"].append(f"Invalid or ambiguous names in {collection}")
        if sum(len(items) for items in names.values()) > 65535:
            report["errors"].append(f"{collection} exceeds uint16 capacity")
        actions = {}
        for row in rows:
            raw = row.get(key)
            if not isinstance(raw, str) or not raw.strip():
                continue
            value = raw.strip()
            matches = names.get(value.lower(), [])
            if len(matches) > 1:
                action = {"status": "reconcile", "error": "ambiguous catalog names"}
            elif matches and not matches[0][1]:
                action = {"status": "reconcile", "error": "catalog entry is inactive"}
            elif matches:
                action = {"status": "existing", "targetName": matches[0][0]}
            else:
                # Keep the source meaning; a missing name is created on apply.
                action = {"status": "wouldCreate", "targetName": value}
                names[value.lower()] = [(value, True)]
            actions.setdefault(value, action)
        catalogs[key] = actions
        report["catalogs"][key] = {value: item["status"] != "reconcile"
                                   for value, item in sorted(actions.items())}
        report["catalogActions"][key] = actions
    branches = {item["_id"]: item for item in db[cols.BRANCHES].find(
        {"_id": {"$in": list(BRANCH_CODES)}}, {"name": 1, "code": 1}
    )}
    for row in progress_items(rows, label="Employees validation"):
        legacy_id = row.get("id")
        entry = {"legacyEmployeeId": legacy_id, "status": "wouldCreate", "errors": []}
        errors = entry["errors"]
        if type(legacy_id) is not int or not 1 <= legacy_id <= 2**63 - 1:
            errors.append("id must be a positive signed 64-bit integer")
        elif ids[legacy_id] > 1:
            errors.append("duplicate source ID")
        elif legacy_id in mappings:
            entry["emsysEmployeeId"] = mappings[legacy_id]
            if mappings[legacy_id] not in existing:
                errors.append("mapping target employee is missing")
            else:
                entry["status"] = "existing"
        # A committed row is immutable to this import. Do not revalidate obsolete
        # source attributes against catalogs after an employee is edited in Portal.
        if entry["status"] != "existing":
            for key in ("name", "title", "department", "email", "phone", "address",
                        "city", "country", "region", "zipcode", "date_hire"):
                try:
                    value = text_value(row, key)
                    if key in ("name", "title", "department") and not value:
                        errors.append(f"{key} is required")
                    elif key in catalogs and catalogs[key].get(value, {}).get("status") == "reconcile":
                        errors.append(f"{key}: {catalogs[key][value]['error']}")
                    elif key == "phone" and value and (
                        not normalize_phone_number(value) or not any(ch.isdecimal() for ch in value)
                    ):
                        errors.append("phone normalization failed")
                    elif key == "date_hire" and value:
                        try:
                            if len(value) == 10:
                                date.fromisoformat(value)
                            elif datetime.fromisoformat(value.replace("Z", "+00:00")).tzinfo is None:
                                raise ValueError
                        except ValueError:
                            errors.append("date_hire must be YYYY-MM-DD or RFC3339")
                except ValueError as exc:
                    errors.append(str(exc))
            if row.get("active") is not None and type(row["active"]) is not bool:
                errors.append("active must be boolean or null")
        branch_id = row.get("branch_id")
        branch = branches.get(branch_id) if type(branch_id) is int else None
        branch_ok = bool(branch and branch.get("name") and branch.get("code") == BRANCH_CODES.get(branch_id))
        report["branches"][str(branch_id)] = {
            "resolved": branch_ok, "name": branch.get("name") if branch else None,
            "code": branch.get("code") if branch else None,
        }
        if entry["status"] != "existing" and not branch_ok:
            errors.append("branch_id must resolve to Tenares branch 1/NY or 2/RD")
        if errors:
            entry["status"] = "reconcile"
        report["rows"].append(entry)
    mapped_targets = set(mappings.values())
    report["unmappedTargetEmployeeIds"] = sorted(
        doc["_id"] for doc in db[cols.EMPLOYEES].find({}, {"_id": 1})
        if doc["_id"] not in mapped_targets
    )
    report["counts"] = {status: sum(entry["status"] == status for entry in report["rows"])
                        for status in ("existing", "wouldCreate", "reconcile")}
    return report


def write_report(path, report):
    """Atomic private report; avoid leaving an incomplete mapping export."""
    path = Path(path)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                     prefix=".employee-report-", delete=False) as stream:
        temp = Path(stream.name)
        try:
            json.dump(report, stream, indent=2, ensure_ascii=False)
            stream.write("\n")
        except BaseException:
            temp.unlink(missing_ok=True)
            raise
    try:
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def operations_cli(settings):
    value = settings.transfer.employee_cli
    exe = shutil.which(str(Path(value).expanduser())) if value else None
    if not exe:
        raise ValueError("Install the Rust emsys-cli from embarques/emsys-cli and set transfer.employee_cli or PATH")
    # The retired Go binary accepts several identical mutating commands. Reject
    # it before invoking any operation, even if an old absolute path is configured.
    try:
        result = subprocess.run([exe, "migration-info"], capture_output=True, text=True, check=False, timeout=10)
        capability = json.loads(result.stdout) if result.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired, ValueError) as exc:
        raise ValueError("Install the direct-migration Rust CLI with make install-cli from emsys-cli") from exc
    if not isinstance(capability, dict) or capability.get("transport") != "mongodb" or capability.get("protocolVersion") != 1 or capability.get("requiresApi") is not False:
        raise ValueError("The installed CLI still requires the API or is the retired Go CLI; install the direct-migration Rust CLI with make install-cli")
    if capability.get('activitySourceVersion') != 1:
        raise ValueError('Rust CLI is out of date; run make install-cli in emsys-cli before migrating (activity source version 1 required)')
    return exe


def operations_environment(settings):
    """Pass the selected database/Firebase connection, never an API login/token."""
    env = {key: value for key, value in os.environ.items()
           if key not in {"EMSYS_API_URL", "EMSYS_API_TOKEN"}
           and not key.startswith("MONGO") and key != "DATABASE_NAME"}
    env.update(MONGO_URI=settings.mongo.build_uri(),
               MONGO_CLIENT_DATABASE=settings.mongo.registry_db)
    if settings.admin.service_account.strip():
        env["FIREBASE_SERVICE_ACCOUNT_JSON"] = str(Path(settings.admin.service_account).expanduser().resolve())
    return env


def operations_arguments(settings):
    args = [operations_cli(settings)]
    path = getattr(settings, "_config_path", None)
    if path is not None:
        args += ["--config", str(path)]
    if settings.transfer.cli_env_file.strip():
        args += ["--env", str(Path(settings.transfer.cli_env_file).expanduser().resolve())]
    return args


def run_employee_process(args, env, total):
    """Drain Rust's count events live; keep its final JSON and error output private."""
    from pg2mongo.cli.context import get_verbosity
    import click
    context = click.get_current_context(silent=True)
    verbosity = get_verbosity(context) if context is not None else 0
    errors, error_size, pending = [], 0, b""
    phase, progress = None, None
    deadline = monotonic() + 330
    with tempfile.TemporaryFile() as output, ExitStack() as display:
        with subprocess.Popen(args, env=env, stdout=output, stderr=subprocess.PIPE) as process:
            def consume(line):
                nonlocal phase, progress, error_size
                if line.startswith(b"EMSYS_PROGRESS employees "):
                    parts = line.decode("ascii").split()
                    if len(parts) != 5 or parts[2] not in {"validation", "import"}:
                        raise ValueError("Invalid Rust employee progress event")
                    current, expected = int(parts[3]), int(parts[4])
                    if expected != total or not 0 <= current <= total:
                        raise ValueError("Rust employee progress count differs from source")
                    if phase != parts[2]:
                        display.close()
                        phase = parts[2]
                        progress = TransferProgress(label=f"Employees Rust {phase}", total=total, verbose=verbosity)
                        progress.announce()
                        display.enter_context(progress)
                    if current < progress.current:
                        raise ValueError("Rust employee progress moved backwards")
                    if current > progress.current:
                        progress.step(amount=current - progress.current)
                elif error_size < 65536:
                    errors.append(line[:65536 - error_size].decode("utf-8", errors="replace"))
                    error_size += len(errors[-1].encode("utf-8"))
            try:
                with selectors.DefaultSelector() as selector:
                    selector.register(process.stderr, selectors.EVENT_READ)
                    while selector.get_map():
                        remaining = deadline - monotonic()
                        if remaining <= 0:
                            raise subprocess.TimeoutExpired(args, 330)
                        for key, _ in selector.select(min(1.0, remaining)):
                            chunk = os.read(key.fd, 65536)
                            if not chunk:
                                selector.unregister(key.fileobj)
                                continue
                            pending += chunk
                            while b"\n" in pending:
                                line, pending = pending.split(b"\n", 1)
                                consume(line)
                            if len(pending) > 65536:
                                consume(pending[:65536])
                                pending = b""
                    if pending:
                        consume(pending)
                    process.wait(timeout=max(0.1, deadline - monotonic()))
            except BaseException:
                if process.poll() is None:
                    process.kill()
                process.wait()
                raise
            output.seek(0)
            return subprocess.CompletedProcess(args, process.returncode,
                output.read().decode("utf-8", errors="replace"), "\n".join(errors))


def run_operations(settings, company_id, input_path, *, apply=False):
    args = operations_arguments(settings) + ["db", "import-legacy-employees", "--company", company_id, "--input", str(input_path), "--progress"]
    if apply:
        args.append("--apply")
        if settings.employee_actor_uid:
            args += ["--actor-uid", settings.employee_actor_uid]
    env = operations_environment(settings)
    uri = settings.mongo.build_uri()
    _, rows = read_extract(input_path)
    result = run_employee_process(args, env, len(rows))
    try:
        payload = json.loads(result.stdout)
    except ValueError:
        payload = None
    error = result.stderr.strip().replace(uri, "[redacted Mongo URI]")
    return result.returncode, payload, error


def verify_result(db, company_id, rows, result, *, apply):
    if not isinstance(result, dict) or result.get("companyId") != company_id or result.get("sourceSystem") != SOURCE_SYSTEM:
        raise ValueError("Invalid company/source in EMSYS employee import report")
    reported = result.get("rows")
    if not isinstance(reported, list) or any(not isinstance(row, dict) for row in reported):
        raise ValueError("Missing EMSYS employee import result rows")
    wanted = {row["id"] for row in rows}
    if len(reported) != len(wanted) or {r.get("legacyEmployeeId") for r in reported} != wanted:
        raise ValueError("EMSYS employee report does not cover the complete extract")
    mappings = employee_mappings(db, company_id)
    committed = set()
    for row in reported:
        status = row.get("status")
        source_id = row["legacyEmployeeId"]
        if not apply and status == "wouldCreate" and source_id not in mappings:
            continue
        if status not in ({"created", "existing"} if apply else {"existing"}):
            raise ValueError(f"Unexpected employee status for {source_id}: {status}")
        target_id = row.get("emsysEmployeeId")
        if not target_id or mappings.get(source_id) != target_id:
            raise ValueError(f"Employee {source_id} does not match the durable mapping")
        committed.add(target_id)
    if committed - existing_employee_ids(db, committed):
        raise ValueError("EMSYS employee report contains missing target employees")


def import_employees(db, settings, company_id, input_path, report_path, *, dry_run):
    content, rows = read_extract(input_path)
    report = preview_report(db, company_id, rows)
    report["sourceSHA256"] = hashlib.sha256(content).hexdigest()
    report["mode"] = "preview" if dry_run else "apply"
    if report["counts"].get("wouldCreate") and report["unmappedTargetEmployeeIds"]:
        if not settings.transfer.employee_reconciled_existing:
            report["errors"].append(
                "Unmapped target employees exist; reconcile them and explicitly set "
                "transfer.employee_reconciled_existing=true before creating employees"
            )
    write_report(report_path, report)
    if report["errors"] or report["counts"].get("reconcile"):
        raise ValueError("Employee preview requires reconciliation; see the report")
    # Preview and apply use precisely the same bytes, even if the original
    # extract is changed while the command is running.
    with tempfile.TemporaryDirectory(prefix="emsys-employees-") as temporary:
        frozen = Path(temporary) / "employees.json"
        frozen.write_bytes(content)
        for apply in ([False] if dry_run else [False, True]):
            status, result, error = run_operations(settings, company_id, frozen, apply=apply)
            key = "apiApply" if apply else "apiPreview"
            report[key] = result
            if status:
                report["errors"].append(error or f"EMSYS operations CLI exited {status}")
                write_report(report_path, report)
                raise ValueError(f"EMSYS employee {'apply' if apply else 'preview'} failed; see the report")
            write_report(report_path, report)
            try:
                verify_result(db, company_id, rows, result, apply=apply)
            except ValueError as exc:
                report["errors"].append(str(exc))
                write_report(report_path, report)
                raise
    report["validationRows"] = report["rows"]
    report["rows"] = result["rows"]
    report["counts"] = dict(Counter(row["status"] for row in result["rows"]))
    write_report(report_path, report)
    return report
