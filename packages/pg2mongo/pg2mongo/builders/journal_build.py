from __future__ import annotations

from decimal import Decimal
from typing import Any, Dict

from pg2mongo.contract import checked, validate_document
from pg2mongo.money import amount, balanced_accounts, cents
from pg2mongo.utils import decimal_to_float, to_utc


def transaction_type(row):
    return (row.get('transaction_type_description') or 'OTHER').strip().upper().replace(' ', '-').replace('_', '-')


def _build_account(row):
    account = {
        '_id': int(row.get('account_chart_id') or 0),
        'name': row.get('account_chart_name') or row.get('account_chart_description') or '',
        'type': (row.get('account_type') or '').upper(),
        'debit': amount(row.get('debit')),
        'credit': amount(row.get('credit')),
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
                          'name': (row.get('payment_method_payment_type') or 'CASH').strip().upper().replace(' ', '-').replace('_', '-')},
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
        'transactionType': transaction_type(row),
        'accounts': [account],
    }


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
        for field in ('branch_id', 'invoice_id', 'payment_method_id', 'currency', 'rate'):
            values = {row.get(field) for row in group if row.get(field) not in (None, '', 0)}
            if len(values) > 1:
                raise ValueError(f'Journal transaction {txn} has conflicting {field}')
        if len({int(row['id']) for row in group}) != len(group):
            raise ValueError(f'Journal transaction {txn} repeats a source line')
        # Legacy SYSTEM rows are the other side of the business entry. Keep
        # their accounts and source identities, but never classify by their label.
        business_rows = [row for row in group if transaction_type(row) != 'SYSTEM']
        business_types = {transaction_type(row) for row in business_rows}
        if not business_rows:
            raise ValueError(f'Journal transaction {txn} has only SYSTEM entries; business type is required')
        if len(business_types) != 1:
            raise ValueError(f'Journal transaction {txn} has conflicting transaction_type_description')
        business = business_rows[0]
        doc = build_journal_doc(business)
        if statements:
            doc['incomeStatement'] = {'_id': next(iter(statements))}
        else:
            doc.pop('incomeStatement', None)
        accounts = [_build_account(row) for row in group]
        debit = balanced_accounts(accounts)
        doc['accounts'] = accounts
        doc['sourceJournalIds'] = [int(row['id']) for row in group]
        # Receipt amount excludes receivable/discount debits in INITIAL-PAYMENT.
        # The API stores the customer's payment, not total balanced ledger turnover.
        receipt = doc['transactionType'] in {'PAYMENT', 'INITIAL-PAYMENT'}
        def receipt_account(account):
            name = account['name'].strip().upper()
            if name:
                return name not in {'ACCOUNTS RECEIVABLE', 'SALES DISCOUNTS'}
            return account['_id'] not in {2, 3}
        receipt_amount = sum((cents(a['debit']) for a in accounts if receipt_account(a)), Decimal(0))
        doc['transactionAmount'] = float(receipt_amount if receipt else debit)
        doc['transactionBalance'] = 0.0
        doc['version'] = 1
        doc['transactionStatus'] = 'ACTIVE'
        doc['pendingChange'] = False
        doc['reconciliationStatus'] = 'OUTSTANDING'
        doc['autoReconciled'] = False
        # These are already-posted historical entries, not new deferred receipts.
        # Imported invoice.payment/balance must not be applied for a second time.
        doc['invoicePaymentApplied'] = receipt
        doc['clearingRequired'] = False
        doc['clearanceStatus'] = 'NOT_REQUIRED'
        doc['clearedAt'] = None
        doc['clearedBy'] = None
        doc['reconciledAt'] = None
        doc['reconciledBy'] = None
        doc['paymentMethod']['name'] = {'CHEQUE': 'CHECK'}.get(
            doc['paymentMethod']['name'], doc['paymentMethod']['name'])
        if business.get('currency'):
            doc['currency'] = business['currency']
        supervisor = int(business.get('supervisor_id') or 0)
        if supervisor:
            doc['employee'] = {'_id': supervisor, 'name': business.get('supervisor_name') or ''}
        validate_document('journal', doc)
        docs.append(doc)
    return docs
