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
