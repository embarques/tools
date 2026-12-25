"""Resolve legacy customer IDs in bounded batches, never invent Mongo identities."""
from bson import ObjectId
import re
from pg2mongo import collections as cols


from pg2mongo.customer_mapping import resolve_customer_ids


# Reviewed Tenares source identity -> current seeded chart identity. Money and
# sourceJournalId stay unchanged; numeric equality alone is never a crosswalk.
LEGACY_JOURNAL_ACCOUNTS = {
    (1, 'CASH', 'ASSET'): (1, 'CASH ON HAND', 'ASSET'),
    (6, 'SALES', 'REVENUE'): (4, 'SALES', 'REVENUE'),
    (18, 'SALES DISCOUNTS', 'REVENUE'): (3, 'SALES DISCOUNTS', 'CONTRA-REVENUE'),
}


def customer_ids_for_rows(db, rows, *, company_id=None, session=None):
    ids = {int(row[f'{prefix}.id']) for row in rows for prefix in ('sender', 'receiver')
           if row.get(f'{prefix}.id')}
    return resolve_customer_ids(db, ids, company_id=company_id, session=session)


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
    'customer': [('createdBy._id', cols.USERS), ('updatedBy._id', cols.USERS)],
    'employee': [('branch._id', cols.BRANCHES)],
    'user': [('branch._id', cols.BRANCHES)],
    'delivery': [('container._id', cols.CONTAINERS), ('employees.id', cols.EMPLOYEES)],
    'income_statement': [('branch._id', cols.BRANCHES), ('container._id', cols.CONTAINERS),
                         ('delivery._id', cols.DELIVERIES)],
    'invoice': [('branch._id', cols.BRANCHES), ('sender._id', cols.CUSTOMERS),
                ('receiver._id', cols.CUSTOMERS), ('container._id', cols.CONTAINERS),
                ('supervisor._id', cols.EMPLOYEES), ('createdBy._id', cols.USERS), ('updatedBy._id', cols.USERS)],
    'pickup': [('branch._id', cols.BRANCHES), ('sender._id', cols.CUSTOMERS),
               ('receivers._id', cols.CUSTOMERS), ('createdBy._id', cols.USERS)],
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
    ids = list({line['_id'] for doc in docs for line in doc['accounts']}
               | {target[0] for target in LEGACY_JOURNAL_ACCOUNTS.values()})
    names = sorted({str(line.get('name') or '').strip() for doc in docs for line in doc['accounts']
                    if str(line.get('name') or '').strip()})
    found = {}
    for start in range(0, max(len(ids), len(names)), 500):
        query = {'$or': [{'_id': {'$in': ids[start:start + 500]}},
                        {'name': {'$in': [re.compile('^' + re.escape(name) + '$', re.I)
                                         for name in names[start:start + 500]]}}]}
        with db[cols.CHART_ACCOUNTS].find(query,
                {'_id': 1, 'name': 1, 'type': 1, 'nonPosting': 1}, session=session, max_time_ms=60000) as cursor:
            found.update({item['_id']: item for item in cursor})
    for doc in docs:
        for line in doc['accounts']:
            identity = (line['_id'], str(line.get('name') or '').strip().upper(),
                        str(line.get('type') or '').strip().upper())
            reviewed = LEGACY_JOURNAL_ACCOUNTS.get(identity)
            if reviewed:
                candidate = found.get(reviewed[0])
                if (not candidate or candidate.get('nonPosting')
                    or (candidate.get('name'), candidate.get('type')) != reviewed[1:]):
                    raise ValueError(f"Journal account {line['_id']} reviewed target chart mapping is unavailable")
                line['_id'], line['name'], line['type'] = reviewed
            target = found.get(line['_id'])
            name, kind = (str(line.get(key) or '').strip().upper() for key in ('name', 'type'))
            if name and kind and (not target or str(target.get('name', '')).strip().upper() != name
                                  or str(target.get('type', '')).strip().upper() != kind):
                matches = [item for item in found.values() if not item.get('nonPosting')
                           and str(item.get('name', '')).strip().upper() == name
                           and str(item.get('type', '')).strip().upper() == kind]
                if len(matches) != 1:
                    raise ValueError(f"Journal account {line['_id']} requires one matching posting name/type; map it explicitly")
                target = matches[0]
            if not target or target.get('nonPosting') or not target.get('name') or not target.get('type'):
                raise ValueError(f"Journal account {line['_id']} is missing or is not a posting account")
            for key in ('name', 'type'):
                source = str(line.get(key) or '').strip().upper()
                if source and source != str(target[key]).strip().upper():
                    raise ValueError(f"Journal account {line['_id']} {key} differs from the target chart; map it explicitly")
                line[key] = target[key]
            line['_id'] = int(target['_id'])
