"""Read-only gates for a fresh legacy import. Never infer financial approvals."""
from pg2mongo.money import balanced_accounts

import click
from pg2mongo import collections as cols
from pg2mongo.employee_mapping import resolve_company
from pg2mongo.clients import connect_mongo
from pg2mongo.contract import validate_document, validate_record, validate_historical_invoice, validate_historical_detail
from pg2mongo.references import REFERENCE_FIELDS
from pg2mongo.transfer.common import resolve_settings_from_ctx


def setup_errors(db):
    errors = []
    for collection in (cols.PERMISSIONS, cols.ROLES, cols.CHART_ACCOUNTS, cols.BARCODE_STATUSES):
        if db[collection].find_one({}, {'_id': 1}) is None:
            errors.append(f'{collection}: missing API seed; run tenant create/db seed first')
    indexes = db[cols.INVOICES].index_information()
    if not any(i.get('unique') and not i.get('sparse') and not i.get('partialFilterExpression') and i.get('key') == [('number', 1)] for i in indexes.values()):
        errors.append('invoices: missing API unique number index; run emsys-cli db migrate')
    return errors


def administrator_errors(db, uid):
    errors = []
    users = list(db[cols.USERS].find({'uid': uid}, {'_id': 1, 'active': 1, 'role': 1, 'branch': 1}).limit(2))
    if len(users) != 1 or not users[0].get('active'):
        return ['administrator: expected exactly one active tenant user for the supplied UID']
    user = users[0]
    role = db[cols.ROLES].find_one({'_id': (user.get('role') or {}).get('_id')})
    if not role or not role.get('active'):
        errors.append('administrator: missing/inactive role')
    else:
        expected = {p['_id'] for p in db[cols.PERMISSIONS].find({}, {'_id': 1})}
        actual = {p.get('_id') for p in role.get('permissions', [])}
        if expected - actual:
            errors.append(f'administrator: role missing {len(expected - actual)} permissions')
    branch_id = (user.get('branch') or {}).get('_id')
    if not branch_id or not db[cols.BRANCHES].find_one({'_id': branch_id}, {'_id': 1}):
        errors.append('administrator: missing valid tenant branch')
    if db[cols.EMPLOYEES].count_documents({'user._id': user['_id'], 'active': True}, limit=2) != 1:
        errors.append('administrator: link exactly one active employee for invoice/payment operations')
    return errors


def dangling_count(db, collection, field, target, *, required=False):
    match = {} if required else {field: {'$exists': True, '$ne': None}}
    pipeline = [{'$match': match}]
    if field.split('.')[0] in {'accounts', 'receivers', 'invoiceDetails', 'employees', 'barcodes'}:
        pipeline.append({'$unwind': {'path': '$' + field.split('.')[0], 'preserveNullAndEmptyArrays': required}})
    pipeline += [{'$lookup': {'from': target, 'localField': field,
                'foreignField': '_id', 'as': '_resolved'}},
                {'$match': {'_resolved': {'$size': 0}}}, {'$count': 'count'}]
    with db[collection].aggregate(pipeline, maxTimeMS=60000) as cursor:
        return next(cursor, {}).get('count', 0)


def audit_target(db, admin_uid):
    errors = setup_errors(db) + administrator_errors(db, admin_uid)
    errors += audit_models(db)
    for field, values in (('version', None), ('transactionStatus', ['ACTIVE', 'VOIDED', 'REVERSED']),
                          ('reconciliationStatus', ['OUTSTANDING', 'RECONCILED', 'NOT_REQUIRED']),
                          ('clearanceStatus', ['OUTSTANDING', 'CLEARED', 'NOT_REQUIRED'])):
        query = {field: {'$nin': values}} if values else {'$or': [{field: {'$exists': False}}, {field: {'$lte': 0}}]}
        count = db[cols.JOURNALS].count_documents(query, maxTimeMS=60000)
        if count:
            errors.append(f'journals.{field}: {count} missing/invalid lifecycle values')
    count = db[cols.JOURNALS].count_documents({'transactionType': {'$in': ['PAYMENT', 'INITIAL-PAYMENT']},
        'clearingRequired': True, 'invoicePaymentApplied': {'$exists': False}}, maxTimeMS=60000)
    if count:
        errors.append(f'journals: {count} deferred receipts are missing invoice application state')
    return errors


