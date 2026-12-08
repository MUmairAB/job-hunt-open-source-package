"""Expose the command-line interface."""

import json
import platform
import sqlite3
from collections.abc import Callable
from contextlib import closing
from dataclasses import asdict
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Annotated, Any, Literal, NoReturn, cast

import typer

from jobcopilot import __version__
from jobcopilot.apply.answer_bank import (
    MAX_ANSWER_LENGTH,
    AnswerBankError,
    AnswerBankRecord,
    LocalAnswerBank,
)
from jobcopilot.config import Settings, load_settings
from jobcopilot.db import (
    connect_database,
    get_database_version,
    latest_schema_version,
    migrate_database,
)
from jobcopilot.demo import build_demo
from jobcopilot.evaluation import validate_datasets
from jobcopilot.evaluation.extraction import build_synthetic_report
from jobcopilot.evaluation.suite import (
    load_saved_reports,
    render_markdown,
    report_name,
    run_offline_evaluations,
    summarize_reports,
)
from jobcopilot.evaluation.validation import DatasetError
from jobcopilot.extract.extractor import PROMPT_VERSION, extract_description
from jobcopilot.extract.normalization import (
    SkillReviewError,
    alias_skill,
    list_skills,
    set_skill_status,
)
from jobcopilot.extract.repository import persist_extraction
from jobcopilot.graph.skills import build_graph
from jobcopilot.ingest.lifecycle import record_board_collection
from jobcopilot.ingest.repository import (
    ingest_postings,
    list_duplicate_candidates,
    persist_description_candidates,
    review_duplicate_candidate,
    search_jobs,
)
from jobcopilot.ingest.similarity import scan_description_candidates
from jobcopilot.llm.embeddings import OllamaEmbedder
from jobcopilot.llm.ollama import OllamaError, OllamaGenerator
from jobcopilot.match.facts import JobFacts, extractor_versions, load_job_facts
from jobcopilot.match.gaps import gap_report
from jobcopilot.match.messages import draft_referral
from jobcopilot.match.referrals import (
    ReferralError,
    company_for_job,
    match_connections,
    referrers_for_company,
)
from jobcopilot.match.scorer import MatchResult, rank_jobs
from jobcopilot.match.similarity import EmbeddingCache, compute_similarities, profile_text
from jobcopilot.profile.cv import read_cv
from jobcopilot.profile.evidence import (
    EvidenceDraft,
    EvidenceError,
    list_evidence,
    set_evidence_status,
    store_evidence,
)
from jobcopilot.profile.github import fetch_github, read_github_fixtures, repository_drafts
from jobcopilot.profile.linkedin_export import read_linkedin_export, store_connections
from jobcopilot.profile.notes import read_notes
from jobcopilot.profile.portfolio import fetch_portfolio_page, portfolio_host, read_portfolio_file
from jobcopilot.sources import RawPosting, import_pasted_text
from jobcopilot.sources.boards import SourcePayloadError
from jobcopilot.sources.directory import collect_directory, load_directory
from jobcopilot.sources.fetch import BoardFetchError, fetch_board
from jobcopilot.sources.models import SourceName
from jobcopilot.sources.transport import (
    SourceTransport,
    SourceTransportError,
    TransportPolicy,
    board_policy,
)
from jobcopilot.terminal import (
    emit,
    render_applications,
    render_gaps,
    render_matches,
    render_referrers,
)
from jobcopilot.tracker.mbox import MailboxError, read_mbox
from jobcopilot.tracker.model import rules_then_model
from jobcopilot.tracker.rules import classify as classify_email
from jobcopilot.tracker.store import (
    Application,
    follow_ups,
    import_messages,
    list_applications,
    list_unresolved_messages,
)
from jobcopilot.tracker.store import Classifier as EmailClassifier

app = typer.Typer(no_args_is_help=True, help="Local job-search tools.")
JsonOption = Annotated[
    bool, typer.Option("--json", help="Print JSON even in a terminal; pipes always get JSON.")
]
ConfigOption = Annotated[Path | None, typer.Option("--config", help="Path to a local TOML config.")]

answers_app = typer.Typer(help="Edit and approve your exact written answers.", no_args_is_help=True)
app.add_typer(answers_app, name="answers")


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
                "model_inference_status": (
                    "NOT_CONFIGURED"
                    if settings.models.backend == "unconfigured" or settings.models.model is None
                    else "NOT_PROBED"
                    if settings.models.backend == "ollama"
                    else "NOT_IMPLEMENTED"
                ),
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


@app.command("demo")
def demo(
    directory: Annotated[
        Path, typer.Argument(help="New or empty directory for the demo workspace.")
    ] = Path("jhc-demo"),
) -> None:
    """Build a demo workspace from synthetic data; no network or model is used."""
    try:
        summary = build_demo(directory)
    except OSError:
        typer.echo(
            "Cannot build the demo; choose a new or empty directory you can write to.", err=True
        )
        raise typer.Exit(code=2) from None
    except (sqlite3.Error, ValueError):
        typer.echo("Cannot build the demo; the bundled demo data did not import.", err=True)
        raise typer.Exit(code=1) from None
    config = summary.config.as_posix()
    typer.echo(
        f"Demo workspace ready in {directory.as_posix()} (synthetic data only).\n"
        f"  {summary.jobs} postings at fictional employers, with fields from demo labels\n"
        f"  {summary.evidence} evidence items for the fictional candidate Avery Synthetic, "
        "marked confirmed\n"
        f"  {summary.connections} connections; {summary.emails} job-related emails "
        f"tracked as {summary.applications} applications\n\n"
        "Try:\n"
        f"  jhc match --config {config} --limit 5\n"
        f"  jhc gaps --config {config}\n"
        f"  jhc referrals find {summary.example_job} --config {config}\n"
        f"  jhc track list --config {config}\n"
        f"  jhc digest --config {config}\n"
        f"  jhc serve --config {config}"
    )


