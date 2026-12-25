"""Opt-in transaction tests on the disposable local replica set only."""
import os
from datetime import datetime, timezone

from bson import ObjectId
import pytest
from pymongo import MongoClient

from pg2mongo.builders.invoice_detail_build import build_invoice_detail_doc, build_barcode_doc
from pg2mongo.builders.journal_build import build_journal_transactions
from pg2mongo.invoice_import import apply_invoice
from pg2mongo.builders.invoice_build import build_invoice_doc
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


def test_invoice_repeat_and_rollback_with_real_transactions(target):
    client, db = target
    sender = ObjectId()
    db.customers.insert_one({'_id': sender, 'legacyCustomerId': 7})
    db.branches.insert_one({'_id': 1})
    db.employees.insert_one({'_id': 42})
    db.users.insert_one({'_id': 9})
    company = str(ObjectId())
    db.legacy_employee_id_mappings.insert_one({'_id': {'companyId': company, 'sourceSystem': 'tenares', 'legacyEmployeeId': 5}, 'emsysEmployeeId': 42})
    db.barcode_statuses.insert_one({'_id': 1, 'name': 'ALM-NY'})
    db.accounts.insert_many([{'_id': 1, 'name': 'CASH ON HAND', 'type': 'ASSET'},
                                   {'_id': 2, 'name': 'ACCOUNTS RECEIVABLE', 'type': 'ASSET'}])
    db.invoices.create_index('number', unique=True)
    stamp = datetime(2020, 1, 1, tzinfo=timezone.utc)
    row = {'id': 10, 'number': 'TEST-10', 'sender.id': 7, 'invoice_date': stamp,
           'time_created': stamp, 'time_modified': stamp, 'driver_id': 5, 'user_id': 9, 'branch_id': 1, 'cost': 10, 'discount': 0, 'payment': 10, 'balance': 0}
    def details(*a, **kw):
        doc = build_invoice_detail_doc(1, {'description': 'Box', 'quantity': 1, 'labels': 1, 'price': 10, 'amount': 10})
        doc['barcodes'] = [build_barcode_doc({'barcode.id': 1, 'barcode.number': 'LABEL-1', 'barcode.status_id': 1, 'barcode.status_name': 'ALM-NY'})]
        return [doc]
    common = {'transaction_id': 8, 'invoice_id': 10, 'trans_date': stamp, 'branch_id': 1, 'transaction_type_description': 'PAYMENT'}
    journals = build_journal_transactions([dict(common, id=1, account_chart_id=1, debit=10),
                                          dict(common, id=2, account_chart_id=2, credit=10)])
    def process(source):
        prior = db.invoices.find_one({'legacyInvoiceId': source['id']})
        header = build_invoice_doc(source, {7: sender})
        header['supervisor'] = {'_id': 42, 'name': 'Supervisor'}
        record = {'header': header, 'invoiceId': prior['_id'] if prior else ObjectId(),
                  'existing': bool(prior), 'details': details(), 'journals': journals}
        with client.start_session() as session, session.start_transaction():
            apply_invoice(db, record, session)
    process(row)
    invoice = db.invoices.find_one({})
    assert invoice['supervisor']['_id'] == 42
    assert 'receivedBy' not in invoice
    before = db.invoice_details.find_one({})
    barcode = db.barcodes.find_one({})
    process(row)
    assert db.invoices.count_documents({}) == db.invoice_details.count_documents({}) == db.barcodes.count_documents({}) == db.journals.count_documents({}) == 1
    assert db.invoices.find_one({})['_id'] == invoice['_id']
    assert db.invoice_details.find_one({})['_id'] == before['_id']
    assert db.barcodes.find_one({})['barcodeId'] == barcode['barcodeId']
    assert db.journals.find_one({})['version'] == 1
    assert db.journals.find_one({})['invoicePaymentApplied'] is True
    assert db.journals.find_one({})['clearingRequired'] is False
    assert db.invoices.find_one({})['payment'] == 10
    assert db.invoices.find_one({})['balance'] == 0
    assert db.journals.find_one({})['reconciliationStatus'] == 'OUTSTANDING'
    # Failure after header/detail writes must roll the entire invoice back.
    db.accounts.update_one({'_id': 1}, {'$set': {'nonPosting': True}})
    with pytest.raises(ValueError, match='posting account'):
        process(dict(row, paid_region='rollback-fixture'))
    assert db.invoices.find_one({})['cost'] == 10
    assert db.invoices.find_one({})['paidRegion'] == ''
    assert db.invoice_details.find_one({})['_id'] == before['_id']
    assert db.barcodes.find_one({})['barcodeId'] == barcode['barcodeId']
    db.accounts.update_one({'_id': 1}, {'$set': {'nonPosting': False}})
    db.journals.update_one({}, {'$set': {'version': 3, 'reconciliationStatus': 'RECONCILED'}})
    with pytest.raises(ValueError, match='lifecycle activity'):
        process(row)
    assert db.journals.find_one({})['version'] == 3
    assert db.invoices.find_one({})['updatedAt'] == stamp.replace(tzinfo=None)
    # A barcode owned by another invoice aborts the full second invoice.
    with pytest.raises(ValueError, match='another invoice|conflicting catalog ownership'):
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
    db.accounts.insert_one({'_id': 1})
    db.barcode_statuses.insert_one({'_id': 1})
    db.invoices.create_index('number', unique=True)
    db.journals.insert_one({'accounts': [{'_id': 1, 'debit': 10}, {'_id': 2, 'credit': 10}],
                           'version': 1, 'transactionStatus': 'ACTIVE',
                           'reconciliationStatus': 'OUTSTANDING', 'clearanceStatus': 'NOT_REQUIRED'})
    assert any('accounts._id' in e for e in audit_target(db, 'fixture'))
    db.accounts.insert_one({'_id': 2})
    assert audit_target(db, 'fixture') == []
    db.roles.update_one({}, {'$set': {'permissions': [{'_id': 1}]}})
    assert any('missing 1 permissions' in e for e in audit_target(db, 'fixture'))


