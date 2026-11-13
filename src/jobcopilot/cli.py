"""Expose the command-line interface."""

import typer

from jobcopilot import __version__

app = typer.Typer(no_args_is_help=True, help="Local job-search tools.")


@app.callback()
def main() -> None:
    """Run local job-search commands."""


@app.command()
def version() -> None:
    """Show the installed package version."""
    typer.echo(__version__)


if __name__ == "__main__":
    app()
