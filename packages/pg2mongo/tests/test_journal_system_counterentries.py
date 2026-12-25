"""Legacy double-entry groups retain SYSTEM counter-lines and stable identity."""
from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal

import pytest

from pg2mongo.builders.journal_build import build_journal_transactions
from pg2mongo.contract import validate_record


def legacy_double_entry():
    common = {'transaction_id': 446433, 'invoice_id': 161465, 'branch_id': 1,
              'trans_date': datetime(2026, 11, 1, tzinfo=timezone.utc),
              'payment_method_id': 1, 'payment_method_payment_type': 'CASH', 'rate': Decimal('1.00')}
    return [dict(common, id=800292, transaction_type_id=2, transaction_type_description='PAYMENT',
                 account_chart_id=2, account_chart_name='ACCOUNTS RECEIVABLE', account_type='ASSET',
                 debit='80.000000', credit='0.000000'),
            dict(common, id=800293, transaction_type_id=8, transaction_type_description='SYSTEM',
                 account_chart_id=6, account_chart_name='REVENUE', account_type='REVENUE',
                 debit='0.000000', credit='80.000000')]


@pytest.mark.parametrize('system_first', [False, True])
def test_system_counterentry_stays_in_balanced_business_transaction(system_first):
    rows = legacy_double_entry()
    if system_first:
        rows.reverse()
    before = deepcopy(rows)
    journal, = build_journal_transactions(rows)
    validate_record('journal', journal)
    assert rows == before
    assert journal['sourceId'] == 'journal-transaction:446433'
    assert journal['transactionType'] == 'PAYMENT'
    assert journal['sourceTransactionTypeId'] == 2
    assert set(journal['sourceJournalIds']) == {800292, 800293}
    assert {(line['sourceJournalId'], line['debit'], line['credit']) for line in journal['accounts']} == {
        (800292, 80.0, 0.0), (800293, 0.0, 80.0)}
    # This is an AR/revenue movement, not a new cash receipt of 80.
    assert journal['transactionAmount'] == 0
    assert journal['invoicePaymentApplied'] is True
    assert journal['clearingRequired'] is False


def test_system_entry_does_not_hide_a_second_business_type():
    rows = legacy_double_entry()
    rows[1]['transaction_type_description'] = 'DISCOUNT'
    rows[1]['transaction_type_id'] = 3
    with pytest.raises(ValueError, match='conflicting transaction_type_description'):
        build_journal_transactions(rows)


def test_all_system_entries_require_business_classification():
    rows = legacy_double_entry()
    rows[0]['transaction_type_description'] = 'SYSTEM'
    with pytest.raises(ValueError, match='only SYSTEM entries'):
        build_journal_transactions(rows)


def test_system_counterentry_still_must_balance():
    rows = legacy_double_entry()
    rows[1]['credit'] = '79.00'
    with pytest.raises(ValueError, match='Unbalanced'):
        build_journal_transactions(rows)
