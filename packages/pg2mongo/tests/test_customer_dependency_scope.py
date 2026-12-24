"""Scoped/full customer sourcing regressions; no live databases or network calls."""
import json
from unittest.mock import MagicMock

import pytest

from pg2mongo import customer_scope, postgres_source, source_snapshot
from pg2mongo.config import Settings
from pg2mongo.customer_import import import_customers
from pg2mongo.transfer import customer


def settings_for(tmp_path):
    return Settings(postgres={"server": "source", "db": "legacy", "username": "reader", "password": "private",
                              "schema_name": 'tenant"schema'},
                    mongo={"uri": "mongodb://localhost", "db": "tenant", "company_id": "abc"},
                    transfer={"snapshot_dir": str(tmp_path / "snapshots")})


def pickup(identifier, sender, receiver=None, *, completed=False, day="2026-10-01"):
    return {"id": identifier, "sender_id": sender, "receiver_id": receiver,
            "completed": completed, "pickup_date": day}


def test_full_scope_includes_both_invoice_parties_and_open_pickup_parties(tmp_path, monkeypatch):
    settings = settings_for(tmp_path)
    connection = MagicMock()
    connection.__enter__.return_value = connection
    cursor = connection.cursor.return_value.__enter__.return_value
    cursor.fetchmany.side_effect = [[{"id": 1, "sender_id": 10, "receiver_id": 11},
                                    {"id": 2, "sender_id": 20, "receiver_id": 21}], []]
    monkeypatch.setattr(customer_scope, "connect_postgres", lambda settings: connection)
    monkeypatch.setattr(customer_scope, "read_pickup_extract", lambda path: (
        [pickup(1, 11, 30), pickup(2, 99, completed=True)], "frozen-pickups"))
    window = ("2026-11-01 00:00:00.000000+0000", "2026-12-24 23:59:59.999999+0000")
    ids, scope = customer_scope.full_customer_scope(settings, window, tmp_path / "pickups.json", invoice_limit=2)
    assert ids == [10, 11, 20, 21, 30]
    assert scope["invoiceCustomers"] == 4 and scope["pickupCustomers"] == 2
    assert scope["customerCount"] == 5
    assert scope["pickupSnapshotSHA256"] == "frozen-pickups"
    query, params = cursor.execute.call_args.args
    assert '"tenant""schema"."vwinvoice_api"' in query.as_string()
    assert "v.is_void = FALSE AND v.registration = 'completed'" in query.as_string()
    assert "ORDER BY v.time_modified ASC, v.id ASC" in query.as_string()
    assert params == (*window, 2)
    connection.execute.assert_any_call("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")


def test_pickup_scope_matches_dates_and_completed_option():
    from datetime import date
    rows = [pickup(1, 10, 11, day="2026-11-01"), pickup(2, 20, completed=True, day="2026-11-30"),
            pickup(3, 30, day="2026-10-31"), pickup(4, 40, day="invalid")]
    assert customer_scope.pickup_customer_ids(rows, start=date(2026, 11, 1), end=date(2026, 11, 30)) == {10, 11}
    assert customer_scope.pickup_customer_ids(rows, include_completed=True,
        start=date(2026, 11, 1), end=date(2026, 11, 30)) == {10, 11, 20}


def test_scoped_snapshot_never_reuses_full_customer_snapshot(tmp_path, monkeypatch):
    settings = settings_for(tmp_path)
    def fetch(settings, entity, **kwargs):
        rows = [{"id": 1}, {"id": 2}]
        return [r for r in rows if r["id"] in kwargs["customer_ids"]] if "customer_ids" in kwargs else rows
    monkeypatch.setattr(source_snapshot, "fetch_postgres_rows", fetch)
    full = source_snapshot.postgres_input(settings, "customer", None, "")
    scoped = source_snapshot.postgres_input(settings, "customer", None, "", customer_ids=[2],
                                             customer_scope={"selection": "invoice-and-pickup-customers"})
    assert full != scoped
    assert [r["id"] for r in json.loads(full.read_text())["data"]] == [1, 2]
    assert [r["id"] for r in json.loads(scoped.read_text())["data"]] == [2]


