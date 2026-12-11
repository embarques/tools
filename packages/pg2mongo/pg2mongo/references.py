"""Resolve legacy customer IDs in bounded batches, never invent Mongo identities."""
from bson import ObjectId
from pg2mongo import collections as cols


def customer_ids_for_rows(db, rows, *, session=None):
    ids = sorted({int(row[f'{prefix}.id']) for row in rows for prefix in ('sender', 'receiver')
                  if row.get(f'{prefix}.id')})
    if not ids:
        return {}
    found = {}
    for item in db[cols.CUSTOMERS].find(
        {'$or': [{'legacyCustomerId': {'$in': ids}}, {'oldID': {'$in': ids}}]},
        {'_id': 1, 'legacyCustomerId': 1, 'oldID': 1}, session=session,
    ):
        if not isinstance(item['_id'], ObjectId):
            raise ValueError('Customer target _id must be a Mongo ObjectID')
        for key in ('legacyCustomerId', 'oldID'):
            source_id = item.get(key)
            if source_id in ids:
                if source_id in found and found[source_id] != item['_id']:
                    raise ValueError(f'Ambiguous customer mapping for legacy ID {source_id}')
                found[source_id] = item['_id']
    missing = set(ids) - found.keys()
    if missing:
        raise ValueError(f'Import customers first; unresolved customer IDs: {sorted(missing)}')
    return found


def assign_party_ids(doc, row, customer_ids):
    for prefix in ('sender', 'receiver'):
        source_id = row.get(f'{prefix}.id')
        if not source_id:
            continue
        target = customer_ids.get(int(source_id))
        if not isinstance(target, ObjectId):
            raise ValueError(f'{prefix}: unresolved customer ID {source_id}')
        party = doc.get(prefix)
        if prefix == 'receiver' and 'receivers' in doc:
            party = doc['receivers'][0] if doc['receivers'] else None
        if party is not None:
            party['_id'] = target


# Storage paths and tenant-local target collections. Distinct DTO id tags matter.
REFERENCE_FIELDS = {
    'customer': [('branch._id', cols.BRANCHES)],
    'employee': [('branch._id', cols.BRANCHES)],
    'user': [('branch._id', cols.BRANCHES)],
    'delivery': [('container._id', cols.CONTAINERS), ('employees.id', cols.EMPLOYEES)],
    'income_statement': [('branch._id', cols.BRANCHES), ('container._id', cols.CONTAINERS),
                         ('delivery._id', cols.DELIVERIES)],
    'invoice': [('branch._id', cols.BRANCHES), ('sender._id', cols.CUSTOMERS),
                ('receiver._id', cols.CUSTOMERS), ('container._id', cols.CONTAINERS),
                ('supervisor._id', cols.EMPLOYEES)],
    'pickup': [('branch._id', cols.BRANCHES), ('sender._id', cols.CUSTOMERS),
               ('receivers._id', cols.CUSTOMERS)],
    'barcode': [('container._id', cols.CONTAINERS), ('delivery._id', cols.DELIVERIES),
                ('status._id', cols.BARCODE_STATUSES)],
    'journal': [('branch._id', cols.BRANCHES), ('incomeStatement._id', cols.INCOME_STATEMENTS),
                ('employee._id', cols.EMPLOYEES), ('customer._id', cols.CUSTOMERS)],
}


def path_values(document, path):
    if isinstance(path, str):
        path = path.split('.')
    if not path:
        return [document]
    if isinstance(document, list):
        return [value for entry in document for value in path_values(entry, path)]
    if not isinstance(document, dict) or path[0] not in document:
        return []
    return path_values(document[path[0]], path[1:])


def validate_reference_batch(db, kind, docs, *, session=None):
    """Resolve references in bounded projected queries against this tenant only."""
    for path, collection in REFERENCE_FIELDS.get(kind, []):
        ids = {value for doc in docs for value in path_values(doc, path) if value is not None}
        ordered = list(ids)
        for start in range(0, len(ordered), 500):
            chunk = ordered[start:start + 500]
            with db[collection].find({'_id': {'$in': chunk}}, {'_id': 1}, session=session, max_time_ms=60000) as cursor:
                found = {doc['_id'] for doc in cursor}
            if set(chunk) != found:
                raise ValueError(f'{kind}.{path}: unresolved tenant references {sorted(set(chunk) - found, key=str)}')


def resolve_journal_accounts(db, docs, *, session=None):
    """Use canonical target snapshots; never trust that a numeric ID means the same account."""
    ids = list({line['_id'] for doc in docs for line in doc['accounts']})
    found = {}
    for start in range(0, len(ids), 500):
        with db[cols.CHART_ACCOUNTS].find({'_id': {'$in': ids[start:start + 500]}},
                {'_id': 1, 'name': 1, 'type': 1, 'nonPosting': 1}, session=session, max_time_ms=60000) as cursor:
            found.update({item['_id']: item for item in cursor})
    for doc in docs:
        for line in doc['accounts']:
            target = found.get(line['_id'])
            if not target or target.get('nonPosting') or not target.get('name') or not target.get('type'):
                raise ValueError(f"Journal account {line['_id']} is missing or is not a posting account")
            for key in ('name', 'type'):
                source = str(line.get(key) or '').strip().upper()
                if source and source != str(target[key]).strip().upper():
                    raise ValueError(f"Journal account {line['_id']} {key} differs from the target chart; map it explicitly")
                line[key] = target[key]
