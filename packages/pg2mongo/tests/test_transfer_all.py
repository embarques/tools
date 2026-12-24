from pg2mongo.transfer.all import _build_invoke_kwargs


def test_build_invoke_kwargs_invoice_includes_verbose():
    kw = _build_invoke_kwargs(
        "invoice",
        start_date="2026-01-01",
        end_date=None,
        dry_run=True,
        limit=10,
        verbose=True,
    )
    assert kw["start_date"] == "2026-01-01"
    assert kw["verbose"] == 0
    assert kw["limit"] == 10


def test_build_invoke_kwargs_branch_limit():
    kw = _build_invoke_kwargs(
        "branch",
        start_date=None,
        end_date=None,
        dry_run=False,
        limit=0,
        verbose=False,
    )
    assert kw["limit"] is None


def test_all_cmd_accepts_verbose_flag():
    from click.testing import CliRunner
    from pg2mongo.transfer.all import all_cmd

    runner = CliRunner()
    result = runner.invoke(all_cmd, ["--help"])
    assert result.exit_code == 0
    assert "--verbose" in result.output
