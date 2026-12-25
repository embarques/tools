from copy import deepcopy
from datetime import datetime, timezone
from unittest.mock import MagicMock

from bson import ObjectId
import pytest

from pg2mongo.builders.invoice_build import build_invoice_doc
from pg2mongo.builders.invoice_detail_build import build_invoice_detail_doc
from pg2mongo.contract import validate_record, validate_historical_detail, validate_historical_invoice
from pg2mongo.references import resolve_journal_accounts


def test_historical_amount_is_independent_and_normal_validation_stays_strict():
    detail = build_invoice_detail_doc(101, {'description':'Box','quantity':1,'labels':1,'price':0,'amount':25})
    detail.update(_id=ObjectId(),invoice={'_id':ObjectId()})
    validate_historical_detail(detail)
    assert detail['price'] == 0 and detail['total'] == 25
    with pytest.raises(ValueError, match='quantity \\* price'):
        validate_record('detail',detail)


def test_missing_quantity_and_blank_description_are_preserved_without_fabrication():
    detail = build_invoice_detail_doc(102, {'description':'','quantity':None,'labels':1,'price':0,'amount':40})
    detail.update(_id=ObjectId(),invoice={'_id':ObjectId()})
    validate_historical_detail(detail)
    assert 'quantity' not in detail and detail['name'] == '' and detail['total'] == 40
    with pytest.raises(ValueError, match='name|quantity'):
        validate_record('detail',detail)
    detail['legacyDetailId'] = 0
    with pytest.raises(ValueError, match='source identity'):
        validate_historical_detail(detail)


@pytest.mark.parametrize('payment,balance,status', [(125,-25,'CLOSED'),(100,0,'CHECK')])
def test_historical_overpayment_and_check_status_keep_source_money(payment,balance,status):
    header = build_invoice_doc({'id':103,'number':'TEST-103','cost':100,'discount':0,'payment':payment,
        'balance':balance,'paid_status':status,'branch_id':1,'invoice_date':datetime(2026,11,1,tzinfo=timezone.utc),
        'sender.id':7}, {7:ObjectId()})
    before = deepcopy(header)
    validate_historical_invoice(header)
    assert header == before
    with pytest.raises(ValueError, match='negative financial|paidStatus'):
        validate_record('invoice',header)
    header['balance'] += 1
    with pytest.raises(ValueError, match='balance'):
        validate_historical_invoice(header)


def test_account_crosswalk_requires_exact_posting_name_and_type():
    db = MagicMock()
    db['accounts'].find.return_value.__enter__.return_value = iter([
        {'_id':4,'name':'SALES','type':'REVENUE','nonPosting':False}])
    docs = [{'accounts':[{'_id':6,'name':'SALES','type':'REVENUE','debit':0,'credit':80,'sourceJournalId':2}]}]
    resolve_journal_accounts(db,docs)
    assert docs[0]['accounts'][0] == {'_id':4,'name':'SALES','type':'REVENUE',
                                    'debit':0,'credit':80,'sourceJournalId':2}


def test_account_crosswalk_does_not_guess_between_two_posting_matches():
    db = MagicMock()
    db['accounts'].find.return_value.__enter__.return_value = iter([
        {'_id':key,'name':'SALES','type':'REVENUE','nonPosting':False} for key in (4,44)])
    with pytest.raises(ValueError, match='map it explicitly'):
        resolve_journal_accounts(db,[{'accounts':[{'_id':66,'name':'SALES','type':'REVENUE'}]}])


def test_legacy_discount_account_is_not_counted_as_cash_received():
    from pg2mongo.builders.journal_build import build_journal_transactions
    common = {'transaction_id':7,'transaction_type_description':'INITIAL-PAYMENT',
              'trans_date':datetime(2026,11,1,tzinfo=timezone.utc)}
    rows = [dict(common,id=1,account_chart_id=1,account_chart_name='CASH',debit=30),
            dict(common,id=2,account_chart_id=2,account_chart_name='ACCOUNTS RECEIVABLE',debit=70),
            dict(common,id=3,account_chart_id=18,account_chart_name='SALES DISCOUNTS',debit=10),
            dict(common,id=4,account_chart_id=2,account_chart_name='ACCOUNTS RECEIVABLE',credit=10),
            dict(common,id=5,account_chart_id=6,account_chart_name='SALES',credit=100)]
    journal, = build_journal_transactions(rows)
    assert journal['transactionAmount'] == 30
    assert sum(a['debit'] for a in journal['accounts']) == 110


def test_native_bson_long_ids_are_accepted_with_the_same_range_checks():
    from bson.int64 import Int64
    from pg2mongo.contract import validate_document
    validate_document('employee', {'_id':Int64(42)})
    with pytest.raises(ValueError,match='uint16'):
        validate_document('employee', {'_id':Int64(65536)})
    with pytest.raises(ValueError,match='uint16'):
        validate_document('employee', {'_id':True})


def test_invoice_source_batches_cover_all_headers_with_bounded_queries():
    from pg2mongo.builders.invoice_detail_build import invoice_source_batches
    ids = list(range(1,206))
    headers = MagicMock()
    headers.fetchmany.side_effect = [[{'id':x} for x in ids[:100]],
                                     [{'id':x} for x in ids[100:200]],
                                     [{'id':x} for x in ids[200:]], []]
    pg = MagicMock()
    cursor = pg.cursor.return_value.__enter__.return_value
    rows = []
    def execute(query,params):
        assert 'invoice_id = ANY(%s)' in query
        assert 0 < len(params[0]) <= 100
        rows[:] = [{'invoice_id':x,'id':x,'quantity':1,'labels':0,'price':0,'amount':0}
                   for x in params[0]]
    cursor.execute.side_effect = execute
    cursor.__iter__.side_effect = lambda:iter(rows)
    source = list(invoice_source_batches(pg,headers))
    assert [row['id'] for row,_ in source] == ids
    assert [details[0]['invoice_id'] for _,details in source] == ids
    assert cursor.execute.call_count == 3