@app.command("eval")
def evaluate(
    dataset_dir: Annotated[
        Path | None,
        typer.Option("--dataset-dir", help="Directory containing evaluation fixture JSON files."),
    ] = None,
    reports_dir: Annotated[
        Path | None,
        typer.Option(
            "--reports-dir",
            help="Read saved reports from, and write new results and summaries to, this directory.",
        ),
    ] = None,
    include_test: Annotated[
        bool, typer.Option("--include-test", help="Also score held-out synthetic test pairs.")
    ] = False,
    live: Annotated[
        bool,
        typer.Option("--live", help="Also run synthetic extraction with the configured model."),
    ] = False,
    applications: Annotated[
        bool, typer.Option(help="Also score synthetic application policy and ledger contracts.")
    ] = False,
    application_browser: Annotated[
        bool, typer.Option(help="Also open isolated visible browsers on saved synthetic forms.")
    ] = False,
    browser_executable: Annotated[
        Path | None, typer.Option(help="Installed browser executable for saved-form checks.")
    ] = None,
    config: ConfigOption = None,
) -> None:
    """Validate fixtures, run offline evaluations and summarize saved results.

    Development splits run by default; test pairs and model calls are opt-in.
    Files are written only when --reports-dir is given.
    """
    if browser_executable is not None and not application_browser:
        typer.echo("--browser-executable requires --application-browser.", err=True)
        raise typer.Exit(code=2)
    try:
        report = validate_datasets(dataset_dir)
    except DatasetError as error:
        typer.echo(f"Evaluation fixtures are invalid: {error}", err=True)
        raise typer.Exit(code=2) from None
    written: list[str] = []
    generated_on = datetime.now(UTC).date().isoformat()
    try:
        dedupe_path = dataset_dir / "dedupe.json" if dataset_dir is not None else None
        computed = run_offline_evaluations(include_test, dedupe_path)
        application_result = None
        if applications or application_browser:
            from jobcopilot.evaluation.apply import BrowserFactory, run_apply_evaluation
            from jobcopilot.evaluation.validation import default_dataset_dir

            factory: BrowserFactory | None = None
            if application_browser:
                from jobcopilot.apply.browser import (
                    SavedFixtureSession,
                    create_saved_fixture_session,
                )

                def open_fixture(path: Path, url: str, digest: str) -> SavedFixtureSession:
                    return create_saved_fixture_session(
                        path,
                        url,
                        digest,
                        visible=True,
                        executable_path=str(browser_executable) if browser_executable else None,
                    )

                factory = open_fixture

            application_result = run_apply_evaluation(
                (dataset_dir or default_dataset_dir()) / "apply.json", browser_factory=factory
            )
            kind = "browser" if application_browser else "offline"
            name = f"apply-contracts-{kind}-v{application_result['dataset_version']}.json"
            computed[name] = application_result
        if live:
            settings = _read_configuration(config)
            extraction = build_synthetic_report(settings.models, progress=False)
            computed[report_name(extraction["model"], extraction["prompt_version"])] = extraction
        saved = (
            load_saved_reports(reports_dir)
            if reports_dir is not None and reports_dir.is_dir()
            else {}
        )
        rows = summarize_reports(saved | computed, frozenset(computed))
        if reports_dir is not None:
            reports_dir.mkdir(parents=True, exist_ok=True)
            outputs = {
                name: json.dumps(value, indent=2, sort_keys=True) + "\n"
                for name, value in computed.items()
            }
            outputs["summary.json"] = (
                json.dumps(
                    {
                        "generated_on": generated_on,
                        "package_version": __version__,
                        "rows": [row.model_dump() for row in rows],
                    },
                    indent=2,
                    ensure_ascii=False,
                )
                + "\n"
            )
            outputs["summary.md"] = render_markdown(rows, generated_on, __version__)
            for name, text in sorted(outputs.items()):
                (reports_dir / name).write_text(text, encoding="utf-8")
                written.append(name)
    except (OSError, ValueError, RuntimeError):
        typer.echo(
            "Cannot run evaluations; check saved reports, local storage and model setup.",
            err=True,
        )
        raise typer.Exit(code=2) from None
    report["dedupe_quality_status"] = "MEASURED_SYNTHETIC"
    report["model_quality_status"] = "MEASURED_SYNTHETIC" if live else "NOT_RUN"
    report["evaluated_splits"] = ["development", "test"] if include_test else ["development"]
    report["generated_on"] = generated_on
    report["summary"] = [row.model_dump() for row in rows]
    report["written"] = written
    if application_result is not None:
        report["application_contracts"] = {
            key: {
                name: value
                for name, value in application_result[key].items()
                if name not in {"outcomes", "forms"}
            }
            for key in (
                "gate_policy",
                "ledger_sequences",
                "field_fill",
                "assisted_challenge_handoff",
                "saved_form_refusals",
            )
        }
    typer.echo(json.dumps(report, indent=2, ensure_ascii=False))
    if application_result is not None and (
        application_result["gate_policy"]["failed"]
        or application_result["ledger_sequences"]["failed"]
        or application_browser
        and (
            application_result["field_fill"]["status"] != "MEASURED"
            or application_result["saved_form_refusals"]["status"] != "MEASURED"
            or application_result["field_fill"]["failed"]
            or any(row["passed"] is not True for row in application_result["field_fill"]["forms"])
            or application_result["assisted_challenge_handoff"]["status"] != "MEASURED"
            or any(
                row["passed"] is not True
                for row in application_result["assisted_challenge_handoff"]["forms"]
            )
            or application_result["saved_form_refusals"]["failed"]
        )
    ):
        raise typer.Exit(code=1)


# Matches the frozen, evaluated extraction method (prompt v7, 2048 output tokens).
EVALUATED_MAX_OUTPUT_TOKENS = 2048
OUTDATED_STORAGE_MESSAGE = "Storage uses an older schema; run `jhc init` to upgrade it, then retry."


class OutdatedStorageError(Exception):
    """Signal readable storage whose schema predates the installed package."""


def _require_current_schema(connection: sqlite3.Connection) -> None:
    """Refuse read-only review on storage that needs migrating first."""
    if get_database_version(connection) < latest_schema_version():
        raise OutdatedStorageError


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
    observed_at = datetime.now(UTC)
    try:
        if lever_region not in {"global", "eu"}:
            raise BoardFetchError("Invalid region")
        postings = fetch_board(
            cast(SourceName, source),
            board,
            company,
            SourceTransport(board_policy()),
            lever_region=cast(Literal["global", "eu"], lever_region),
            now=lambda: observed_at,
        )
    except (BoardFetchError, SourcePayloadError, SourceTransportError, ValueError):
        typer.echo(
            "Cannot fetch this board; check source access, token and request limits.", err=True
        )
        raise typer.Exit(code=2) from None
    try:
        settings.database_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(connect_database(settings.database_path)) as connection:
            migrate_database(connection)
            summary = record_board_collection(
                connection,
                source,
                board,
                postings,
                observed_at=observed_at,
                region=lever_region,
                close_after_missed_fetches=settings.sources.close_after_missed_fetches,
            )
    except (OSError, sqlite3.Error, ValueError):
        typer.echo("Cannot store postings; check the database and source identities.", err=True)
        raise typer.Exit(code=2) from None
    typer.echo(summary.model_dump_json(indent=2))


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


@app.command("duplicates")
def duplicates(
    status: Annotated[str, typer.Option(help="pending, duplicate or distinct.")] = "pending",
    limit: Annotated[int, typer.Option(min=1, max=500)] = 50,
    config: ConfigOption = None,
) -> None:
    """List possible duplicate jobs queued for review, without modifying storage."""
    settings = _read_configuration(config)
    try:
        with closing(connect_database(settings.database_path, read_only=True)) as connection:
            _require_current_schema(connection)
            records = list_duplicate_candidates(connection, status, limit=limit)
    except OutdatedStorageError:
        typer.echo(OUTDATED_STORAGE_MESSAGE, err=True)
        raise typer.Exit(code=2) from None
    except (OSError, sqlite3.Error, ValueError):
        typer.echo(
            "Cannot read duplicate candidates; initialize and import postings first.", err=True
        )
        raise typer.Exit(code=2) from None
    typer.echo(json.dumps([record.model_dump(mode="json") for record in records], indent=2))


