from pathlib import Path
from unittest.mock import MagicMock
import json

import pytest
from click.testing import CliRunner
from pg2mongo.config import Settings
from pg2mongo import source_snapshot
from pg2mongo.transfer import user_activity
from pg2mongo.transfer.all import _build_invoke_kwargs
from pg2mongo.transfer.delivery import delivery_cmd


def settings_for(tmp_path):
    return Settings(postgres={"server": "source", "db": "legacy", "username": "reader", "password": "private"},
                    mongo={"uri": "mongodb://localhost", "db": "tenant", "company_id": "abc"},
                    transfer={"snapshot_dir": str(tmp_path)})


def test_postgres_is_captured_and_reused_without_fetching_again(tmp_path, monkeypatch):
    settings = settings_for(tmp_path)
    fetch = MagicMock(return_value=[{"id": 1}, {"id": 2}, {"id": 3}])
    monkeypatch.setattr(source_snapshot, "fetch_postgres_rows", fetch)
    path = source_snapshot.postgres_input(settings, "customer", None, "")
    assert json.loads(path.read_text())["data"] == [{"id": 1}, {"id": 2}, {"id": 3}]
    assert path.stat().st_mode & 0o077 == 0
    assert source_snapshot.postgres_input(settings, "customer", None, "") == path
    fetch.assert_called_once_with(settings, "customer", include_completed=False)


def test_failed_postgres_read_never_publishes_snapshot(tmp_path, monkeypatch):
    settings = settings_for(tmp_path)
    monkeypatch.setattr(source_snapshot, "fetch_postgres_rows", MagicMock(side_effect=ValueError("source failed")))
    with pytest.raises(ValueError, match="source failed"):
        source_snapshot.postgres_input(settings, "employee", None, "")
    assert not list(tmp_path.glob("**/*.json"))


def test_explicit_input_does_not_connect_to_postgres(tmp_path, monkeypatch):
    settings = settings_for(tmp_path)
    fetch = MagicMock(side_effect=AssertionError("must not connect"))
    monkeypatch.setattr(source_snapshot, "fetch_postgres_rows", fetch)
    path = tmp_path / "explicit.json"
    path.write_text("{}")
    assert source_snapshot.postgres_input(settings, "customer", str(path), "") == path
    fetch.assert_not_called()


def test_open_and_completed_pickup_capture_have_distinct_checkpoints(tmp_path, monkeypatch):
    settings = settings_for(tmp_path)
    def fetch(settings, entity, *, include_completed):
        rows = [{"id": 1, "completed": False}]
        return rows + [{"id": 2, "completed": True}] if include_completed else rows
    monkeypatch.setattr(source_snapshot, "fetch_postgres_rows", fetch)
    open_path = source_snapshot.postgres_input(settings, "pickup", None, "")
    all_path = source_snapshot.postgres_input(settings, "pickup", None, "", include_completed=True)
    assert open_path != all_path
    assert json.loads(open_path.read_text())["totalCount"] == 1
    assert json.loads(all_path.read_text())["totalCount"] == 2


def test_activity_date_window_exports_only_once_and_imports(tmp_path, monkeypatch):
    settings = settings_for(tmp_path)
    monkeypatch.setattr(user_activity, "operations_cli", lambda settings: "emsys-cli")
    monkeypatch.setattr(user_activity, "connect_postgres", lambda *a, **k: MagicMock())
    monkeypatch.setattr(user_activity, "resolve_settings_from_ctx", lambda *a, **k: settings)
    monkeypatch.setattr(user_activity, "connect_mongo", lambda *a, **k: MagicMock())
    monkeypatch.setattr(user_activity, "resolve_company", lambda *a: "tenant")
    def dump(pg, target, **kwargs):
        target.mkdir()
        (target / "manifest.json").write_text(json.dumps({"sourceCount": 0, "batches": []}))
        return {"sourceCount": 0, "batches": []}
    exporter = MagicMock(side_effect=dump)
    monkeypatch.setattr(user_activity, "export_user_activities", exporter)
    importer = MagicMock(return_value={"counts": {}})
    monkeypatch.setattr(user_activity, "import_user_activities", importer)
    args = ["--start-date", "2026-11-01", "--end-date", "2026-11-30"]
    assert CliRunner().invoke(user_activity.user_activity_cmd, args + ["--dry-run"]).exit_code == 0
    assert CliRunner().invoke(user_activity.user_activity_cmd, args).exit_code == 0
    exporter.assert_called_once()
    assert exporter.call_args.kwargs["start"] == "2026-11-01T00:00:00+00:00"
    assert exporter.call_args.kwargs["end"] == "2026-11-30T23:59:59.999999+00:00"
    assert importer.call_count == 2
    assert not importer.call_args.kwargs["dry_run"]


def test_all_includes_earlier_delivery_dependencies_only_through_cutoff():
    kwargs = _build_invoke_kwargs("delivery", start_date="2026-11-01", end_date="2026-11-30",
                                  dry_run=True, limit=0, verbose=False)
    assert kwargs["start_date"] == "1900-01-01"
    assert kwargs["end_date"] == "2026-11-30"
    assert CliRunner().invoke(delivery_cmd, ["--start-date", "2026-11-01", "--start-year", "2026"]).exit_code != 0


def test_modified_automatic_snapshot_blocks_reuse(tmp_path, monkeypatch):
    settings = settings_for(tmp_path)
    monkeypatch.setattr(source_snapshot, "fetch_postgres_rows", lambda *a, **k: [{"id": 1}])
    path = source_snapshot.postgres_input(settings, "container", None, "")
    captured = json.loads(path.read_text())
    captured["data"][0]["id"] = 2
    path.write_text(json.dumps(captured))
    with pytest.raises(ValueError, match="differs"):
        source_snapshot.postgres_input(settings, "container", None, "")


def test_target_api_accepts_private_token_in_config(tmp_path, monkeypatch):
    from pydantic import SecretStr
    from pg2mongo.tenant_api import TenantAPI
    settings = settings_for(tmp_path)
    settings.api.base_url = "https://target.example.test/v1"
    settings.api.access_token = SecretStr("private-token")
    monkeypatch.delenv("EMSYS_API_TOKEN", raising=False)
    assert TenantAPI.from_settings(settings, "tenant").token == "private-token"
    assert "private-token" not in repr(settings)