def test_reference_queries_do_not_resolve_another_tenants_records(target):
    from pg2mongo.references import validate_reference_batch, resolve_journal_accounts
    _, tenant_a = target
    # Both databases exist only inside the disposable local test container.
    tenant_b = tenant_a.client['emsys_dev']
    assert tenant_b.name in {'emsys_dev', 'emsys_codex_test'}
    assert tenant_b.list_collection_names() == []
    oid = ObjectId()
    try:
        tenant_b.customers.insert_one({'_id': oid})
        tenant_b.accounts.insert_one({'_id': 1, 'name': 'CASH ON HAND', 'type': 'ASSET'})
        with pytest.raises(ValueError, match='unresolved tenant'):
            validate_reference_batch(tenant_a, 'invoice', [{'sender': {'_id': oid}}])
        with pytest.raises(ValueError, match='missing'):
            resolve_journal_accounts(tenant_a, [{'accounts': [{'_id': 1}]}])
        validate_reference_batch(tenant_b, 'invoice', [{'sender': {'_id': oid}}])
        assert tenant_a.customers.count_documents({}) == 0
    finally:
        tenant_a.client.drop_database('emsys_dev')


def test_reference_validation_query_budget_on_representative_batch(target):
    import time
    from pymongo.monitoring import CommandListener
    from pg2mongo.references import validate_reference_batch

    class QueryCount(CommandListener):
        def __init__(self):
            self.finds = 0

        def started(self, event):
            if event.command_name == 'find':
                self.finds += 1

        def succeeded(self, event):
            pass

        def failed(self, event):
            pass

    _, db = target
    ids = [ObjectId() for _ in range(1200)]
    db.customers.insert_many([{'_id': oid} for oid in ids])
    counter = QueryCount()
    client = MongoClient(os.environ['EMSYS_BOOTSTRAP_TEST_URI'], event_listeners=[counter])
    try:
        start = time.perf_counter()
        validate_reference_batch(client[db.name], 'invoice', [{'sender': {'_id': oid}} for oid in ids])
        elapsed = (time.perf_counter() - start) * 1000
        assert counter.finds == 3
        plan = db.customers.find({'_id': {'$in': ids[:500]}}, {'_id': 1}).explain()
        assert 'IXSCAN' in str(plan)
        print(f'Reference validation: 1200 references, {counter.finds} indexed find queries, {elapsed:.2f} ms (local synthetic fixture)')
    finally:
        client.close()


