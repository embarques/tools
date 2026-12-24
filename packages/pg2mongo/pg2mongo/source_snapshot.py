"""Capture immutable legacy source snapshots automatically; never write to legacy."""
from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import tempfile
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, build_opener

import click

from pg2mongo.tenant_api import _NoRedirect

ENDPOINTS = {
    "employee": "/api/employees/list/",
    "customer": "/api/customers/list/",
    "container": "/api/containers/list/paginated/",
    "predefined_route": "/api/pickup/list_routes/",
    "invoice_description": "/api/invoices/list_descriptions_paginated/",
    "pickup": "/api/pickup/sql/list_paginated/",
}


def snapshot_directory(settings, scope):
    """Separate snapshots by source, target and scope; credentials never enter paths."""
    identity = {
        "target": [settings.mongo.registry_db, settings.mongo.db, settings.mongo.company_id],
        "postgres": [settings.postgres.server, settings.postgres.port, settings.postgres.db,
                     settings.postgres.schema_name],
        "scope": scope,
    }
    key = sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:24]
    directory = Path(settings.transfer.snapshot_dir).expanduser().resolve() / key
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    return directory


def legacy_url(settings):
    url = settings.legacy.base_url.rstrip("/")
    parts = urlsplit(url)
    local = parts.scheme == "http" and parts.hostname in {"localhost", "127.0.0.1", "::1"}
    if not parts.hostname or not (parts.scheme == "https" or local) or parts.username or parts.password or parts.query or parts.fragment:
        raise ValueError("Set legacy.base_url in db.toml to the frozen legacy server's HTTPS URL (no /api suffix)")
    if parts.path.endswith("/api"):
        raise ValueError("legacy.base_url must be the server root, without /api")
    return url


def get_page(settings, url, endpoint, params):
    headers = {"Accept": "application/json"}
    for name, value in (("Authorization", settings.legacy.authorization.get_secret_value()),
                        ("Cookie", settings.legacy.cookie.get_secret_value())):
        if value:
            headers[name] = value
    try:
        request = Request(f"{url}{endpoint}?{urlencode(params)}", headers=headers)
        with build_opener(_NoRedirect()).open(request, timeout=60) as response:
            # Cap an individual response to avoid unbounded memory use.
            raw = response.read(32 * 1024 * 1024 + 1)
            if len(raw) > 32 * 1024 * 1024:
                raise ValueError(f"Legacy response too large: {endpoint}; reduce legacy.page_size")
            return json.loads(raw)
    except HTTPError as exc:
        raise ValueError(f"Legacy GET {endpoint} failed (HTTP {exc.code}); check the configured legacy credentials") from None
    except (URLError, TimeoutError, json.JSONDecodeError, ValueError):
        raise ValueError(f"Legacy GET {endpoint} failed or did not return valid JSON; check the source connection") from None


def fetch_rows(settings, url, endpoint, filters=None):
    rows, seen, total, page = [], set(), None, 1
    while total is None or len(rows) < total:
        offset = len(rows)
        page_size = settings.legacy.page_size
        payload = get_page(settings, url, endpoint, {
            **(filters or {}), "page": page, "start": offset, "limit": page_size,
        })
        if (not isinstance(payload, dict) or payload.get("success") is not True
                or type(payload.get("totalCount")) is not int or payload["totalCount"] < 0
                or not isinstance(payload.get("data"), list)):
            raise ValueError(f"Invalid legacy response at {endpoint}, offset {offset}")
        if total is None:
            total = payload["totalCount"]
        data = payload["data"]
        if payload["totalCount"] != total or len(rows) + len(data) > total or (not data and offset < total):
            raise ValueError(f"Legacy population changed or is incomplete at {endpoint}, offset {offset}")
        for row in data:
            key = row.get("id") if isinstance(row, dict) else None
            if type(key) is not int or key <= 0 or key in seen:
                raise ValueError(f"Invalid or duplicate legacy ID at {endpoint}, offset {offset}")
            seen.add(key)
            rows.append(row)
        click.echo(f"  Source rows: {len(rows):,}/{total:,}")
        page += 1
    return rows


def rows_checksum(rows):
    return sha256(json.dumps(rows, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


def legacy_input(settings, entity, explicit, configured, *, include_completed=False):
    """Honor explicit frozen source overrides; otherwise capture and retain source."""
    if explicit or configured:
        path = Path(explicit or configured).expanduser().resolve()
        click.echo(f"Using frozen {entity.replace('_', ' ')} source: {path}")
        return path
    url = legacy_url(settings)
    scope = {"legacy": url, "resource": entity, "includeCompleted": include_completed}
    directory = snapshot_directory(settings, scope)
    path = directory / f"{entity}.json"
    if path.exists():
        saved = json.loads(path.read_text(encoding="utf-8"))
        metadata = saved.get("snapshot") if isinstance(saved, dict) else None
        rows = saved.get("data") if isinstance(saved, dict) else None
        if (not isinstance(metadata, dict) or not isinstance(rows, list)
                or saved.get("success") is not True or metadata.get("scope") != scope
                or saved.get("totalCount") != len(rows)
                or metadata.get("sha256") != rows_checksum(rows)):
            raise ValueError(f"Frozen source snapshot differs from its manifest: {path}")
        click.echo(f"Reusing frozen {entity.replace('_', ' ')} source: {path}")
        return path
    endpoint = ENDPOINTS[entity]
    click.echo(f"Reading {entity.replace('_', ' ')} from legacy API: {endpoint}")
    if entity == "pickup":
        from pg2mongo.builders.pickup_build import completed_value
        rows = fetch_rows(settings, url, endpoint, {"completed": "n"})
        if any(completed_value(row.get("completed")) for row in rows):
            raise ValueError("Legacy open-pickup filter returned completed rows")
        if include_completed:
            completed = fetch_rows(settings, url, endpoint, {"completed": "y"})
            if any(not completed_value(row.get("completed")) for row in completed):
                raise ValueError("Legacy completed-pickup filter returned open rows")
            rows += completed
            if len({row["id"] for row in rows}) != len(rows):
                raise ValueError("Legacy open and completed pickup snapshots overlap")
    else:
        rows = fetch_rows(settings, url, endpoint)
    # Atomic, non-overwriting publication; a failed capture never becomes reusable.
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory, delete=False) as stream:
        temp = Path(stream.name)
        try:
            json.dump({"success": True, "totalCount": len(rows), "data": rows,
                       "snapshot": {"scope": scope, "capturedAt": datetime.now(timezone.utc).isoformat(),
                                    "sha256": rows_checksum(rows)}}, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
            os.link(temp, path)
        finally:
            temp.unlink(missing_ok=True)
    click.echo(f"Captured {len(rows):,} source rows; snapshot: {path}")
    return path
