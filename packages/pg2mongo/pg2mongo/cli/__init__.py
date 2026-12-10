def main():
    """Load the command tree only at the CLI entry point."""
    from pg2mongo.cli.main import main as run
    run()