@app.command("review-duplicate")
def review_duplicate(
    job_id: Annotated[int, typer.Argument(min=1)],
    other_job_id: Annotated[int, typer.Argument(min=1)],
    verdict: Annotated[str, typer.Option(help="duplicate or distinct; records a review only.")],
    reviewer_id: Annotated[str, typer.Option(help="Pseudonymous ID for this explicit review.")],
    config: ConfigOption = None,
) -> None:
    """Record a queued pair's review verdict while retaining both jobs and their links."""
    settings = _read_configuration(config)
    try:
        with closing(connect_database(settings.database_path, must_exist=True)) as connection:
            migrate_database(connection)
            record = review_duplicate_candidate(
                connection,
                job_id,
                other_job_id,
                verdict,
                reviewer_id,
                datetime.now(UTC).isoformat(timespec="seconds"),
            )
            connection.commit()
    except (OSError, sqlite3.Error, ValueError):
        typer.echo("Cannot review this pair; check the candidate, verdict and storage.", err=True)
        raise typer.Exit(code=2) from None
    typer.echo(
        json.dumps(
            {
                "job_id": record.job_id,
                "other_job_id": record.other_job_id,
                "status": record.status,
                "reviewed_by": record.reviewed_by,
                "reviewed_at": record.reviewed_at,
                "jobs_merged": False,
            },
            indent=2,
        )
    )


@app.command("scan-duplicates")
def scan_duplicates(
    embedding_model: Annotated[
        str | None, typer.Option(help="Installed local model; default [models] embedding_model.")
    ] = None,
    job_ids: Annotated[
        list[int] | None, typer.Option("--job-id", min=1, help="Repeat to scan specific jobs.")
    ] = None,
    threshold: Annotated[
        float, typer.Option(min=0, max=1, help="Review threshold; its quality is unmeasured.")
    ] = 0.95,
    max_jobs: Annotated[int, typer.Option(min=1, max=5000)] = 500,
    max_pairs: Annotated[int, typer.Option(min=1, max=100_000)] = 10_000,
    config: ConfigOption = None,
) -> None:
    """Opt in to local description proposals; no jobs are merged or marked duplicate."""
    settings = _read_configuration(config)
    model = embedding_model or settings.models.embedding_model
    if model is None:
        typer.echo("Set --embedding-model or [models] embedding_model for this scan.", err=True)
        raise typer.Exit(code=2)
    try:
        with closing(connect_database(settings.database_path, must_exist=True)) as connection:
            migrate_database(connection)
            scan = scan_description_candidates(
                connection,
                OllamaEmbedder(settings.models, model),
                EmbeddingCache(settings.data_dir / "embeddings.sqlite3"),
                job_ids=job_ids,
                threshold=threshold,
                max_jobs=max_jobs,
                max_pairs=max_pairs,
            )
            inserted = persist_description_candidates(
                connection, scan.proposals, datetime.now(UTC).isoformat(timespec="seconds")
            )
            connection.commit()
    except (OSError, sqlite3.Error, ValueError):
        typer.echo(
            "Cannot complete the scan; check storage, the local model and job/pair limits. "
            "Use --job-id to select a smaller cohort.",
            err=True,
        )
        raise typer.Exit(code=2) from None
    output = asdict(scan)
    output.pop("proposals")
    output.update(proposals=len(scan.proposals), newly_queued=inserted, jobs_merged=False)
    typer.echo(json.dumps(output, indent=2))


@app.command("fetch-directory")
def fetch_directory(
    boards: Annotated[Path, typer.Option(help="Local reviewed board directory JSON.")],
    config: ConfigOption = None,
) -> None:
    """Collect explicit boards with shared budgets and separate failure outcomes."""
    settings = _read_configuration(config)
    try:
        directory = load_directory(boards)
        settings.database_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(connect_database(settings.database_path)) as connection:
            migrate_database(connection)
            outcomes = collect_directory(
                connection,
                directory,
                SourceTransport(board_policy()),
                close_after_missed_fetches=settings.sources.close_after_missed_fetches,
            )
    except (ValueError, OSError, sqlite3.Error):
        typer.echo("Cannot collect directory; check the board file and local storage.", err=True)
        raise typer.Exit(code=2) from None
    failures = sum(outcome["status"] == "FAILED" for outcome in outcomes)
    typer.echo(
        json.dumps(
            {
                "outcomes": outcomes,
                "successful_boards": sum(outcome["status"] == "SUCCESS" for outcome in outcomes),
                "empty_boards": sum(outcome["status"] == "EMPTY" for outcome in outcomes),
                "failed_boards": failures,
            },
            indent=2,
        )
    )
    if failures:
        raise typer.Exit(code=1)


def _extract_and_store(
    settings: Settings,
    generator: OllamaGenerator,
    job_id: int,
    description: str,
    attempts: int,
    timeout: float,
) -> tuple[int, Any, str]:
    """Extract one description with the evaluated settings and store the result."""
    assert settings.models.model is not None
    extracted = extract_description(
        description,
        generator,
        settings.models.model,
        max_attempts=attempts,
        max_output_tokens=EVALUATED_MAX_OUTPUT_TOKENS,
        timeout_seconds=timeout,
    )
    digest = generator.validated_model_digest
    if digest is None:
        raise ValueError("Model revision was not verified")
    version = f"{PROMPT_VERSION}:{settings.models.model}:{digest}"
    with closing(connect_database(settings.database_path, must_exist=True)) as connection:
        migrate_database(connection)
        stored = persist_extraction(connection, job_id, description, extracted, version)
    return stored, extracted, digest


@app.command("extract")
def extract(
    job_ids: Annotated[
        list[int] | None, typer.Argument(min=1, help="Local job identities from search.")
    ] = None,
    from_file: Annotated[
        Path | None, typer.Option("--from-file", help="File with one job ID per line.")
    ] = None,
    attempts: Annotated[int, typer.Option(min=1, max=3)] = 1,
    timeout: Annotated[float, typer.Option(min=1, max=3600)] = 120,
    config: ConfigOption = None,
) -> None:
    """Extract postings through a configured local-only model.

    With several jobs, each failure is reported and the rest continue; the
    command exits 1 when any job failed.
    """
    settings = _read_configuration(config)
    message = "Cannot extract job; check local model setup, source freshness and output validity."
    try:
        requested = list(job_ids or [])
        if from_file is not None:
            requested += [
                int(line) for line in from_file.read_text(encoding="utf-8").split() if line
            ]
        if not requested or len(set(requested)) != len(requested) or min(requested) < 1:
            raise ValueError("Provide unique positive job IDs")
        if settings.models.model is None:
            raise ValueError("Configure an installed model")
        with closing(connect_database(settings.database_path, read_only=True)) as connection:
            descriptions = {
                job_id: row[0]
                for job_id in requested
                if (
                    row := connection.execute(
                        "SELECT description_text FROM jobs WHERE id = ?", (job_id,)
                    ).fetchone()
                )
                is not None
            }
        if len(requested) == 1 and not descriptions:
            raise ValueError("Unknown job")
    except (OSError, ValueError, sqlite3.Error):
        typer.echo(message, err=True)
        raise typer.Exit(code=2) from None
    generator = OllamaGenerator(settings.models)
    if len(requested) == 1:
        job_id = requested[0]
        try:
            stored, extracted, digest = _extract_and_store(
                settings, generator, job_id, str(descriptions[job_id]), attempts, timeout
            )
        except (OSError, ValueError, sqlite3.Error):
            typer.echo(message, err=True)
            raise typer.Exit(code=2) from None
        typer.echo(
            json.dumps(
                {
                    "job_id": job_id,
                    "fields_stored": stored,
                    "model_digest": digest,
                    "extraction": extracted.model_dump(mode="json"),
                    "semantic_review_status": "NOT_REVIEWED",
                },
                indent=2,
            )
        )
        return
    results = []
    batch_digest: str | None = None
    for position, job_id in enumerate(requested, start=1):
        status, stored = "failed", 0
        if job_id in descriptions:
            try:
                stored, _, batch_digest = _extract_and_store(
                    settings, generator, job_id, str(descriptions[job_id]), attempts, timeout
                )
                status = "stored"
            except (OSError, ValueError, sqlite3.Error):
                status = "failed"
        else:
            status = "unknown_job"
        results.append({"job_id": job_id, "status": status, "fields_stored": stored})
        typer.echo(f"{position}/{len(requested)} job {job_id}: {status}", err=True)
    failed = sum(item["status"] != "stored" for item in results)
    typer.echo(
        json.dumps(
            {
                "results": results,
                "stored": len(results) - failed,
                "failed": failed,
                "model_digest": batch_digest,
                "semantic_review_status": "NOT_REVIEWED",
            },
            indent=2,
        )
    )
    if failed:
        raise typer.Exit(code=1)


