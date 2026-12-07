"""Exercise the synthetic application runner without launching a browser."""

import json
import runpy
import tempfile
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_apply_browser import FakePage

from jobcopilot.apply import state
from jobcopilot.apply.browser import SavedFixtureSession
from jobcopilot.db import connect_database
from jobcopilot.db import database as database_module

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "check_saved_application_integration.py"
CASE_IDS = ("assisted", "auto_with_repeat", "kill_before_capture", "withdraw_before_fill")
FORM_SHA256 = "c6c2d5b602322a68b2fa5f400bd93c8f4b4d9357c03de3891b1e0c06332213b1"


class ObservedPage(FakePage):
    def evaluate(self, expression):
        if expression == "() => window.__jhcLocalCapture.count":
            return self.captures
        return super().evaluate(expression)


@pytest.fixture
def runner(monkeypatch, tmp_path):
    temporary_root = tmp_path / "runner-tmp"
    temporary_root.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temporary_root))
    module = runpy.run_path(str(SCRIPT))
    return module["main"], module["main"].__globals__, temporary_root


def install_browser(runner, monkeypatch, *, fail_first=False, request_first=False):
    _, namespace, _ = runner
    calls = []
    pages = []

    def open_browser(path, url, digest, *, executable_path):
        calls.append((path, url, digest, executable_path))
        assert path == ROOT / "tests" / "fixtures" / "forms" / "greenhouse.html"
        assert digest == FORM_SHA256
        assert url.startswith("https://boards.greenhouse.io/")
        if fail_first and len(calls) == 1:
            raise RuntimeError("SYNTHETIC_SECRET /mock/private/config.toml")
        page = ObservedPage()
        pages.append(page)
        return SimpleNamespace(
            session=SavedFixtureSession(path, url, digest, page, visible=True),
            events=SimpleNamespace(
                page_requests=int(request_first and len(calls) == 1),
                navigations=0,
                page_errors=0,
            ),
            version="Test Browser 1.0",
        )

    monkeypatch.setitem(namespace, "open_browser", open_browser)
    return calls, pages


def read_report(capsys):
    output = capsys.readouterr()
    assert output.err == ""
    report = json.loads(output.out)
    assert report["contract_version"] == 1
    assert tuple(row["case"] for row in report["results"]) == CASE_IDS
    for private_value in (
        "SYNTHETIC_SECRET",
        "/mock/private/config.toml",
        str(ROOT),
        "avery.synthetic@example.invalid",
        "Built a synthetic Python task tracker.",
        "Will you require employer sponsorship",
    ):
        assert private_value not in output.out
    return report["results"]


def test_real_controller_runs_four_contracts_with_synthetic_browser(
    runner, monkeypatch, capsys, tmp_path
):
    main, _, temporary_root = runner
    calls, pages = install_browser(runner, monkeypatch)
    owner_workspace = tmp_path / "synthetic-owner-cwd"
    owner_workspace.mkdir()
    data = owner_workspace / "data"
    data.mkdir()
    config = data / "config.toml"
    config.write_text("SYNTHETIC_SECRET", encoding="utf-8", newline="\n")
    monkeypatch.chdir(owner_workspace)
    monkeypatch.setenv("JHC_KILL_SWITCH", "from an unrelated synthetic workspace")

    def forbid_owner_config(*args, **kwargs):
        pytest.fail("Synthetic integration must not load owner configuration")

    monkeypatch.setattr("jobcopilot.config.load_settings", forbid_owner_config)
    assert main(["--browser-executable", "fixture-browser"]) == 0
    results = read_report(capsys)
    assert [row["status"] for row in results] == ["PASS"] * 4
    assert [row["captures"] for row in results] == [0, 1, 0, 0]
    assert len(calls) == 5
    assert all(call[-1] == "fixture-browser" for call in calls)
    for page in pages[:2]:
        assert page.fields["contact"] == ["Email"]
        assert page.fields["resume"][0]["bytes"]
    assert [page.captures for page in pages] == [0, 1, 0, 0, 0]
    for page in (pages[2], pages[4]):
        assert {"fill", "check", "upload"}.isdisjoint(page.operations)
    assert all(page.operations.count("close") == 1 for page in pages)
    assert not list(temporary_root.iterdir())
    assert list(data.iterdir()) == [config]
    assert config.read_text(encoding="utf-8") == "SYNTHETIC_SECRET"


@pytest.mark.parametrize("failed_start", [True, False])
def test_case_failure_retains_all_outcomes_and_cleans_up(runner, monkeypatch, capsys, failed_start):
    main, _, temporary_root = runner
    _, pages = install_browser(
        runner, monkeypatch, fail_first=failed_start, request_first=not failed_start
    )
    assert main([]) != 0
    results = read_report(capsys)
    assert [row["status"] for row in results] == ["FAIL", "PASS", "PASS", "PASS"]
    assert all(page.operations.count("close") == 1 for page in pages)
    assert not list(temporary_root.iterdir())


