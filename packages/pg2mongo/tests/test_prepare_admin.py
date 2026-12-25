from contextlib import nullcontext
import json
from pathlib import Path
import subprocess
from threading import Event, Thread
from types import SimpleNamespace
from unittest.mock import Mock, MagicMock

from bson import ObjectId
from click.testing import CliRunner
import pytest
from pydantic import SecretStr

from pg2mongo.cli.main import cli
from pg2mongo.config import Settings, load_settings
from pg2mongo import prepare_admin as module
from pg2mongo import readiness

COMPANY = "64d5c0b0d1eab2aaf30b1818"


@pytest.fixture
def config(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    path = tmp_path / "db.toml"
    path.write_text("""
[postgres]
server = "source"
db = "legacy"
username = "reader"
password = "private"
[mongo]
uri = "mongodb://localhost:27017"
db = "acmedb"
company_id = "64d5c0b0d1eab2aaf30b1818"
registry_db = "clientdb"
[admin]
name = "Acme Admin"
uid = "acme-uid"
email = "admin@example.com"
branch_id = 7
""")
    return path


def test_admin_config_and_legacy_actor_override(config):
    settings = load_settings(None)
    settings.api.base_url = "https://api.example.test/v1"
    settings.api.access_token = SecretStr("fixture-config-token")
    assert settings.admin.name == "Acme Admin"
    assert settings.admin.branch_id == 7
    assert settings.employee_actor_uid == "acme-uid"
    settings.transfer.employee_actor_uid = "reviewed-audit-user"
    assert settings.employee_actor_uid == "reviewed-audit-user"
    # Old files still load without an admin section.
    config.write_text(config.read_text().split("[admin]")[0])
    assert load_settings(None).admin.uid == ""


def test_prepare_local_and_global_overrides(config, monkeypatch):
    client = object()
    monkeypatch.setattr(module, "connect_mongo", lambda *a: nullcontext(client))
    prepare = Mock(return_value=COMPANY)
    monkeypatch.setattr(module, "prepare_administrator", prepare)
    result = CliRunner().invoke(cli, ["--admin-uid", "root-uid", "prepare-admin",
                                      "--admin-uid", "local-uid", "--admin-branch-id", "8"])
    assert result.exit_code == 0, result.output
    assert "Checking administrator configuration..." in result.stderr
    assert "Connecting to MongoDB for acmedb..." in result.stderr
    assert result.stdout == f"Administrator ready for acmedb ({COMPANY}); verify Portal login.\n"
    passed_client, settings, admin = prepare.call_args.args
    assert passed_client is client
    assert settings.admin.uid == "root-uid"
    assert settings.employee_actor_uid == "root-uid"
    assert (admin.uid, admin.branch_id, admin.name, admin.email) == (
        "local-uid", 8, "Acme Admin", "admin@example.com")
    assert load_settings(None).admin.uid == "acme-uid"


def test_check_target_reads_config_and_supports_override(config, monkeypatch):
    client = MagicMock()
    monkeypatch.setattr(readiness, "connect_mongo", lambda *a: client)
    monkeypatch.setattr(readiness, "resolve_company", lambda *a: COMPANY)
    audit = Mock(return_value=[])
    monkeypatch.setattr(readiness, "audit_target", audit)
    runner = CliRunner()
    for flags, expected in [([], "acme-uid"), (["--admin-uid", "other-uid"], "other-uid")]:
        result = runner.invoke(cli, ["check-target", *flags])
        assert result.exit_code == 0, result.output
        assert audit.call_args.args[1] == expected


def test_prepare_requires_complete_identity_before_connecting(config, monkeypatch):
    config.write_text(config.read_text().split("[admin]")[0])
    connection = Mock()
    monkeypatch.setattr(module, "connect_mongo", connection)
    result = CliRunner().invoke(cli, ["prepare-admin"])
    assert result.exit_code != 0
    assert "Set admin.name" in result.output
    connection.assert_not_called()


@pytest.fixture
def fake_target(config, tmp_path):
    settings = load_settings(None)
    settings.api.base_url = "https://api.example.test/v1"
    settings.api.access_token = SecretStr("fixture-config-token")
    key = tmp_path / "firebase.json"
    key.touch()
    settings.admin.service_account = str(key)
    registry = MagicMock()
    client = {"clientdb": {"companies": registry}, "acmedb": {"branches": MagicMock(), "users": MagicMock()}}
    registry.find_one.return_value = {"_id": ObjectId(COMPANY), "name": "Acme", "dbName": "acmedb"}
    registry.count_documents.return_value = 1
    db = client["acmedb"]
    db["branches"].find_one.return_value = {"_id": 7}
    db["users"].find_one.return_value = None
    return client, settings, db, registry


def test_prepare_uses_exact_target_and_verified_api_command(fake_target, tmp_path, monkeypatch, capsys):
    client, settings, db, registry = fake_target
    monkeypatch.setattr(module, "operations_arguments", lambda s: ["/usr/local/bin/emsys-cli"])
    monkeypatch.setattr(module, "administrator_errors", lambda d, u: [])
    result = {"company": {"id": COMPANY}, "database": "acmedb", "firebaseLinked": True,
              "administrator": {"uid": "acme-uid", "email": "admin@example.com", "branch": {"id": 7}}}
    command = Mock(return_value=SimpleNamespace(returncode=0, stdout=json.dumps(result), stderr=""))
    monkeypatch.setattr(module.subprocess, "run", command)
    monkeypatch.setenv("MONGODB_URI", "mongodb://wrong-target")
    monkeypatch.setenv("MONGO_CLIENT_DATABASE", "wrong-registry")
    assert module.prepare_administrator(client, settings, settings.admin) == COMPANY
    progress = capsys.readouterr()
    assert progress.out == ""
    assert progress.err.splitlines() == [
        "Validating target company, branch and existing administrator...",
        "Preparing tenant database, administrator and Firebase profile...",
        "Validating EMSYS preparation response...",
        "Verifying administrator permissions, branch and employee link...",
    ]
    args = command.call_args.args[0]
    assert args[:3] == ["/usr/local/bin/emsys-cli", "db", "prepare"]
    assert args[args.index("--name") + 1] == "Acme"
    assert args[args.index("--db-name") + 1] == "acmedb"
    assert args[args.index("--expected-company-id") + 1] == COMPANY
    assert args[args.index("--branch-id") + 1] == "7"
    assert args[args.index("--admin-uid") + 1] == "acme-uid"
    assert args[args.index("--service-account") + 1] == settings.admin.service_account
    env = command.call_args.kwargs["env"]
    assert env['MONGO_URI'] == settings.mongo.build_uri()
    assert env['MONGO_CLIENT_DATABASE'] == settings.mongo.registry_db
    assert env['FIREBASE_SERVICE_ACCOUNT_JSON'] == settings.admin.service_account
    assert not {'EMSYS_API_URL', 'EMSYS_API_TOKEN'} & env.keys()
    assert "fixture-config-token" not in repr(args)
    assert command.call_args.kwargs["cwd"] == Path.cwd()
    # A mismatched response cannot be reported as success.
    result["company"]["id"] = "other-tenant"
    command.return_value.stdout = json.dumps(result)
    with pytest.raises(ValueError, match="does not match"):
        module.prepare_administrator(client, settings, settings.admin)


@pytest.mark.parametrize("problem", ["wrong-db", "duplicate-db", "missing-branch", "email-collision"])
def test_prepare_blocks_unsafe_targets(fake_target, monkeypatch, problem):
    client, settings, db, registry = fake_target
    if problem == "wrong-db":
        registry.find_one.return_value["dbName"] = "anotherdb"
    elif problem == "duplicate-db":
        registry.count_documents.return_value = 2
    elif problem == "missing-branch":
        db["branches"].find_one.return_value = None
    else:
        db["users"].find_one.return_value = {"_id": 99}
    command = Mock()
    monkeypatch.setattr(module.subprocess, "run", command)
    with pytest.raises(ValueError):
        module.prepare_administrator(client, settings, settings.admin)
    command.assert_not_called()


def test_employee_operations_uses_configured_native_actor(config, monkeypatch, tmp_path):
    from pg2mongo import employee_import
    settings = load_settings(None)
    settings.api.base_url = "https://api.example.test/v1"
    settings.api.access_token = SecretStr("fixture-config-token")
    command = Mock(return_value=SimpleNamespace(returncode=0, stdout="{}", stderr=""))
    monkeypatch.setattr(employee_import, "run_employee_process", command)
    monkeypatch.setattr(employee_import, "operations_cli", lambda s: "/usr/local/bin/emsys-cli")
    path = tmp_path / 'employees.json'
    path.write_text('{"success":true,"data":[{"id":1}],"totalCount":1}')
    employee_import.run_operations(settings, COMPANY, path, apply=True)
    args = command.call_args.args[0]
    assert args[args.index("--actor-uid") + 1] == "acme-uid"
    assert '--expected-actor-uid' not in args


def test_operations_environment_does_not_require_api_checkout(config, monkeypatch):
    from pg2mongo.employee_import import operations_environment
    settings = load_settings(None)
    settings.api.base_url = "https://api.example.test/v1"
    settings.api.access_token = SecretStr("fixture-config-token")
    settings.api.project_dir = "/missing/retired-go-checkout"
    monkeypatch.setenv("MONGO_URI", "mongodb://wrong-host")
    monkeypatch.setenv("FIREBASE_SERVICE_ACCOUNT_JSON", "private-key-path")
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", "private-key-path")
    env = operations_environment(settings)
    assert 'EMSYS_API_URL' not in env and 'EMSYS_API_TOKEN' not in env
    assert env['MONGO_URI'] == settings.mongo.build_uri()
    assert env['FIREBASE_SERVICE_ACCOUNT_JSON'] == 'private-key-path'
    assert env['GOOGLE_APPLICATION_CREDENTIALS'] == 'private-key-path'


def test_prepare_result_reports_json_contamination_without_leaking_output(config):
    settings = load_settings(None)
    settings.api.base_url = "https://api.example.test/v1"
    settings.api.access_token = SecretStr("fixture-config-token")
    output = '{"level":"info","message":"private-uri"}\n{"database":"acmedb"}'
    with pytest.raises(ValueError, match="stdout is not a single JSON object") as error:
        module.validate_prepare_result(output, COMPANY, "acmedb", settings.admin)
    assert "private-uri" not in str(error.value)
    assert "rebuild emsys-cli" in str(error.value)


@pytest.mark.parametrize("path, value", [
    (("company", "id"), "another-company"),
    (("database",), "another-db"),
    (("firebaseLinked",), 1),
    (("administrator", "uid"), "other-uid"),
    (("administrator", "email"), "other@example.com"),
    (("administrator", "branch", "id"), True),
])
def test_prepare_result_rejects_inconsistent_json_fields(config, path, value):
    settings = load_settings(None)
    settings.api.base_url = "https://api.example.test/v1"
    settings.api.access_token = SecretStr("fixture-config-token")
    response = {"company": {"id": COMPANY}, "database": "acmedb", "firebaseLinked": True,
                "administrator": {"uid": "acme-uid", "email": "admin@example.com", "branch": {"id": 7}}}
    module.validate_prepare_result(json.dumps(response), COMPANY, "acmedb", settings.admin)
    current = response
    for key in path[:-1]:
        current = current[key]
    current[path[-1]] = value
    with pytest.raises(ValueError, match="does not match requested " + r"\.".join(path)):
        module.validate_prepare_result(json.dumps(response), COMPANY, "acmedb", settings.admin)
    del current[path[-1]]
    with pytest.raises(ValueError, match="missing " + r"\.".join(path)):
        module.validate_prepare_result(json.dumps(response), COMPANY, "acmedb", settings.admin)


def test_prepare_rejects_old_cli_with_upgrade_instruction(fake_target, tmp_path, monkeypatch):
    client, settings, _, _ = fake_target
    monkeypatch.setattr(module, "operations_arguments", lambda s: ["/usr/local/bin/emsys-cli"])
    monkeypatch.setattr(module.subprocess, "run", Mock(return_value=SimpleNamespace(
        returncode=1, stdout="", stderr="Error: unknown flag: --expected-company-id")))
    with pytest.raises(ValueError, match="Rebuild emsys-cli"):
        module.prepare_administrator(client, settings, settings.admin)

@pytest.mark.parametrize("timed_out", [False, True])
def test_prepare_reports_while_cli_is_running_and_stops_reporter(tmp_path, monkeypatch, timed_out):
    reported = Event()
    messages = []
    threads = []

    def echo(message, *, err):
        assert err
        messages.append(message)
        reported.set()

    def thread_factory(**kwargs):
        thread = Thread(**kwargs)
        threads.append(thread)
        return thread

    response = SimpleNamespace(returncode=0, stdout='{"private":"response"}', stderr="private logs")

    def run(args, **kwargs):
        assert kwargs["capture_output"] is True
        assert kwargs["timeout"] == 420
        # The command cannot finish until progress has appeared.
        assert reported.wait(2), "no progress while the subprocess was running"
        if timed_out:
            raise subprocess.TimeoutExpired(args, kwargs["timeout"])
        return response

    monkeypatch.setattr(module, "PREPARE_PROGRESS_INTERVAL", 0.01)
    monkeypatch.setattr(module.click, "echo", echo)
    monkeypatch.setattr(module, "Thread", thread_factory)
    monkeypatch.setattr(module.subprocess, "run", run)

    if timed_out:
        with pytest.raises(subprocess.TimeoutExpired):
            module.run_prepare_command(["emsys-cli"], env={}, project=tmp_path)
    else:
        assert module.run_prepare_command(["emsys-cli"], env={}, project=tmp_path) is response
    assert messages
    assert all("Administrator preparation still running" in message for message in messages)
    assert all("private" not in message for message in messages)
    assert len(threads) == 1 and not threads[0].is_alive()
