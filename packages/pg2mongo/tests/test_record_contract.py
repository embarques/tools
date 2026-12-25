from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import MagicMock

from bson import ObjectId
import pytest

from pg2mongo.contract import ROOTS, validate_document, validate_record
from pg2mongo.builders.customer_build import build_customer_doc
from pg2mongo.builders.invoice_build import build_invoice_doc
from pg2mongo.builders.journal_build import build_journal_transactions
from pg2mongo.builders.invoice_description_build import build_invoice_description_doc
from pg2mongo.money import amount
from pg2mongo.references import validate_reference_batch, resolve_journal_accounts

STAMP = datetime(2020, 1, 1, tzinfo=timezone.utc)


def invoice():
    return build_invoice_doc({'id': 1, 'number': 'INV1', 'invoice_date': STAMP,
        'branch_id': 1, 'sender.id': 2, 'sender.name': 'Sender',
        'cost': 100, 'discount': 10, 'payment': 30, 'balance': 60}, {2: ObjectId()})


@pytest.mark.parametrize('kind', list(ROOTS))
def test_complete_records_reject_empty_documents(kind):
    with pytest.raises(ValueError, match='required import field'):
        validate_record(kind, {})


def test_invoice_contract_enforces_totals_enums_and_customer_identity():
    doc = invoice()
    validate_record('invoice', doc)
    assert doc['paidStatus'] == 'OPEN'
    for field, value, message in [('registration', 'invalid', 'unsupported'),
                                  ('cost', -1, 'negative'), ('balance', 50, 'balance')]:
        invalid = dict(doc, **{field: value})
        with pytest.raises(ValueError, match=message):
            validate_record('invoice', invalid)
    doc['sender'].pop('_id')
    with pytest.raises(ValueError, match='reference identity'):
        validate_record('invoice', doc)


def test_legacy_customer_maps_full_contact_without_inventing_ledger_balance():
    doc = build_customer_doc({'id': 7, 'name': 'Customer', 'c_type': 0, 'account_bal': 12.5, 'active': True,
        'phone2': '3055550101', 'email': 'customer@example.test',
        'address1': 'Main Street', 'apt': '2B'})
    validate_record('customer', doc)
    assert doc['phones'][0]['isPrimary'] is True
    assert doc['addresses'][0]['apartment'] == '2B'
    assert doc['receivers'] == []
    assert 'address' not in doc and doc['accountBalance'] == 12.5
    assert doc['email'] == 'customer@example.test'
    assert 'branch' not in doc  # no fabricated zero branch reference


def test_employee_source_inactive_is_preserved():
    doc = {'_id': 41, 'name': 'Former employee', 'active': False, 'phones': []}
    validate_record('employee', doc)
    assert doc['active'] is False


@pytest.mark.parametrize('kind,doc', [('city', {'_id': 65536}),
                                     ('invoice_description', {'price': float('inf')})])
def test_lookup_tables_share_api_bson_validation(kind, doc):
    with pytest.raises(ValueError):
        validate_document(kind, doc)


def test_invalid_money_is_rejected_and_rounding_matches_api():
    assert amount(Decimal('1.005')) == 1.01
    assert amount(Decimal('-1.005')) == -1.01
    with pytest.raises(ValueError):
        build_invoice_description_doc({'id': 1, 'price': 'invalid'})


def initial_rows():
    common = {'transaction_id': 1, 'branch_id': 1, 'trans_date': STAMP,
              'transaction_type_description': 'INITIAL-PAYMENT',
              'payment_method_id': 2, 'payment_method_payment_type': 'CHECK'}
    # Cost 100, discount 10, payment 30, remaining balance 60.
    return [dict(common, id=1, account_chart_id=1, debit=30),
            dict(common, id=2, account_chart_id=2, debit=70),
            dict(common, id=3, account_chart_id=3, debit=10),
            dict(common, id=4, account_chart_id=2, credit=10),
            dict(common, id=5, account_chart_id=4, credit=100)]


def test_initial_payment_records_receipt_not_ledger_turnover():
    doc, = build_journal_transactions(initial_rows())
    validate_record('journal', doc)
    assert doc['transactionAmount'] == 30  # balanced debits are 110
    assert doc['transactionBalance'] == 0
    assert doc['invoicePaymentApplied'] is True
    assert doc['clearingRequired'] is False
    assert doc['clearanceStatus'] == 'NOT_REQUIRED'
    assert doc['reconciliationStatus'] == 'OUTSTANDING'
    assert doc['clearedAt'] is None and doc['reconciledAt'] is None


@pytest.mark.parametrize('mutation,message', [
    (lambda rows: rows[1].update(branch_id=2), 'conflicting branch'),
    (lambda rows: rows[1].update(invoice_id=99), 'conflicting invoice'),
    (lambda rows: rows[1].update(id=1), 'repeats a source line'),
    (lambda rows: rows[1].update(credit=1), 'one nonnegative debit or credit'),
    (lambda rows: rows[4].update(credit=99), 'Unbalanced'),
])
def test_invalid_transactions_fail_closed(mutation, message):
    rows = initial_rows()
    rows[0]['invoice_id'] = 7
    mutation(rows)
    with pytest.raises(ValueError, match=message):
        build_journal_transactions(rows)