skills_app = typer.Typer(help="Review normalized job skills.", no_args_is_help=True)
app.add_typer(skills_app, name="skills")


@skills_app.command("list")
def skills_list(
    status: Annotated[str, typer.Option(help="pending, approved or rejected.")] = "pending",
    limit: Annotated[int, typer.Option(min=1, max=1000)] = 100,
    config: ConfigOption = None,
) -> None:
    """List skills by review status without modifying storage."""
    settings = _read_configuration(config)
    try:
        with closing(connect_database(settings.database_path, read_only=True)) as connection:
            _require_current_schema(connection)
            items = list_skills(connection, cast(Any, status), limit=limit)
    except OutdatedStorageError:
        typer.echo(OUTDATED_STORAGE_MESSAGE, err=True)
        raise typer.Exit(code=2) from None
    except (OSError, sqlite3.Error, ValueError):
        typer.echo("Cannot read skills; initialize storage and extract postings first.", err=True)
        raise typer.Exit(code=2) from None
    typer.echo(json.dumps([item.model_dump(mode="json") for item in items], indent=2))


def _review_skill(config: Path | None, action: Callable[[sqlite3.Connection], Any]) -> None:
    """Apply one review action to existing storage and print the resulting skill."""
    settings = _read_configuration(config)
    try:
        with closing(connect_database(settings.database_path, must_exist=True)) as connection:
            migrate_database(connection)
            item = action(connection)
    except (OSError, sqlite3.Error, ValueError) as error:
        detail = str(error) if isinstance(error, SkillReviewError) else "check local storage"
        typer.echo(f"Cannot update skill review: {detail}.", err=True)
        raise typer.Exit(code=2) from None
    typer.echo(item.model_dump_json(indent=2))


@skills_app.command("approve")
def skills_approve(
    name: Annotated[str, typer.Argument(help="Skill name or alias.")],
    config: ConfigOption = None,
) -> None:
    """Approve a pending or rejected skill as a canonical skill."""
    _review_skill(config, lambda connection: set_skill_status(connection, name, "approved"))


@skills_app.command("reject")
def skills_reject(
    name: Annotated[str, typer.Argument(help="Skill name or alias.")],
    config: ConfigOption = None,
) -> None:
    """Mark a skill as rejected; its links remain but are flagged."""
    _review_skill(config, lambda connection: set_skill_status(connection, name, "rejected"))


@skills_app.command("alias")
def skills_alias(
    name: Annotated[str, typer.Argument(help="Pending skill to fold into another skill.")],
    to: Annotated[str, typer.Option("--to", help="Approved skill that keeps the links.")],
    config: ConfigOption = None,
) -> None:
    """Fold a pending skill into an approved skill and keep its name as an alias."""
    _review_skill(config, lambda connection: alias_skill(connection, name, to))


profile_app = typer.Typer(
    help="Import candidate evidence from local files and permitted public sources.",
    no_args_is_help=True,
)
app.add_typer(profile_app, name="profile")
evidence_app = typer.Typer(help="Review imported evidence.", no_args_is_help=True)
app.add_typer(evidence_app, name="evidence")


@profile_app.command("import")
def profile_import(
    cv: Annotated[Path | None, typer.Option(help="CV as Markdown or plain text.")] = None,
    linkedin: Annotated[
        Path | None, typer.Option(help="Unzipped LinkedIn data export directory.")
    ] = None,
    github_user: Annotated[
        str | None, typer.Option(help="GitHub username; reads public repositories.")
    ] = None,
    github_fixtures: Annotated[
        Path | None, typer.Option(help="Directory of saved GitHub API responses.")
    ] = None,
    portfolio: Annotated[
        list[str] | None, typer.Option(help="Portfolio page URL or saved HTML file; repeatable.")
    ] = None,
    notes: Annotated[Path | None, typer.Option(help="Directory of Markdown notes.")] = None,
    config: ConfigOption = None,
) -> None:
    """Import evidence; each given source replaces its previous import."""
    settings = _read_configuration(config)
    if github_user and github_fixtures:
        typer.echo("Choose either --github-user or --github-fixtures, not both.", err=True)
        raise typer.Exit(code=2)
    if not any((cv, linkedin, github_user, github_fixtures, portfolio, notes)):
        typer.echo("Provide at least one evidence source.", err=True)
        raise typer.Exit(code=2)
    imported_at = datetime.now(UTC).isoformat(timespec="seconds")
    result: dict[str, Any] = {"evidence": []}
    try:
        batches: list[tuple[Any, list[EvidenceDraft]]] = []
        if cv is not None:
            batches.append(("cv", read_cv(cv)))
        if linkedin is not None:
            export = read_linkedin_export(linkedin)
            batches.append(("linkedin", export.drafts))
            result["linkedin_files_used"] = export.files_used
            result["linkedin_files_ignored"] = export.files_ignored
        if github_fixtures is not None:
            batches.append(("github", repository_drafts(read_github_fixtures(github_fixtures))))
        if github_user is not None:
            transport = SourceTransport(
                TransportPolicy(allowed_hosts=frozenset({"api.github.com"}), max_requests=45)
            )
            batches.append(("github", repository_drafts(fetch_github(github_user, transport))))
        if portfolio:
            pages: list[EvidenceDraft] = []
            for page in portfolio:
                if page.startswith("https://"):
                    host_transport = SourceTransport(
                        TransportPolicy(
                            allowed_hosts=frozenset({portfolio_host(page)}), max_requests=5
                        )
                    )
                    pages.extend(fetch_portfolio_page(page, host_transport))
                else:
                    pages.extend(read_portfolio_file(Path(page)))
            batches.append(("portfolio", pages))
        if notes is not None:
            batches.append(("note", read_notes(notes)))
        settings.database_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(connect_database(settings.database_path)) as connection:
            migrate_database(connection)
            # One transaction: a failure in any source leaves every source unchanged.
            connection.execute("BEGIN IMMEDIATE")
            try:
                for source, drafts in batches:
                    summary = store_evidence(connection, source, drafts, imported_at)
                    result["evidence"].append(summary.model_dump())
                if linkedin is not None:
                    result["connections"] = store_connections(connection, export.connections)
                    result["connection_matches"] = match_connections(connection)
                connection.commit()
            except BaseException:
                connection.rollback()
                raise
    except EvidenceError as error:
        typer.echo(f"Cannot import evidence: {error}.", err=True)
        raise typer.Exit(code=2) from None
    except (OSError, sqlite3.Error, ValueError):
        typer.echo("Cannot import evidence; check the paths, network access and storage.", err=True)
        raise typer.Exit(code=2) from None
    typer.echo(json.dumps(result, indent=2))


