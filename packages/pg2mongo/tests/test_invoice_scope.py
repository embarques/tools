"""Normal imports require dates, not a redundant scope acknowledgment."""
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import click
from click.testing import CliRunner
import pytest

from pg2mongo.transfer import all as full
from pg2mongo.transfer import invoice


@pytest.mark.parametrize("old_flag", [[], ["--approve-scope"]])
@pytest.mark.parametrize("errors", [[], [{"reason": "Conflicting source identity"}]])
def test_invoice_import_without_approval(monkeypatch, tmp_path, old_flag, errors):
    settings = SimpleNamespace(mongo=SimpleNamespace(db="test"))
    pg = Mock()
    runner = Mock(return_value={"counts": {}, "committed": 0 if errors else 1, "errors": errors})
    monkeypatch.setattr(invoice, "resolve_settings_from_ctx", lambda *a, **k: settings)
    monkeypatch.setattr(invoice, "connect_mongo", lambda *a, **k: nullcontext({"test": {"invoices": {}}}))
    monkeypatch.setattr(invoice, "resolve_company", lambda *a: "test-company")
    monkeypatch.setattr(invoice, "connect_postgres", lambda *a, **k: nullcontext(pg))
    monkeypatch.setattr(invoice, "import_invoices", runner)
    result = CliRunner().invoke(invoice.invoice_cmd, [
        "--start-date", "2026-11-01", "--end-date", "2026-11-30",
        "--report", str(tmp_path / "report.json"), *old_flag,
    ])
    assert result.exit_code == bool(errors), result.output
    assert "Invoice scope: completed, non-void" in result.output
    pg.execute.assert_called_once_with("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
    assert runner.call_args.kwargs["dry_run"] is False
    if errors:
        assert "blocking findings" in result.output


@pytest.mark.parametrize("old_flag", [[], ["--approve-invoice-scope"]])
def test_full_import_without_scope_approval(monkeypatch, old_flag):
    seen = []
    @click.command()
    @click.option("--start-date")
    @click.option("--end-date")
    @click.option("--limit", type=int)
    @click.option("--dry-run", is_flag=True)
    @click.option("--report-path")
    @click.option("--verbose", type=int)
    def invoice_step(**kwargs):
        seen.append(kwargs)

    monkeypatch.setattr(full, "TRANSFER_STEPS", [("invoice", invoice_step)])
    result = CliRunner().invoke(full.all_cmd, [
        "--start-date", "2026-11-01", "--end-date", "2026-11-30", *old_flag,
    ])
    assert result.exit_code == 0, result.output
    assert "Invoice scope: completed, non-void" in result.output
    assert seen[0]["start_date"] == "2026-11-01"
    assert seen[0]["end_date"] == "2026-11-30"
    assert seen[0]["dry_run"] is False


def test_obsolete_flags_not_in_help():
    for command, flag in [(full.all_cmd, "--approve-invoice-scope"), (invoice.invoice_cmd, "--approve-scope")]:
        result = CliRunner().invoke(command, ["--help"])
        assert result.exit_code == 0
        assert flag not in result.output


def test_missing_invoice_index_still_blocks_apply(monkeypatch, tmp_path, capsys):
    from pg2mongo import invoice_import as importer

    pg = Mock()
    coll = Mock()
    coll.list_indexes.return_value = []
    db = {importer.cols.INVOICES: coll}
    counts = {"eligibleInvoices": 0, "excludedOutsideWindow": 5,
              "excludedVoidOrNonCompleted": 2, "excludedJournalLinesByTypeOrAccount": 3}
    monkeypatch.setattr(importer, "SnapshotDirectory", lambda _db: SimpleNamespace(status_translations=[]))
    monkeypatch.setattr(importer, "employee_mappings", lambda *a: {})
    monkeypatch.setattr(importer, "scope_counts", lambda *a: counts)
    monkeypatch.setattr(importer, "load_journals_by_invoice", lambda *a, **kw: {})
    monkeypatch.setattr(importer, "collect_income_statement_ids_from_journals", lambda *a: [])
    cursor = MagicMock()
    cursor.__iter__.return_value = iter([])
    pg.cursor.return_value = nullcontext(cursor)
    sync = Mock()
    monkeypatch.setattr(importer, "sync_income_statements_by_ids", sync)
    result = importer.import_invoices(
        pg, db, "test-company", "2026-11-01", "2026-11-30",
        tmp_path / "invoice-report.json", "SELECT 1",
        dry_run=False, limit=0, verbose=False,
    )
    assert result["committed"] == 0
    assert any("Missing unique invoice-number index" in item["reason"] for item in result["errors"])
    sync.assert_not_called()
    cursor.execute.assert_not_called()
    assert "5 outside window" in capsys.readouterr().out
