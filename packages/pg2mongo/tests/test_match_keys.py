from pg2mongo.builders.customer_build import build_customer_doc
from pg2mongo.match_keys import customer_match_filter, invoice_match_filter, pickup_match_filter


def test_customer_match_filter_uses_canonical_legacy_identity():
    doc = build_customer_doc(
        {
            "id": 99,
            "name": "Acme",
            "c_type": 0, "account_bal": 0, "active": True,
            "id_number": "RNC-123",
            "phone1": "3055551000",
        }
    )
    assert customer_match_filter(doc) == {"legacyCustomerId": 99}
    # Natural-key collisions must not override canonical identity.
    assert doc["legacyCustomerId"] == 99 and "oldID" not in doc


def test_invoice_match_filter():
    assert invoice_match_filter({"number": "INV-1"}) == {"number": "INV-1"}


def test_pickup_match_filter_legacy_addresses_fallback():
    filt = pickup_match_filter(
        {
            "date": "2026-01-01",
            "sender": {
                "name": "Maria",
                "addresses": [{"isPrimary": True, "address1": "456 Oak"}],
            },
        }
    )
    assert filt["sender.address.address1"] == "456 Oak"


def test_pickup_match_filter():
    filt = pickup_match_filter(
        {
            "date": "2026-01-01",
            "sender": {
                "name": "Maria",
                "address": {"address1": "123 Main"},
            },
        }
    )
    assert filt["sender.name"] == "Maria"
    assert filt["sender.address.address1"] == "123 Main"
