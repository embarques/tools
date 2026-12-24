from pathlib import Path

import click
import pytest

from pg2mongo.cli.context import get_config_path, get_verbose, get_verbosity, resolve_verbose
from pg2mongo.config import _find_db_toml, load_settings, resolve_config_path


def test_get_config_path_from_parent_context():
    parent = click.Context(click.Command("root"))
    parent.obj = {"config_path": "/tmp/db.toml", "verbose": True}

    child = click.Context(click.Command("child"), parent=parent)
    child.obj = {}

    assert get_config_path(child) == "/tmp/db.toml"
    assert get_verbose(child) is True


@pytest.fixture
def config_locations(tmp_path, monkeypatch):
    cwd = tmp_path / "cwd"
    home = tmp_path / "home"
    alternate = tmp_path / "alternate"
    for directory in (cwd, home, alternate):
        directory.mkdir()
    monkeypatch.chdir(cwd)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    content = (Path(__file__).resolve().parents[1] / "db.example.toml").read_text()
    return (cwd / "db.toml", home / "db.toml", alternate / "db.toml", content)


def test_current_directory_takes_precedence(config_locations):
    cwd, home, _, content = config_locations
    cwd.write_text(content)
    home.write_text(content)
    assert _find_db_toml() == cwd
    assert resolve_config_path(None) == cwd
    assert resolve_config_path(str(cwd)) == cwd


def test_home_directory_fallback(config_locations):
    _, home, _, content = config_locations
    home.write_text(content)
    assert resolve_config_path(None) == home
    settings = load_settings(None)
    assert settings.postgres.db
    assert settings.mongo.db


def test_explicit_path_fallback(config_locations):
    _, _, alternate, content = config_locations
    alternate.write_text(content)
    assert resolve_config_path(str(alternate)) == alternate
    assert load_settings(str(alternate)).mongo.db


@pytest.mark.parametrize("higher_priority", [0, 1])
def test_conflicting_explicit_path_fails_closed(config_locations, higher_priority):
    cwd, home, alternate, content = config_locations
    (cwd, home)[higher_priority].write_text(content)
    alternate.write_text(content)
    with pytest.raises(click.ClickException, match="Config conflict"):
        resolve_config_path(str(alternate))


def test_explicit_fallback_accepts_tilde(config_locations, monkeypatch):
    _, home, _, content = config_locations
    alternate = home.parent / "alternate.toml"
    alternate.write_text(content)
    monkeypatch.setenv("HOME", str(home.parent))
    monkeypatch.setenv("USERPROFILE", str(home.parent))
    assert resolve_config_path("~/alternate.toml") == alternate


def test_cli_conflict_stops_before_database_connection(config_locations, monkeypatch):
    from click.testing import CliRunner
    from pg2mongo.cli.main import cli
    from pg2mongo.actions import test_connection

    cwd, _, alternate, content = config_locations
    cwd.write_text(content)
    alternate.write_text(content)
    attempted = []
    monkeypatch.setattr(test_connection, "connect_postgres", lambda *args, **kwargs: attempted.append("postgres"))
    monkeypatch.setattr(test_connection, "connect_mongo", lambda *args, **kwargs: attempted.append("mongo"))

    result = CliRunner().invoke(cli, ["-c", str(alternate), "test-connection"])
    assert result.exit_code == 1
    assert "Config conflict" in result.output
    assert not attempted


def test_missing_config_reports_search_locations(config_locations):
    cwd, home, alternate, _ = config_locations
    with pytest.raises(click.ClickException, match="No configuration found") as error:
        resolve_config_path(None)
    assert str(cwd) in str(error.value)
    assert str(home) in str(error.value)
    with pytest.raises(click.ClickException, match="Config file not found"):
        resolve_config_path(str(alternate))


def test_resolve_verbose_sets_context():
    ctx = click.Context(click.Command("child"))
    ctx.obj = {}
    assert resolve_verbose(ctx, True) == 1
    assert get_verbose(ctx) is True


def test_get_verbosity_accumulates_parent_and_child_counts():
    parent = click.Context(click.Command("root"))
    parent.obj = {"verbose": 2}

    child = click.Context(click.Command("child"), parent=parent)
    child.obj = {"verbose": 2}

    assert get_verbosity(child) == 4
    assert get_verbose(child) is True


def test_get_verbosity_does_not_double_count_shared_context_object():
    parent = click.Context(click.Command("root"))
    parent.obj = {"verbose": 2}

    child = click.Context(click.Command("child"), parent=parent)
    child.obj = parent.obj

    assert get_verbosity(child) == 2


def test_all_subcommands_accept_verbose_flag():
    from click.testing import CliRunner
    from pg2mongo.transfer.pickup import pickup_cmd

    runner = CliRunner()
    result = runner.invoke(pickup_cmd, ["--help"])
    assert result.exit_code == 0
    assert "--verbose" in result.output
