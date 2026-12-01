"""Check the application controller with an isolated synthetic browser fixture."""

import argparse
import hashlib
import json
import re
import sqlite3
import sys
from collections.abc import Iterator, Sequence
from contextlib import closing, contextmanager
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import UTC, datetime
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from platform import python_version
from tempfile import TemporaryDirectory
from typing import Any, Literal

from jobcopilot import __version__
from jobcopilot.apply.answer_bank import LocalAnswerBank
from jobcopilot.apply.browser import (
    SavedFixtureSession,
    SavedPagePort,
    SyntheticUpload,
    _PlaywrightPage,
    create_saved_fixture_session,
)
from jobcopilot.apply.controller import SavedApplicationExercise, SavedApplicationState
from jobcopilot.apply.schema import FormSnapshot, TrustedSessionSnapshot
from jobcopilot.apply.state import ApplicationStateReader, ReviewedUpload
from jobcopilot.config import ApplicationSettings, MatchSettings, Settings, TargetSettings
from jobcopilot.db import connect_database, get_database_version, migrate_database
from jobcopilot.db import database as database_module
from jobcopilot.extract.normalization import ensure_seed_skills
from jobcopilot.ingest import ingest_postings
from jobcopilot.sources.boards import parse_greenhouse

ROOT = Path(__file__).resolve().parents[1]
DATASET = ROOT / "eval" / "datasets" / "apply.json"
FORM = ROOT / "tests" / "fixtures" / "forms" / "greenhouse.html"
DATASET_SHA256 = "28537d0bf00484f0cec3d5cba556e26ec67696bdbe3150e993163f9d945a57b0"
FORM_SHA256 = "c6c2d5b602322a68b2fa5f400bd93c8f4b4d9357c03de3891b1e0c06332213b1"
LOGICAL_URL = "https://boards.greenhouse.io/averysynthetic/jobs/100001"
LEGAL_QUESTION = "Will you require employer sponsorship for this role?"
CASES = ("assisted", "auto_with_repeat", "kill_before_capture", "withdraw_before_fill")
NOW = datetime(2026, 11, 28, 12, tzinfo=UTC)


class CheckFailure(ValueError):
    """Report a fixed synthetic check failure code."""


def require(condition: bool, error: str) -> None:
    if not condition:
        raise CheckFailure(error)


