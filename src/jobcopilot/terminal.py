"""Print command results as readable tables when a person is watching a terminal.

Scripts, pipes and tests keep getting JSON: the tables are used only when
standard output is an interactive terminal and `--json` was not given.
"""

import json
import sys
from collections.abc import Callable, Mapping, Sequence
from typing import Any

import typer
from rich import box
from rich.console import Console
from rich.table import Table
from rich.text import Text

OUTCOME_STYLE = {"pass": "bold blue", "fail": "bold red", "unclear": "yellow"}
STATUS_STYLE = {
    "applied": "blue",
    "received": "blue",
    "assessment": "magenta",
    "interview": "bold magenta",
    "offer": "bold cyan",
    "rejection": "red",
    "withdrawn": "dim",
}


def stdout_is_terminal() -> bool:
    """Return whether standard output is an interactive terminal."""
    return sys.stdout.isatty()


def emit(data: Any, render: Callable[[Console, Any], None], force_json: bool) -> None:
    """Print JSON for scripts, or a readable rendering for a person at a terminal."""
    if force_json or not stdout_is_terminal():
        typer.echo(json.dumps(data, indent=2))
        return
    render(Console(highlight=False), data)


def _table(title: str | None = None) -> Table:
    return Table(title=title, title_justify="left", box=box.SIMPLE_HEAD, header_style="bold")


def _percent(score: float) -> str:
    return f"{round(score * 100)}%"


def _skills(items: Sequence[Mapping[str, Any]], limit: int = 4) -> str:
    names = [str(item["skill"]) for item in items]
    shown = ", ".join(names[:limit])
    return f"{shown} +{len(names) - limit}" if len(names) > limit else shown or "none"


def _filters(filters: Sequence[Mapping[str, Any]]) -> Text:
    text = Text()
    for index, item in enumerate(filters):
        if index:
            text.append(" ")
        outcome = str(item["outcome"])
        mark = {"pass": "✓", "fail": "✗"}.get(outcome, "?")
        text.append(f"{mark} {item['name']}", style=OUTCOME_STYLE.get(outcome, ""))
    return text


def render_matches(console: Console, output: Mapping[str, Any]) -> None:
    """Show ranked jobs with fit, filters and the skills behind the score."""
    table = _table(f"Ranked {output['jobs_ranked']} open jobs")
    for column, justify in (
        ("#", "right"),
        ("Job", "right"),
        ("Role", "left"),
        ("Employer", "left"),
        ("Fit", "right"),
        ("Filters", "left"),
        ("Matched", "left"),
        ("Missing", "left"),
    ):
        table.add_column(column, justify=justify)  # type: ignore[arg-type]
    for result in output["results"]:
        fit = Text(_percent(result["score"]), style="bold" if result["passed_filters"] else "dim")
        table.add_row(
            str(result["rank"]),
            str(result["job_id"]),
            Text(f"{result['title']}\n{result['location'] or ''}".rstrip()),
            str(result["company"]),
            fit,
            _filters(result["filters"]),
            Text(_skills(result["matched"]), style="blue"),
            Text(_skills(result["missing"]), style="yellow" if result["missing"] else "dim"),
        )
    console.print(table)
    for note in output["notes"]:
        console.print(f"Note: {note}", style="dim")
    console.print(
        "Evidence IDs for each matched skill: add --json, or open the job in `jhc serve`.",
        style="dim",
    )


def render_gaps(console: Console, output: Mapping[str, Any]) -> None:
    """Show skills the chosen jobs ask for, with a suggested next step."""
    table = _table(f"Skill gaps across {output['basis']}")
    table.add_column("Skill")
    table.add_column("Jobs", justify="right")
    table.add_column("Suggested action")
    for gap in output["gaps"]:
        table.add_row(str(gap["skill"]), str(gap["jobs"]), Text(str(gap["action"]), style="cyan"))
    console.print(table)
    if not output["gaps"]:
        console.print("No gaps: your evidence covers every skill these jobs ask for.")
    for note in output["notes"]:
        console.print(f"Note: {note}", style="dim")


def render_referrers(console: Console, output: Mapping[str, Any]) -> None:
    """Show the connections who work at a job's employer."""
    title = f"People you know at {output['company']} (job {output['job_id']})"
    if not output["referrers"]:
        console.print(f"{title}: none found.")
        return
    table = _table(title)
    table.add_column("Name")
    table.add_column("Position")
    table.add_column("Employer match")
    table.add_column("Why")
    for person in output["referrers"]:
        confidence = str(person["confidence"])
        table.add_row(
            Text(str(person["name"]), style="bold"),
            str(person["position"] or ""),
            Text(confidence, style="yellow" if confidence == "possible" else "blue"),
            str(person["reason"]),
        )
    console.print(table)


def render_applications(console: Console, applications: Sequence[Mapping[str, Any]]) -> None:
    """Show tracked applications with their current status."""
    if not applications:
        console.print("No applications yet; import a mailbox export with `jhc track import`.")
        return
    table = _table(f"{len(applications)} tracked applications")
    for column in ("ID", "Employer", "Role", "Status", "Applied", "Last activity", "Events"):
        table.add_column(column, justify="right" if column in {"ID", "Events"} else "left")
    for item in applications:
        status = str(item["status"])
        table.add_row(
            str(item["id"]),
            str(item["company"] or ""),
            str(item["title"] or ""),
            Text(status, style=STATUS_STYLE.get(status, "")),
            str(item["applied_at"] or "")[:10],
            str(item["last_event_at"] or "")[:10],
            str(item["events"]),
        )
    console.print(table)
