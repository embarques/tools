"""Reviewed BSON contract extracted from the sibling API; no database access."""
from __future__ import annotations

import argparse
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

SNAPSHOT = Path(__file__).with_name('api_contract.json')
ROOTS = {
    'branch': 'core.Branch', 'customer': 'customer.Customer',
    'employee': 'employee.Employee', 'user': 'user.User',
    'container': 'container.Container', 'delivery': 'delivery.Delivery',
    'pickup': 'pickup.Pickup', 'invoice': 'invoice.Invoice',
    'detail': 'invoice.InvoiceDetail', 'barcode': 'barcode.Barcode',
    'journal': 'journal.Journal', 'income_statement': 'income_statement.IncomeStatement',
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
            if top and key == 'oldID':  # retained only as importer resume metadata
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
        valid = type(value) in (int, float) and math.isfinite(value)
    elif re.fullmatch(r'u?int(8|16|32|64)?', type_name):
        unsigned = type_name.startswith('u')
        bits = int(re.search(r'\d+', type_name)[0]) if re.search(r'\d+', type_name) else 64
        low, high = (0, 2**bits - 1) if unsigned else (-2**(bits-1), 2**(bits-1)-1)
        valid = type(value) is int and low <= value <= min(high, 2**63-1)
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
        if file.parent.name not in {'core', 'branch', 'customer', 'employee', 'user', 'container', 'delivery', 'pickup', 'invoice', 'barcode', 'journal', 'income_statement', 'route', 'vehicle', 'vehicle_route'}:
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
    for module in ('customer', 'invoice', 'pickup', 'journal', 'income_statement', 'delivery', 'branch', 'employee', 'user', 'container'):
        for name in ('service.go', 'repository.go'):
            file = root / 'internal' / module / name
            if file.exists():
                sources[str(file.relative_to(root))] = hashlib.sha256(file.read_bytes()).hexdigest()
    for name in ('internal/database/collections.go', 'internal/invoice/legacy_sync.go'):
        file = root / name
        sources[name] = hashlib.sha256(file.read_bytes()).hexdigest()
    revision = subprocess.check_output(['git', '-C', str(root), 'rev-parse', 'HEAD'], text=True).strip()
    SNAPSHOT.write_text(json.dumps({'api_revision': revision, 'sources': sources, 'types': selected}, indent=2, sort_keys=True) + '\n')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--refresh', action='store_true', help='Refresh only after reviewing API changes and importer tests')
    args = parser.parse_args()
    if args.refresh:
        refresh(api_path())
    else:
        check_api_contract()
    print('API BSON contract checked.')