def test_model_audit_allows_api_pending_invoice_without_detail_references(target):
    from pg2mongo.readiness import audit_models
    _, db = target
    db.invoices.insert_one({'number': 'PENDING-1', 'registration': 'PENDING', 'invoiceDetails': []})
    assert audit_models(db) == []


def test_exact_historical_number_variants_keep_distinct_source_identities(target):
    from pg2mongo.invoice_identity import existing_invoice
    _, db = target
    db.invoices.create_index('number',unique=True)
    one,two = ObjectId(),ObjectId()
    db.invoices.insert_many([{'_id':one,'legacyInvoiceId':101,'number':'TEST-101'},
                             {'_id':two,'legacyInvoiceId':102,'number':' TEST-101'}])
    for _ in range(2):
        assert existing_invoice(db,101,'TEST-101')['_id'] == one
        assert existing_invoice(db,102,' TEST-101')['_id'] == two
    assert db.invoices.count_documents({}) == 2
    with pytest.raises(ValueError,match='different or native'):
        existing_invoice(db,999,'TEST-101')


def test_historical_moved_barcode_keeps_delivery_and_container_owners(target):
    from pg2mongo.invoice_identity import SnapshotDirectory
    _, db = target
    db.containers.insert_many([{'_id':1,'name':'1-26'},{'_id':2,'name':'2-26'}])
    db.barcode_statuses.insert_one({'_id':1,'name':'ALM-NY'})
    db.deliveries.insert_one({'_id':10,'name':'1-2-26','container':{'_id':2}})
    piece = {'number':'TEST-BARCODE-1','container':{'_id':1,'name':'1-26'},
             'delivery':{'_id':10,'name':'1-2-26'},'status':{'_id':1,'name':'ALM-NY'}}
    SnapshotDirectory(db).pieces([{'barcodes':[piece]}],{})
    assert piece['container']['_id'] == 1
    assert piece['delivery']['_id'] == 10


def test_custom_posting_account_lock_is_atomic_and_replay_safe(target):
    from pg2mongo.builders.journal_sync import upsert_invoice_journals
    client,db=target
    db.accounts.insert_many([{'_id':1,'name':'CASH ON HAND','type':'ASSET'},
                              {'_id':31,'name':'CUSTOM RECEIVABLE','type':'ASSET'}])
    db.branches.insert_one({'_id':1})
    stamp=datetime(2026,11,1,tzinfo=timezone.utc)
    common={'transaction_id':7,'transaction_type_description':'PAYMENT','trans_date':stamp,'branch_id':1}
    journals=build_journal_transactions([dict(common,id=1,account_chart_id=1,debit=10),
                                         dict(common,id=2,account_chart_id=31,credit=10)])
    invoice_id=ObjectId()
    def write(session):
        upsert_invoice_journals(client,db.name,invoice_id,journals,session=session,invoice_doc={'branch':{'_id':1}})
    with client.start_session() as session:
        with pytest.raises(RuntimeError,match='force rollback'):
            with session.start_transaction():
                write(session)
                raise RuntimeError('force rollback')
    assert db.journals.count_documents({})==0
    assert 'hasPostedJournal' not in db.accounts.find_one({'_id':31})
    for _ in range(2):
        with client.start_session() as session,session.start_transaction():write(session)
    assert db.journals.count_documents({})==1
    assert db.accounts.find_one({'_id':31})['hasPostedJournal'] is True