@evidence_app.command("list")
def evidence_list(
    status: Annotated[
        str | None, typer.Option(help="pending, confirmed, rejected or withdrawn.")
    ] = None,
    source: Annotated[
        str | None, typer.Option(help="cv, github, portfolio, linkedin or note.")
    ] = None,
    config: ConfigOption = None,
) -> None:
    """List evidence with linked skills, without modifying storage."""
    settings = _read_configuration(config)
    try:
        with closing(connect_database(settings.database_path, read_only=True)) as connection:
            _require_current_schema(connection)
            items = list_evidence(connection, cast(Any, status), cast(Any, source))
    except OutdatedStorageError:
        typer.echo(OUTDATED_STORAGE_MESSAGE, err=True)
        raise typer.Exit(code=2) from None
    except (OSError, sqlite3.Error, ValueError):
        typer.echo("Cannot read evidence; import evidence first.", err=True)
        raise typer.Exit(code=2) from None
    typer.echo(json.dumps([item.model_dump(mode="json") for item in items], indent=2))


def _review_evidence(config: Path | None, ids: list[str], status: str) -> None:
    settings = _read_configuration(config)
    try:
        with closing(connect_database(settings.database_path, must_exist=True)) as connection:
            migrate_database(connection)
            items = set_evidence_status(connection, ids, cast(Any, status))
    except EvidenceError as error:
        typer.echo(f"Cannot update evidence review: {error}.", err=True)
        raise typer.Exit(code=2) from None
    except (OSError, sqlite3.Error, ValueError):
        typer.echo("Cannot update evidence review; check local storage.", err=True)
        raise typer.Exit(code=2) from None
    typer.echo(json.dumps([item.model_dump(mode="json") for item in items], indent=2))


@evidence_app.command("confirm")
def evidence_confirm(
    ids: Annotated[list[str], typer.Argument(help="Evidence IDs such as EV-001.")],
    config: ConfigOption = None,
) -> None:
    """Confirm that evidence items are accurate."""
    _review_evidence(config, ids, "confirmed")


@evidence_app.command("reject")
def evidence_reject(
    ids: Annotated[list[str], typer.Argument(help="Evidence IDs such as EV-001.")],
    config: ConfigOption = None,
) -> None:
    """Mark evidence items as inaccurate; they are excluded from matching."""
    _review_evidence(config, ids, "rejected")


referrals_app = typer.Typer(
    help="Find connections who could refer you; messages are never sent.", no_args_is_help=True
)
app.add_typer(referrals_app, name="referrals")


@referrals_app.command("match")
def referrals_match(config: ConfigOption = None) -> None:
    """Match stored connections to directory employers and store confident matches."""
    settings = _read_configuration(config)
    try:
        with closing(connect_database(settings.database_path, must_exist=True)) as connection:
            migrate_database(connection)
            counts = match_connections(connection)
            connection.commit()
    except (OSError, sqlite3.Error, ValueError):
        typer.echo("Cannot match connections; import a LinkedIn export first.", err=True)
        raise typer.Exit(code=2) from None
    typer.echo(json.dumps(counts, indent=2))


@referrals_app.command("find")
def referrals_find(
    job_id: Annotated[int, typer.Argument(help="Job ID, as shown by jhc search.")],
    include_possible: Annotated[
        bool,
        typer.Option(
            "--include-possible", help="Also list connections whose employer needs confirming."
        ),
    ] = False,
    json_output: JsonOption = False,
    config: ConfigOption = None,
) -> None:
    """List connections at a job's employer, most relevant first, without modifying storage."""
    settings = _read_configuration(config)
    try:
        with closing(connect_database(settings.database_path, read_only=True)) as connection:
            _require_current_schema(connection)
            company_id, company = company_for_job(connection, job_id)
            referrers = referrers_for_company(connection, company_id, include_possible)
    except OutdatedStorageError:
        typer.echo(OUTDATED_STORAGE_MESSAGE, err=True)
        raise typer.Exit(code=2) from None
    except ReferralError as error:
        typer.echo(f"Cannot find referrers: {error}.", err=True)
        raise typer.Exit(code=2) from None
    except (OSError, sqlite3.Error, ValueError):
        typer.echo("Cannot find referrers; import postings and a LinkedIn export first.", err=True)
        raise typer.Exit(code=2) from None
    output = {
        "job_id": job_id,
        "company": company,
        "referrers": [asdict(item) for item in referrers],
    }
    emit(output, render_referrers, json_output)


class MatchSetupError(Exception):
    """Report matching setup problems whose message is safe to print."""


def _extractor_version(settings: Settings, connection: sqlite3.Connection) -> str | None:
    if settings.match.extractor_version is not None:
        return settings.match.extractor_version
    versions = extractor_versions(connection)
    if len(versions) > 1:
        raise MatchSetupError(
            f"Storage holds {len(versions)} extraction versions; set [match] extractor_version"
        )
    return versions[0] if versions else None


def _rank(
    settings: Settings, connection: sqlite3.Connection, facts: list[JobFacts]
) -> tuple[list[MatchResult], list[str]]:
    """Rank jobs with similarities when an embedding model is configured."""
    notes = []
    if (
        connection.execute(
            "SELECT 1 FROM evidence WHERE review_status = 'confirmed' LIMIT 1"
        ).fetchone()
        is None
    ):
        notes.append("No confirmed evidence: coverage is zero; confirm with jhc evidence confirm.")
    graph = build_graph(connection, facts)
    profile = role = None
    model = settings.models.embedding_model
    if model is not None and settings.models.backend == "ollama":
        similarities = compute_similarities(
            OllamaEmbedder(settings.models, model),
            EmbeddingCache(settings.data_dir / "embeddings.sqlite3"),
            profile_text(connection, settings.target.roles),
            settings.target.roles,
            facts,
        )
        profile, role = similarities.profile, similarities.role
        if similarities.truncated_jobs:
            notes.append(f"{similarities.truncated_jobs} postings were truncated for embedding.")
        if similarities.profile_truncated:
            notes.append("The profile was truncated for embedding; later evidence was not read.")
    else:
        notes.append("No embedding model configured: titles are compared word by word.")
    results = rank_jobs(facts, graph, settings.target, settings.match, profile, role)
    return results, notes