def test_explicit_full_extract_is_filtered_without_overwriting_it(tmp_path, monkeypatch):
    settings = settings_for(tmp_path)
    path = tmp_path / "all-customers.json"
    original = json.dumps({"success": True, "totalCount": 3, "data": [{"id": 1}, {"id": 2}, {"id": 3}]})
    path.write_text(original)
    fetch = MagicMock(side_effect=AssertionError("frozen override must not query PostgreSQL"))
    monkeypatch.setattr(source_snapshot, "fetch_postgres_rows", fetch)
    scoped = source_snapshot.postgres_input(settings, "customer", str(path), "", customer_ids=[1, 3],
                                             customer_scope={"selection": "invoice-and-pickup-customers"})
    assert [row["id"] for row in json.loads(scoped.read_text())["data"]] == [1, 3]
    assert path.read_text() == original
    fetch.assert_not_called()


def test_missing_required_customer_fails_before_publishing_checkpoint(tmp_path, monkeypatch):
    settings = settings_for(tmp_path)
    monkeypatch.setattr(source_snapshot, "fetch_postgres_rows", lambda *a, **k: [{"id": 1}])
    with pytest.raises(ValueError, match="missing or duplicate"):
        source_snapshot.postgres_input(settings, "customer", None, "", customer_ids=[1, 2], customer_scope={})
    assert not list((tmp_path / "snapshots").glob("**/*.json"))


def test_standalone_customer_input_keeps_full_source_default(tmp_path, monkeypatch):
    settings = settings_for(tmp_path)
    path = tmp_path / "source.json"
    fetch = MagicMock(return_value=path)
    monkeypatch.setattr(customer, "postgres_input", fetch)
    monkeypatch.setattr(customer, "read_customer_extract", lambda path: [])
    assert customer.customer_input(settings, None) == path
    fetch.assert_called_once_with(settings, "customer", None, "")


def test_empty_dependency_set_is_successful_without_target_writes(tmp_path):
    path = tmp_path / "empty.json"
    path.write_text(json.dumps({"success": True, "totalCount": 0, "data": []}))
    db = MagicMock()
    report = import_customers(db, "company", path, tmp_path / "report.json", dry_run=False)
    assert not report["blocked"] and report["committed"] == 0
    db.create_collection.assert_not_called()
    db.client.start_session.assert_not_called()


def test_postgres_customer_filter_is_parameterized_and_scoped(tmp_path, monkeypatch):
    settings = settings_for(tmp_path)
    connection = MagicMock()
    connection.__enter__.return_value = connection
    setup, rows = MagicMock(), MagicMock()
    connection.cursor.side_effect = [setup, rows]
    rows.__enter__.return_value.fetchmany.side_effect = [[], []]
    monkeypatch.setattr(postgres_source, "connect_postgres", lambda settings: connection)
    assert postgres_source.fetch_postgres_rows(settings, "customer", customer_ids=[10, 20]) == []
    query, params = rows.__enter__.return_value.execute.call_args.args
    assert "WHERE c.id = ANY(%s)" in query.as_string()
    assert '"tenant""schema"."customer"' in query.as_string()
    assert params == ([10, 20],)


def test_same_metadata_with_different_required_ids_has_distinct_checkpoints(tmp_path, monkeypatch):
    settings = settings_for(tmp_path)
    monkeypatch.setattr(source_snapshot, "fetch_postgres_rows", lambda settings, entity, **kw: [{"id": key} for key in kw["customer_ids"]])
    first = source_snapshot.postgres_input(settings, "customer", None, "", customer_ids=[1], customer_scope={})
    second = source_snapshot.postgres_input(settings, "customer", None, "", customer_ids=[2], customer_scope={})
    assert first != second
