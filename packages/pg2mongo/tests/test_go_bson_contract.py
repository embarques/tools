"""Opt-in decoding with actual Go API models. No databases or network services."""
import json
import os
from pathlib import Path
import re
import subprocess

from bson import ObjectId, json_util
from bson.int64 import Int64
import pytest

from pg2mongo.contract import api_path, validate_record
from pg2mongo.builders.branch_build import build_branch_doc
from pg2mongo.builders.customer_build import build_customer_doc
from pg2mongo.builders.user_build import build_user_doc
from pg2mongo.builders.container_build import build_container_doc
from pg2mongo.builders.delivery_build import build_delivery_doc
from pg2mongo.builders.pickup_build import build_pickup_doc
from pg2mongo.builders.invoice_build import build_invoice_doc
from pg2mongo.builders.invoice_detail_build import build_invoice_detail_doc, build_barcode_doc
from pg2mongo.builders.income_statement_build import build_income_statement_doc
from pg2mongo.builders.city_build import build_city_doc
from pg2mongo.builders.invoice_description_build import build_invoice_description_doc
from pg2mongo.builders.journal_build import build_journal_transactions
from datetime import datetime, timezone


def test_all_imported_objects_decode_through_actual_api_models(tmp_path):
    if os.environ.get('RUN_GO_CONTRACT_TESTS') != 'true':
        pytest.skip('opt-in Go API contract compilation')
    api = api_path()
    stamp = datetime(2020, 1, 1, tzinfo=timezone.utc)
    sender, invoice_id = ObjectId(), ObjectId()
    customer = build_customer_doc({'id': 7, 'name': 'Sender', 'branch_id': 1,
                                  'c_type': 0, 'active': True, 'account_bal': 0,
                                  'address1': 'Main', 'phone1': '3055550101'})
    customer['_id'] = sender
    invoice = build_invoice_doc({'id': 1, 'number': 'INV1', 'branch_id': 1, 'invoice_date': stamp,
                                'sender.id': 7, 'cost': 10, 'discount': 0, 'payment': 10, 'balance': 0}, {7: sender})
    invoice['_id'] = invoice_id
    detail = build_invoice_detail_doc(1, {'description': 'Box', 'quantity': 1, 'labels': 1, 'price': 10, 'amount': 10})
    detail['_id'] = ObjectId()
    detail['invoice'] = {'_id': invoice_id}
    barcode = build_barcode_doc({'barcode.id': 1, 'barcode.number': 'LABEL-1', 'barcode.status_id': 1, 'barcode.status_name': 'ALM-NY'})
    barcode['invoice'] = {'_id': invoice_id}
    barcode['barcodeId'] = ObjectId()
    detail['barcodes'] = [barcode]
    invoice['invoiceDetails'] = [{'_id': detail['_id']}]
    common = {'transaction_id': 1, 'trans_date': stamp, 'branch_id': 1,
              'transaction_type_description': 'PAYMENT'}
    journal, = build_journal_transactions([dict(common, id=1, account_chart_id=1, debit=10),
                                          dict(common, id=2, account_chart_id=2, credit=10)])
    journal['_id'] = ObjectId()
    journal['invoice'] = {'_id': invoice_id}
    fixtures = {
        'branch': build_branch_doc({'id': 1, 'name': 'Main', 'code': 'MAIN'}),
        'customer': customer,
        'employee': {'_id': Int64(1), 'name': 'Driver', 'active': True, 'phones': []},
        'user': build_user_doc({'id': 1, 'username': 'User'}),
        'container': build_container_doc({'id': 1, 'designation': '1-26'}),
        'delivery': build_delivery_doc({'id': 1, 'delivery_number': 'Delivery', 'delivery_date': stamp,
                                       'employee_id': 1, 'employee_name': 'Driver'}),
        'pickup': build_pickup_doc({'id': 1, 'pickup_date': stamp.date().isoformat(), 'completed': False,
                                   'sender.id': 7}, branch={'_id': 1}, sender=customer),
        'invoice': invoice, 'detail': detail, 'barcode': barcode, 'journal': journal,
        'income_statement': build_income_statement_doc({'id': 1, 'stmt_date': stamp, 'branch_id': 1, 'invoice_total': 10}),
        'city': build_city_doc({'id': 1, 'name': 'City'}),
        'invoice_description': build_invoice_description_doc({'id': 1, 'description': 'Box', 'price': 10}),
    }
    for kind, doc in fixtures.items():
        validate_record(kind, doc)
    # An isolated child module can legally import the API's internal packages.
    # Dependencies are resolved from the installed cache, never external services.
    version = re.search(r'^go (\S+)', (api / 'go.mod').read_text(), re.M)[1]
    (tmp_path / 'go.mod').write_text(
        f'module github.com/embarques/emsys-api/importcontract\n\ngo {version}\n\n'
        f'require github.com/embarques/emsys-api v0.0.0\n'
        f'replace github.com/embarques/emsys-api => {api}\n')
    (tmp_path / 'go.sum').write_bytes((api / 'go.sum').read_bytes())
    source = Path(__file__).with_name('go_bson') / 'main.go'
    (tmp_path / 'main.go').write_bytes(source.read_bytes())
    result = subprocess.run(['go', 'run', '-mod=mod', '.'], cwd=tmp_path,
        input='\n'.join(json_util.dumps({'kind': k, 'doc': d}) for k, d in fixtures.items()),
        text=True, capture_output=True, timeout=120,
        env=dict(os.environ, GOPROXY='off', GOSUMDB='off'))
    assert result.returncode == 0, result.stderr
    decoded = dict(zip(fixtures, map(json.loads, result.stdout.splitlines()), strict=True))
    assert decoded['customer']['id'] == str(sender)
    assert decoded['customer']['addresses'][0]['address1'] == 'Main'
    assert decoded['invoice']['sender']['id'] == str(sender)
    assert decoded['invoice']['invoiceDetails'][0]['id'] == str(detail['_id'])
    assert decoded['detail']['invoice']['id'] == str(invoice_id)
    assert decoded['delivery']['employees'][0]['id'] == 1
    assert decoded['pickup']['sender']['id'] == str(sender)
    assert decoded['journal']['invoice']['id'] == str(invoice_id)
    assert decoded['journal']['transactionAmount'] == 10
    assert decoded['income_statement']['summaryTotal']['invoices'] == 10