def _matching_error(error: Exception) -> NoReturn:
    if isinstance(error, OutdatedStorageError):
        typer.echo(OUTDATED_STORAGE_MESSAGE, err=True)
    elif isinstance(error, MatchSetupError | ReferralError):
        typer.echo(f"Cannot match jobs: {error}.", err=True)
    elif isinstance(error, OllamaError):
        typer.echo("Cannot compute similarities; check the local embedding model.", err=True)
    else:
        typer.echo("Cannot match jobs; check settings and local storage.", err=True)
    raise typer.Exit(code=2)


@app.command("match")
def match(
    limit: Annotated[int, typer.Option(min=1, max=500)] = 20,
    json_output: JsonOption = False,
    config: ConfigOption = None,
) -> None:
    """Rank open jobs for your evidence and settings, with explanations.

    Storage is read only; embeddings are cached in the data directory.
    """
    settings = _read_configuration(config)
    try:
        with closing(connect_database(settings.database_path, read_only=True)) as connection:
            _require_current_schema(connection)
            version = _extractor_version(settings, connection)
            facts = load_job_facts(connection, None, version)
            results, notes = _rank(settings, connection, facts)
    except (OutdatedStorageError, MatchSetupError, OSError, sqlite3.Error, ValueError) as error:
        _matching_error(error)
    output = {
        "extractor_version": version,
        "embedding_model": settings.models.embedding_model,
        "jobs_ranked": len(results),
        "notes": notes,
        "results": [asdict(result) for result in results[:limit]],
    }
    emit(output, render_matches, json_output)


@app.command("gaps")
def gaps(
    top: Annotated[
        int, typer.Option(min=1, max=200, help="Matches to use when no job is labelled.")
    ] = 20,
    json_output: JsonOption = False,
    config: ConfigOption = None,
) -> None:
    """Compare skills wanted by jobs you marked interested with your evidence."""
    settings = _read_configuration(config)
    try:
        with closing(connect_database(settings.database_path, read_only=True)) as connection:
            _require_current_schema(connection)
            version = _extractor_version(settings, connection)
            labelled = [
                int(row[0])
                for row in connection.execute(
                    "SELECT job_id FROM user_labels WHERE label = 'interested' ORDER BY job_id"
                )
            ]
            notes: list[str] = []
            if labelled:
                basis = f"{len(labelled)} jobs marked interested"
                jobs = load_job_facts(connection, labelled, version)
            else:
                facts = load_job_facts(connection, None, version)
                results, notes = _rank(settings, connection, facts)
                chosen = {result.job_id for result in results if result.passed_filters}
                ordered = [result.job_id for result in results if result.job_id in chosen][:top]
                basis = f"top {len(ordered)} matches passing your filters (no jobs labelled)"
                by_id = {job.job_id: job for job in facts}
                jobs = [by_id[job_id] for job_id in ordered]
            report = gap_report(jobs, build_graph(connection, jobs))
    except (OutdatedStorageError, MatchSetupError, OSError, sqlite3.Error, ValueError) as error:
        _matching_error(error)
    output = {"basis": basis, "notes": notes, "gaps": [asdict(gap) for gap in report]}
    emit(output, render_gaps, json_output)


@referrals_app.command("draft")
def referrals_draft(
    job_id: Annotated[int, typer.Argument(help="Job ID, as shown by jhc search.")],
    connection_id: Annotated[int, typer.Argument(help="Connection ID from jhc referrals find.")],
    config: ConfigOption = None,
) -> None:
    """Draft a referral request citing your evidence; nothing is sent."""
    settings = _read_configuration(config)
    try:
        with closing(connect_database(settings.database_path, read_only=True)) as connection:
            _require_current_schema(connection)
            company_id, company = company_for_job(connection, job_id)
            referrer = next(
                (
                    item
                    for item in referrers_for_company(connection, company_id, True)
                    if item.connection_id == connection_id
                ),
                None,
            )
            if referrer is None:
                raise ReferralError(f"Connection {connection_id} does not match {company}")
            version = _extractor_version(settings, connection)
            facts = load_job_facts(connection, [job_id], version)
            graph = build_graph(connection, facts)
            result = rank_jobs(facts, graph, settings.target, settings.match)[0]
            texts = {
                str(row[0]): str(row[1])
                for row in connection.execute(
                    "SELECT id, text FROM evidence WHERE review_status = 'confirmed'"
                )
            }
            draft = draft_referral(result, referrer, texts)
    except (OutdatedStorageError, MatchSetupError, OSError, sqlite3.Error, ValueError) as error:
        _matching_error(error)
    typer.echo(draft.text)
    typer.echo("")
    for citation in draft.citations:
        typer.echo(f"Evidence {citation.evidence_id}: {', '.join(citation.skills)}")
    for warning in draft.warnings:
        typer.echo(f"Note: {warning}")


track_app = typer.Typer(
    help="Track applications from a local mailbox export; nothing is sent.", no_args_is_help=True
)
app.add_typer(track_app, name="track")


@track_app.command("import")
def track_import(
    mbox: Annotated[Path, typer.Option(help="Local mbox file, such as a Google Takeout export.")],
    use_model: Annotated[
        bool,
        typer.Option(
            "--use-model", help="Ask the configured local model when rules cannot decide."
        ),
    ] = False,
    config: ConfigOption = None,
) -> None:
    """Store job-related email and record application events; repeat imports add nothing."""
    settings = _read_configuration(config)
    classifier: EmailClassifier = classify_email
    if use_model:
        if settings.models.model is None:
            typer.echo("Set [models] model to use a local model for undecided email.", err=True)
            raise typer.Exit(code=2)
        try:
            classifier = rules_then_model(OllamaGenerator(settings.models), settings.models.model)
        except OllamaError:
            typer.echo("Cannot use the local model; check its settings.", err=True)
            raise typer.Exit(code=2) from None
    imported_at = datetime.now(UTC).isoformat(timespec="seconds")
    try:
        settings.database_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(connect_database(settings.database_path)) as connection:
            migrate_database(connection)
            summary = import_messages(connection, read_mbox(mbox), imported_at, classifier)
            connection.commit()
    except MailboxError as error:
        typer.echo(f"Cannot import mail: {error}.", err=True)
        raise typer.Exit(code=2) from None
    except (OSError, sqlite3.Error, ValueError):
        typer.echo(
            "Cannot import mail; check the mbox file, the local model and storage.", err=True
        )
        raise typer.Exit(code=2) from None
    typer.echo(json.dumps(asdict(summary), indent=2))


def _read_tracker(config: Path | None) -> tuple[Settings, list[Application]]:
    settings = _read_configuration(config)
    try:
        with closing(connect_database(settings.database_path, read_only=True)) as connection:
            _require_current_schema(connection)
            return settings, list_applications(connection)
    except OutdatedStorageError:
        typer.echo(OUTDATED_STORAGE_MESSAGE, err=True)
        raise typer.Exit(code=2) from None
    except (OSError, sqlite3.Error):
        typer.echo("Cannot read applications; import a mailbox first.", err=True)
        raise typer.Exit(code=2) from None


@track_app.command("list")
def track_list(json_output: JsonOption = False, config: ConfigOption = None) -> None:
    """List tracked applications, most recent activity first, without modifying storage."""
    _, applications = _read_tracker(config)
    emit([asdict(item) for item in applications], render_applications, json_output)


