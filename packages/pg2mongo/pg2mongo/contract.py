"""Reviewed BSON contract extracted from the sibling API; no database access."""
from __future__ import annotations

import argparse
from decimal import Decimal
from datetime import datetime
from functools import lru_cache, wraps
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess

from bson import ObjectId
from bson.int64 import Int64

SNAPSHOT = Path(__file__).with_name('api_contract.json')
ROOTS = {
    'branch': 'core.Branch', 'customer': 'customer.Customer',
    'employee': 'employee.Employee', 'user': 'user.User',
    'container': 'container.Container', 'delivery': 'delivery.Delivery',
    'pickup': 'pickup.Pickup', 'invoice': 'invoice.Invoice',
    'detail': 'invoice.InvoiceDetail', 'barcode': 'barcode.Barcode',
    'journal': 'journal.Journal', 'income_statement': 'income_statement.IncomeStatement',
    'city': 'city.City', 'invoice_description': 'invoice_description.InvoiceDescription',
}


def api_path():
    configured = os.environ.get('EMSYS_API_PATH')
    if configured:
        return Path(configured).expanduser().resolve()
    for parent in Path(__file__).resolve().parents:
        candidate = parent / 'emsys-api'
        if (candidate / 'go.mod').exists():
            return candidate
    raise ValueError('Cannot locate emsys-api; set EMSYS_API_PATH to the current API checkout.')


@lru_cache(maxsize=1)
def contract():
    return json.loads(SNAPSHOT.read_text())


def check_api_contract():
    """Fail closed before connections if reviewed API source changed or is missing."""
    root = api_path()
    changed = [name for name, digest in contract()['sources'].items()
               if not (root / name).exists()
               or hashlib.sha256((root / name).read_bytes()).hexdigest() != digest]
    if changed:
        raise ValueError('API contract changed; audit importers and tests before refreshing: '
                         + ', '.join(changed))


def validate_document(kind, doc):
    _validate(ROOTS[kind], doc, kind, top=True)
    return doc


def _validate(type_name, value, path, *, top=False):
    if type_name.startswith('*'):
        if value is None:
            return
        return _validate(type_name[1:], value, path)
    if type_name.startswith('[]'):
        if not isinstance(value, list):
            raise ValueError(f'{path}: expected array')
        for i, entry in enumerate(value):
            _validate(type_name[2:], entry, f'{path}[{i}]')
        return
    schemas = contract()['types']
    if type_name in schemas:
        schema = schemas[type_name]
        if isinstance(schema, str):
            return _validate(schema, value, path)
        if not isinstance(value, dict):
            raise ValueError(f'{path}: expected document')
        for key, entry in value.items():
            if top and key == 'oldID' and path not in ('customer', 'pickup'):  # retained only as importer resume metadata
                _validate('uint32', entry, f'{path}.{key}')
                continue
            if key not in schema:
                raise ValueError(f'{path}.{key}: field absent from API BSON model')
            _validate(schema[key], entry, f'{path}.{key}')
        return
    valid = False
    if type_name == 'primitive.ObjectID':
        valid = isinstance(value, ObjectId)
    elif type_name == 'time.Time':
        valid = isinstance(value, datetime)
    elif type_name == 'string':
        valid = isinstance(value, str)
    elif type_name == 'bool':
        valid = isinstance(value, bool)
    elif type_name in ('float64', 'float32'):
        valid = type(value) in (int, float, Int64) and math.isfinite(value)
    elif re.fullmatch(r'u?int(8|16|32|64)?', type_name):
        unsigned = type_name.startswith('u')
        bits = int(re.search(r'\d+', type_name)[0]) if re.search(r'\d+', type_name) else 64
        low, high = (0, 2**bits - 1) if unsigned else (-2**(bits-1), 2**(bits-1)-1)
        valid = type(value) in (int, Int64) and low <= value <= min(high, 2**63-1)
    else:
        raise ValueError(f'{path}: unsupported API type {type_name}')
    if not valid:
        raise ValueError(f'{path}: expected {type_name}, got {type(value).__name__}')


def checked(kind):
    def decorate(fn):
        @wraps(fn)
        def build(*args, **kwargs):
            doc = fn(*args, **kwargs)
            if doc is not None:
                _omit_empty_references(ROOTS[kind], doc)
                validate_document(kind, doc)
            return doc
        return build
    return decorate