MODEL_COLLECTIONS = {
    'branch': cols.BRANCHES, 'customer': cols.CUSTOMERS, 'employee': cols.EMPLOYEES,
    'user': cols.USERS, 'container': cols.CONTAINERS, 'delivery': cols.DELIVERIES,
    'pickup': cols.PICKUPS, 'invoice': cols.INVOICES, 'detail': cols.INVOICE_DETAILS,
    'barcode': cols.BARCODES, 'journal': cols.JOURNALS,
    'income_statement': cols.INCOME_STATEMENTS, 'city': cols.CITIES,
    'invoice_description': cols.INVOICE_DESCRIPTIONS,
}


def audit_models(db):
    """Check model shape and tenant references without requiring login/origin evidence."""
    errors = []
    for kind, collection in MODEL_COLLECTIONS.items():
        invalid = 0
        with db[collection].find({}).batch_size(500).max_time_ms(60000) as cursor:
            for doc in cursor:
                try:
                    if kind == 'invoice' and doc.get('legacyInvoiceId'):
                        validate_historical_invoice(doc)
                    elif kind == 'detail' and doc.get('legacyDetailId'):
                        validate_historical_detail(doc)
                    elif 'oldID' in doc or doc.get('sourceSystem') == 'pg2mongo':
                        validate_record(kind, doc)
                    else:
                        validate_document(kind, doc)
                    if kind == 'journal':
                        balanced_accounts(doc.get('accounts'))
                except (ValueError, ArithmeticError):
                    invalid += 1
        if invalid:
            errors.append(f'{collection}: {invalid} documents violate the API import contract')
        for field, target in REFERENCE_FIELDS.get(kind, []):
            count = dangling_count(db, collection, field, target)
            if count:
                errors.append(f'{collection}.{field}: {count} unresolved tenant references')
    for collection, field, target in (
        (cols.JOURNALS, 'accounts._id', cols.CHART_ACCOUNTS),
        (cols.INVOICES, 'invoiceDetails._id', cols.INVOICE_DETAILS),
        (cols.INVOICE_DETAILS, 'invoice._id', cols.INVOICES),
        (cols.BARCODES, 'invoice._id', cols.INVOICES),
    ):
        count = dangling_count(db, collection, field, target, required=collection != cols.INVOICES)
        if count:
            errors.append(f'{collection}.{field}: {count} missing/unresolved references')
    return errors


@click.command('check-target')
@click.option('--models-only', is_flag=True, help='Check stored objects and references without administrator/Firebase setup.')
@click.option('--setup-only', is_flag=True, help='Check API seeds/indexes before the import.')
@click.option('--admin-uid', help='Override admin.uid from db.toml for the final check.')
@click.pass_context
def check_target_cmd(ctx, setup_only, admin_uid, models_only):
    """Read-only local tenant checks; does not certify source completeness or Firebase."""
    if setup_only and models_only:
        raise click.UsageError('Choose either --setup-only or --models-only')
    settings = resolve_settings_from_ctx(ctx)
    if not setup_only and not models_only:
        admin_uid = (admin_uid if admin_uid is not None else settings.admin.uid).strip()
        if not admin_uid:
            raise click.UsageError('Set admin.uid in db.toml or pass --admin-uid')
    client = connect_mongo(settings)
    try:
        if not setup_only and not models_only:
            try:
                resolve_company(client, settings)
            except ValueError as exc:
                raise click.ClickException(str(exc)) from exc
        db = client[settings.mongo.db]
        errors = audit_models(db) if models_only else (setup_errors(db) if setup_only else audit_target(db, admin_uid))
        for error in errors:
            click.echo(error)
        if errors:
            raise click.ClickException(f'{len(errors)} readiness checks failed for {db.name}')
        click.echo(f'Target checks passed for {db.name}; reconcile source totals and verify portal login separately.')
    finally:
        client.close()
