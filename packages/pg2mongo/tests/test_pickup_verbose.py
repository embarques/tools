from unittest.mock import MagicMock
from click.testing import CliRunner
from pg2mongo.transfer import pickup


def test_pickup_summary_does_not_expose_customer_contacts(monkeypatch, tmp_path):
    source = tmp_path / "source.json"
    settings = MagicMock()
    monkeypatch.setattr(pickup, "resolve_settings_from_ctx", lambda *a, **kw: settings)
    monkeypatch.setattr(pickup, "pickup_input", lambda *a, **kw: source)
    monkeypatch.setattr(pickup, "connect_mongo", lambda *a, **kw: MagicMock())
    monkeypatch.setattr(pickup, "resolve_company", lambda *a: "tenant")
    importer = MagicMock(return_value={"counts": {"planned": 1}, "blocked": False,
                                      "rows": [{"name": "Maria Lopez", "phone": "+18095551234"}]})
    monkeypatch.setattr(pickup, "import_pickups", importer)
    result = CliRunner().invoke(pickup.pickup_cmd, ["--dry-run", "--verbose"])
    assert result.exit_code == 0, result.output
    assert "planned" in result.output and "report:" in result.output
    assert "Maria Lopez" not in result.output and "+18095551234" not in result.output
    assert importer.call_args.kwargs["dry_run"] is True

    importer.return_value["blocked"] = True
    blocked = CliRunner().invoke(pickup.pickup_cmd, ["--dry-run"])
    assert blocked.exit_code != 0
    assert "block pickup writes" in blocked.output