@track_app.command("reminders")
def track_reminders(
    days: Annotated[
        int | None, typer.Option(min=1, max=365, help="Days of silence; default from config.")
    ] = None,
    today: Annotated[
        str | None, typer.Option(help="Date to count from, YYYY-MM-DD; default today.")
    ] = None,
    config: ConfigOption = None,
) -> None:
    """List open applications with no news for a while, to follow up yourself."""
    settings = _read_configuration(config)
    try:
        moment = date.fromisoformat(today) if today else datetime.now(UTC).date()
    except ValueError:
        typer.echo("Give --today as YYYY-MM-DD.", err=True)
        raise typer.Exit(code=2) from None
    limit = days or settings.tracker.follow_up_days
    try:
        with closing(connect_database(settings.database_path, read_only=True)) as connection:
            _require_current_schema(connection)
            due = follow_ups(connection, moment, limit)
    except OutdatedStorageError:
        typer.echo(OUTDATED_STORAGE_MESSAGE, err=True)
        raise typer.Exit(code=2) from None
    except (OSError, sqlite3.Error):
        typer.echo("Cannot read applications; import a mailbox first.", err=True)
        raise typer.Exit(code=2) from None
    output = [asdict(item) | {"days_silent": silent} for item, silent in due]
    typer.echo(json.dumps({"follow_up_days": limit, "due": output}, indent=2))


@track_app.command("unresolved")
def track_unresolved(config: ConfigOption = None) -> None:
    """List application email awaiting a clear link without changing application status."""
    settings = _read_configuration(config)
    try:
        with closing(connect_database(settings.database_path, read_only=True)) as connection:
            _require_current_schema(connection)
            messages = list_unresolved_messages(connection)
    except OutdatedStorageError:
        typer.echo(OUTDATED_STORAGE_MESSAGE, err=True)
        raise typer.Exit(code=2) from None
    except (OSError, sqlite3.Error):
        typer.echo("Cannot read application email; import a mailbox first.", err=True)
        raise typer.Exit(code=2) from None
    typer.echo(json.dumps(messages, indent=2))


def _answer_metadata(record: AnswerBankRecord, *, include_answer: bool = False) -> dict[str, Any]:
    output = asdict(record)
    if not include_answer:
        for field in ("answer", "value", "fingerprint"):
            output.pop(field, None)
    return output


def _read_answer_file(path: Path, settings: Settings) -> str:
    if path.is_symlink():
        raise ValueError("Answer files cannot be symbolic links")
    try:
        resolved = path.resolve(strict=True)
        private_root = settings.data_dir.resolve(strict=True)
    except RuntimeError:
        raise ValueError("Answer file path cannot be resolved") from None
    if not resolved.is_relative_to(private_root) or not resolved.is_file():
        raise ValueError("Answer files must stay in private data_dir")
    with resolved.open("rb") as source:
        content = source.read(MAX_ANSWER_LENGTH * 4 + 1)
    if len(content) > MAX_ANSWER_LENGTH * 4:
        raise ValueError("Answer file is too large")
    return content.decode("utf-8")


@answers_app.command("save")
def save_written_answer(
    question: Annotated[str, typer.Argument(help="Exact question, including its context.")],
    answer_file: Annotated[Path, typer.Option(help="Your written UTF-8 answer inside data_dir.")],
    legal: Annotated[
        bool, typer.Option(help="Classify this as a legal or attestation answer.")
    ] = False,
    choices: Annotated[
        bool, typer.Option(help="Read the answer file as an explicit JSON list of choices.")
    ] = False,
    replaces_question: Annotated[
        str | None, typer.Option(help="Move an existing entry from this exact question.")
    ] = None,
    config: ConfigOption = None,
) -> None:
    """Save your written answer; changed content needs a separate approval."""
    settings = _read_configuration(config)
    try:
        text = _read_answer_file(answer_file, settings)
        answer: str | tuple[str, ...] = text
        if choices:
            try:
                decoded = json.loads(text)
            except RecursionError:
                raise ValueError("Choice nesting is too deep") from None
            if not isinstance(decoded, list) or any(type(item) is not str for item in decoded):
                raise ValueError("Choices must be an explicit string list")
            answer = tuple(decoded)
        record = LocalAnswerBank(settings).save(
            question, answer, is_legal=legal, replaces_question=replaces_question
        )
    except (OSError, ValueError):
        typer.echo(
            "Cannot save the answer; check the private file, question and current storage.",
            err=True,
        )
        raise typer.Exit(code=2) from None
    typer.echo(json.dumps(_answer_metadata(record), ensure_ascii=False, indent=2))


@answers_app.command("list")
def list_written_answers(config: ConfigOption = None) -> None:
    """List question and approval metadata without revealing answer text."""
    try:
        records = LocalAnswerBank(_read_configuration(config)).list_entries()
    except AnswerBankError:
        typer.echo("Cannot read answer metadata; check current local storage.", err=True)
        raise typer.Exit(code=2) from None
    typer.echo(
        json.dumps([_answer_metadata(record) for record in records], ensure_ascii=False, indent=2)
    )


@answers_app.command("show")
def show_written_answer(
    question: Annotated[str, typer.Argument(help="Exact stored question.")],
    include_answer: Annotated[
        bool, typer.Option(help="Reveal the private answer text in this terminal.")
    ] = False,
    config: ConfigOption = None,
) -> None:
    """Read one entry; reveal answer text only when explicitly requested."""
    try:
        record = LocalAnswerBank(_read_configuration(config)).get(
            question, include_answer=include_answer
        )
    except AnswerBankError:
        typer.echo(
            "Cannot read the answer; check the exact question and current storage.", err=True
        )
        raise typer.Exit(code=2) from None
    typer.echo(
        json.dumps(
            _answer_metadata(record, include_answer=include_answer), ensure_ascii=False, indent=2
        )
    )


@answers_app.command("approve")
def approve_written_answer(
    question: Annotated[str, typer.Argument(help="Exact question whose answer you reviewed.")],
    fingerprint: Annotated[
        str, typer.Option(help="Content fingerprint from the entry you reviewed.")
    ],
    config: ConfigOption = None,
) -> None:
    """Approve only the exact current answer and legal classification you reviewed."""
    try:
        record = LocalAnswerBank(_read_configuration(config)).approve(
            question, fingerprint=fingerprint
        )
    except AnswerBankError:
        typer.echo(
            "Cannot approve the answer; review its current content and fingerprint first.", err=True
        )
        raise typer.Exit(code=2) from None
    typer.echo(json.dumps(_answer_metadata(record), ensure_ascii=False, indent=2))


@answers_app.command("withdraw")
def withdraw_written_answer(
    question: Annotated[str, typer.Argument(help="Exact question whose approval to withdraw.")],
    config: ConfigOption = None,
) -> None:
    """Withdraw approval while retaining the written answer."""
    try:
        record = LocalAnswerBank(_read_configuration(config)).withdraw(question)
    except AnswerBankError:
        typer.echo(
            "Cannot withdraw approval; check the exact question and current storage.", err=True
        )
        raise typer.Exit(code=2) from None
    typer.echo(json.dumps(_answer_metadata(record), ensure_ascii=False, indent=2))


