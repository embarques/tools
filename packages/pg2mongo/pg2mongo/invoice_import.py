"""Frozen historical invoice preflight, private crosswalk, and atomic per-invoice apply."""
from __future__ import annotations

from pg2mongo.transfer.progress import progress_items

from collections import defaultdict
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import tempfile

from bson import ObjectId, json_util
import click

from pg2mongo import collections as cols
from pg2mongo.builders.invoice_build import build_invoice_doc
from pg2mongo.builders.invoice_detail_build import load_invoice_details, source_id, invoice_source_batches
from pg2mongo.builders.journal_sync import (
    load_journals_by_invoice, upsert_invoice_journals, journal_for_invoice, review_journal_replay,
)
from pg2mongo.builders.income_statement_sync import (
    collect_income_statement_ids_from_journals, sync_income_statements_by_ids,
)
from pg2mongo.contract import validate_record, validate_historical_invoice
from pg2mongo.employee_import import write_report
from pg2mongo.employee_mapping import employee_mappings
from pg2mongo.invoice_identity import SnapshotDirectory, bind_details, existing_invoice, printed_key, write_details, review_invoice_finances
from pg2mongo.money import cents
from pg2mongo.references import customer_ids_for_rows, resolve_journal_accounts, validate_reference_batch

SCOPE_SQL = """
SELECT COUNT(*) AS source_total,
       COUNT(*) FILTER (WHERE time_modified BETWEEN %s AND %s) AS in_window,
       COUNT(*) FILTER (WHERE time_modified BETWEEN %s AND %s AND is_void = FALSE
                         AND registration = 'completed') AS selected
FROM invoice
"""
JOURNAL_SCOPE_SQL = """
SELECT COUNT(*) AS total,
       COUNT(*) FILTER (WHERE gj.transaction_type_id IN (2,3,4,8)
                         AND gj.account_chart_id != 19) AS selected
FROM vwgeneral_journal gj JOIN invoice inv ON inv.id = gj.invoice_id
WHERE inv.is_void = FALSE AND inv.registration = 'completed'
  AND inv.time_modified BETWEEN %s AND %s
"""
PENDING_HISTORIES = {
    "comments": "Legacy MongoDB comments, separate import; preserve actor, time and identity",
    "completeLedger": "Selected journal types only; full accounts, currencies/rates, payment/loan and clearance history require independent reconciliation",
    "documents": "Object profile/bucket/key, size, checksums and readable bytes require separate migration",
    "tracking": "Historical tracking and activity events require separate catalog/actor/reference crosswalks",
}


def warn_invoice_scope():
    """Display the agreed importer coverage without requiring an approval flag."""
    click.secho(
        "Invoice scope: completed, non-void invoices by source modification date (UTC); "
        "authoritative details, printed barcodes and selected invoice-linked journals.",
        fg="yellow",
    )
    click.echo("Excluded: void/pending invoices, out-of-window invoices, other journal types/account 19, "
               "and separate histories (comments, documents, complete ledger, tracking and activity). "
               "Review the migration manifest before cutover.")


def default_invoice_report(company_id, dry_run):
    directory = Path.home() / ".pg2mongo" / "reports"
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    mode = "preview" if dry_run else "apply"
    return directory / f"{company_id}-invoice-{mode}-{datetime.now(timezone.utc):%Y%m%dT%H%M%S%f}.json"


def scope_counts(pg, start, end):
    with pg.cursor() as cursor:
        cursor.execute(SCOPE_SQL, (start, end, start, end))
        header = cursor.fetchone()
        cursor.execute(JOURNAL_SCOPE_SQL, (start, end))
        journals = cursor.fetchone()
    return {"totalSourceInvoices": header["source_total"], "inWindow": header["in_window"],
            "excludedOutsideWindow": header["source_total"] - header["in_window"],
            "excludedVoidOrNonCompleted": header["in_window"] - header["selected"],
            "eligibleInvoices": header["selected"], "journalLinesInEligibleInvoices": journals["total"],
            "excludedJournalLinesByTypeOrAccount": journals["total"] - journals["selected"],
            "selectedJournalLines": 0}