def test_persisted_accounts_are_rounded_not_only_balance_check():
    rows = initial_rows()
    rows[0]['debit'] = Decimal('30.004')
    doc, = build_journal_transactions(rows)
    assert doc['accounts'][0]['debit'] == 30.0
    validate_record('journal', doc)


class Tenant:
    def __init__(self, collections):
        self.collections = collections
        self.calls = []

    def __getitem__(self, name):
        return self.Collection(self, name)

    class Collection:
        def __init__(self, tenant, name):
            self.tenant, self.name = tenant, name

        @contextmanager
        def find(self, query, projection, **kwargs):
            self.tenant.calls.append((self.name, query, projection, kwargs))
            if '$or' in query:
                ids = query['$or'][0]['_id']['$in']
                patterns = query['$or'][1]['name']['$in']
            else:
                ids, patterns = query['_id']['$in'], []
            yield iter(d for d in self.tenant.collections.get(self.name, [])
                       if d['_id'] in ids or any(p.search(d.get('name', '')) for p in patterns))


def test_reference_validation_is_tenant_local_and_bounded():
    ids = [ObjectId() for _ in range(1200)]
    docs = [{'sender': {'_id': oid}} for oid in ids]
    tenant_a = Tenant({'customers': [{'_id': oid} for oid in ids]})
    tenant_b = Tenant({})
    validate_reference_batch(tenant_a, 'invoice', docs)
    assert len(tenant_a.calls) == 3
    assert all(len(call[1]['_id']['$in']) <= 500 for call in tenant_a.calls)
    with pytest.raises(ValueError, match='unresolved tenant'):
        validate_reference_batch(tenant_b, 'invoice', docs)


def test_account_resolution_rejects_missing_nonposting_and_semantic_collisions():
    for target in ([], [{'_id': 1, 'name': 'CASH ON HAND', 'type': 'ASSET', 'nonPosting': True}],
                   [{'_id': 1, 'name': 'SALES', 'type': 'REVENUE'}]):
        db = Tenant({'accounts': target})
        docs = [{'accounts': [{'_id': 1, 'name': 'CASH ON HAND', 'type': 'ASSET'}]}]
        with pytest.raises(ValueError):
            resolve_journal_accounts(db, docs)
    db = Tenant({'accounts': [{'_id': 1, 'name': 'CASH ON HAND', 'type': 'ASSET'}]})
    docs = [{'accounts': [{'_id': 1, 'debit': 10, 'credit': 0}]}]
    resolve_journal_accounts(db, docs)
    assert docs[0]['accounts'][0]['name'] == 'CASH ON HAND'
    assert docs[0]['accounts'][0]['type'] == 'ASSET'


def test_models_only_check_does_not_require_admin_or_origin(monkeypatch):
    from click.testing import CliRunner
    from pg2mongo import readiness
    client = MagicMock()
    monkeypatch.setattr(readiness, 'resolve_settings_from_ctx', lambda ctx: MagicMock())
    monkeypatch.setattr(readiness, 'connect_mongo', lambda settings: client)
    monkeypatch.setattr(readiness, 'audit_models', lambda db: [])
    result = CliRunner().invoke(readiness.check_target_cmd, ['--models-only'])
    assert result.exit_code == 0
    client.close.assert_called_once()


def test_customer_resync_preserves_api_receiver_links():
    from pg2mongo.customer_import import apply_group
    db = MagicMock()
    collection, aliases = MagicMock(), MagicMock()
    db.__getitem__.side_effect = {'customers': collection, 'legacy_customer_id_mappings': aliases}.__getitem__
    collection.update_one.return_value.matched_count = 1
    doc = build_customer_doc({'id': 1, 'name': 'Customer', 'c_type': 0, 'active': True, 'account_bal': 0})
    oid = ObjectId()
    entry = {'canonicalLegacyCustomerId': 1, 'legacyCustomerIds': [1]}
    collection.find_one.return_value = {'_id': oid, 'legacyCustomerId': 1, 'accountBalance': 0}
    assert apply_group(db, 'tenant', entry, doc, {'_id': oid}, object()) == oid
    query, update = collection.update_one.call_args.args
    assert query['_id'] == oid
    assert 'receivers' not in update['$set']
    assert '_id' not in update['$set']
    assert 'oldID' in update['$unset']


def test_deliveries_are_imported_before_referencing_objects():
    from importlib import import_module
    steps = [name for name, _ in import_module('pg2mongo.transfer.all').TRANSFER_STEPS]
    assert steps.index('delivery') < steps.index('income-statement') < steps.index('invoice')


def test_optional_source_fields_are_selected_without_requiring_legacy_schema_changes():
    from pg2mongo.transfer.invoice import INVOICE_SELECT_SQL
    assert "to_jsonb(v)->>'sender.id_number'" in INVOICE_SELECT_SQL
    doc = build_customer_doc({'id': 1, 'name': 'Customer', 'c_type': 0,
                              'active': True, 'account_bal': 0})
    assert doc['email'] == '' and doc['addresses'] == []
    with pytest.raises(ValueError, match='account_bal'):
        build_customer_doc({'id': 1, 'name': 'Customer', 'c_type': 0, 'active': True})
