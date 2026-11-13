"""Check the installed command-line entry points."""

from typer.testing import CliRunner

from jobcopilot import __version__
from jobcopilot.cli import app


def test_version() -> None:
    """Report the package version without model dependencies."""
    result = CliRunner().invoke(app, ["version"])
    assert result.exit_code == 0
    assert result.stdout.strip() == __version__


def test_help() -> None:
    """Expose readable help without accessing external services."""
    result = CliRunner().invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "Local job-search tools" in result.stdout
