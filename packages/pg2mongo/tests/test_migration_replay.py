"""Replay safety regressions. These fixtures never connect to a database."""
from copy import deepcopy
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest
from bson import ObjectId

from pg2mongo import collections as cols
from pg2mongo.builders.income_statement_sync import upsert_income_statements
from pg2mongo.builders.journal_sync import review_journal_replay
from pg2mongo.customer_import import apply_group
from pg2mongo.invoice_identity import reserve_barcode_ids, review_invoice_finances
from pg2mongo.replay import same_source_value


def test_customer_replay_does_not_restore_a_balance_changed_after_review():
    db = MagicMock()
    customer = db[cols.CUSTOMERS]
    target = ObjectId()
    customer.find_one.return_value = {"_id": target, "legacyCustomerId": 9, "accountBalance": 40}
    with pytest.raises(ValueError, match="accountBalance"):
        apply_group(db, "company", {"canonicalLegacyCustomerId": 9, "legacyCustomerIds": [9]},
                    {"accountBalance": 50, "customerType": 1}, {"_id": target}, object())
    customer.update_one.assert_not_called()
    customer.insert_one.assert_not_called()


def test_customer_replay_preserves_balance_and_creation_audit_fields():
    db = MagicMock()
    customer, mappings = MagicMock(), MagicMock()
    db.__getitem__.side_effect = {cols.CUSTOMERS: customer, 'legacy_customer_id_mappings': mappings}.__getitem__
    target = ObjectId()
    customer.find_one.return_value = {"_id": target, "legacyCustomerId": 9, "accountBalance": 50}
    customer.update_one.return_value.matched_count = 1
    apply_group(db, "company", {"canonicalLegacyCustomerId": 9, "legacyCustomerIds": [9]},
                {"accountBalance": 50, "customerType": 1, "createdAt": "source", "createdBy": {"_id": 1}},
                {"_id": target}, object())
    fields = customer.update_one.call_args.args[1]["$set"]
    assert not {"accountBalance", "createdAt", "createdBy"} & fields.keys()


@pytest.mark.parametrize("field,value", [("payment", 20), ("balance", 80), ("isVoid", True),
                                         ("sender", {"_id": ObjectId()})])
def test_invoice_replay_rejects_financial_or_ownership_changes(field, value):
    source = {"cost": 100, "payment": 10, "discount": 0, "balance": 90, "surcharge": 0,
              "registration": "COMPLETED", "isVoid": False, "isArchive": False, "paidStatus": "OPEN",
              "sender": {"_id": ObjectId()}, "branch": {"_id": 1}}
    current = deepcopy(source)
    current[field] = value
    with pytest.raises(ValueError, match="differs"):
        review_invoice_finances(current, source)


def test_journal_replay_rejects_changed_amount_or_payment_application_flag():
    source = {"sourceId": "journal-transaction:7", "sourceSystem": "pg2mongo", "transactionAmount": 10,
              "invoicePaymentApplied": True, "accounts": [{"_id": 1, "debit": 10, "credit": 0}]}
    review_journal_replay(deepcopy(source), source)
    for field, value in (("transactionAmount", 20), ("invoicePaymentApplied", False)):
        current = dict(source, **{field: value})
        with pytest.raises(ValueError, match=field):
            review_journal_replay(current, source)


def test_statement_replay_never_reopens_or_overwrites_existing_summary():
    db_client = MagicMock()
    coll = db_client["tenant"][cols.INCOME_STATEMENTS]
    source = {"_id": 12, "status": "open", "summaryTotal": {"receipts": 10}}
    coll.find.return_value.__enter__.return_value = iter([dict(source, status="closed")])
    with patch("pg2mongo.builders.income_statement_sync.build_income_statement_doc", return_value=source), \
         patch("pg2mongo.builders.income_statement_sync.validate_record"), \
         patch("pg2mongo.builders.income_statement_sync.validate_reference_batch"):
        with pytest.raises(ValueError, match="status"):
            upsert_income_statements(None, db_client, "tenant", [{}])
    coll.bulk_write.assert_not_called()


def test_barcode_allocation_respects_reserved_counter_above_existing_rows():
    db = MagicMock()
    catalog, counter = MagicMock(), MagicMock()
    db.__getitem__.side_effect = {cols.BARCODES: catalog, cols.COUNTERS: counter}.__getitem__
    catalog.find_one.return_value = {"_id": 40}
    counter.find_one_and_update.return_value = {"sequenceValue": 102}
    session = object()
    assert reserve_barcode_ids(db, 2, session=session) == 100
    assert counter.update_one.call_args.args[1] == {"$max": {"sequenceValue": 40}}
    assert counter.find_one_and_update.call_args.args == (
        {"_id": "barcodes_id"}, {"$inc": {"sequenceValue": 2}})
    assert counter.find_one_and_update.call_args.kwargs["session"] is session


def test_exact_barcode_replay_allocates_no_ids():
    db = MagicMock()
    assert reserve_barcode_ids(db, 0, session=object()) == 0
    db.__getitem__.assert_not_called()


def test_replay_compares_source_timestamps_at_bson_millisecond_precision():
    source = datetime(2026, 11, 1, microsecond=123456, tzinfo=timezone.utc)
    assert same_source_value(source.replace(microsecond=123000, tzinfo=None), source)
    assert not same_source_value(source.replace(microsecond=124000), source)


def test_existing_statement_replay_is_insert_only():
    db_client = MagicMock()
    coll = db_client["tenant"][cols.INCOME_STATEMENTS]
    source = {"_id": 12, "status": "open", "summaryTotal": {"receipts": 10}}
    coll.find.return_value.__enter__.return_value = iter([deepcopy(source)])
    with patch("pg2mongo.builders.income_statement_sync.build_income_statement_doc", return_value=source), \
         patch("pg2mongo.builders.income_statement_sync.validate_record"), \
         patch("pg2mongo.builders.income_statement_sync.validate_reference_batch"):
        upsert_income_statements(None, db_client, "tenant", [{}])
    operations = coll.bulk_write.call_args.args[0]
    assert operations[0]._doc == {"$setOnInsert": source}


def test_unchanged_invoice_description_never_sends_an_audited_mutation(tmp_path):
    from pg2mongo.invoice_description_import import import_invoice_descriptions
    api = MagicMock()
    report = {"errors": [], "rows": [{"id": 7, "status": "unchanged", "errors": []}]}
    with patch("pg2mongo.invoice_description_import.read_extract", return_value=(b"source", [])), \
         patch("pg2mongo.invoice_description_import.plan_import", return_value=report), \
         patch("pg2mongo.invoice_description_import.write_report"):
        import_invoice_descriptions(api, "source.json", tmp_path / "report.json",
                                    dry_run=False, exclusions=())
    api.request.assert_not_called()
