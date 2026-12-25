from __future__ import annotations

from typing import Any, Dict, List
import json

import click
from pg2mongo.contract import validate_document, validate_record
from bson import ObjectId

from pg2mongo.references import resolve_journal_accounts, validate_reference_batch
from pg2mongo.employee_mapping import map_employee_rows
from pg2mongo import collections as cols
from pg2mongo.builders.journal_build import build_journal_transactions
from pg2mongo.utils import pg_row_to_dict
from pg2mongo.replay import require_same_fields


def journal_for_invoice(template, invoice_id, invoice_doc):
    doc = dict(template)
    doc["invoice"] = {"_id": invoice_id}
    if invoice_doc:
        doc["invoice"].update({key: invoice_doc[key] for key in ("number", "cost", "payment", "balance") if key in invoice_doc})
        sender = invoice_doc.get("sender")
        if sender:
            doc["customer"] = {key: sender[key] for key in ("_id", "name") if key in sender}
        if not doc.get("branch") and invoice_doc.get("branch"):
            doc["branch"] = dict(invoice_doc["branch"])
    return doc


def review_journal_replay(current, doc):
    if (current.get('pendingChange') or current.get('clearingRequired') or current.get('version', 1) > 1
        or current.get('transactionStatus', 'ACTIVE') != 'ACTIVE'
        or current.get('reconciliationStatus') == 'RECONCILED'
        or current.get('clearanceStatus') == 'CLEARED'
        or any(current.get(key) for key in ('reconciledAt', 'clearedAt', 'voidedAt', 'reversedAt'))):
        raise ValueError(f"Journal {doc['sourceId']} has application lifecycle activity; offline import cannot replace it")
    ignored = {'version', 'transactionStatus', 'pendingChange', 'reconciliationStatus', 'autoReconciled',
               'clearedAt', 'clearedBy', 'reconciledAt', 'reconciledBy', 'createdAt', 'updatedAt', 'oldID'}
    require_same_fields(current, doc, tuple(key for key in doc if key not in ignored),
                        f"Journal {doc['sourceId']}")


JOURNALS_BY_INVOICE_SQL = """
SELECT gj.id,
       gj.time_created,
       gj.time_modified,
       gj.trans_date,
       gj.trans_description,
       gj.debit,
       gj.credit,
       gj.ref_number,
       gj.account_chart_id,
       gj.transaction_type_id,
       gj.invoice_id,
       gj.payment_method_id,
       gj.branch_id,
       gj.customer_id,
       gj.created_by_id,
       gj.income_statement_id,
       gj.rate,
       ist.currency,
       ist.supervisor_id,
       e.name AS supervisor_name,
       gj.open_balance_temp,
       gj.transaction_id,
       gj.account_chart_description,
       gj.account_chart_display_name,
       gj.transaction_type_description,
       gj.account_chart_name,
       gj.account_type,
       COALESCE(gj.payment_method_payment_type, 'CASH'::character varying)
           AS payment_method_payment_type
FROM vwgeneral_journal gj
LEFT JOIN invoice inv ON inv.id = gj.invoice_id
LEFT JOIN income_statement ist ON ist.id = gj.income_statement_id
LEFT JOIN employee e ON e.id = ist.supervisor_id
WHERE gj.transaction_type_id IN (2, 3, 4, 8)
  AND inv.is_void = FALSE
  AND inv.registration = 'completed'
  AND gj.account_chart_id != 19
  AND inv.time_modified BETWEEN %s AND %s
ORDER BY gj.invoice_id, gj.transaction_id, gj.id
"""


