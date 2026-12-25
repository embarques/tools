from unittest.mock import MagicMock
from click.testing import CliRunner
import click
import pytest

from pg2mongo.readiness import setup_errors, administrator_errors, dangling_count
from pg2mongo.builders.invoice_build import build_invoice_doc
from pg2mongo.builders.journal_build import build_journal_transactions
from pg2mongo.admin import ensure_business_indexes


def test_digitizer_is_never_invented_as_supervisor():
    doc = build_invoice_doc({'id': 1, 'cost': 0, 'discount': 0, 'payment': 0, 'balance': 0, 'user_id': 9, 'user.name': 'Digitizer'})
    assert doc['createdBy']['_id'] == 9
    assert 'receivedBy' not in doc and 'supervisor' not in doc


def test_setup_does_not_add_legacy_business_uniqueness_or_drop_indexes():
    db = MagicMock()
    ensure_business_indexes(db)
    for call in db.method_calls:
        assert 'drop' not in str(call)
    assert db['customers'].create_indexes.call_count == 0
    assert db['users'].create_indexes.call_count == 0
    with pytest.raises(ValueError, match='disabled'):
        ensure_business_indexes(db, drop_existing=True)


def test_setup_requires_api_seed_and_unique_invoice_number_index():
    db = MagicMock()
    db.__getitem__.return_value.find_one.return_value = None
    db.__getitem__.return_value.index_information.return_value = {}
    assert len(setup_errors(db)) == 5


def test_admin_missing_permissions_branch_and_employee_is_rejected():
    db = MagicMock()
    def collection(name):
        coll = MagicMock()
        if name == 'users':
            coll.find.return_value.limit.return_value = [{'_id': 2, 'uid': 'uid', 'active': True, 'role': {'_id': 1}}]
        elif name == 'roles':
            coll.find_one.return_value = {'active': True, 'permissions': [{'_id': 1}]}
        elif name == 'permissions':
            coll.find.return_value = [{'_id': 1}, {'_id': 2}]
        elif name == 'employees':
            coll.count_documents.return_value = 0
        return coll
    db.__getitem__.side_effect = collection
    errors = administrator_errors(db, 'uid')
    assert len(errors) == 3
    assert 'missing 1 permissions' in errors[0]


def test_all_stops_before_dependent_entities_after_error(monkeypatch):
    import importlib
    module = importlib.import_module('pg2mongo.transfer.all')
    called = []
    @click.command()
    def broken(**kwargs):
        called.append('broken')
        raise ValueError('source failure')
    @click.command()
    def dependent(**kwargs):
        called.append('dependent')
    monkeypatch.setattr(module, 'TRANSFER_STEPS', [('branch', broken), ('user', dependent)])
    result = CliRunner().invoke(module.all_cmd)
    assert result.exit_code != 0
    assert called == ['broken']


def test_contract_supports_new_inline_fields():
    from pg2mongo.contract import validate_document
    validate_document('barcode', {'voidReason': 'Retained history'})
    validate_document('user', {'loginWindows': [{'days': ['mon'], 'startTime': '08:00', 'endTime': '17:00'}]})
    with pytest.raises(ValueError):
        validate_document('user', {'branch': {'code': 'obsolete'}})


def test_source_audit_exits_nonzero_for_excluded_rows(monkeypatch):
    from pg2mongo import source_audit as module
    connection = MagicMock()
    connection.cursor.return_value.__enter__.return_value.__iter__.return_value = iter([
        {'category': 'voided invoices', 'count': 1},
        {'category': 'non-completed invoices', 'count': 0},
        {'category': 'journal rows excluded from invoice transfer', 'count': 2},
    ])
    monkeypatch.setattr(module, 'resolve_settings_from_ctx', lambda ctx: object())
    monkeypatch.setattr(module, 'connect_postgres', lambda settings: connection)
    result = CliRunner().invoke(module.audit_source_cmd)
    assert result.exit_code == 1
    assert 'voided invoices: 1' in result.output
    assert 'outside the transfer scope' in result.output
    connection.close.assert_called_once()


def test_journal_state_is_initial_only_and_bank_approvals_are_not_invented():
    from pg2mongo.builders.journal_sync import upsert_invoice_journals
    from bson import ObjectId
    from datetime import datetime, timezone
    common = {'trans_date': datetime(2020, 1, 1, tzinfo=timezone.utc), 'transaction_id': 1, 'payment_method_payment_type': 'CHECK', 'transaction_type_description': 'PAYMENT'}
    docs = build_journal_transactions([dict(common, id=1, account_chart_id=1, debit=1),
                                       dict(common, id=2, account_chart_id=2, credit=1)])
    client = MagicMock()
    collections = {name: MagicMock() for name in ('journals', 'accounts', 'branches')}
    client['fixture'].__getitem__.side_effect = collections.__getitem__
    collections['accounts'].find.return_value.__enter__.return_value = iter([
        {'_id': 1, 'name': 'CASH ON HAND', 'type': 'ASSET'},
        {'_id': 2, 'name': 'ACCOUNTS RECEIVABLE', 'type': 'ASSET'},
    ])
    upsert_invoice_journals(client, 'fixture', ObjectId(), docs, invoice_doc={'branch': {'_id': 1}})
    update = client['fixture']['journals'].update_one.call_args.args[1]
    assert '$set' not in update
    assert update['$setOnInsert']['version'] == 1
    assert update['$setOnInsert']['clearanceStatus'] == 'NOT_REQUIRED'
    assert update['$setOnInsert']['invoicePaymentApplied'] is True
    assert update['$setOnInsert']['clearingRequired'] is False
    assert update['$setOnInsert']['reconciledAt'] is None
    assert update['$setOnInsert']['clearedAt'] is None


def test_pickup_resync_keeps_existing_id_out_of_set():
    from pg2mongo.pickup_import import write_pickup
    from datetime import datetime, timezone
    from bson import ObjectId
    db = MagicMock()
    coll = db['pickups']
    doc = {'legacyPickupId': 42, 'completed': False, 'purpose': 'Pickup',
           'createdAt': datetime(2020, 1, 1, tzinfo=timezone.utc),
           'comments': [], 'receivers': [], 'sender': {'_id': ObjectId()}}
    coll.find.return_value = [{'_id': 17, 'legacyPickupId': 42}]
    coll.find_one.return_value = {'_id': 17, **doc}
    coll.update_one.return_value.matched_count = 1
    session = object()
    assert write_pickup(db, doc, {}, session=session) == (17, 'updated')
    query, update = coll.update_one.call_args.args
    assert query['_id'] == 17 and query['legacyPickupId'] == 42
    assert '_id' not in update['$set'] and 'legacyPickupId' not in update['$set']
    assert coll.update_one.call_args.kwargs['session'] is session
    coll.update_one.reset_mock()
    coll.find.return_value = [{'_id': 17, 'legacyPickupId': 42, 'completed': True}]
    assert write_pickup(db, doc, {}, session=session) == (17, 'unchangedClosed')
    coll.update_one.assert_not_called()


def test_current_invoice_comment_storage_shape():
    from datetime import datetime, timezone
    from bson import ObjectId
    from pg2mongo.contract import validate_document
    validate_document('invoice', {'comments': [{
        'id': ObjectId(), 'description': 'Historical note',
        'createdAt': datetime.now(timezone.utc),
        'createdBy': {'_id': 1, 'name': 'Reviewer'},
    }]})