def test_missing_browser_reports_all_four_fixed_failures(runner, monkeypatch, capsys):
    main, namespace, temporary_root = runner

    def missing_browser(*args, **kwargs):
        raise ModuleNotFoundError("SYNTHETIC_SECRET /mock/private/config.toml")

    monkeypatch.setitem(namespace, "open_browser", missing_browser)
    assert main([]) != 0
    results = read_report(capsys)
    assert {(row["status"], row["error"]) for row in results} == {("FAIL", "browser_unavailable")}
    assert not list(temporary_root.iterdir())


def test_unrelated_workspace_write_fails_the_case(runner, monkeypatch, capsys):
    main, namespace, temporary_root = runner
    calls, _ = install_browser(runner, monkeypatch)
    open_browser = namespace["open_browser"]

    def mutate_first_workspace(*args, **kwargs):
        if not calls:
            (database,) = temporary_root.rglob("jobcopilot.sqlite3")
            with closing(connect_database(database)) as connection, connection:
                connection.execute("CREATE TABLE unexpected_runner_write(id INTEGER)")
        return open_browser(*args, **kwargs)

    monkeypatch.setitem(namespace, "open_browser", mutate_first_workspace)
    assert main([]) != 0
    assert [row["status"] for row in read_report(capsys)] == ["FAIL", "PASS", "PASS", "PASS"]
    assert not list(temporary_root.iterdir())


def test_modified_fixture_reports_four_failures_before_browser_start(runner, monkeypatch, capsys):
    main, namespace, _ = runner
    read_bytes = Path.read_bytes

    def replace_dataset(path):
        if path == ROOT / "eval" / "datasets" / "apply.json":
            return read_bytes(path) + b" "
        return read_bytes(path)

    def forbid_browser(*args, **kwargs):
        pytest.fail("Modified fixture must fail before browser activity")

    monkeypatch.setattr(Path, "read_bytes", replace_dataset)
    monkeypatch.setitem(namespace, "open_browser", forbid_browser)
    assert main([]) != 0
    results = read_report(capsys)
    assert all(row["status"] == "FAIL" for row in results)


@pytest.mark.parametrize("mismatch", ["import", "migrations"])
def test_mismatched_checkout_fails_all_cases_before_browser(runner, monkeypatch, capsys, mismatch):
    main, namespace, temporary_root = runner

    def forbid_browser(*args, **kwargs):
        pytest.fail("Mismatched checkout must fail before browser activity")

    separate_tree = Path("/mock/private/config.toml")
    if mismatch == "import":
        monkeypatch.setattr(state, "__file__", str(separate_tree))
    else:
        monkeypatch.setattr(database_module, "MIGRATIONS_DIRECTORY", separate_tree)
    monkeypatch.setitem(namespace, "open_browser", forbid_browser)
    assert main([]) != 0
    assert {(row["status"], row["error"]) for row in read_report(capsys)} == {
        ("FAIL", "source_checkout_mismatch")
    }
    assert not list(temporary_root.iterdir())


@pytest.mark.parametrize(
    ("browser_number", "failed_case"), [(3, "auto_with_repeat"), (5, "withdraw_before_fill")]
)
def test_refusal_rejects_transient_field_writes(
    runner, monkeypatch, capsys, browser_number, failed_case
):
    main, _, temporary_root = runner
    _, pages = install_browser(runner, monkeypatch)
    original_values = SavedFixtureSession.values
    touched = False

    def write_before_values(session):
        nonlocal touched
        if len(pages) == browser_number and not touched:
            touched = True
            session.page.fill("first_name", "Transient synthetic value")
            session.page.fill("first_name", "")
        return original_values(session)

    monkeypatch.setattr(SavedFixtureSession, "values", write_before_values)
    assert main([]) != 0
    assert touched and pages[browser_number - 1].fields["first_name"] == ""
    results = read_report(capsys)
    assert [row["case"] for row in results if row["status"] == "FAIL"] == [failed_case]
    assert next(row["error"] for row in results if row["case"] == failed_case) == (
        "unexpected_field_writes"
    )
    assert all(page.operations.count("close") == 1 for page in pages)
    assert not list(temporary_root.iterdir())


@pytest.mark.parametrize(
    "option", ["--config", "--job-id", "--url", "--form", "--upload", "--profile"]
)
def test_no_owner_inputs_are_accepted(runner, monkeypatch, option):
    main, namespace, _ = runner

    def forbid_browser(*args, **kwargs):
        pytest.fail("Invalid arguments must fail before browser activity")

    monkeypatch.setitem(namespace, "open_browser", forbid_browser)
    with pytest.raises(SystemExit) as error:
        main([option, "synthetic-argument"])
    assert error.value.code == 2
