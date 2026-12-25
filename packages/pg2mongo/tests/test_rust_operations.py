"""Direct Rust migration credentials, capability checks and subprocess boundaries."""
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from pg2mongo.config import Settings
from pg2mongo import employee_import, user_activity_import, container_import

COMPANY = '0123456789abcdef01234567'


def settings():
    return Settings.model_validate({
        'postgres': {'server': 'source', 'db': 'legacy', 'username': 'reader', 'password': 'fixture'},
        'mongo': {'uri': 'mongodb://127.0.0.1:27017', 'db': 'tenant', 'username': 'writer', 'password': 'fixture'},
        'admin': {'uid': 'operator'},
    })


def test_config_and_explicit_env_file_are_forwarded_as_paths(monkeypatch, tmp_path):
    config = settings()
    config._config_path = tmp_path / 'db.toml'
    config.transfer.cli_env_file = str(tmp_path / 'operator.env')
    monkeypatch.setattr(employee_import, 'operations_cli', lambda _: '/rust/emsys-cli')
    assert employee_import.operations_arguments(config) == [
        '/rust/emsys-cli', '--config', str(config._config_path), '--env', config.transfer.cli_env_file]


def test_direct_environment_uses_selected_mongo_and_removes_api_tokens(monkeypatch):
    config = settings()
    monkeypatch.setenv('EMSYS_API_URL', 'https://retired.example.test')
    monkeypatch.setenv('EMSYS_API_TOKEN', 'retired-token')
    monkeypatch.setenv('MONGO_URI', 'wrong-uri')
    monkeypatch.setenv('DATABASE_NAME', 'wrong-db')
    env = employee_import.operations_environment(config)
    assert env['MONGO_URI'] == config.mongo.build_uri()
    assert env['MONGO_CLIENT_DATABASE'] == config.mongo.registry_db
    assert not {'DATABASE_NAME', 'EMSYS_API_TOKEN', 'EMSYS_API_URL'} & env.keys()


def test_missing_api_target_and_token_are_supported():
    config = settings()
    assert not config.api.base_url and not config.api.access_token.get_secret_value()
    assert employee_import.operations_environment(config)['MONGO_URI'] == config.mongo.build_uri()


def test_service_account_is_forwarded_as_a_path_without_key_contents(tmp_path):
    config = settings()
    config.admin.service_account = str(tmp_path / 'firebase.json')
    env = employee_import.operations_environment(config)
    assert env['FIREBASE_SERVICE_ACCOUNT_JSON'] == config.admin.service_account


def test_activity_and_final_migration_use_direct_credentials(monkeypatch):
    config = settings()
    monkeypatch.setattr(employee_import, 'operations_cli', lambda _: '/rust/emsys-cli')
    command = Mock(return_value=SimpleNamespace(returncode=0, stdout='{"rows":1}', stderr=''))
    monkeypatch.setattr(user_activity_import.subprocess, 'run', command)
    status, report = user_activity_import.run_activity_operations(config, COMPANY, b'[{"id":1}]', apply=True)
    assert status == 0 and report == {'rows': 1}
    args = command.call_args.args[0]
    assert args[:5] == ['/rust/emsys-cli', 'db', 'import-legacy-user-activities', '--company', COMPANY]
    assert '--apply' in args
    assert command.call_args.kwargs['env']['MONGO_URI'] == config.mongo.build_uri()
    assert not Path(args[args.index('--input') + 1]).exists()
    container_import.migrate_tenant(config, COMPANY)
    assert command.call_args.args[0] == ['/rust/emsys-cli', 'db', 'migrate', '--company', COMPANY]
    assert 'EMSYS_API_TOKEN' not in command.call_args.kwargs['env']


@pytest.mark.parametrize('response', [
    SimpleNamespace(returncode=1, stdout='', stderr='unknown command'),
    SimpleNamespace(returncode=0, stdout='emsys-cli 0.1.0', stderr=''),
    SimpleNamespace(returncode=0, stdout='{"protocolVersion":1,"transport":"api","requiresApi":true}', stderr=''),
])
def test_rejects_go_and_api_dependent_capabilities(monkeypatch, response):
    monkeypatch.setattr(employee_import.shutil, 'which', lambda _: '/old/emsys-cli')
    command = Mock(return_value=response)
    monkeypatch.setattr(employee_import.subprocess, 'run', command)
    with pytest.raises(ValueError, match='direct-migration|retired Go'):
        employee_import.operations_cli(settings())
    assert command.call_args.args[0] == ['/old/emsys-cli', 'migration-info']
    assert command.call_count == 1


def test_accepts_native_capability_without_credentials_on_probe(monkeypatch):
    monkeypatch.setattr(employee_import.shutil, 'which', lambda _: '/rust/emsys-cli')
    command = Mock(return_value=SimpleNamespace(returncode=0, stdout=json.dumps({
        'protocolVersion': 1, 'transport': 'mongodb', 'requiresApi': False, 'activitySourceVersion': 1}), stderr=''))
    monkeypatch.setattr(employee_import.subprocess, 'run', command)
    assert employee_import.operations_cli(settings()) == '/rust/emsys-cli'
    assert 'env' not in command.call_args.kwargs


def test_employee_apply_uses_configured_actor_and_progress_without_api(monkeypatch, tmp_path):
    config = settings()
    path = tmp_path / 'employees.json'
    path.write_text('{"success":true,"data":[{"id":1}],"totalCount":1}')
    monkeypatch.setattr(employee_import, 'operations_cli', lambda _: '/rust/emsys-cli')
    command = Mock(return_value=SimpleNamespace(returncode=0, stdout='{}', stderr=''))
    monkeypatch.setattr(employee_import, 'run_employee_process', command)
    employee_import.run_operations(config, COMPANY, path, apply=True)
    args, env, count = command.call_args.args
    assert args[args.index('--actor-uid') + 1] == 'operator'
    assert '--progress' in args and '--apply' in args and count == 1
    assert env['MONGO_URI'] == config.mongo.build_uri()
    assert 'EMSYS_API_TOKEN' not in env
    assert config.mongo.password not in repr(args)


def test_old_native_binary_is_rejected_before_any_import_work(monkeypatch):
    monkeypatch.setattr(employee_import.shutil,'which',lambda _:'/old/native-cli')
    command=Mock(return_value=SimpleNamespace(returncode=0,stdout=json.dumps({
        'protocolVersion':1,'transport':'mongodb','requiresApi':False}),stderr=''))
    monkeypatch.setattr(employee_import.subprocess,'run',command)
    with pytest.raises(ValueError,match='out of date; run make install-cli'):
        employee_import.operations_cli(settings())
    assert command.call_args.args[0]==['/old/native-cli','migration-info']
    assert command.call_count==1
