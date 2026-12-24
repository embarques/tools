"""Regression cases for direct PostgreSQL sources; no real database access."""
from datetime import date
from decimal import Decimal
from unittest.mock import MagicMock

import pytest

from pg2mongo import postgres_source
from pg2mongo.config import Settings
from pg2mongo.invoice_description_import import source_item


def test_dates_and_money_survive_checkpoint_without_float_conversion():
    row = postgres_source.source_row("container", {
        "id": 1, "departure_date": date(2026, 11, 1), "cost": Decimal("9007199254740993.01"),
    })
    assert row["departure_date"] == "2026-11-01"
    assert row["cost"] == "9007199254740993.01"
    assert source_item({"id": 1, "description": "Box", "price": "10.25"})["price"] == 10.25


@pytest.mark.parametrize("entity,row", [
    ("customer", {"id": 1, "address_id": 2, "_source_address_id": None}),
    ("pickup", {"id": 1, "sender_address_id": 2, "_source_sender_address_id": None}),
])
def test_dangling_or_foreign_party_address_blocks_source(entity, row):
    with pytest.raises(ValueError, match="unresolved"):
        postgres_source.source_row(entity, row)


def test_source_is_read_only_batched_and_schema_qualified(monkeypatch):
    settings = Settings(
        postgres={"server": "source", "db": "legacy", "username": "reader", "password": "private",
                  "schema_name": 'tenant"schema'},
        mongo={"uri": "mongodb://localhost", "db": "target"},
    )
    connection = MagicMock()
    setup, source = MagicMock(), MagicMock()
    connection.cursor.side_effect = [setup, source]
    source.__enter__.return_value.fetchmany.side_effect = [[{"id": 1, "name": "Employee"}], []]
    monkeypatch.setattr(postgres_source, "connect_postgres", lambda settings: connection)
    connection.__enter__.return_value = connection
    assert postgres_source.fetch_postgres_rows(settings, "employee") == [{"id": 1, "name": "Employee"}]
    assert setup.__enter__.return_value.execute.call_args_list[0].args == (
        "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY",)
    query = source.__enter__.return_value.execute.call_args.args[0]
    assert '"tenant""schema"."employee"' in query.as_string()
    source.__enter__.return_value.fetchmany.assert_called_with(1000)


@pytest.mark.parametrize("rows", [[{"id": 1}, {"id": 1}], [{"id": 2}, {"id": 1}], [{"id": 0}]])
def test_bad_source_identity_cannot_be_published(monkeypatch, rows):
    settings = Settings(
        postgres={"server": "source", "db": "legacy", "username": "reader", "password": "private"},
        mongo={"uri": "mongodb://localhost", "db": "target"},
    )
    connection = MagicMock()
    connection.__enter__.return_value = connection
    connection.cursor.return_value.__enter__.return_value.fetchmany.side_effect = [rows, []]
    monkeypatch.setattr(postgres_source, "connect_postgres", lambda settings: connection)
    with pytest.raises(ValueError, match="source ID"):
        postgres_source.fetch_postgres_rows(settings, "employee")
