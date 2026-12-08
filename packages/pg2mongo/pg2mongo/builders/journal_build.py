from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Dict

from pg2mongo.contract import checked
from pg2mongo.utils import decimal_to_float, to_utc


def _build_account(row):
    account = {
        '_id': int(row.get('account_chart_id') or 0),
        'name': row.get('account_chart_name') or row.get('account_chart_description') or '',
        'type': (row.get('account_type') or '').upper(),
        'debit': decimal_to_float(row.get('debit') or 0),
        'credit': decimal_to_float(row.get('credit') or 0),
        'sourceJournalId': int(row['id']),
    }
    if account['_id'] <= 0 or account['debit'] < 0 or account['credit'] < 0:
        raise ValueError('Invalid journal account or negative source amount')
    return account


@checked('journal')
def build_journal_doc(row: Dict[str, Any]) -> Dict[str, Any]:
    """Build one source line; load_journals_by_invoice groups complete transactions."""
    account = _build_account(row)
    return {
        'oldID': int(row['id']),
        'description': row.get('trans_description') or '',
        'date': to_utc(row.get('trans_date')),
        'createdAt': to_utc(row.get('time_created')),
        'updatedAt': to_utc(row.get('time_modified')),
        'transactionId': int(row.get('transaction_id') or 0),
        'createdBy': {'_id': int(row.get('created_by_id') or 0)},
        'refNumber': row.get('ref_number') or '',
        'paymentMethod': {'_id': int(row.get('payment_method_id') or 0),
                          'name': (row.get('payment_method_payment_type') or 'CASH').upper()},
        'incomeStatement': {'_id': int(row.get('income_statement_id') or 0)},
        'rate': decimal_to_float(row.get('rate') or 0),
        'branch': {'_id': int(row.get('branch_id') or 0)},
        'sourceBranchId': int(row.get('branch_id') or 0),
        'sourceIncomeStatementId': int(row.get('income_statement_id') or 0),
        'sourcePaymentMethodId': int(row.get('payment_method_id') or 0),
        'sourceTransactionTypeId': int(row.get('transaction_type_id') or 0),
        'sourceCustomerId': int(row.get('customer_id') or 0),
        'sourceInvoiceId': int(row.get('invoice_id') or 0),
        'sourceSystem': 'pg2mongo',
        'sourceId': f"journal-transaction:{int(row.get('transaction_id') or 0)}",
        'sourceJournalIds': [int(row['id'])],
        'transactionBalance': decimal_to_float(row.get('open_balance_temp') or 0),
        'transactionType': (row.get('transaction_type_description') or 'OTHER').upper(),
        'accounts': [account],
    }


def _cents(value):
    return Decimal(str(value)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)


def build_journal_transactions(rows):
    """Use the API's transaction grouping and cent-based balance invariant."""
    groups = {}
    for row in rows:
        txn = int(row.get('transaction_id') or 0)
        if txn <= 0:
            raise ValueError('Journal source transaction_id must be positive')
        groups.setdefault(txn, []).append(row)
    docs = []
    for txn, group in groups.items():
        statements = {int(row.get('income_statement_id') or 0) for row in group} - {0}
        if len(statements) > 1:
            raise ValueError(f'Journal transaction {txn} has conflicting income statements')
        doc = build_journal_doc(group[0])
        if statements:
            doc['incomeStatement'] = {'_id': next(iter(statements))}
        else:
            doc.pop('incomeStatement', None)
        accounts = [_build_account(row) for row in group]
        debit = sum((_cents(a['debit']) for a in accounts), Decimal(0))
        credit = sum((_cents(a['credit']) for a in accounts), Decimal(0))
        if debit <= 0 or debit != credit:
            raise ValueError(f'Unbalanced journal transaction {txn}: debit={debit}, credit={credit}')
        doc['accounts'] = accounts
        doc['sourceJournalIds'] = [int(row['id']) for row in group]
        doc['transactionAmount'] = float(debit)
        doc['transactionBalance'] = 0.0
        doc['version'] = 1
        doc['transactionStatus'] = 'ACTIVE'
        doc['pendingChange'] = False
        doc['reconciliationStatus'] = 'OUTSTANDING'
        doc['autoReconciled'] = False
        bank = doc['paymentMethod']['name'] in {'CHECK', 'CHEQUE', 'ZELLE', 'DEPOSIT', 'CREDIT-CARD', 'DEBIT-CARD', 'WIRE'}
        financial = doc['transactionType'] not in {'DISCOUNT', 'SURCHARGE', 'VOID', 'REVERSAL'}
        doc['clearanceStatus'] = 'OUTSTANDING' if bank and financial else 'NOT_REQUIRED'
        # Never invent settlement or invoice-application evidence for old bank receipts.
        docs.append(doc)
    return docs
