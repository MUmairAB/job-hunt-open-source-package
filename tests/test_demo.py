"""Check that the demo workspace builds offline from the bundled synthetic data."""

import json
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from jobcopilot import demo
from jobcopilot.cli import app
from jobcopilot.config import load_settings
from jobcopilot.db import connect_database
from jobcopilot.demo import DemoError, build_demo, demo_data
from jobcopilot.evaluation.distillation import parse_generation
from jobcopilot.workspace import Workspace


def test_demo_labels_quote_their_postings() -> None:
    document = json.loads((demo_data() / "jobs.json").read_text(encoding="utf-8"))
    assert document["provenance"] == "synthetic" and len(document["jobs"]) == 30
    for job in document["jobs"]:
        rejected: list[str] = []
        parse_generation(job["text"], json.dumps(job["labels"]), rejected)
        assert rejected == [], job["key"]
        assert "fictional employer" in job["text"] and ".example/" in job["url"]


def test_demo_builds_a_workspace_the_commands_can_use(tmp_path: Path) -> None:
    summary = build_demo(tmp_path / "demo")
    assert (summary.jobs, summary.evidence, summary.connections) == (30, 35, 56)
    assert summary.emails > 0 and summary.applications > 0
    config = str(summary.config)
    runner = CliRunner()
    for command in (
        ["match", "--config", config, "--limit", "5"],
        ["gaps", "--config", config],
        ["track", "list", "--config", config],
        ["digest", "--config", config],
    ):
        result = runner.invoke(app, command)
        assert result.exit_code == 0, (command, result.output)
    referrals = runner.invoke(
        app, ["referrals", "find", str(summary.example_job), "--config", config]
    )
    assert referrals.exit_code == 0 and "Nadia Benali" in referrals.output
    workspace = Workspace(load_settings(summary.config))
    assert len(workspace.jobs("", 50)) == 30 and len(workspace.evidence()) == 35
    assert workspace.job(summary.example_job)["match"] is not None
    # The search box looks in titles, employers and required skills.
    assert {item["company"] for item in workspace.jobs("copperwren", 50)} == {"Copperwren AI"}
    by_skill = workspace.jobs("kubernetes", 50)
    assert by_skill and not any("kubernetes" in item["title"].casefold() for item in by_skill)
    assert workspace.jobs("no such role or skill", 50) == []
    job = workspace.job(19)
    assert job["posting"]["requirements"] and job["posting"]["extracted"] is True
    assert {item["level"] for item in job["posting"]["requirements"]} <= {"must", "nice"}
    assert "Nadia Benali" in [person["name"] for person in job["referrers"]]
    # Filters narrow the ranked list; the summary counts every open job.
    from jobcopilot.workspace_filters import JobFilters

    passing = workspace.jobs("", 100, JobFilters(passes=True))
    assert passing and all(item["match"]["passed_filters"] for item in passing)
    remote = workspace.jobs("", 100, JobFilters(work_type="remote"))
    assert remote and {item["work_type"] for item in remote} == {"remote"}
    assert [
        item["id"] for item in workspace.jobs("", 100, JobFilters(employer="copperwren ai"))
    ] == [19]
    strong = workspace.jobs("", 100, JobFilters(min_fit=95))
    assert strong and all(item["match"]["score"] >= 0.945 for item in strong)
    facets = workspace.job_facets("", JobFilters(passes=True))
    assert facets["total"] == 30 and facets["matching"] == len(passing)
    # Each menu's counts follow the other choices, and every employer stays listed.
    assert sum(facets["work_types"].values()) == len(passing)
    assert len(facets["employers"]) == len({item["company"] for item in workspace.jobs("", 100)})
    chosen = JobFilters(passes=True, work_type="remote")
    remote_passing = workspace.job_facets("", chosen)
    assert remote_passing["work_types"]["remote"] == remote_passing["matching"]
    assert sum(item["count"] for item in remote_passing["employers"]) == remote_passing["matching"]
    # People see where each piece of evidence comes from, not only its ID.
    assert all(" · " in item["label"] for item in workspace.evidence())
    assert job["evidence"] and all(" · " in item["label"] for item in job["evidence"].values())
    view = workspace.digest_view()
    assert view["gaps"]["basis"] == "top_matches" and view["gaps"]["items"]
    assert any(item["name"] == "Nadia Benali" for item in view["referrals"])
    assert len(view["roles"]) == 10
    digest = workspace.digest()
    assert "Copperwren AI" in digest
    # With no jobs labelled interested, gaps come from the top matches, as in `jhc gaps`.
    gaps = digest.split("## Skill gaps across your top matches\n", 1)[1].split("\n\n", 1)[0]
    assert gaps.startswith("- ") and "jobs;" in gaps
    assert workspace.tracker()["applications"]


def test_demo_refuses_a_directory_with_files(tmp_path: Path) -> None:
    keep = tmp_path / "notes.txt"
    keep.write_text("keep", encoding="utf-8", newline="\n")
    with pytest.raises(FileExistsError):
        build_demo(tmp_path)
    assert [path.name for path in tmp_path.iterdir()] == ["notes.txt"]


@pytest.mark.parametrize("exists", [False, True])
def test_failed_demo_leaves_no_partial_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exists: bool
) -> None:
    def fail(*args: object) -> None:
        raise DemoError("broken demo data")

    monkeypatch.setattr(demo, "_import_candidate", fail)
    target = tmp_path / "demo"
    if exists:
        target.mkdir()
    with pytest.raises(DemoError):
        build_demo(target)
    assert target.exists() == exists and not (exists and any(target.iterdir()))


def test_demo_command_prints_next_steps_and_refuses_reuse(tmp_path: Path) -> None:
    runner = CliRunner()
    target = tmp_path / "demo"
    first = runner.invoke(app, ["demo", str(target)])
    assert first.exit_code == 0, first.output
    assert "synthetic data only" in first.output
    assert f"jhc match --config {target.as_posix()}/config.toml" in first.output
    second = runner.invoke(app, ["demo", str(target)])
    assert second.exit_code == 2 and "new or empty directory" in second.output


def test_ranking_is_reused_until_storage_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from jobcopilot import workspace as workspace_module
    from jobcopilot.config import load_settings
    from jobcopilot.workspace import Workspace
    from jobcopilot.workspace_filters import JobFilters

    summary = build_demo(tmp_path / "demo")
    calls: list[int] = []
    real_rank = workspace_module.rank_jobs

    def counted(*arguments: Any, **keywords: Any) -> Any:
        calls.append(1)
        return real_rank(*arguments, **keywords)

    monkeypatch.setattr(workspace_module, "rank_jobs", counted)
    workspace = Workspace(load_settings(summary.config))
    first = workspace.jobs("", 100)
    workspace.job_facets("", JobFilters(passes=True))
    workspace.jobs("", 100, JobFilters(work_type="remote"))
    assert len(calls) == 1
    with closing(connect_database(summary.config.parent / "jobcopilot.sqlite3")) as connection:
        connection.execute("UPDATE jobs SET status = 'closed' WHERE id = 2")
        connection.commit()
    after = workspace.jobs("", 100)
    assert len(calls) == 2
    assert 2 in {item["id"] for item in first} and 2 not in {item["id"] for item in after}