def journal_preflight(db, journals, invoice_id, header, source):
    """Validate selected source transactions and existing ownership without posting money."""
    resolve_journal_accounts(db, journals)
    if journals and db[cols.JOURNALS].find_one({
        "sourceSystem": "legacy-api",
        "$or": [{"sourceInvoiceId": header["legacyInvoiceId"]},
                {"sourceJournalIds": {"$in": [line for j in journals for line in j["sourceJournalIds"]]}}],
    }, {"_id": 1}):
        raise ValueError("Existing API bridge journal history overlaps the selected source; reconcile crosswalk first")
    for transaction in journals:
        validate_record("journal", transaction)
        refs = {k: v for k, v in transaction.items() if k != "incomeStatement"}
        validate_reference_batch(db, "journal", [refs])
        matches = list(db[cols.JOURNALS].find({"sourceSystem": transaction["sourceSystem"],
                                              "sourceId": transaction["sourceId"]}))
        if len(matches) > 1:
            raise ValueError(f"Duplicate journal source key {transaction['sourceId']}")
        if matches:
            current = matches[0]
            review_journal_replay(current, journal_for_invoice(transaction, invoice_id, header))
    receipt_groups = defaultdict(lambda: cents(0))
    for journal in journals:
        if journal["transactionType"] in ("PAYMENT", "INITIAL-PAYMENT"):
            receipt_groups[(str(journal.get("currency") or "UNSPECIFIED"),
                            str(journal.get("rate") or "UNSPECIFIED"))] += cents(journal["transactionAmount"])
    # Do not add receipts expressed in different currency/rate contexts.
    currency = str(source.get("source_currency") or "UNSPECIFIED")
    rate = str(source.get("source_rate") or "UNSPECIFIED")
    comparable = bool(receipt_groups) and currency != "UNSPECIFIED" and set(receipt_groups) == {(currency, rate)}
    if comparable and receipt_groups[(currency, rate)] > cents(header["payment"]):
        raise ValueError("Selected comparable receipts exceed recorded source payment")
    return {
        "legacyInvoiceId": header["legacyInvoiceId"], "headerPayment": str(cents(header["payment"])),
        "headerCurrency": currency, "headerRate": rate,
        "selectedReceiptsByCurrencyAndRate": [
            {"currency": key[0], "rate": key[1], "amount": str(value)}
            for key, value in receipt_groups.items()],
        "comparison": ("match" if receipt_groups[(currency, rate)] == cents(header["payment"]) else "difference")
        if comparable else "manual reconciliation required"
    }