def refresh(root):
    """Extract the explicitly tagged Go declarations; reject unsupported shapes."""
    declarations, origins = {}, {}
    for file in sorted((root / 'internal').glob('**/*.go')):
        if file.name.endswith('_test.go'):
            continue
        if file.parent.name not in {'core', 'branch', 'customer', 'employee', 'user', 'container', 'delivery', 'pickup', 'invoice', 'barcode', 'journal', 'income_statement', 'route', 'vehicle', 'vehicle_route', 'city', 'invoice_description'}:
            continue
        text = file.read_text()
        module = str(file.parent.relative_to(root / 'internal')).replace('/', '.')
        imports = {}
        for alias, target in re.findall(r'^\s*(?:(\w+)\s+)?"[^"]*/internal/([^"]+)"', text, re.M):
            imports[alias or target.rsplit('/', 1)[-1]] = target.replace('/', '.')
        def qualify(t):
            prefix = ''
            while t.startswith(('*', '[]')):
                token = '[]' if t.startswith('[]') else '*'
                prefix += token
                t = t[len(token):]
            if '.' in t:
                alias, name = t.split('.', 1)
                t = imports.get(alias, alias) + '.' + name
            elif t not in {'string', 'bool', 'int', 'int64', 'int32', 'int16', 'int8', 'uint', 'uint64', 'uint32', 'uint16', 'uint8', 'float64', 'float32'}:
                t = module + '.' + t
            return prefix + t
        for name, body in re.findall(r'^type (\w+) struct \{\n(.*?)^\}', text, re.M | re.S):
            fields = {}
            for line in body.splitlines():
                if not line.strip() or line.lstrip().startswith('//'):
                    continue
                match = re.match(r'\s*(\w+)\s+(\S+)\s+`[^`]*bson:"([^",]+)[^"]*"[^`]*`', line)
                if match:
                    _, typ, tag = match.groups()
                    if tag != '-':
                        fields[tag] = qualify(typ)
                elif re.match(r'\s*([\w.]+)\s+`bson:",inline"`', line):
                    embedded = re.match(r'\s*([\w.]+)', line)[1]
                    fields['@inline:' + qualify(embedded)] = qualify(embedded)
                elif 'bson:' in line and (file.name == 'model.go' or file.parent.name == 'core'):
                    raise ValueError(f'Unsupported exported struct field: {file}: {line}')
            declarations[module + '.' + name] = fields
            origins[module + '.' + name] = file
        for name, typ in re.findall(r'^type (\w+) (string|u?int\d*)\s*$', text, re.M):
            declarations[module + '.' + name] = typ
            origins[module + '.' + name] = file
    def flatten(typ, pending=()):
        fields = declarations[typ]
        if not isinstance(fields, dict):
            return fields
        if typ in pending:
            raise ValueError(f'Recursive BSON inline type: {typ}')
        result = {}
        for key, nested in fields.items():
            if key.startswith('@inline:'):
                if nested not in declarations:
                    raise ValueError(f'Missing inline BSON declaration: {nested}')
                result.update(flatten(nested, (*pending, typ)))
            else:
                result[key] = nested
        return result

    selected, sources = {}, {}
    def visit(typ):
        typ = typ.lstrip('*')
        if typ.startswith('[]'):
            return visit(typ[2:])
        if typ in selected or typ not in declarations:
            return
        selected[typ] = flatten(typ)
        file = origins[typ]
        sources[str(file.relative_to(root))] = hashlib.sha256(file.read_bytes()).hexdigest()
        for nested in declarations[typ].values() if isinstance(declarations[typ], dict) else [declarations[typ]]:
            visit(nested)
    for typ in ROOTS.values():
        if typ not in declarations:
            raise ValueError(f'API root model missing: {typ}')
        visit(typ)
    for module in ('customer', 'invoice', 'pickup', 'journal', 'income_statement', 'delivery', 'branch', 'employee', 'user', 'container', 'city', 'invoice_description'):
        for name in ('service.go', 'repository.go'):
            file = root / 'internal' / module / name
            if file.exists():
                sources[str(file.relative_to(root))] = hashlib.sha256(file.read_bytes()).hexdigest()
    for name in ('internal/database/collections.go', 'internal/invoice/legacy_sync.go', 'internal/pickup/legacy_sync.go',
                 'internal/chart_account/model.go', 'internal/journal/posting_engine.go',
                 'internal/invoice/payment_summary.go', 'internal/journal/clearance.go'):
        file = root / name
        sources[name] = hashlib.sha256(file.read_bytes()).hexdigest()
    revision = subprocess.check_output(['git', '-C', str(root), 'rev-parse', 'HEAD'], text=True).strip()
    SNAPSHOT.write_text(json.dumps({'api_revision': revision, 'sources': sources, 'types': selected}, indent=2, sort_keys=True) + '\n')


