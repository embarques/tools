"""Retain private, immutable PostgreSQL checkpoints for repeatable migration retries."""
from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import tempfile
import click

from pg2mongo.postgres_source import fetch_postgres_rows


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


def rows_checksum(rows):
    return sha256(json.dumps(rows, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


def postgres_input(settings, entity, explicit, configured, *, include_completed=False):
    """Read PostgreSQL automatically; retain optional explicit-file compatibility."""
    if explicit or configured:
        path = Path(explicit or configured).expanduser().resolve()
        click.echo(f"Using frozen {entity.replace('_', ' ')} source: {path}")
        return path
    scope = {"source": "postgresql", "mappingVersion": 1, "resource": entity,
             "includeCompleted": include_completed}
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
    click.echo(f"Reading {entity.replace('_', ' ')} from PostgreSQL")
    rows = fetch_postgres_rows(settings, entity, include_completed=include_completed)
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
