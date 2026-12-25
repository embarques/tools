from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import Mock

from bson import ObjectId
import pytest

from pg2mongo import contract as api
from pg2mongo.builders.customer_build import build_customer_doc
from pg2mongo.builders.delivery_build import build_delivery_doc
from pg2mongo.builders.pickup_build import build_pickup_doc
from pg2mongo.builders.user_build import build_user_doc
from pg2mongo.builders.journal_build import build_journal_transactions
from pg2mongo.references import customer_ids_for_rows


def test_reviewed_contract_matches_local_api():
    # This test intentionally fails after relevant API source changes.
    api.check_api_contract()


def test_explicit_audit_detects_api_drift(tmp_path, monkeypatch):
    monkeypatch.setenv('EMSYS_API_PATH', str(tmp_path))
    with pytest.raises(ValueError, match='API contract changed'):
        api.check_api_contract()


@pytest.mark.parametrize('kind,doc,error', [
    ('customer', {'address': {}}, 'address'),
    ('invoice', {'branch': {'id': 1}}, 'branch.id'),
    ('invoice', {'sender': {'_id': 123}}, 'ObjectID'),
    ('invoice', {'invoiceDetails': [{'_id': str(ObjectId())}]}, 'ObjectID'),
    ('pickup', {'receiver': {}}, 'receiver'),
    ('delivery', {'employee': {'id': 5}}, 'employee'),
    ('user', {'_id': 65536}, 'uint16'),
    ('invoice', {'cost': Decimal('1.00')}, 'float64'),
    ('invoice', {'cost': float('nan')}, 'float64'),
])
def test_contract_rejects_obsolete_shapes_and_bson_types(kind, doc, error):
    with pytest.raises(ValueError, match=error):
        api.validate_document(kind, doc)


def test_delivery_employee_dto_preserves_its_distinct_id_tag():
    doc = build_delivery_doc({'id': 1, 'employee_id': 5, 'employee_name': 'Driver',
                              'helper1_id': 6, 'helper1_name': 'Helper', 'helper2_id': 5})
    assert doc['employees'] == [{'id': 5, 'name': 'Driver'}, {'id': 6, 'name': 'Helper'}]
    assert 'helper1' not in doc


def test_customer_address_identity_is_stable_and_snapshot_is_singular():
    row = {'id': 25, 'address1': 'Main St', 'c_type': 1, 'active': True, 'account_bal': 0}
    a, b = build_customer_doc(row), build_customer_doc(row)
    assert isinstance(a['addresses'][0]['_id'], ObjectId)
    assert a['addresses'][0]['_id'] == b['addresses'][0]['_id']
    oid = ObjectId()
    pickup = build_pickup_doc({'id': 1, 'pickup_date': '2026-01-01', 'completed': False,
                               'receiver_address_address1': 'Main St'}, branch={'_id': 1},
                              sender={'_id': ObjectId(), 'name': 'Sender', 'customerType': 1},
                              receiver={**a, '_id': oid})
    assert pickup['receivers'][0]['_id'] == oid
    assert pickup['receivers'][0]['address']['address1'] == 'Main St'
    assert 'addresses' not in pickup['receivers'][0]
    assert 'employee' not in pickup and 'sector' not in pickup


def test_users_do_not_clear_api_managed_identity_and_role():
    doc = build_user_doc({'id': 3, 'username': 'jdoe', 'full_name': 'John Doe'})
    assert doc['name'] == 'John Doe'
    assert 'uid' not in doc and 'role' not in doc


def test_customer_resolution_is_batched_and_requires_unique_objectids():
    db = Mock()
    oid = ObjectId()
    coll, aliases = Mock(), Mock()
    db.__getitem__ = Mock(side_effect={'customers': coll, 'legacy_customer_id_mappings': aliases}.__getitem__)
    aliases.find.return_value = []
    coll.find.return_value = [{'_id': oid, 'legacyCustomerId': 7}]
    rows = [{'sender.id': 7}, {'receiver.id': 7}]
    assert customer_ids_for_rows(db, rows) == {7: oid}
    coll.find.assert_called_once()
    aliases.find.assert_called_once()
    coll.find.return_value = []
    with pytest.raises(ValueError, match='unresolved'):
        customer_ids_for_rows(db, rows)
    coll.find.return_value = [{'_id': oid, 'legacyCustomerId': 7}, {'_id': ObjectId(), 'legacyCustomerId': 7}]
    with pytest.raises(ValueError, match='ambiguous'):
        customer_ids_for_rows(db, rows)


def journal_rows():
    common = {'transaction_id': 8, 'income_statement_id': 4, 'invoice_id': 10,
              'trans_date': datetime(2026, 1, 1, tzinfo=timezone.utc)}
    return [dict(common, id=1, account_chart_id=1, debit=Decimal('10.25'), credit=0),
            dict(common, id=2, account_chart_id=5, debit=0, credit=Decimal('10.25'))]


def test_journal_transactions_are_balanced_with_stable_api_source_identity():
    doc, = build_journal_transactions(journal_rows())
    assert doc['transactionAmount'] == 10.25
    assert doc['transactionBalance'] == 0
    assert doc['sourceJournalIds'] == [1, 2]
    assert doc['sourceId'] == 'journal-transaction:8'
    assert doc['transactionId'] == 8
    api.validate_document('journal', doc)


def test_unbalanced_journal_aborts_instead_of_importing_partial_ledger():
    rows = journal_rows()
    rows[1]['credit'] = 9
    with pytest.raises(ValueError, match='Unbalanced'):
        build_journal_transactions(rows)