def _omit_empty_references(type_name, doc):
    """Optional unresolved references are absent, never {_id: 0} or {}."""
    schema = contract()['types'].get(type_name.lstrip('*'))
    if not isinstance(schema, dict) or not isinstance(doc, dict):
        return
    for key, entry in list(doc.items()):
        typ = schema.get(key, '')
        target = contract()['types'].get(typ.lstrip('*'))
        if typ.startswith('*') and isinstance(target, dict) and '_id' in target:
            if isinstance(entry, dict) and key == 'paymentMethod' and not entry.get('_id'):
                entry.pop('_id', None)
                continue
            if entry is None or (isinstance(entry, dict) and (not entry or ('_id' in entry and not entry['_id']))):
                doc.pop(key)
                continue
        if isinstance(entry, dict):
            _omit_empty_references(typ, entry)


_REQUIRED = {
    'branch': ('_id', 'name', 'code', 'phones', 'settings'),
    'customer': ('name', 'customerType', 'active', 'phones', 'addresses', 'receivers'),
    'employee': ('_id', 'name', 'active', 'phones'),
    'user': ('_id', 'name', 'active'),
    'container': ('_id', 'name', 'sender_doc_type', 'receiver_doc_type'),
    'delivery': ('_id', 'name', 'date', 'employees'),
    'pickup': ('date', 'branch', 'sender', 'receivers', 'completed', 'comments'),
    'invoice': ('number', 'date', 'branch', 'sender', 'registration',
                'cost', 'payment', 'balance', 'discount', 'surcharge', 'paidStatus', 'invoiceDetails'),
    'detail': ('_id', 'name', 'quantity', 'price', 'total', 'labels', 'barcodes', 'invoice'),
    'barcode': ('_id', 'barcodeId', 'number', 'status', 'invoice'),
    'journal': ('date', 'branch', 'transactionType', 'transactionAmount', 'transactionBalance',
                'accounts', 'version', 'transactionStatus', 'reconciliationStatus',
                'clearanceStatus', 'pendingChange', 'autoReconciled', 'invoicePaymentApplied',
                'clearingRequired'),
    'income_statement': ('_id', 'date', 'branch', 'status', 'summaryTotal'),
    'city': ('_id', 'name', 'active'),
    'invoice_description': ('_id', 'name', 'price'),
}


def validate_record(kind, doc):
    """Validate a complete import at its write boundary, not an HTTP partial model.

    Source attribution, Firebase linking, daily routes and approval actors are not
    required to decode historical records. Missing operational identity or broken
    financial invariants must fail before writes.
    """
    return _validate_record(kind, doc, _REQUIRED[kind])


def validate_historical_customer(doc):
    """Preserve unnamed legacy customers without relaxing normal record validation."""
    legacy = doc.get('legacyCustomerId')
    _validate('uint32', legacy, 'customer.legacyCustomerId')
    if legacy == 0:
        raise ValueError('customer.legacyCustomerId: nonzero source identity required')
    if not isinstance(doc.get('name'), str):
        raise ValueError('customer.name: historical names must remain strings')
    required = tuple(key for key in _REQUIRED['customer'] if key != 'name')
    return _validate_record('customer', doc, required)


def validate_historical_invoice(doc):
    _validate('uint32', doc.get('legacyInvoiceId'), 'invoice.legacyInvoiceId')
    if not doc['legacyInvoiceId']:
        raise ValueError('invoice: historical source identity required')
    return _validate_record('invoice', doc, _REQUIRED['invoice'], historical=True)


def validate_historical_detail(doc):
    _validate('uint32', doc.get('legacyDetailId'), 'detail.legacyDetailId')
    if not doc['legacyDetailId']:
        raise ValueError('detail: historical source identity required')
    # Legacy billing amounts were entered independently of unit price/quantity.
    # Preserve absent quantity and blank descriptions instead of inventing values.
    required = tuple(key for key in _REQUIRED['detail'] if key not in ('quantity', 'name'))
    return _validate_record('detail', doc, required, historical=True)


