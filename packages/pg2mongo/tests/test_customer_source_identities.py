"""Customer identity and historical-name regressions; no live databases."""
import json
from unittest.mock import MagicMock

import pytest
from bson import ObjectId

from pg2mongo import collections as cols
from pg2mongo.contract import validate_historical_customer, validate_record
from pg2mongo.customer_import import apply_group, import_customers
from pg2mongo.customer_mapping import MAPPINGS
from pg2mongo.builders.customer_build import build_customer_doc

COMPANY = "64d5c0b0d1eab2aaf30b1819"


def source(identifier, *, name="Same Customer", balance="0.00", **fields):
    return {"id": identifier, "name": name, "c_type": 0, "account_bal": balance,
            "active": True, "phone1": "2015550100", **fields}


def database(customers=(), mappings=()):
    db = MagicMock()
    collections = {cols.CUSTOMERS: MagicMock(), MAPPINGS: MagicMock(), cols.USERS: MagicMock()}
    collections[cols.CUSTOMERS].find.return_value = list(customers)
    collections[MAPPINGS].find.return_value = list(mappings)
    collections[cols.USERS].find.return_value = []
    db.__getitem__.side_effect = collections.__getitem__
    return db


def preview(tmp_path, rows, db=None):
    path = tmp_path / "customers.json"
    path.write_text(json.dumps({"success": True, "totalCount": len(rows), "data": rows}))
    return import_customers(db if db is not None else database(), COMPANY, path,
                            tmp_path / "report.json", dry_run=True)


def test_same_contacts_with_different_types_and_balances_stay_separate(tmp_path):
    report = preview(tmp_path, [source(1, balance="12.34"), source(2, balance="-56.78", c_type=1)])
    assert not report["blocked"]
    assert report["counts"]["wouldInsert"] == 2
    assert report["counts"]["mergeConflicts"] == 0
    assert [entry["legacyCustomerIds"] for entry in report["groups"]] == [[1], [2]]
    assert build_customer_doc(source(1, balance="12.34"))["accountBalance"] == 12.34
    assert build_customer_doc(source(2, balance="-56.78"))["accountBalance"] == -56.78


@pytest.mark.parametrize("name,expected", [(None, ""), ("", ""), ("   ", "   "), ("unknown", "unknown")])
def test_historical_names_are_preserved_and_reported_without_blocking(tmp_path, name, expected):
    row = source(1, name=name)
    report = preview(tmp_path, [row])
    assert not report["blocked"]
    assert report["counts"]["placeholderNames"] == 1
    doc = build_customer_doc(row)
    assert doc["name"] == expected
    validate_historical_customer(doc)
    if not expected.strip():
        with pytest.raises(ValueError, match="customer.name"):
            validate_record("customer", doc)


def test_previously_merged_mapping_is_not_silently_split(tmp_path):
    target = ObjectId()
    db = database(customers=[{"_id": target, "legacyCustomerId": 1, "customerType": 1}],
                  mappings=[{"_id": 2, "companyId": COMPANY, "sourceSystem": "tenares",
                             "canonicalLegacyCustomerId": 1, "emsysCustomerId": target}])
    report = preview(tmp_path, [source(1), source(2)], db)
    assert report["blocked"]
    assert any("Previously merged" in entry["reason"] for entry in report["errors"])
    db[cols.CUSTOMERS].insert_one.assert_not_called()
    db[cols.CUSTOMERS].update_one.assert_not_called()


def test_same_contacts_already_imported_under_separate_ids_are_reused(tmp_path):
    customers = [{"_id": ObjectId(), "legacyCustomerId": key, "customerType": 1,
                  "name": "Same Customer", "phones": [{"number": "+12015550100"}], "addresses": [],
                  "accountBalance": 0.0}
                 for key in (1, 2)]
    report = preview(tmp_path, [source(1), source(2)], database(customers))
    assert not report["blocked"]
    assert report["counts"]["wouldUpdate"] == 2
    assert len({entry["emsysCustomerId"] for entry in report["groups"]}) == 2


def test_writes_keep_distinct_balances_and_one_to_one_mappings():
    db = database()
    db[cols.CUSTOMERS].find_one.return_value = None
    targets = []
    for key, balance in ((1, "12.34"), (2, "-56.78")):
        entry = {"legacyCustomerIds": [key], "canonicalLegacyCustomerId": key}
        targets.append(apply_group(db, COMPANY, entry, build_customer_doc(source(key, balance=balance)), None, None))
    assert targets[0] != targets[1]
    inserts = [call.args[0] for call in db[cols.CUSTOMERS].insert_one.call_args_list]
    assert [(doc["legacyCustomerId"], doc["accountBalance"]) for doc in inserts] == [(1, 12.34), (2, -56.78)]
    aliases = [call.args[0] for call in db[MAPPINGS].update_one.call_args_list]
    assert [(alias["_id"], alias["canonicalLegacyCustomerId"], alias["emsysCustomerId"])
            for alias in aliases] == [(1, 1, targets[0]), (2, 2, targets[1])]


def test_legacy_name_exception_still_requires_real_source_identity():
    doc = build_customer_doc(source(1, name=None))
    doc["legacyCustomerId"] = 0
    with pytest.raises(ValueError, match="nonzero"):
        validate_historical_customer(doc)