def test_detail_reimport_preserves_ids_and_writes_both_barcode_locations(monkeypatch):
    from pg2mongo.builders import invoice_detail_build as details
    from pg2mongo.invoice_identity import write_details
    from unittest.mock import MagicMock
    invoice_id, detail_id, barcode_id = ObjectId(), ObjectId(), ObjectId()
    item = details.build_invoice_detail_doc(20, {'description': 'Box', 'quantity': 2, 'price': 10, 'amount': 20, 'labels': 1})
    piece = details.build_barcode_doc({'barcode.number': 'LBL-50', 'barcode.id': 50, 'barcode.status_id': 1, 'barcode.status_name': 'ALM-NY'})
    item['barcodes'] = [piece]
    prior = {**item, '_id': detail_id, 'legacyDetailId': 20, 'invoice': {'_id': invoice_id},
             'barcodes': [{**piece, 'barcodeId': barcode_id}]}
    cat = {**piece, '_id': 99, 'barcodeId': barcode_id, 'invoice': {'_id': invoice_id}}
    db = MagicMock()
    inv, line, labels = Mock(), Mock(), Mock()
    db.__getitem__.side_effect = {'invoices': inv, 'invoice_details': line, 'barcodes': labels}.__getitem__
    monkeypatch.setattr('pg2mongo.invoice_identity.validate_reference_batch', lambda *a, **kw: None)
    line.find.return_value = [prior]
    labels.find.return_value = [cat]
    labels.find_one.return_value = {'_id': 99}
    inv.find_one.return_value = {'invoiceDetails': [{'_id': detail_id}]}
    line.find_one.return_value = prior
    session = object()
    for _ in range(2):
        mapping = write_details(db, invoice_id, 'INV1', [item], session=session)
        assert mapping['details'] == [{'legacyDetailId': 20, 'detailId': str(detail_id)}]
        written = line.update_one.call_args.args[1]['$set']
        assert written['invoice'] == {'_id': invoice_id, 'number': 'INV1'}
        assert written['barcodes'][0]['barcodeId'] == barcode_id
        catalog = labels.update_one.call_args.args[1]['$set']
        assert catalog['invoice'] == written['invoice']
        assert labels.update_one.call_args.args[0]['_id'] == 99 and written['barcodes'][0]['_id'] == 50
        assert labels.update_one.call_args.kwargs['session'] is session
        assert mapping['barcodes'][0]['barcodeId'] == str(barcode_id)
        api.validate_document('detail', written)


def test_journal_write_uses_canonical_invoice_and_customer_refs():
    from pg2mongo.builders.journal_sync import upsert_invoice_journals
    from unittest.mock import MagicMock
    invoice_id, customer_id = ObjectId(), ObjectId()
    client = MagicMock()
    collections = {name: MagicMock() for name in ('journals', 'accounts', 'income_statements', 'branches')}
    client['test'].__getitem__.side_effect = collections.__getitem__
    coll = collections['journals']
    client['test']['accounts'].find.return_value.__enter__.return_value = iter([
        {'_id': 1, 'name': 'CASH ON HAND', 'type': 'ASSET'},
        {'_id': 5, 'name': 'LOAN RECEIVABLE', 'type': 'ASSET'},
    ])
    client['test']['income_statements'].find.return_value.__enter__.return_value = iter([{'_id': 4}])
    client['test']['branches'].find.return_value.__enter__.return_value = iter([{'_id': 1}])
    session = object()
    upsert_invoice_journals(client, 'test', invoice_id, build_journal_transactions(journal_rows()),
                            session=session, invoice_doc={'number': 'INV1',
                            'sender': {'_id': customer_id, 'name': 'Sender'}, 'branch': {'_id': 1}})
    query, update = coll.update_one.call_args.args
    assert query == {'sourceSystem': 'pg2mongo', 'sourceId': 'journal-transaction:8'}
    assert update['$setOnInsert']['invoice']['_id'] == invoice_id
    assert update['$setOnInsert']['customer'] == {'_id': customer_id, 'name': 'Sender'}
    assert coll.update_one.call_args.kwargs['session'] is session
    assert '$set' not in update
    api.validate_document('journal', update['$setOnInsert'])


def test_all_import_collection_names_exist_in_api():
    import re
    from pg2mongo import collections
    text = (api.api_path() / 'internal/database/collections.go').read_text()
    names = set(re.findall(r'=\s*"([a-z_]+)"', text))
    for key, value in vars(collections).items():
        if key == 'CHART_ACCOUNT_POSTED_FIELD':
            assert re.search(r'ChartAccountPostedField\s*=\s*"' + re.escape(value) + '"', text)
            continue
        if key.isupper() and key != 'INVOICE_DETAILS_FIELD':
            assert value in names, (key, value)


def test_invalid_linked_details_do_not_delete_existing_data():
    from pg2mongo.builders.invoice_detail_build import build_barcode_doc
    from pg2mongo.invoice_identity import write_details
    from unittest.mock import MagicMock
    db = MagicMock()
    db['invoice_details'].find.return_value = []
    db['barcodes'].find.return_value = []
    with pytest.raises(ValueError, match='barcode source ID'):
        build_barcode_doc({'barcode.number': 'missing-id'})
    with pytest.raises(ValueError, match='Duplicate printed barcode'):
        write_details(db, ObjectId(), 'INV1', [{'legacyDetailId': 1, 'barcodes': [
            {'_id': 1, 'number': 'LABEL-1'}, {'_id': 2, 'number': 'label-1'}]}], session=object())
    db['invoice_details'].delete_many.assert_not_called()
    db['invoice_details'].update_one.assert_not_called()
    db['barcodes'].replace_one.assert_not_called()
