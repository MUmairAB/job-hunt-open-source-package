"""Check that commands print tables for people and JSON for scripts."""

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from jobcopilot import terminal
from jobcopilot.cli import app
from jobcopilot.demo import build_demo


@pytest.fixture
def config(tmp_path: Path) -> str:
    return str(build_demo(tmp_path / "demo").config)


COMMANDS = [
    ["match", "--limit", "3"],
    ["gaps"],
    ["referrals", "find", "19"],
    ["track", "list"],
]


@pytest.mark.parametrize("command", COMMANDS)
def test_pipes_and_scripts_get_json(config: str, command: list[str]) -> None:
    result = CliRunner().invoke(app, [*command, "--config", config])
    assert result.exit_code == 0, result.output
    json.loads(result.output)


@pytest.mark.parametrize("command", COMMANDS)
def test_json_flag_wins_in_a_terminal(
    config: str, command: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(terminal, "stdout_is_terminal", lambda: True)
    result = CliRunner().invoke(app, [*command, "--json", "--config", config])
    assert result.exit_code == 0, result.output
    json.loads(result.output)


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        (["match", "--limit", "3"], ["Ranked 30 open jobs", "Copperwren", "100%", "location"]),
        (["gaps"], ["Skill gaps across", "Statistics", "learn"]),
        (["referrals", "find", "19"], ["People you know at Copperwren AI", "Nadia Benali"]),
        (["track", "list"], ["tracked applications", "Kestrel", "rejection"]),
    ],
)
def test_a_terminal_gets_readable_tables(
    config: str, command: list[str], expected: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(terminal, "stdout_is_terminal", lambda: True)
    result = CliRunner().invoke(app, [*command, "--config", config])
    assert result.exit_code == 0, result.output
    assert not result.output.lstrip().startswith(("{", "["))
    for text in expected:
        assert text in result.output


def test_empty_results_say_what_to_do() -> None:
    from rich.console import Console

    console = Console(record=True, width=100)
    terminal.render_applications(console, [])
    terminal.render_referrers(console, {"company": "Example", "job_id": 1, "referrers": []})
    terminal.render_gaps(console, {"basis": "top 1 matches", "notes": [], "gaps": []})
    text = console.export_text()
    assert "jhc track import" in text
    assert "none found" in text
    assert "No gaps" in text
