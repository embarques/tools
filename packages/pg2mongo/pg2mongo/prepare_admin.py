"""Prepare the configured tenant administrator through the API's verified identity path."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
from threading import Event, Thread
from time import monotonic

from bson import ObjectId
import click

from pg2mongo import collections as cols
from pg2mongo.cli.context import admin_options, admin_overrides
from pg2mongo.clients import connect_mongo
from pg2mongo.config import AdminConfig
from pg2mongo.employee_import import operations_cli
from pg2mongo.employee_mapping import resolve_company
from pg2mongo.readiness import administrator_errors
from pg2mongo.transfer.common import resolve_settings_from_ctx


PREPARE_PROGRESS_INTERVAL = 5


def run_prepare_command(args, *, env, project):
    """Keep the operator informed while capturing the CLI's strict JSON response."""
    finished = Event()
    started = monotonic()

    def report_progress():
        while not finished.wait(PREPARE_PROGRESS_INTERVAL):
            elapsed = int(monotonic() - started)
            click.echo(f"  Administrator preparation still running ({elapsed}s elapsed)...", err=True)

    reporter = Thread(target=report_progress, daemon=True)
    reporter.start()
    try:
        return subprocess.run(args, env=env, cwd=project, capture_output=True, text=True, timeout=420)
    finally:
        finished.set()
        reporter.join()


def api_project_dir(settings):
    configured = settings.api.project_dir.strip()
    if configured:
        candidates = [Path(configured).expanduser().resolve()]
    else:
        candidates = [p for parent in (Path.cwd(), *Path.cwd().parents)
                      for p in (parent, parent / "emsys-api")]
    for path in candidates:
        module = path / "go.mod"
        if module.is_file() and "module github.com/embarques/emsys-api" in module.read_text().splitlines():
            return path
    raise ValueError("Set api.project_dir to the EMSYS API checkout (required for API seeding)")


def validate_admin(admin):
    if not admin.name.strip() or not admin.uid.strip() or not admin.email.strip() or admin.branch_id is None:
        raise ValueError("Set admin.name, admin.uid, admin.email and admin.branch_id in db.toml")
    if len(admin.uid.strip()) > 128:
        raise ValueError("admin.uid must be at most 128 characters")


def prepare_administrator(client, settings, admin):
    """Use the registry-bound database and a real existing branch; never create another tenant."""
    validate_admin(admin)
    click.echo("Validating target company, branch and existing administrator...", err=True)
    company_id = resolve_company(client, settings)
    registry = client[settings.mongo.registry_db]["companies"]
    company = registry.find_one({"_id": ObjectId(company_id)})
    name = company.get("name", "").strip() if company else ""
    if not name or registry.count_documents({"dbName": settings.mongo.db}, limit=2) != 1:
        raise ValueError("Target database must have exactly one named registered company")
    db = client[settings.mongo.db]
    if not db[cols.BRANCHES].find_one({"_id": admin.branch_id}):
        raise ValueError("Configured administrator branch is absent from this tenant; import branches first")
    uid, email = admin.uid.strip(), admin.email.strip()
    # The API also validates the Firebase identity and guards against re-linking.
    # Reject an imported user with this email before invoking any mutating operation.
    collision = db[cols.USERS].find_one({"email": email, "uid": {"$ne": uid}})
    if collision:
        raise ValueError("Administrator email belongs to another tenant user; reconcile that identity explicitly")
    project = api_project_dir(settings)
    args = [str(Path(operations_cli(settings)).resolve()), "db", "prepare", "--name", name,
            "--db-name", settings.mongo.db, "--resume", "--expected-company-id", company_id,
            "--branch-id", str(admin.branch_id),
            "--admin-uid", uid, "--admin-email", email, "--admin-name", admin.name.strip()]
    if admin.service_account.strip():
        key = Path(admin.service_account).expanduser().resolve()
        if not key.is_file():
            raise ValueError("Configured admin.service_account file does not exist")
        args += ["--service-account", str(key)]
    elif not os.environ.get("FIREBASE_SERVICE_ACCOUNT_JSON"):
        raise ValueError("Set admin.service_account to the authorized Firebase Admin SDK JSON path")
    uri = settings.mongo.build_uri()
    # Never let a different API checkout's .env select another Mongo cluster or registry.
    env = {key: value for key, value in os.environ.items()
           if not key.startswith("MONGO") and key != "DATABASE_NAME"}
    env.update(APP_ENV="production", MONGO_URI=uri, MONGODB_URI=uri,
               MONGO_CLIENT_DATABASE=settings.mongo.registry_db)
    click.echo("Preparing tenant database, administrator and Firebase profile...", err=True)
    result = run_prepare_command(args, env=env, project=project)
    if result.returncode:
        if "unknown flag: --expected-company-id" in result.stderr:
            raise ValueError("Rebuild emsys-cli from API dev (make install-cli) before administrator preparation")
        error = result.stderr.strip().replace(uri, "[redacted Mongo URI]")
        if settings.mongo.password:
            error = error.replace(settings.mongo.password, "[redacted]")
        raise ValueError(f"EMSYS administrator preparation failed: {error or result.returncode}")
    click.echo("Validating EMSYS preparation response...", err=True)
    validate_prepare_result(result.stdout, company_id, settings.mongo.db, admin)
    click.echo("Verifying administrator permissions, branch and employee link...", err=True)
    errors = administrator_errors(db, uid)
    if errors:
        raise ValueError("; ".join(errors))
    return company_id


