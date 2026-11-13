"""Expose the command-line interface."""

import json
import platform
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Annotated, Literal, cast

import typer

from jobcopilot import __version__
from jobcopilot.config import Settings, load_settings
from jobcopilot.db import connect_database, migrate_database
from jobcopilot.evaluation import validate_datasets
from jobcopilot.evaluation.validation import DatasetError
from jobcopilot.ingest.repository import ingest_postings, search_jobs
from jobcopilot.sources import RawPosting, import_pasted_text
from jobcopilot.sources.boards import SourcePayloadError
from jobcopilot.sources.fetch import BoardFetchError, fetch_board
from jobcopilot.sources.models import SourceName
from jobcopilot.sources.transport import SourceTransport, SourceTransportError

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


def _store_postings(settings: Settings, postings: list[RawPosting]) -> None:
    """Persist a complete batch and report counts without echoing source payloads."""
    try:
        settings.database_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(connect_database(settings.database_path)) as connection:
            migrate_database(connection)
            summary = ingest_postings(connection, postings)
    except (OSError, sqlite3.Error, ValueError):
        typer.echo("Cannot store postings; check the database and source identities.", err=True)
        raise typer.Exit(code=2) from None
    typer.echo(summary.model_dump_json(indent=2))


@app.command("import-text")
def import_text(
    path: Annotated[
        Path, typer.Argument(help="UTF-8 file containing manually pasted posting text.")
    ],
    url: Annotated[str | None, typer.Option(help="Reference URL; never fetched.")] = None,
    title: Annotated[str | None, typer.Option()] = None,
    company: Annotated[str | None, typer.Option()] = None,
    location: Annotated[str | None, typer.Option()] = None,
    config: ConfigOption = None,
) -> None:
    """Import a local text file without fetching its reference URL."""
    settings = _read_configuration(config)
    try:
        with path.open("rb") as stream:
            content = stream.read(2_000_001)
        if len(content) > 2_000_000:
            raise ValueError("Text exceeds import limit")
        posting = import_pasted_text(
            content.decode("utf-8"), url=url, title=title, company=company, location=location
        )
    except (OSError, ValueError):
        typer.echo("Cannot import text; provide a nonempty UTF-8 file up to 2 MB.", err=True)
        raise typer.Exit(code=2) from None
    _store_postings(settings, [posting])


@app.command("fetch")
def fetch(
    source: Annotated[str, typer.Option(help="greenhouse, lever or ashby.")],
    board: Annotated[str, typer.Option(help="Explicit company board token.")],
    company: Annotated[str, typer.Option(help="Employer name for source provenance.")],
    lever_region: Annotated[str, typer.Option(help="global or eu (Lever only).")] = "global",
    config: ConfigOption = None,
) -> None:
    """Fetch a permitted company ATS board and store the complete result."""
    settings = _read_configuration(config)
    try:
        if lever_region not in {"global", "eu"}:
            raise BoardFetchError("Invalid region")
        postings = fetch_board(
            cast(SourceName, source),
            board,
            company,
            SourceTransport(),
            lever_region=cast(Literal["global", "eu"], lever_region),
        )
    except (BoardFetchError, SourcePayloadError, SourceTransportError, ValueError):
        typer.echo(
            "Cannot fetch this board; check source access, token and request limits.", err=True
        )
        raise typer.Exit(code=2) from None
    _store_postings(settings, postings)


@app.command("search")
def search(
    query: Annotated[str, typer.Argument(help="Literal title, employer or description text.")] = "",
    limit: Annotated[int, typer.Option(min=1, max=500)] = 50,
    offset: Annotated[int, typer.Option(min=0)] = 0,
    config: ConfigOption = None,
) -> None:
    """Search local postings without creating or modifying a database."""
    settings = _read_configuration(config)
    try:
        with closing(connect_database(settings.database_path, read_only=True)) as connection:
            records = search_jobs(connection, query, limit=limit, offset=offset)
    except (OSError, sqlite3.Error, ValueError):
        typer.echo("Cannot search storage; initialize and import postings first.", err=True)
        raise typer.Exit(code=2) from None
    typer.echo(json.dumps([record.model_dump(mode="json") for record in records], indent=2))


if __name__ == "__main__":
    app()
