from pg2mongo.builders.customer_build import build_customer_doc


def test_build_customer_doc_uses_new_contact_shape():
    doc = build_customer_doc(
        {
            "id": 10,
            "name": "Acme Corp",
            "c_type": 1,
            "account_bal": 0,
            "phone1": "+12015550100",
            "phone2": "305-555-0101",
            "id_number": "123456789",
            "active": True,
            "branch_id": 1,
            "branch_code": "NYC",
            "branch_name": "New York",
            "address1": "123 Main St",
            "city": "Miami",
            "state": "FL",
            "zipcode": "33101",
            "country": "US",
        }
    )

    assert "oldID" not in doc
    assert doc["customerType"] == 2
    assert doc["phones"] == [
        {"type": "other", "number": "+12015550100", "isPrimary": True},
        {"type": "other", "number": "+13055550101", "isPrimary": False},
    ]
    assert doc["email"] == ""
    assert doc["IDNumber"] == "123456789"
    assert doc["notes"] == ""
    assert "branch" not in doc
    assert {key: doc["addresses"][0][key] for key in ("address1", "city", "state", "zipcode", "country")} == {
        "address1": "123 Main St",
        "city": "Miami",
        "state": "FL",
        "zipcode": "33101",
        "country": "US",
    }
    assert "address" not in doc
    assert doc["addresses"][0]["isPrimary"] is True
    assert doc["legacyCustomerId"] == 10
    assert "phone1" not in doc
    assert "phone2" not in doc