def import_invoices(pg, db, company_id, start, end, report_path, select_sql, *,
                    dry_run, limit, verbose):
    if start > end:
        raise ValueError("Invoice start date must precede end date")
    report = {
        "companyId": company_id, "sourceSystem": "tenares", "dryRun": dry_run,
        "scope": {"from": start, "to": end, "timezone": "UTC", "windowField": "time_modified",
                  "states": "non-void COMPLETED", "limit": limit,
                  "journalTypes": [2, 3, 4, 8], "excludedAccountId": 19,
                  "snapshot": "PostgreSQL REPEATABLE READ READ ONLY"},
        "counts": {}, "pendingHistories": PENDING_HISTORIES, "errors": [], "invoices": [],
        "committed": 0, "paymentReconciliation": [], "labelCountDifferences": [],
        "missingSourceTimestamps": {"details": 0, "barcodes": 0}, "financialTotals": {},
    }
    digest = sha256()
    counts = report["counts"]
    totals = defaultdict(lambda: cents(0))
    ledger_totals = defaultdict(lambda: {"debits": cents(0), "credits": cents(0), "transactions": 0})
    source_invoice_ids, source_numbers, printed_numbers, detail_ids = set(), set(), set(), set()
    directory = SnapshotDirectory(db)
    employees = employee_mappings(db, company_id)
    # Store planned BSON on a private temporary stream rather than keeping all pieces in RAM.
    with tempfile.TemporaryFile(mode="w+", encoding="utf-8") as plan:
        try:
            counts.update(scope_counts(pg, start, end))
            click.echo(
                f"Invoice scope counts: {counts['eligibleInvoices']:,} eligible; "
                f"{counts['excludedOutsideWindow']:,} outside window; "
                f"{counts['excludedVoidOrNonCompleted']:,} void/non-completed; "
                f"{counts['excludedJournalLinesByTypeOrAccount']:,} excluded journal lines."
            )
            number_indexes = [i["name"] for i in db[cols.INVOICES].list_indexes()
                              if i.get("unique") and not i.get("sparse") and not i.get("partialFilterExpression") and list(i["key"].items()) == [("number", 1)]]
            report["uniqueInvoiceNumberIndexes"] = number_indexes
            if not number_indexes:
                report["errors"].append({"reason": "Missing unique invoice-number index; run the API tenant migration before import"})
                return report
            counts.update({"sourceHeaders": 0, "sourceDetails": 0, "sourceBarcodes": 0,
                           "journalTransactions": 0, "plannedInvoices": 0, "zeroDetailInvoices": 0})
            journals = load_journals_by_invoice(pg, start, end, db=db, company_id=company_id,
                                                verbose=verbose, digest=digest, coverage=counts)
            stmt_ids = collect_income_statement_ids_from_journals(journals)
            if stmt_ids:
                with pg.cursor() as cursor:
                    cursor.execute("SELECT id FROM income_statement WHERE id = ANY(%s)", (list(stmt_ids),))
                    available = {r["id"] for r in cursor}
                if set(stmt_ids) - available:
                    raise ValueError("Selected journals reference absent source income statements")
            with pg.cursor(name="pg2mongo_invoice_headers") as cursor:
                cursor.execute(select_sql, (start, end))
                for row, detail_rows in progress_items(invoice_source_batches(pg, cursor, limit=limit), label="Invoices validation",
                        total=min(limit, counts["eligibleInvoices"]) if limit else counts["eligibleInvoices"]):
                    if limit and counts["sourceHeaders"] >= limit:
                        break
                    counts["sourceHeaders"] += 1
                    digest.update(json.dumps(row, sort_keys=True, default=str).encode() + b"\n")
                    legacy = row.get("id")
                    try:
                        source_id(legacy, "invoice ID")
                        number = str(row.get("number") or "")
                        printed_key(number)  # Validate presence; keep exact legacy spelling as identity.
                        key = number
                        if legacy in source_invoice_ids or key in source_numbers:
                            raise ValueError("Duplicate source invoice ID or number")
                        source_invoice_ids.add(legacy)
                        source_numbers.add(key)
                        target = existing_invoice(db, legacy, number)
                        invoice_id = target["_id"] if target else ObjectId()
                        mapped_row = dict(row)
                        if row.get("driver_id"):
                            if row["driver_id"] not in employees:
                                raise ValueError(f"Unmapped legacy supervisor {row['driver_id']}")
                            mapped_row["driver_id"] = employees[row["driver_id"]]
                        customer_ids = customer_ids_for_rows(db, [row], company_id=company_id)
                        header = build_invoice_doc(mapped_row, customer_ids)
                        directory.header(header)
                        party_targets = {target["_id"]: target for target in db[cols.CUSTOMERS].find(
                            {"_id": {"$in": list(customer_ids.values())}}, {"customerType": 1})}
                        for party in ("sender", "receiver"):
                            if party in header:
                                expected_type = party_targets.get(header[party].get("_id"), {}).get("customerType")
                                source_type = row.get(f"{party}.cus_type")
                                if expected_type not in (1, 2) or (source_type is not None and
                                    (source_type not in (0, 1) or source_type + 1 != expected_type)):
                                    raise ValueError(f"{party} type conflicts with canonical tenant customer")
                                header[party]["customerType"] = expected_type
                        header["legacyInvoiceId"] = legacy
                        validate_historical_invoice(header)
                        if target:
                            review_invoice_finances(target, header)
                        validate_reference_batch(db, "invoice", [header])
                        details = load_invoice_details(pg, legacy, digest=digest, rows=detail_rows)
                        counts["sourceDetails"] += len(details)
                        if not details:
                            counts["zeroDetailInvoices"] += 1
                        for detail in details:
                            detail_id = detail["legacyDetailId"]
                            if detail_id in detail_ids:
                                raise ValueError(f"Duplicate source detail ID {detail_id}")
                            detail_ids.add(detail_id)
                            if "createdAt" not in detail or "updatedAt" not in detail:
                                report["missingSourceTimestamps"]["details"] += 1
                            if detail["labels"] != len(detail["barcodes"]):
                                report["labelCountDifferences"].append({"legacyDetailId": detail_id,
                                    "labels": detail["labels"], "issuedPieces": len(detail["barcodes"])})
                            for piece in detail["barcodes"]:
                                counts["sourceBarcodes"] += 1
                                piece_key = printed_key(piece["number"])
                                if piece_key in printed_numbers:
                                    raise ValueError(f"Duplicate printed source barcode {piece['number']}")
                                printed_numbers.add(piece_key)
                                if "createdAt" not in piece or "updatedAt" not in piece:
                                    report["missingSourceTimestamps"]["barcodes"] += 1
                        directory.pieces(details, header)
                        details, pieces, refs = bind_details(db, invoice_id, number, details)
                        if target:
                            old_refs = {r.get("_id") for r in target.get("invoiceDetails", [])}
                            if old_refs - {r["_id"] for r in refs}:
                                raise ValueError("Existing invoice references details outside the reviewed source")
                        journal_docs = journals.get(legacy, [])
                        reconciliation = journal_preflight(db, journal_docs, invoice_id, header, row)
                        counts["journalTransactions"] += len(journal_docs)
                        if reconciliation["comparison"] != "match":
                            report["paymentReconciliation"].append(reconciliation)
                        for field in ("cost", "discount", "payment", "balance", "surcharge"):
                            totals[field] += cents(header[field])
                        for journal in journal_docs:
                            currency = str(journal.get("currency") or "UNSPECIFIED")
                            rate = str(journal.get("rate") or "UNSPECIFIED")
                            ledger = ledger_totals[f"{currency}|{rate}"]
                            ledger["debits"] += sum((cents(a["debit"]) for a in journal["accounts"]), cents(0))
                            ledger["credits"] += sum((cents(a["credit"]) for a in journal["accounts"]), cents(0))
                            ledger["transactions"] += 1
                        entry = {"legacyInvoiceId": legacy, "number": number, "invoiceId": str(invoice_id),
                                 "action": "update" if target else "insert", "status": "planned",
                                 "sourceDigitizerId": row.get("user_id"), "sourceSupervisorId": row.get("driver_id"),
                                 "sourceDigitizerName": row.get("user.name"), "sourceSupervisorName": row.get("driver.name"),
                                 "sourceBranchId": row.get("branch_id"),
                                 "targetBranchId": header["branch"]["_id"],
                                 "targetSupervisorId": (header.get("supervisor") or {}).get("_id"),
                                 "targetDigitizerId": (header.get("createdBy") or {}).get("_id"),
                                 "customerIds": {str(key): str(value) for key, value in customer_ids.items()},
                                 "details": [{"legacyDetailId": d["legacyDetailId"], "detailId": str(d["_id"])} for d in details],
                                 "barcodes": [{"sourceBarcodeId": b["_id"], "number": b["number"],
                                               "barcodeId": str(b["barcodeId"]), "catalogId": cat} for b, cat in pieces]}
                        report["invoices"].append(entry)
                        plan.write(json_util.dumps({"header": header, "details": details, "journals": journal_docs,
                                                     "invoiceId": invoice_id, "existing": bool(target)}) + "\n")
                        counts["plannedInvoices"] += 1
                    except (ValueError, TypeError, KeyError) as exc:
                        report["errors"].append({"legacyInvoiceId": legacy, "reason": str(exc)})
                    if verbose and counts["sourceHeaders"] % 500 == 0:
                        click.echo(f"Reviewed {counts['sourceHeaders']} invoice headers")
            selected_total = counts["eligibleInvoices"]
            counts["notProcessedBecauseOfLimit"] = max(0, selected_total - counts["sourceHeaders"]) if limit else 0
            if counts["sourceHeaders"] != (min(selected_total, limit) if limit else selected_total):
                report["errors"].append({"reason": "Raw invoice count differs from authoritative view coverage"})
            report["sourceChecksumSHA256"] = digest.hexdigest()
            report["statusTranslations"] = [
                {"sourceStatusId": a, "sourceName": b, "targetStatusId": c, "targetName": d}
                for a, b, c, d in sorted(directory.status_translations, key=str)]
            report["financialTotals"] = {key: str(value) for key, value in totals.items()}
            report["selectedJournalTotalsByCurrencyAndRate"] = {
                key: {field: str(value) if field != "transactions" else value for field, value in fields.items()}
                for key, fields in ledger_totals.items()}
            write_report(report_path, report)
            if dry_run or report["errors"]:
                return report
            # Populate referenced source statements only after invoice ownership review.
            sync_income_statements_by_ids(pg, db.client, db.name, stmt_ids, verbose=verbose)
            plan.seek(0)
            with db.client.start_session() as session:
                for entry, line in progress_items(zip(report["invoices"], plan),
                        label="Invoices import", total=len(report["invoices"])):
                    record = json_util.loads(line)
                    crosswalk = session.with_transaction(lambda txn: apply_invoice(db, record, txn))
                    entry.update(crosswalk, status="committed")
                    report["committed"] += 1
                    if verbose and report["committed"] % 500 == 0:
                        click.echo(f"Committed {report['committed']} invoices")
            report["counts"]["targetInvoicesCommitted"] = report["committed"]
            report["counts"]["targetDetailsCommitted"] = sum(len(e["details"]) for e in report["invoices"])
            report["counts"]["targetCatalogPiecesCommitted"] = sum(len(e["barcodes"]) for e in report["invoices"])
            return report
        except Exception as exc:
            report["errors"].append({"reason": str(exc)})
            raise
        finally:
            write_report(report_path, report)