def _validate_record(kind, doc, required, *, historical=False):
    from pg2mongo.money import cents, balanced_accounts
    validate_document(kind, doc)
    for key in required:
        value = doc.get(key)
        if value is None or (isinstance(value, str) and not value.strip()):
            raise ValueError(f'{kind}.{key}: required import field')
    if '_id' in doc and (not doc['_id'] or doc['_id'] == ObjectId('000000000000000000000000')):
        raise ValueError(f'{kind}._id: nonzero identity required')
    _validate_references_and_enums(ROOTS[kind], doc, kind)
    if kind == 'customer':
        addresses = doc['addresses']
        if addresses and sum(a.get('isPrimary', False) for a in addresses) != 1:
            raise ValueError('customer.addresses: exactly one primary address required')
        if any(not isinstance(a.get('_id'), ObjectId) for a in addresses):
            raise ValueError('customer.addresses: stable ObjectID required')
    if kind == 'invoice':
        values = {key: cents(doc[key]) for key in ('cost', 'discount', 'payment', 'balance', 'surcharge')}
        if any(value < 0 for key, value in values.items() if not (historical and key == 'balance')):
            raise ValueError('invoice: negative financial totals')
        if values['balance'] != values['cost'] - values['discount'] - values['payment']:
            raise ValueError('invoice.balance: must equal cost - discount - payment')
        if not historical and doc['paidStatus'] != ('CLOSED' if values['balance'] == 0 else 'OPEN'):
            raise ValueError('invoice.paidStatus: inconsistent with balance')
    if kind in ('detail', 'invoice_description'):
        for key in ('quantity', 'price', 'total', 'labels'):
            if key in doc and doc[key] < 0:
                raise ValueError(f'{kind}.{key}: negative amount')
        if kind == 'detail' and not historical and cents(doc['total']) != cents(cents(doc['price']) * Decimal(str(doc['quantity']))):
            raise ValueError('detail.total: must equal quantity * price')
    if kind == 'journal':
        method = (doc.get('paymentMethod') or {}).get('name')
        if method and method not in {'CASH', 'CHECK', 'ZELLE', 'DEPOSIT', 'CREDIT-CARD', 'DEBIT-CARD', 'WIRE'}:
            raise ValueError('journal.paymentMethod: unsupported value')
        balanced_accounts(doc['accounts'])
        if cents(doc['transactionBalance']) != 0 or cents(doc['transactionAmount']) < 0:
            raise ValueError('journal: invalid transaction totals')
        if doc['version'] <= 0:
            raise ValueError('journal.version: must be positive')
        receipt = doc['transactionType'] in ('PAYMENT', 'INITIAL-PAYMENT')
        if receipt and not doc['clearingRequired'] and not doc['invoicePaymentApplied']:
            raise ValueError('journal: immediately posted receipt must be marked applied')
        if doc['clearingRequired'] and not doc.get('invoice'):
            raise ValueError('journal: deferred receipt requires an invoice')
    return doc


def _validate_references_and_enums(type_name, value, path):
    if value is None:
        return
    typ = type_name.lstrip('*')
    if typ.startswith('[]'):
        for i, entry in enumerate(value):
            _validate_references_and_enums(typ[2:], entry, f'{path}[{i}]')
        return
    schema = contract()['types'].get(typ)
    if not isinstance(schema, dict) or not isinstance(value, dict):
        return
    if typ == 'core.CustomerParty' and not value.get('_id'):
        raise ValueError(f'{path}._id: resolved customer required')
    for key, entry in value.items():
        if key in ('_id', 'barcodeId') and (not entry or entry == ObjectId('000000000000000000000000')):
            raise ValueError(f'{path}.{key}: nonzero reference required')
        enums = {
            'customerType': (1, 2), 'registration': ('PENDING', 'COMPLETED'),
            'transactionStatus': ('ACTIVE', 'VOIDED', 'REVERSED'),
            'clearanceStatus': ('NOT_REQUIRED', 'OUTSTANDING', 'CLEARED'),
            'reconciliationStatus': ('NOT_REQUIRED', 'OUTSTANDING', 'RECONCILED'),
            'transactionType': ('INITIAL-PAYMENT', 'PAYMENT', 'SALES', 'EXPENSE', 'DISCOUNT',
                                'SURCHARGE', 'TRANSFER', 'LOAN', 'LOAN-PAYMENT', 'LOAN-DECREASE',
                                'REFUND', 'VOID', 'COMMISSION', 'OTHER', 'INVENTORY'),
        }
        allowed = enums.get(key)
        if typ == 'income_statement.IncomeStatement' and key == 'status':
            allowed = ('open', 'closing', 'closed')
        if allowed and entry not in allowed:
            raise ValueError(f'{path}.{key}: unsupported value {entry!r}')
        if key in schema:
            nested = schema[key].lstrip('*')
            target = contract()['types'].get(nested)
            if (isinstance(entry, dict) and key in {'branch', 'container', 'delivery', 'sender', 'receiver', 'invoice', 'incomeStatement', 'employee', 'supervisor', 'customer', 'status'}
                    and isinstance(target, dict) and '_id' in target and '_id' not in entry):
                raise ValueError(f'{path}.{key}._id: reference identity required')
            _validate_references_and_enums(schema[key], entry, f'{path}.{key}')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--refresh', action='store_true', help='Refresh only after reviewing API changes and importer tests')
    args = parser.parse_args()
    if args.refresh:
        refresh(api_path())
    else:
        check_api_contract()
    print('API BSON contract checked.')