def validate_prepare_result(stdout, company_id, database, admin):
    """Fail closed with the exact failing JSON field, without exposing raw output."""
    suffix = "; preparation may have committed; check the tenant before retrying"
    try:
        payload = json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise ValueError(
            f"Invalid EMSYS administrator preparation result: stdout is not a single JSON object "
            f"(line {exc.lineno}, column {exc.colno}); rebuild emsys-cli from dev{suffix}"
        ) from None
    checks = (
        (("company", "id"), company_id),
        (("database",), database),
        (("firebaseLinked",), True),
        (("administrator", "uid"), admin.uid.strip()),
        (("administrator", "email"), admin.email.strip().casefold()),
        (("administrator", "branch", "id"), admin.branch_id),
    )
    for path, expected in checks:
        label = ".".join(path)
        actual = payload
        for key in path:
            if not isinstance(actual, dict) or key not in actual:
                raise ValueError(f"Invalid EMSYS administrator preparation result: missing {label}{suffix}")
            actual = actual[key]
        if label == "administrator.email" and isinstance(actual, str):
            actual = actual.casefold()
        if type(actual) is not type(expected) or actual != expected:
            # Deliberately omit actual values; stdout can contain credentials or personal data.
            raise ValueError(f"EMSYS administrator result does not match requested {label}{suffix}")


@click.command("prepare-admin")
@admin_options
@click.option("--service-account", type=click.Path(dir_okay=False), help="Override admin.service_account.")
@click.pass_context
def prepare_admin_cmd(ctx, service_account, **flags):
    """Prepare a registered tenant's configured administrator and linked employee."""
    settings = resolve_settings_from_ctx(ctx)
    admin = AdminConfig(**{**settings.admin.model_dump(), **admin_overrides(**flags),
                           **({"service_account": service_account} if service_account is not None else {})})
    try:
        click.echo("Checking administrator configuration...", err=True)
        validate_admin(admin)
        click.echo(f"Connecting to MongoDB for {settings.mongo.db}...", err=True)
        with connect_mongo(settings) as client:
            company_id = prepare_administrator(client, settings, admin)
        click.echo(f"Administrator ready for {settings.mongo.db} ({company_id}); verify Portal login.")
    except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
        raise click.ClickException(str(exc)) from exc
