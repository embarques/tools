from pg2mongo.builders.customer_build import build_customer_doc


def test_build_customer_doc_uses_new_contact_shape():
    doc = build_customer_doc(
        {
            "id": 10,
            "name": "Acme Corp",
            "cus_type": 1,
            "phone1": "+12015550100",
            "phone2": "305-555-0101",
            "id_number": "123456789",
            "active": True,
            "branch_id": 1,
            "branch_code": "NYC",
            "branch_name": "New York",
            "address.address1": "123 Main St",
            "address.city": "Miami",
            "address.state": "FL",
            "address.zipcode": "33101",
            "address.country": "US",
        }
    )

    assert doc["oldID"] == 10
    assert doc["customerType"] == 2
    assert doc["phones"] == [
        {"type": "mobile", "number": "+12015550100", "isPrimary": True},
        {"type": "business", "number": "+13055550101"},
    ]
    assert doc["email"] == ""
    assert doc["IDNumber"] == "123456789"
    assert doc["notes"] == ""
    assert doc["branch"] == {"_id": 1, "code": "NYC", "name": "New York"}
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
