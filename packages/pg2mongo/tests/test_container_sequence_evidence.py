"""Stored sequence and historical namespace regressions; no live source/target access."""
from collections import defaultdict
from unittest.mock import MagicMock

from pg2mongo.container_import import barcode_namespaces, record_sequence_evidence, scan_usage

FIELDS = ("observedMax", "observedCount", "unrecognizedCount", "sourceSequenceCount",
          "invalidSourceSequenceCount", "historicalFormatCount", "namespaceReservedCount")
DOCS = {514: {"name": "64-18"}, 515: {"name": "65-18"}}


def evidence(row, field="barcodeSequence"):
    usage = defaultdict(lambda: {kind: dict.fromkeys(FIELDS, 0) for kind in ("barcodeSequence", "deliverySequence")})
    namespaces = barcode_namespaces(DOCS, ["ET"])
    record_sequence_evidence(usage, row, field, namespaces,
                             sorted({len(prefix) for prefix in namespaces}), {"64-18": 514, "65-18": 515})
    return usage


def test_reassigned_label_preserves_source_and_original_printed_namespace():
    usage = evidence({"container_id": 515, "source_sequence": 213, "number": "ET064180213"})
    assert usage[515]["barcodeSequence"]["observedMax"] == 213
    assert usage[514]["barcodeSequence"]["observedMax"] == 213
    assert usage[515]["barcodeSequence"]["unrecognizedCount"] == 0
    assert usage[515]["barcodeSequence"]["sourceSequenceCount"] == 1
    assert usage[515]["barcodeSequence"]["historicalFormatCount"] == 1


def test_stored_sequence_is_not_replaced_by_row_count_or_smaller_printed_number():
    usage = evidence({"container_id": 514, "source_sequence": 2751, "number": "ET064180212"})
    assert usage[514]["barcodeSequence"]["observedMax"] == 2751
    assert usage[514]["barcodeSequence"]["observedCount"] == 1


def test_higher_printed_sequence_also_remains_reserved():
    usage = evidence({"container_id": 514, "source_sequence": 212, "number": "ET064180999"})
    assert usage[514]["barcodeSequence"]["observedMax"] == 999


def test_reassigned_delivery_reserves_both_container_counters():
    usage = evidence({"container_id": 515, "source_sequence": 8, "number": "8-64-18"}, "deliverySequence")
    assert usage[515]["deliverySequence"]["observedMax"] == 8
    assert usage[514]["deliverySequence"]["observedMax"] == 8
    assert usage[515]["deliverySequence"]["unrecognizedCount"] == 0


def test_missing_evidence_and_invalid_stored_sequences_remain_distinct_blockers():
    unknown = evidence({"container_id": 515, "source_sequence": None, "number": "unrecognized"})
    invalid = evidence({"container_id": 515, "source_sequence": 70000, "number": "ET065180001"})
    assert unknown[515]["barcodeSequence"]["unrecognizedCount"] == 1
    assert invalid[515]["barcodeSequence"]["invalidSourceSequenceCount"] == 1


def test_missing_gen_num_can_use_a_recognized_historical_number():
    usage = evidence({"container_id": 515, "source_sequence": None, "number": "ET064180214"})
    assert usage[515]["barcodeSequence"]["observedMax"] == 214
    assert usage[514]["barcodeSequence"]["observedMax"] == 214
    assert usage[515]["barcodeSequence"]["unrecognizedCount"] == 0


def test_source_query_uses_record_owner_gen_num_and_configured_schema():
    pg = MagicMock()
    prefixes, barcodes, deliveries = MagicMock(), MagicMock(), MagicMock()
    pg.cursor.side_effect = [prefixes, barcodes, deliveries]
    prefixes.__enter__.return_value.__iter__.return_value = iter([{"prefix": "ET"}])
    barcodes.__enter__.return_value.__iter__.return_value = iter([
        {"container_id": 515, "source_sequence": 213, "number": "ET064180213"}])
    deliveries.__enter__.return_value.__iter__.return_value = iter([])
    usage = scan_usage(pg, DOCS, source_schema='tenant"schema')
    query, params = barcodes.__enter__.return_value.execute.call_args.args
    text = query.as_string()
    assert '"tenant""schema"."barcode"' in text
    assert "gen_num AS source_sequence" in text
    assert "JOIN invoice" not in text
    assert params == ([514, 515],)
    assert usage[515]["barcodeSequence"]["observedMax"] == 213
