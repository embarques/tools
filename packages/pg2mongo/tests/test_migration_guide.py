from pathlib import Path
import re
import shlex

from pg2mongo.cli.main import cli


def test_documented_pg2mongo_commands_parse():
    guide = Path(__file__).resolve().parents[1] / "MIGRATION.md"
    commands = re.findall(r"^pg2mongo .+$", guide.read_text(), re.MULTILINE)
    assert commands
    for command in commands:
        args = shlex.split(command)[1:]
        ctx = cli.make_context("pg2mongo", args)
        with ctx:
            while hasattr(ctx.command, "resolve_command"):
                remainder = ctx._protected_args + ctx.args
                name, subcommand, remaining = ctx.command.resolve_command(ctx, remainder)
                ctx = subcommand.make_context(name, remaining, parent=ctx)
            assert not ctx.args, command
