"""Opt-in transaction tests on the disposable local replica set only."""
import os
from datetime import datetime, timezone
from unittest.mock import MagicMock

from bson import ObjectId
import pytest
from pymongo import MongoClient
from pymongo.errors import DuplicateKeyError

from pg2mongo.builders.invoice_detail_build import build_invoice_detail_doc, build_barcode_doc
from pg2mongo.builders.journal_build import build_journal_transactions
from pg2mongo.transfer.invoice import _process_single_invoice
from pg2mongo.readiness import audit_target


@pytest.fixture
def target():
    if os.environ.get('RUN_INTEGRATION_TESTS') != 'true':
        pytest.skip('requires isolated MongoDB')
    assert os.environ.get('APP_ENV') == 'codex'
    uri = os.environ['EMSYS_BOOTSTRAP_TEST_URI']
    assert uri.startswith('mongodb://127.0.0.1:27219/')
    client = MongoClient(uri)
    db = client['emsys_codex_test']
    assert all(db[name].count_documents({}) == 0 for name in db.list_collection_names())
    try:
        yield client, db
    finally:
        client.drop_database('emsys_codex_test')
        client.close()


def test_invoice_repeat_and_rollback_with_real_transactions(target, monkeypatch):
    client, db = target
    sender = ObjectId()
    db.customers.insert_one({'_id': sender, 'legacyCustomerId': 7})
    db.invoices.create_index('number', unique=True)
    stamp = datetime(2020, 1, 1, tzinfo=timezone.utc)
    row = {'id': 10, 'number': 'TEST-10', 'sender.id': 7, 'invoice_date': stamp,
           'time_created': stamp, 'time_modified': stamp, 'driver_id': 5, 'user_id': 9}
    def details(*a, **kw):
        doc = build_invoice_detail_doc(1, {'quantity': 1, 'labels': 1, 'price': 10, 'amount': 10})
        doc['barcodes'] = [build_barcode_doc({'barcode.id': 1, 'barcode.number': 'LABEL-1'})]
        return [doc]
    monkeypatch.setattr('pg2mongo.builders.invoice_detail_build.load_invoice_details', details)
    common = {'transaction_id': 8, 'invoice_id': 10, 'trans_date': stamp}
    journals = build_journal_transactions([dict(common, id=1, account_chart_id=1, debit=10),
                                          dict(common, id=2, account_chart_id=2, credit=10)])
    def process(source):
        _process_single_invoice(None, client, db.name, db.invoices, source, False, False, MagicMock(), {10: journals})
    process(row)
    invoice = db.invoices.find_one({})
    before = db.invoice_details.find_one({})
    barcode = db.barcodes.find_one({})
    process(row)
    assert db.invoices.count_documents({}) == db.invoice_details.count_documents({}) == db.barcodes.count_documents({}) == db.journals.count_documents({}) == 1
    assert db.invoices.find_one({})['_id'] == invoice['_id']
    assert db.invoice_details.find_one({})['_id'] == before['_id']
    assert db.barcodes.find_one({})['barcodeId'] == barcode['barcodeId']
    assert db.journals.find_one({})['version'] == 1
    assert db.journals.find_one({})['reconciliationStatus'] == 'OUTSTANDING'
    db.journals.update_one({}, {'$set': {'version': 3, 'reconciliationStatus': 'RECONCILED'}})
    with pytest.raises(ValueError, match='lifecycle activity'):
        process(row)
    assert db.journals.find_one({})['version'] == 3
    assert db.invoices.find_one({})['updatedAt'] == stamp.replace(tzinfo=None)
    # A barcode owned by another invoice aborts the full second invoice.
    with pytest.raises(DuplicateKeyError):
        process(dict(row, id=11, number='TEST-11'))
    assert db.invoices.count_documents({}) == 1
    assert db.barcodes.find_one({})['invoice']['_id'] == invoice['_id']


def test_target_gate_checks_every_account_reference_and_admin_grant(target):
    _, db = target
    db.permissions.insert_many([{'_id': 1}, {'_id': 2}])
    db.roles.insert_one({'_id': 1, 'active': True, 'permissions': [{'_id': 1}, {'_id': 2}]})
    db.users.insert_one({'_id': 1, 'uid': 'fixture', 'active': True, 'role': {'_id': 1}, 'branch': {'_id': 1}})
    db.branches.insert_one({'_id': 1})
    db.employees.insert_one({'_id': 1, 'active': True, 'user': {'_id': 1}})
    db.chart_accounts.insert_one({'_id': 1})
    db.barcode_statuses.insert_one({'_id': 1})
    db.invoices.create_index('number', unique=True)
    db.journals.insert_one({'accounts': [{'_id': 1, 'debit': 10}, {'_id': 2, 'credit': 10}],
                           'version': 1, 'transactionStatus': 'ACTIVE',
                           'reconciliationStatus': 'OUTSTANDING', 'clearanceStatus': 'NOT_REQUIRED'})
    assert any('accounts._id' in e for e in audit_target(db, 'fixture'))
    db.chart_accounts.insert_one({'_id': 2})
    assert audit_target(db, 'fixture') == []
    db.roles.update_one({}, {'$set': {'permissions': [{'_id': 1}]}})
    assert any('missing 1 permissions' in e for e in audit_target(db, 'fixture'))
