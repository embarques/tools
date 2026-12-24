"""Legacy customer lookup using the canonical tenant identity mapping."""
from pg2mongo import collections as cols
from pg2mongo.customer_mapping import resolve_customer_ids


def find_customer_in_mongo(mongo_client, mongo_db_name, pg_conn, pg_customer_id, *, session=None):
    db = mongo_client[mongo_db_name]
    target = resolve_customer_ids(db, [pg_customer_id], session=session)[pg_customer_id]
    return db[cols.CUSTOMERS].find_one({"_id": target}, {"_id": 1, "name": 1}, session=session)
