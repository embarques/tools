"""Compatibility entry points for the old TableSpec aliases."""
from pg2mongo.builders.customer_build import build_customer_doc
from pg2mongo.builders.invoice_build import build_invoice_doc


def map_customer_view_row_to_doc(row):
    converted = dict(row)
    for key in ('address1', 'address2', 'city', 'state', 'zipcode', 'country'):
        if key in row:
            converted['address.' + key] = row[key]
    if 'apt' in row:
        converted['address.apt'] = row['apt']
    return build_customer_doc(converted)


def map_invoice_view_row_to_doc(row):
    converted = dict(row)
    for prefix in ('sender', 'receiver'):
        for key in ('id', 'name', 'cus_type', 'phone1', 'phone2'):
            if prefix + '_' + key in row:
                converted[prefix + '.' + key] = row[prefix + '_' + key]
        for key in ('address1', 'address2', 'city', 'state', 'zipcode', 'country'):
            if prefix + '_' + key in row:
                converted[prefix + '.address.' + key] = row[prefix + '_' + key]
        if prefix + '_apt' in row:
            converted[prefix + '.address.apt'] = row[prefix + '_apt']
    return build_invoice_doc(converted)