def digest(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def checkout_source_hashes() -> dict[str, str]:
    """Verify that imported sources and SQLite migrations belong to this checkout."""
    source_root = ROOT / "src"
    expected_migrations = source_root / "jobcopilot" / "db" / "migrations"
    require(
        database_module.MIGRATIONS_DIRECTORY.resolve() == expected_migrations,
        "source_checkout_mismatch",
    )
    paths = [Path(__file__).resolve(), *sorted(expected_migrations.glob("[0-9]*_*.sql"))]
    for name, module in tuple(sys.modules.items()):
        if name != "jobcopilot" and not name.startswith("jobcopilot."):
            continue
        expected = source_root.joinpath(*name.split("."))
        expected = (
            expected / "__init__.py" if hasattr(module, "__path__") else expected.with_suffix(".py")
        )
        origin = getattr(module, "__file__", None)
        require(
            isinstance(origin, str) and Path(origin).resolve() == expected,
            "source_checkout_mismatch",
        )
        paths.append(expected)
    require(all(path.resolve() == path for path in paths), "source_checkout_mismatch")
    return {path.relative_to(ROOT).as_posix(): digest(path.read_bytes()) for path in paths}


@dataclass
class BrowserEvents:
    page_requests: int = 0
    navigations: int = 0
    page_errors: int = 0

    def record(self, event: Literal["page_requests", "navigations", "page_errors"]) -> None:
        setattr(self, event, getattr(self, event) + 1)


@dataclass
class ObservedBrowser:
    session: SavedFixtureSession
    version: str
    events: BrowserEvents = field(default_factory=BrowserEvents)


class ObservedPageWrites:
    """Count each field operation before forwarding it to the saved page."""

    def __init__(self, page: SavedPagePort) -> None:
        self.page = page
        self.attempts = 0

    def __getattr__(self, name: str) -> Any:
        return getattr(self.page, name)

    def fill(self, element_id: str, value: str) -> None:
        self.attempts += 1
        self.page.fill(element_id, value)

    def select(self, element_id: str, value: str) -> None:
        self.attempts += 1
        self.page.select(element_id, value)

    def check(self, element_id: str, checked: bool) -> None:
        self.attempts += 1
        self.page.check(element_id, checked)

    def upload(self, element_id: str, upload: SyntheticUpload) -> None:
        self.attempts += 1
        self.page.upload(element_id, upload)


def open_browser(
    path: Path, logical_url: str, expected_digest: str, *, executable_path: str | None
) -> ObservedBrowser:
    """Open and instrument the existing saved-form browser for this diagnostic."""
    session = create_saved_fixture_session(
        path, logical_url, expected_digest, visible=True, executable_path=executable_path
    )
    try:
        port = session.page
        if not isinstance(port, _PlaywrightPage):
            raise CheckFailure("browser_unavailable")
        observed = ObservedBrowser(session, str(port._browser.version))
        page = port._page
        page.on("request", lambda _event: observed.events.record("page_requests"))
        page.on("framenavigated", lambda _event: observed.events.record("navigations"))
        page.on("pageerror", lambda _event: observed.events.record("page_errors"))
        return observed
    except BaseException:
        session.close()
        raise


@contextmanager
def observe_browser(
    executable_path: str | None,
) -> Iterator[tuple[ObservedBrowser, ObservedPageWrites]]:
    try:
        observed = open_browser(FORM, LOGICAL_URL, FORM_SHA256, executable_path=executable_path)
    except Exception:
        raise CheckFailure("browser_unavailable") from None
    try:
        require(observed.session.visible, "browser_not_visible")
        writes = ObservedPageWrites(observed.session.page)
        observed.session.page = writes
        yield observed, writes
    finally:
        try:
            observed.session.close()
        except Exception:
            raise CheckFailure("browser_cleanup_failed") from None


def check_events(observed: ObservedBrowser, row: dict[str, Any]) -> None:
    row["browser_version"] = (
        observed.version if re.fullmatch(r"[0-9.]+", observed.version) else None
    )
    events = {
        "page_requests": observed.events.page_requests,
        "navigations": observed.events.navigations,
        "page_errors": observed.events.page_errors,
    }
    for name, count in events.items():
        row[name] = row.get(name, 0) + count
    require(not any(events.values()), "unexpected_page_activity")


def captures(session: SavedFixtureSession) -> int:
    count = session.page.evaluate("() => window.__jhcLocalCapture.count")
    if type(count) is not int or count < 0:
        raise CheckFailure("capture_count_unavailable")
    return count


def setup_workspace(
    directory: Path, inputs: dict[str, Any]
) -> tuple[Settings, LocalAnswerBank, ApplicationStateReader, dict[str, str]]:
    directory.mkdir(mode=0o700)
    settings = Settings(
        data_dir=directory,
        target=TargetSettings(roles=["Junior ML Engineer"], relocate=True),
        match=MatchSettings(coverage_weight=0.0, role_weight=1.0),
        application=ApplicationSettings(
            mode="auto", daily_cap=2, allowed_domains=["boards.greenhouse.io"]
        ),
    )
    source = {
        "id": 100001,
        "absolute_url": LOGICAL_URL,
        "title": "Junior ML Engineer",
        "content": "<p>Python role.</p>",
        "location": {"name": "Toronto, Canada"},
    }
    fact = inputs["evidence"][0]
    settings.database_path.touch(mode=0o600)
    with closing(connect_database(settings.database_path)) as connection, connection:
        migrate_database(connection)
        ensure_seed_skills(connection)
        postings = parse_greenhouse({"jobs": [source]}, "averysynthetic", "Synthetic", NOW)
        ingest_postings(connection, postings)
        connection.execute(
            "INSERT INTO evidence(id,source,text,review_status) VALUES(?,'note',?,'confirmed')",
            (fact["id"], fact["text"]),
        )

    upload = directory / inputs["upload"]["filename"]
    upload.write_bytes(inputs["upload"]["content"].encode("utf-8"))
    bank = LocalAnswerBank(settings)
    answers = [
        ("First name", inputs["identity"]["first_name"], False),
        ("Last name", inputs["identity"]["last_name"], False),
        ("Email", inputs["identity"]["email"], False),
        ("Phone", "", False),
        ("Portfolio URL", "", False),
        ("Resume", upload.name, False),
    ]
    answers.extend(
        (record["question"], record["answer"], record["is_legal"])
        for record in inputs["answer_bank"]
    )
    for question, answer, legal in answers:
        value = tuple(answer) if isinstance(answer, list) else answer
        saved = bank.save(question, value, is_legal=legal)
        if saved.fingerprint is None:
            raise CheckFailure("synthetic_approval_missing")
        bank.approve(question, fingerprint=saved.fingerprint)

    session = TrustedSessionSnapshot(
        session_id="synthetic-integration",
        confirmed_session_id="synthetic-integration",
        auto_confirmed=True,
        confirmation_source="cli",
    )
    environment: dict[str, str] = {}
    reader = ApplicationStateReader(
        lambda: settings,
        lambda: session,
        evidence_choices={"summary": fact["id"]},
        uploads={"resume": ReviewedUpload(upload, digest(upload.read_bytes()))},
        environment=environment,
        clock=lambda: NOW,
    )
    return settings, bank, reader, environment


def source_state(path: Path, *, expect_withdrawal: bool = False) -> tuple[int, tuple[str, ...]]:
    with closing(connect_database(path, read_only=True, must_exist=True)) as original:
        if not expect_withdrawal:
            return get_database_version(original), tuple(original.iterdump())
        with closing(sqlite3.connect(":memory:")) as expected:
            original.backup(expected)
            updated = expected.execute(
                "UPDATE answer_bank SET approved_by_user=0 "
                "WHERE question_pattern=? AND is_legal=1 AND approved_by_user=1",
                (LEGAL_QUESTION,),
            )
            require(updated.rowcount == 1, "synthetic_approval_missing")
            return get_database_version(expected), tuple(expected.iterdump())


def verify_receipt(path: Path | None, upload_sha256: str) -> None:
    if path is None:
        raise CheckFailure("capture_receipt_missing")
    receipt = json.loads(path.read_bytes())
    require(
        receipt["event"] == "prevented_saved_form_capture"
        and receipt["mode"] == "auto"
        and receipt["local_capture_count"] == 1
        and receipt["upload_fingerprints"]["resume"]["sha256"] == upload_sha256,
        "capture_receipt_mismatch",
    )
    for name in ("outcome_snapshot_path", "outcome_screenshot_path", "answers_path"):
        require((path.parent / receipt[name]).is_file(), "capture_artifact_missing")


def run_case(
    case: str, root: Path, inputs: dict[str, Any], executable_path: str | None
) -> dict[str, Any]:
    row: dict[str, Any] = {"case": case, "status": "FAIL"}
    try:
        settings, bank, reader, environment = setup_workspace(root / case, inputs)
        expected_state = source_state(
            settings.database_path, expect_withdrawal=case == "withdraw_before_fill"
        )
        upload = inputs["upload"]["content"].encode("utf-8")
        fields = next(form["fields"] for form in inputs["forms"] if form["id"] == "FORM-GH-001")
        expected_values = {field["id"]: field["expected"] for field in fields}
        expected_values["resume"] = [
            {"filename": inputs["upload"]["filename"], "bytes": list(upload)}
        ]
        mode: Literal["assisted", "auto"] = "assisted" if case == "assisted" else "auto"
        calls = 0
        initial_values: dict[str, object] | None = None
        boundary_changed = False

        def current_state(
            job_id: int, form: FormSnapshot, requested_mode: Literal["assisted", "auto"]
        ) -> SavedApplicationState:
            nonlocal calls, initial_values, boundary_changed
            calls += 1
            if calls == 1:
                initial_values = deepcopy(observed.session.values())
            if case == "kill_before_capture" and calls == 4:
                environment["JHC_KILL_SWITCH"] = ""
                boundary_changed = True
            if case == "withdraw_before_fill" and calls == 2:
                boundary_changed = not bank.withdraw(LEGAL_QUESTION).approved_by_user
            return reader(job_id, form, requested_mode)

        with SavedApplicationExercise(
            root / case / "exercise", current_state, clock=lambda: NOW
        ) as exercise:
            with observe_browser(executable_path) as (observed, writes):
                outcome = exercise.run(observed.session, job_id=1, requested_mode=mode)
                count = captures(observed.session)
                row["captures"] = count
                observed_values = observed.session.values()
            check_events(observed, row)
            row["field_writes"] = writes.attempts
            require(
                writes.attempts == 0 if case == "withdraw_before_fill" else writes.attempts > 0,
                "unexpected_field_writes",
            )
            require(count == (1 if case == "auto_with_repeat" else 0), "unexpected_capture_count")
            require(
                observed_values
                == (initial_values if case == "withdraw_before_fill" else expected_values),
                "unexpected_field_values",
            )
            if case == "assisted":
                require(outcome.status == "assisted_filled", "assisted_failed")
            elif case == "auto_with_repeat":
                require(outcome.status == "submitted_local_capture", "local_capture_failed")
                verify_receipt(outcome.receipt_path, digest(upload))
                with observe_browser(executable_path) as (observed, repeat_writes):
                    repeated = exercise.run(observed.session, job_id=1, requested_mode="auto")
                    row["repeat_captures"] = captures(observed.session)
                    require(
                        repeated.status == "refused"
                        and repeated.reason == "review_required"
                        and row["repeat_captures"] == 0
                        and observed.session.values() == initial_values,
                        "repeat_not_refused",
                    )
                check_events(observed, row)
                row["repeat_field_writes"] = repeat_writes.attempts
                require(repeat_writes.attempts == 0, "unexpected_field_writes")
                with closing(
                    connect_database(
                        exercise.directory / "saved-form-exercise.sqlite3",
                        read_only=True,
                        must_exist=True,
                    )
                ) as ledger:
                    attempts = tuple(
                        tuple(attempt)
                        for attempt in ledger.execute(
                            "SELECT status, action_started FROM application_attempts"
                        )
                    )
                require(attempts == (("submitted", 1),), "isolated_ledger_mismatch")
            else:
                expected_reason = (
                    "kill_switch" if case == "kill_before_capture" else "stale_evidence"
                )
                require(
                    boundary_changed
                    and outcome.status == "refused"
                    and outcome.reason == expected_reason,
                    "boundary_not_enforced",
                )

        require(source_state(settings.database_path) == expected_state, "source_workspace_changed")
        row["status"] = "PASS"
    except CheckFailure as error:
        row["error"] = str(error)
    except Exception:
        row["error"] = "integration_failure"
    return row


def main(argv: Sequence[str] | None = None) -> int:
    """Run the fixed synthetic cases and emit a redacted JSON report."""
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--browser-executable", help="Installed Chromium-based browser binary.")
    arguments = parser.parse_args(argv)
    try:
        playwright_version = version("playwright")
    except PackageNotFoundError:
        playwright_version = None
    report: dict[str, Any] = {
        "contract_version": 1,
        "provenance": "synthetic_development_contract",
        "versions": {
            "jobcopilot": __version__,
            "python": python_version(),
            "playwright": playwright_version,
        },
        "reference_sha256": {"dataset": DATASET_SHA256, "form": FORM_SHA256},
        "source_sha256": {},
    }
    try:
        source = DATASET.read_bytes()
        require(digest(source) == DATASET_SHA256, "fixture_integrity_failed")
        require(digest(FORM.read_bytes()) == FORM_SHA256, "fixture_integrity_failed")
        initial_hashes = checkout_source_hashes()
        inputs = json.loads(source)
        with TemporaryDirectory(prefix="jhc-application-integration-") as temporary:
            results = [
                run_case(case, Path(temporary), inputs, arguments.browser_executable)
                for case in CASES
            ]
        final_hashes = checkout_source_hashes()
        require(
            all(final_hashes.get(path) == value for path, value in initial_hashes.items()),
            "source_checkout_mismatch",
        )
        report["source_sha256"] = final_hashes
    except CheckFailure as error:
        results = [{"case": case, "status": "FAIL", "error": str(error)} for case in CASES]
    except (OSError, ValueError):
        results = [{"case": case, "status": "FAIL", "error": "setup_failed"} for case in CASES]
    report["results"] = results
    print(json.dumps(report, indent=2, sort_keys=True))
    return int(any(row["status"] != "PASS" for row in results))


if __name__ == "__main__":
    raise SystemExit(main())
