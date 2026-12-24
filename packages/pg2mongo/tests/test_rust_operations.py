"""Migration subprocesses select the configured API and never the retired Go DB path."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from pg2mongo.config import Settings
from pg2mongo import employee_import, user_activity_import, container_import

COMPANY = "0123456789abcdef01234567"


def settings():
    return Settings.model_validate({
        "postgres": {"server": "source", "db": "legacy", "username": "reader", "password": "private"},
        "mongo": {"uri": "mongodb://127.0.0.1:27017", "db": "tenant", "username": "writer", "password": "private"},
        "api": {"base_url": "https://target.example.test/v1", "access_token": "fixture-config-token"},
    })


def test_explicit_cli_environment_file_and_api_target(monkeypatch, tmp_path):
    config = settings()
    config.transfer.cli_env_file = str(tmp_path / "operator.env")
    monkeypatch.setattr(employee_import, "operations_cli", lambda _: "/rust/emsys-cli")
    monkeypatch.setenv("EMSYS_API_URL", "https://wrong.example.test")
    monkeypatch.setenv("MONGO_URI", "private-uri")
    monkeypatch.setenv("DATABASE_NAME", "wrong-db")
    monkeypatch.setenv("FIREBASE_SERVICE_ACCOUNT_JSON", "private-key")
    assert employee_import.operations_arguments(config) == ["/rust/emsys-cli", "--env", str(tmp_path / "operator.env")]
    env = employee_import.operations_environment(config)
    assert env["EMSYS_API_URL"] == "https://target.example.test"
    assert not {"MONGO_URI", "DATABASE_NAME", "FIREBASE_SERVICE_ACCOUNT_JSON"} & env.keys()


def test_missing_api_target_fails_before_any_subprocess():
    config = settings()
    config.api.base_url = ""
    with pytest.raises(ValueError, match="api.base_url"):
        employee_import.operations_environment(config)


def test_activity_and_final_migration_use_configured_token_without_db_credentials(monkeypatch):
    config = settings()
    config.transfer.employee_cli = "/rust/emsys-cli"
    monkeypatch.setattr(employee_import, "operations_cli", lambda _: "/rust/emsys-cli")
    command = Mock(return_value=SimpleNamespace(returncode=0, stdout='{"rows":1}', stderr=""))
    monkeypatch.setattr(user_activity_import.subprocess, "run", command)
    monkeypatch.setenv("MONGO_URI", "must-not-forward")
    status, report = user_activity_import.run_activity_operations(config, COMPANY, b'[{"id":1}]', apply=True)
    assert status == 0 and report == {"rows": 1}
    args = command.call_args.args[0]
    assert args[:5] == ["/rust/emsys-cli", "db", "import-legacy-user-activities", "--company", COMPANY]
    assert "--apply" in args
    assert "MONGO_URI" not in command.call_args.kwargs["env"]
    assert command.call_args.kwargs["env"]["EMSYS_API_TOKEN"] == "fixture-config-token"
    assert not Path(args[args.index("--input") + 1]).exists()
    container_import.migrate_tenant(config, COMPANY)
    assert command.call_args.args[0] == ["/rust/emsys-cli", "db", "migrate", "--company", COMPANY]
    assert command.call_args.kwargs["env"]["EMSYS_API_URL"] == "https://target.example.test"


def test_rejects_retired_go_binary_before_any_mutating_command(monkeypatch):
    config = settings()
    monkeypatch.setattr(employee_import.shutil, "which", lambda _: "/old/emsys-cli")
    command = Mock(return_value=SimpleNamespace(returncode=1, stdout="", stderr="unknown flag: --version"))
    monkeypatch.setattr(employee_import.subprocess, "run", command)
    with pytest.raises(ValueError, match="retired Go CLI"):
        employee_import.operations_cli(config)
    assert command.call_count == 1
    assert command.call_args.args[0] == ["/old/emsys-cli", "--version"]


def test_accepts_rust_version_without_forwarding_database_secrets(monkeypatch):
    config = settings()
    monkeypatch.setattr(employee_import.shutil, "which", lambda _: "/rust/emsys-cli")
    command = Mock(return_value=SimpleNamespace(returncode=0, stdout="emsys-cli 0.1.0\n", stderr=""))
    monkeypatch.setattr(employee_import.subprocess, "run", command)
    monkeypatch.setenv("MONGO_URI", "private-uri")
    assert employee_import.operations_cli(config) == "/rust/emsys-cli"
    assert "MONGO_URI" not in command.call_args.kwargs["env"]
    assert command.call_args.kwargs["env"]["EMSYS_API_TOKEN"] == "fixture-config-token"


def test_db_token_is_forwarded_only_in_environment(monkeypatch):
    config = settings()
    monkeypatch.delenv("EMSYS_API_TOKEN", raising=False)
    monkeypatch.setattr(employee_import, "operations_cli", lambda _: "/rust/emsys-cli")
    command = Mock(return_value=SimpleNamespace(returncode=0, stdout="{}", stderr=""))
    monkeypatch.setattr(employee_import.subprocess, "run", command)
    employee_import.run_operations(config, COMPANY, Path("frozen.json"), apply=True)
    assert command.call_args.kwargs["env"]["EMSYS_API_TOKEN"] == "fixture-config-token"
    assert "fixture-config-token" not in repr(command.call_args.args)


def test_environment_token_overrides_db_and_env_file(monkeypatch, tmp_path):
    config = settings()
    file = tmp_path / "migration.env"
    file.write_text("EMSYS_API_TOKEN=file-fixture-token\n")
    config.transfer.cli_env_file = str(file)
    monkeypatch.setenv("EMSYS_API_TOKEN", "exported-fixture-token")
    env = employee_import.operations_environment(config)
    assert env["EMSYS_API_TOKEN"] == "exported-fixture-token"


def test_private_env_file_token_is_shared_with_tools_http(monkeypatch, tmp_path):
    from pydantic import SecretStr
    from pg2mongo.tenant_api import TenantAPI
    config = settings()
    config.api.access_token = SecretStr("")
    monkeypatch.delenv("EMSYS_API_TOKEN", raising=False)
    file = tmp_path / "migration.env"
    file.write_text("EMSYS_API_TOKEN=file-fixture-token\n")
    config.transfer.cli_env_file = str(file)
    assert employee_import.operations_environment(config)["EMSYS_API_TOKEN"] == "file-fixture-token"
    assert TenantAPI.from_settings(config, COMPANY).token == "file-fixture-token"


def test_automatic_dotenv_token_does_not_need_login(monkeypatch, tmp_path):
    from pydantic import SecretStr
    from pg2mongo import tenant_api
    config = settings()
    config.api.access_token = SecretStr("")
    monkeypatch.delenv("EMSYS_API_TOKEN", raising=False)
    file = tmp_path / ".env"
    file.write_text("EMSYS_API_TOKEN=dotenv-fixture-token\n")
    monkeypatch.setattr(tenant_api, "find_dotenv", lambda **_: str(file))
    assert employee_import.operations_environment(config)["EMSYS_API_TOKEN"] == "dotenv-fixture-token"


def test_missing_token_fails_before_subprocess_without_falling_back_to_session(monkeypatch):
    from pydantic import SecretStr
    from pg2mongo import tenant_api
    config = settings()
    config.api.access_token = SecretStr("")
    monkeypatch.delenv("EMSYS_API_TOKEN", raising=False)
    monkeypatch.setattr(tenant_api, "find_dotenv", lambda **_: "")
    monkeypatch.setattr(employee_import.shutil, "which", lambda _: "/rust/emsys-cli")
    command = Mock()
    monkeypatch.setattr(employee_import.subprocess, "run", command)
    with pytest.raises(ValueError, match="api.access_token"):
        employee_import.operations_cli(config)
    command.assert_not_called()
