"""Frozen, ordered PostgreSQL export in the Rust migration CLI batch format."""
from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path

from psycopg import Error as PostgresError, sql

from pg2mongo.employee_import import write_report
from pg2mongo.transfer.progress import progress_items
from pg2mongo.user_activity_import import MAX_BYTES, MAX_ROWS

# PostgreSQL's text extraction preserves numeric amount precision and the
# timestamp's source offset without Python float or timezone conversions.
EXPORT_SQL = """
SELECT a.id,
       to_jsonb(a)->>'time_created' AS time_created,
       COALESCE(to_jsonb(a)->>'description', '') AS description,
       COALESCE(to_jsonb(a)->>'description_for_user', '') AS description_for_user,
       COALESCE(to_jsonb(a)->>'origin', '') AS origin,
       to_jsonb(a)->>'amount' AS amount,
       COALESCE(to_jsonb(a)->>'user', '') AS "user",
       COALESCE(to_jsonb(a)->>'created_by', '') AS created_by,
       COALESCE(a.created_by_id, 0) AS created_by_id,
       u.username AS source_username
FROM {activity_table} a
LEFT JOIN {users_table} u ON u.id = a.created_by_id
"""


def write_batch(directory, number, encoded, first, last):
    raw = b"[" + b",".join(encoded) + b"]"
    path = directory / f"batch-{number:06d}.json"
    with path.open("xb") as stream:
        stream.write(raw)
    path.chmod(0o600)
    return {"file": path.name, "rows": len(encoded), "firstId": first, "lastId": last,
            "sha256": sha256(raw).hexdigest(), "bytes": len(raw)}


def export_user_activities(pg, output_dir, *, source_database, source_schema="public", start=None, end=None):
    try:
        return _export_user_activities(pg, output_dir, source_database=source_database,
                                       source_schema=source_schema, start=start, end=end)
    except PostgresError:
        raise ValueError("PostgreSQL activity export failed; check [postgres] schema and user_activity/auth_user table access") from None


def _export_user_activities(pg, output_dir, *, source_database, source_schema, start=None, end=None):
    """No source mutations; count and rows come from the same read-only snapshot."""
    if start and end and start > end:
        raise ValueError("Activity export start date must precede end date")
    directory = Path(output_dir).expanduser().resolve()
    directory.mkdir(mode=0o700, parents=True, exist_ok=False)
    conditions, params = [], []
    if start:
        conditions.append("a.time_created >= %s")
        params.append(start)
    if end:
        conditions.append("a.time_created <= %s")
        params.append(end)
    where = " WHERE " + " AND ".join(conditions) if conditions else ""
    activity_table = sql.Identifier(source_schema, "user_activity")
    export_query = sql.SQL(EXPORT_SQL).format(
        activity_table=activity_table, users_table=sql.Identifier(source_schema, "auth_user"))
    pg.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
    pg.execute("SET LOCAL statement_timeout = '60s'")
    with pg.cursor() as cursor:
        cursor.execute("SHOW TIME ZONE")
        timezone_name = next(iter(cursor.fetchone().values()))
        cursor.execute(sql.SQL("SELECT COUNT(*) AS count FROM {} a").format(activity_table) + sql.SQL(where), tuple(params))
        count = cursor.fetchone()["count"]
    manifest = {"format": "tenares-user-activities-v1", "sourceCount": count,
                "scope": {"sourceDatabase": source_database, "schema": source_schema, "table": "user_activity",
                          "dateField": "time_created", "from": start, "to": end,
                          "postgresTimezone": timezone_name, "snapshot": "REPEATABLE READ READ ONLY",
                          "exportedAt": datetime.now(timezone.utc).isoformat()}, "batches": []}
    encoded, size, previous, first, exported = [], 2, 0, None, 0
    with pg.cursor(name="pg2mongo_user_activity_export") as cursor:
        cursor.execute(export_query + sql.SQL(where + " ORDER BY a.id"), tuple(params))
        for record in progress_items(cursor, label="User activity source", total=count):
            row = dict(record)
            source_username = row.pop("source_username", None)
            if not row["user"].strip() and not row["created_by"].strip() and source_username:
                row["user"] = source_username
            key = row["id"]
            if type(key) is not int or not previous < key <= 2**63 - 1:
                raise ValueError("Source activity ids are not positive and strictly ascending")
            stamp = datetime.fromisoformat(str(row.get("time_created") or "").strip())
            if stamp.tzinfo is None:
                raise ValueError(f"Source activity {key} has no timestamp offset; obtain a timezone-qualified export")
            data = json.dumps(row, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
            if len(data) + 2 > MAX_BYTES:
                raise ValueError(f"Source activity {key} exceeds the API batch byte limit")
            if encoded and (len(encoded) == MAX_ROWS or size + len(data) + 1 > MAX_BYTES):
                manifest["batches"].append(write_batch(directory, len(manifest["batches"]) + 1, encoded, first, previous))
                encoded, size, first = [], 2, None
            if first is None:
                first = key
            size += len(data) + bool(encoded)
            encoded.append(data)
            previous = key
            exported += 1
    if encoded:
        manifest["batches"].append(write_batch(directory, len(manifest["batches"]) + 1, encoded, first, previous))
    if exported != count:
        raise ValueError("Activity source count differs from frozen snapshot export")
    write_report(directory / "manifest.json", manifest)
    return manifest