def apply_invoice(db, record, session):
    header, invoice_id = record["header"], record["invoiceId"]
    coll = db[cols.INVOICES]
    owned = existing_invoice(db, header["legacyInvoiceId"], header["number"], session=session)
    if record["existing"]:
        if not owned or owned["_id"] != invoice_id:
            raise ValueError("Invoice changed after preflight")
        review_invoice_finances(owned, header)
        fields = {k: v for k, v in header.items() if k not in (
            "invoiceDetails", "cost", "payment", "discount", "balance", "surcharge", "createdAt", "createdBy")}
        obsolete = {"oldID": "", "driver": "", "employee": "", "user": "", "invoice_details": ""}
        if owned.get("receivedBy"):
            # Existing ownership review permits only a redundant legacy employee snapshot.
            obsolete["receivedBy"] = ""
        coll.update_one({"_id": invoice_id}, {"$set": fields, "$unset": obsolete}, session=session)
    else:
        if owned:
            raise ValueError("Invoice was created after preflight")
        coll.insert_one({"_id": invoice_id, **header}, session=session)
    crosswalk = write_details(db, invoice_id, header["number"], record["details"], session=session)
    upsert_invoice_journals(db.client, db.name, invoice_id, record["journals"], invoice_doc=header, session=session)
    saved = coll.find_one({"_id": invoice_id}, session=session)
    if not saved or saved.get("legacyInvoiceId") != header["legacyInvoiceId"] or saved.get("number") != header["number"]:
        raise ValueError("Invoice identity readback failed")
    for field in ("cost", "payment", "discount", "balance", "surcharge"):
        if cents(saved.get(field)) != cents(header[field]):
            raise ValueError(f"Invoice financial readback failed for {field}")
    if record["journals"]:
        expected = {(d["sourceSystem"], d["sourceId"]) for d in record["journals"]}
        actual = list(db[cols.JOURNALS].find({"invoice._id": invoice_id,
                                            "sourceId": {"$in": [key[1] for key in expected]}},
                                           {"sourceSystem": 1, "sourceId": 1}, session=session))
        if len(actual) != len(expected) or {(d["sourceSystem"], d["sourceId"]) for d in actual} != expected:
            raise ValueError("Journal source-key readback failed")
    return crosswalk