@app.command("apply")
def prepare_application(
    job_id: Annotated[int, typer.Argument(min=1)],
    output: Annotated[
        Path | None, typer.Option(help="New private JSON packet under data_dir.")
    ] = None,
    config: ConfigOption = None,
) -> None:
    """Prepare a Manual packet from current saved drafts; you review and apply."""
    from jobcopilot.apply.manual import prepare_manual_packet, write_manual_packet

    settings = _read_configuration(config)
    try:
        packet = prepare_manual_packet(settings, job_id)
        if output is None:
            typer.echo(packet.to_json(), nl=False)
        else:
            write_manual_packet(packet, output, settings.data_dir)
            typer.echo("Wrote the private Manual application packet.")
    except (OSError, ValueError, sqlite3.Error):
        typer.echo(
            "Cannot prepare the packet; check storage, saved drafts and a new private output path.",
            err=True,
        )
        raise typer.Exit(code=2) from None


@app.command("ask")
def ask_question(
    question: Annotated[str, typer.Argument(help="A question about your local job search.")],
    config: ConfigOption = None,
) -> None:
    """Ask the bounded local assistant and save private run and tool traces."""
    from jobcopilot.workspace import Workspace

    try:
        result = Workspace(_read_configuration(config)).ask(question)
    except (OSError, ValueError, sqlite3.Error):
        typer.echo("Cannot answer; initialize storage and check the local model.", err=True)
        raise typer.Exit(code=2) from None
    typer.echo(json.dumps(result, ensure_ascii=False, indent=2))
    if result["status"] in {"error", "exhausted"}:
        raise typer.Exit(code=1)


@app.command("draft")
def draft_document(
    job_id: Annotated[int, typer.Argument(min=1)],
    kind: Annotated[
        str, typer.Option(help="cover_letter, cv_bullet, why_company or short_answer.")
    ] = "cover_letter",
    question: Annotated[str, typer.Option(help="The application question, if applicable.")] = "",
    config: ConfigOption = None,
) -> None:
    """Prepare a private evidence-backed draft for owner review; nothing is sent."""
    from jobcopilot.workspace import Workspace

    try:
        result = Workspace(_read_configuration(config)).draft(job_id, kind, question)
    except (OSError, ValueError, sqlite3.Error):
        typer.echo("Cannot prepare a draft; check the job, confirmed evidence and model.", err=True)
        raise typer.Exit(code=2) from None
    typer.echo(json.dumps(result, ensure_ascii=False, indent=2))
    if result.get("status") != "ready_for_review":
        raise typer.Exit(code=1)


@app.command("digest")
def daily_digest(
    output: Annotated[
        Path | None, typer.Option(help="New Markdown file under the configured private data_dir.")
    ] = None,
    config: ConfigOption = None,
) -> None:
    """Summarize local roles, skill gaps and follow-ups without calling a model."""
    from jobcopilot.workspace import Workspace

    settings = _read_configuration(config)
    try:
        text = Workspace(settings).digest()
        if output is None:
            typer.echo(text)
        else:
            path = output.resolve()
            if not path.is_relative_to(settings.data_dir):
                raise ValueError("Digest output must stay under private data_dir")
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("x", encoding="utf-8") as stream:
                stream.write(text)
            typer.echo("Wrote the private digest.")
    except (OSError, ValueError, sqlite3.Error):
        typer.echo(
            "Cannot write the digest; check storage and a new private output path.", err=True
        )
        raise typer.Exit(code=2) from None


extension_app = typer.Typer(
    help="Pair the Chrome extension with the local interface.", no_args_is_help=True
)
app.add_typer(extension_app, name="extension")


def _extension_storage(settings: Settings) -> sqlite3.Connection:
    """Open existing storage at the current schema for extension pairing."""
    connection = connect_database(settings.database_path, must_exist=True)
    try:
        migrate_database(connection)
    except BaseException:
        connection.close()
        raise
    return connection


@extension_app.command("pair")
def extension_pair(config: ConfigOption = None) -> None:
    """Print a one-time code that pairs the extension; it ends after ten minutes."""
    from jobcopilot.ui.pairing import create_pairing_code

    settings = _read_configuration(config)
    try:
        with closing(_extension_storage(settings)) as connection:
            code = create_pairing_code(connection)
    except (OSError, ValueError, sqlite3.Error):
        typer.echo("Cannot create a pairing code; run `jhc init` or `jhc demo` first.", err=True)
        raise typer.Exit(code=2) from None
    typer.echo(f"Pairing code: {code}")
    typer.echo("Enter it in the extension within 10 minutes, while `jhc serve` is running.")


@extension_app.command("path")
def extension_path() -> None:
    """Print the folder to load in Chrome with Developer mode on."""
    from jobcopilot.ui.extension import extension_directory

    directory = extension_directory()
    if not (directory / "manifest.json").is_file():
        typer.echo("The extension files are missing from this installation.", err=True)
        raise typer.Exit(code=2)
    typer.echo(directory)


@extension_app.command("list")
def extension_list(config: ConfigOption = None) -> None:
    """List paired extensions, including revoked ones."""
    from jobcopilot.ui.pairing import list_extension_clients

    settings = _read_configuration(config)
    try:
        with closing(_extension_storage(settings)) as connection:
            clients = list_extension_clients(connection)
    except (OSError, ValueError, sqlite3.Error):
        typer.echo("Cannot read paired extensions; check storage.", err=True)
        raise typer.Exit(code=2) from None
    typer.echo(json.dumps([asdict(client) for client in clients], indent=2))


@extension_app.command("revoke")
def extension_revoke(
    client_id: Annotated[
        int, typer.Argument(min=1, max=2**63 - 1, help="Client ID from jhc extension list.")
    ],
    config: ConfigOption = None,
) -> None:
    """Revoke a paired extension so its token stops working."""
    from jobcopilot.ui.pairing import revoke_extension_client

    settings = _read_configuration(config)
    try:
        with closing(_extension_storage(settings)) as connection:
            revoked = revoke_extension_client(connection, client_id)
    except (OSError, ValueError, sqlite3.Error):
        typer.echo("Cannot revoke the extension; check storage.", err=True)
        raise typer.Exit(code=2) from None
    if not revoked:
        typer.echo(f"No active paired extension has ID {client_id}.", err=True)
        raise typer.Exit(code=1)
    typer.echo(f"Revoked paired extension {client_id}.")


@app.command("serve")
def serve_local(
    port: Annotated[int, typer.Option(min=1024, max=65535)] = 8765,
    config: ConfigOption = None,
) -> None:
    """Open the local browser interface on loopback; no public hosting or submissions."""
    import uvicorn

    from jobcopilot.ui.app import create_app
    from jobcopilot.workspace import Workspace

    settings = _read_configuration(config)
    try:
        if settings.database_path.is_file():
            with closing(connect_database(settings.database_path, must_exist=True)) as connection:
                migrate_database(connection)
        application = create_app(Workspace(settings))
    except (OSError, ValueError, sqlite3.Error):
        typer.echo("Cannot start the local interface; check configuration and storage.", err=True)
        raise typer.Exit(code=2) from None
    typer.echo(f"Local interface: http://127.0.0.1:{port}")
    uvicorn.run(
        application,
        host="127.0.0.1",
        port=port,
        access_log=False,
        server_header=False,
        proxy_headers=False,
        log_level="warning",
    )


if __name__ == "__main__":
    app()