def load_journals_by_invoice(
    pg_conn,
    start_iso: str,
    end_iso: str,
    *,
    db,
    company_id: str,
    verbose: bool = False,
    digest=None,
    coverage=None,
) -> Dict[int, List[Dict[str, Any]]]:
    """
    Load journal rows for the invoice date window, grouped by Postgres ``invoice_id``.
    """
    journals: Dict[int, List[Dict[str, Any]]] = {}

    with pg_conn.cursor() as cur:
        cur.execute(JOURNALS_BY_INVOICE_SQL, (start_iso, end_iso))
        for row in cur:
            rec = pg_row_to_dict(row)
            if digest is not None:
                digest.update(json.dumps(rec, sort_keys=True, default=str).encode() + b"\n")
            if coverage is not None:
                coverage["selectedJournalLines"] += 1
            invoice_id = int(rec.get("invoice_id") or 0)
            if invoice_id <= 0:
                continue
            journals.setdefault(invoice_id, []).append(rec)

    transaction_owners = {}
    for invoice_id, rows in journals.items():
        for row in rows:
            transaction_id = int(row.get('transaction_id') or 0)
            prior = transaction_owners.setdefault(transaction_id, invoice_id)
            if prior != invoice_id:
                raise ValueError(f'Journal transaction {transaction_id} spans invoices; explicit allocation is required')
    mapped = map_employee_rows(db, company_id, [row for rows in journals.values() for row in rows], ("supervisor_id",))
    journals = {}
    for row in mapped:
        journals.setdefault(int(row["invoice_id"]), []).append(row)
    journals = {key: build_journal_transactions(rows) for key, rows in journals.items()}

    if verbose:
        entry_count = sum(len(v) for v in journals.values())
        click.secho(
            f"[journals] Loaded {entry_count:,} entr{'y' if entry_count == 1 else 'ies'} "
            f"for {len(journals):,} invoice(s)",
            fg="cyan",
        )

    return journals


def upsert_invoice_journals(
    mongo_client,
    mongo_db_name: str,
    invoice_id: ObjectId,
    journal_docs: List[Dict[str, Any]],
    session=None,
    *,
    verbose: bool = False,
    invoice_doc=None,
) -> int:
    """Upsert journal documents for one invoice (same Mongo transaction as the invoice)."""
    if not journal_docs:
        return 0

    coll = mongo_client[mongo_db_name][cols.JOURNALS]
    written = 0
    # Work on independent account snapshots; caller templates remain reusable.
    journal_docs = [dict(doc, accounts=[dict(line) for line in doc["accounts"]]) for doc in journal_docs]
    resolve_journal_accounts(mongo_client[mongo_db_name], journal_docs, session=session)
    validate_reference_batch(mongo_client[mongo_db_name], "journal", journal_docs, session=session)
    posted = sorted({line['_id'] for doc in journal_docs for line in doc['accounts']
                     if 30 < line['_id'] < 3_900_000_000})
    if posted:
        result = mongo_client[mongo_db_name][cols.CHART_ACCOUNTS].update_many(
            {'_id': {'$in': posted}}, {'$set': {cols.CHART_ACCOUNT_POSTED_FIELD: True}}, session=session)
        if result.matched_count != len(posted):
            raise ValueError('Journal posting accounts changed during import')
    # One indexed lookup for this invoice's bounded transaction identities.
    with coll.find(
        {"sourceSystem": {"$in": list({d['sourceSystem'] for d in journal_docs})},
         "sourceId": {"$in": [d['sourceId'] for d in journal_docs]}},
        session=session,
    ) as cursor:
        existing_by_key = {(d['sourceSystem'], d['sourceId']): d for d in cursor}

    for template in journal_docs:
        doc = journal_for_invoice(template, invoice_id, invoice_doc)
        validate_record("journal", doc)
        current = existing_by_key.get((doc["sourceSystem"], doc["sourceId"]))
        if current is not None:
            review_journal_replay(current, doc)
            written += 1
            continue
        # Remove old one-row journals only inside the parent invoice transaction.
        coll.delete_many({"$or": [{"invoice.id": invoice_id}, {"invoice._id": invoice_id}],
                          "oldID": {"$in": doc["sourceJournalIds"]},
                          "sourceSystem": {"$exists": False}}, session=session)

        coll.update_one(
            {"sourceSystem": doc["sourceSystem"], "sourceId": doc["sourceId"]},
            {"$setOnInsert": doc},
            upsert=True,
            session=session,
        )
        written += 1

        if verbose:
            account = (doc.get("accounts") or [{}])[0]
            click.secho(
                f"[journal] upserted sourceId={doc['sourceId']} "
                f"account={account.get('name', '')}",
                fg="blue",
            )

    return written
