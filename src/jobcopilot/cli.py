"""Expose the command-line interface."""

import json
import platform
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Annotated

import typer

from jobcopilot import __version__
from jobcopilot.config import Settings, load_settings
from jobcopilot.db import connect_database, migrate_database
from jobcopilot.evaluation import validate_datasets
from jobcopilot.evaluation.validation import DatasetError

app = typer.Typer(no_args_is_help=True, help="Local job-search tools.")
ConfigOption = Annotated[Path | None, typer.Option("--config", help="Path to a local TOML config.")]


def _read_configuration(path: Path | None) -> Settings:
    """Load settings without echoing private configuration values on failure."""
    try:
        return load_settings(path)
    except (OSError, ValueError):
        typer.echo(
            "Cannot load configuration; check the path, TOML fields and local model settings.",
            err=True,
        )
        raise typer.Exit(code=2) from None


@app.callback()
def main() -> None:
    """Run local job-search commands."""


@app.command()
def version() -> None:
    """Show the installed package version."""
    typer.echo(__version__)


@app.command("config-check")
def config_check(config: ConfigOption = None) -> None:
    """Validate configuration without creating files or contacting services."""
    _read_configuration(config)
    typer.echo("Configuration is valid.")


@app.command()
def doctor(config: ConfigOption = None) -> None:
    """Report core configuration and distinguish unprobed model hardware."""
    settings = _read_configuration(config)
    typer.echo(
        json.dumps(
            {
                "package_version": __version__,
                "python_version": platform.python_version(),
                "operating_system": platform.system(),
                "machine_architecture": platform.machine(),
                "configuration_valid": True,
                "model_backend": settings.models.backend,
                "requested_device": settings.models.device.value,
                "observed_device": None,
                "hardware_status": "NOT_PROBED",
                "model_inference_status": "NOT_IMPLEMENTED",
                "application_mode": settings.application.mode,
                "voice_enabled": settings.voice.enabled,
            },
            indent=2,
        )
    )


@app.command("init")
def initialize(config: ConfigOption = None) -> None:
    """Create or migrate the configured local database."""
    settings = _read_configuration(config)
    try:
        settings.database_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(connect_database(settings.database_path)) as connection:
            schema_version = migrate_database(connection)
    except (OSError, sqlite3.Error, ValueError):
        typer.echo(
            "Cannot initialize database; check storage permissions and schema compatibility.",
            err=True,
        )
        raise typer.Exit(code=2) from None
    typer.echo(f"Database is ready (schema {schema_version}).")


@app.command("eval")
def evaluate(
    dataset_dir: Annotated[
        Path | None,
        typer.Option("--dataset-dir", help="Directory containing evaluation fixture JSON files."),
    ] = None,
) -> None:
    """Validate synthetic fixtures; model quality is not measured by this command."""
    try:
        report = validate_datasets(dataset_dir)
    except DatasetError as error:
        typer.echo(f"Evaluation fixtures are invalid: {error}", err=True)
        raise typer.Exit(code=2) from None
    typer.echo(json.dumps(report, indent=2))


if __name__ == "__main__":
    app()
