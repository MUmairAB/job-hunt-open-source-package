"""Check evidence importers, the evidence store and skill detection with synthetic data."""

import base64
import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from jobcopilot.cli import app
from jobcopilot.db import connect_database, database, migrate_database
from jobcopilot.evaluation.persona_evidence import PERSONA_ROOT, run_persona_evidence
from jobcopilot.profile.cv import parse_cv, read_cv
from jobcopilot.profile.evidence import (
    EvidenceDraft,
    EvidenceError,
    content_ref,
    list_evidence,
    set_evidence_status,
    store_evidence,
)
from jobcopilot.profile.github import (
    GitHubRepository,
    fetch_github,
    read_github_fixtures,
    readme_summary,
    repository_drafts,
)
from jobcopilot.profile.linkedin_export import read_linkedin_export, store_connections
from jobcopilot.profile.notes import parse_note
from jobcopilot.profile.portfolio import (
    fetch_portfolio_page,
    parse_portfolio,
    portfolio_host,
    read_portfolio_file,
)
from jobcopilot.profile.skill_scan import build_patterns, detect_skills
from jobcopilot.sources.transport import SourceResponse, SourceTransportError


@pytest.fixture
def connection(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    with closing(connect_database(tmp_path / "profile.sqlite3")) as opened:
        migrate_database(opened)
        yield opened


def test_persona_evidence_matches_its_fixed_reference() -> None:
    report = run_persona_evidence()
    assert report["status"] == "PASS"
    assert report["matched_items"] == report["reference_items"] == 35
    assert report["imported"]["connections"] == 50


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Built React dashboards", {"React"}),
        ("Learned to react to feedback quickly", set()),
        ("Designed REST APIs for scoring", {"REST"}),
        ("Handled the rest of the backlog", set()),
        ("Led ML projects", {"Machine learning"}),
        ("Measured 5 ml samples", set()),
        ("Updated my CV with recent work", set()),
        ("Ran R&D reviews", set()),
        ("Analysed survey data in R and Python", {"Python", "R"}),
        ("Optimised C++ inference code", {"C++"}),
        ("Wrote a Dockerfile for the service", set()),
        ("Published code on GitHub", set()),
        ("Fine-tuned LLMs and an LLM router", {"Large language models"}),
        ("Explored Golang services", {"Go"}),
        ("Spark of an idea", {"Spark"}),
        ("spark of an idea", set()),
    ],
)
def test_skill_scan_casing_rules(
    connection: sqlite3.Connection, text: str, expected: set[str]
) -> None:
    assert detect_skills(text, build_patterns(connection)) == expected


def test_owner_approved_skills_are_detected(connection: sqlite3.Connection) -> None:
    connection.execute(
        "INSERT INTO skills (canonical_name, review_status) VALUES ('Feature stores', 'approved')"
    )
    connection.execute(
        "INSERT INTO skills (canonical_name, review_status) VALUES ('Vibe coding', 'pending')"
    )
    found = detect_skills("Built feature stores and vibe coding demos", build_patterns(connection))
    assert found == {"Feature stores"}


def test_cv_parser_reads_section_entries_with_heading_context() -> None:
    text = """# Synthetic Name

Intro paragraph that is not evidence.
- Not under a section either.

## Experience
### Engineer, Synthetic Co
- Built PyTorch models
  that served traffic.
* Wrote SQL

## Skills
1. Python
- Built PyTorch models
  that served traffic.
"""
    drafts = parse_cv(text)
    assert [(draft.context, draft.text) for draft in drafts] == [
        ("Experience > Engineer, Synthetic Co", "Built PyTorch models that served traffic."),
        ("Experience > Engineer, Synthetic Co", "Wrote SQL"),
        ("Skills", "Python"),
        ("Skills", "Built PyTorch models that served traffic."),
    ]
    assert len({draft.source_ref for draft in drafts}) == 4


@pytest.mark.parametrize(
    "name,content", [("cv.pdf", b"%PDF"), ("cv.md", b"\xff\xfe\x00"), ("cv.md", b"x" * 1_000_001)]
)
def test_unsupported_or_malformed_cv_files_are_refused(
    tmp_path: Path, name: str, content: bytes
) -> None:
    path = tmp_path / name
    path.write_bytes(content)
    with pytest.raises(EvidenceError):
        read_cv(path)


def test_notes_use_entries_or_paragraphs() -> None:
    listed = parse_note("a.md", "# Launch\n\n- First fact here\n- Second fact here\n")
    assert [(draft.context, draft.text) for draft in listed] == [
        ("Launch", "First fact here"),
        ("Launch", "Second fact here"),
    ]
    prose = parse_note("plain.md", "A paragraph with enough words to count.\n\nshort\n")
    assert [(draft.context, draft.text) for draft in prose] == [
        ("plain", "A paragraph with enough words to count.")
    ]


def write_csv(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8", newline="\n")


def test_linkedin_files_are_classified_by_headers(tmp_path: Path) -> None:
    write_csv(
        tmp_path / "Contacts export.csv",
        'Notes:\n"preamble"\n\n'
        "First Name,Last Name,URL,Email Address,Company,Position,Connected On\n"
        "Sam,Example,,,Cohere Inc.,Recruiter,01 Jan 2025\n,,,,,,\n",
    )
    write_csv(tmp_path / "Languages.csv", "Name,Proficiency\nFrench,Professional\n")
    write_csv(tmp_path / "My Skills.csv", "Name\nPython\n")
    write_csv(
        tmp_path / "Jobs.csv",
        "Company Name,Title,Description,Location,Started On,Finished On\n"
        "Synthetic Co,Engineer,,Toronto,Jan 2024,\n",
    )
    export = read_linkedin_export(tmp_path)
    assert sorted(export.files_used) == ["Contacts export.csv", "Jobs.csv", "My Skills.csv"]
    assert export.files_ignored == ["Languages.csv"]
    assert [(item.name, item.company_raw) for item in export.connections] == [
        ("Sam Example", "Cohere Inc.")
    ]
    texts = {draft.text for draft in export.drafts}
    assert texts == {"Engineer at Synthetic Co", "Lists Python as a skill on LinkedIn."}
    position = next(draft for draft in export.drafts if draft.context == "LinkedIn position")
    assert position.date == "Jan 2024 to present"


def test_position_identity_survives_description_edits(
    tmp_path: Path, connection: sqlite3.Connection
) -> None:
    path = tmp_path / "Positions.csv"
    header = "Company Name,Title,Description,Location,Started On,Finished On\n"
    write_csv(path, header + "Synthetic Co,Engineer,Built SQL reports,,Jan 2024,\n")
    store_evidence(connection, "linkedin", read_linkedin_export(tmp_path).drafts, "t1")
    first = list_evidence(connection)
    set_evidence_status(connection, [first[0].id], "confirmed")
    write_csv(path, header + "Synthetic Co,Engineer,Built PyTorch models,,Jan 2024,\n")
    summary = store_evidence(connection, "linkedin", read_linkedin_export(tmp_path).drafts, "t2")
    second = list_evidence(connection)
    assert summary.updated == 1 and second[0].id == first[0].id
    assert second[0].review_status == "pending" and second[0].skills == ("PyTorch",)


def draft(text: str, reference: str | None = None) -> EvidenceDraft:
    return EvidenceDraft("note", reference or content_ref("note:x", text), text)


def test_evidence_ids_stay_stable_and_missing_items_are_withdrawn(
    connection: sqlite3.Connection,
) -> None:
    store_evidence(connection, "note", [draft("Wrote Python tools"), draft("Used Docker")], "t1")
    assert [item.id for item in list_evidence(connection)] == ["EV-001", "EV-002"]
    summary = store_evidence(connection, "note", [draft("Used Docker")], "t2")
    assert (summary.unchanged, summary.withdrawn) == (1, 1)
    withdrawn = list_evidence(connection, status="withdrawn")
    assert [item.text for item in withdrawn] == ["Wrote Python tools"]
    with pytest.raises(EvidenceError, match="no longer"):
        set_evidence_status(connection, ["EV-001"], "confirmed")
    revived = store_evidence(
        connection, "note", [draft("Wrote Python tools"), draft("Used Docker")], "t3"
    )
    assert revived.updated == 1
    assert list_evidence(connection, status="pending")[0].id == "EV-001"
    store_evidence(connection, "cv", [EvidenceDraft("cv", "cv:new", "Built SQL views")], "t4")
    assert list_evidence(connection, source="cv")[0].id == "EV-003"


def test_evidence_review_actions_and_validation(connection: sqlite3.Connection) -> None:
    store_evidence(connection, "note", [draft("Wrote Python tools")], "t1")
    assert set_evidence_status(connection, ["EV-001"], "confirmed")[0].review_status == "confirmed"
    assert set_evidence_status(connection, ["EV-001"], "rejected")[0].review_status == "rejected"
    with pytest.raises(EvidenceError, match="Unknown"):
        set_evidence_status(connection, ["EV-001", "EV-404"], "confirmed")
    assert list_evidence(connection)[0].review_status == "rejected"
    with pytest.raises(EvidenceError, match="share"):
        store_evidence(connection, "note", [draft("a", "r"), draft("b", "r")], "t2")
    with pytest.raises(EvidenceError, match="imported source"):
        store_evidence(connection, "cv", [draft("a")], "t2")
    with pytest.raises(EvidenceError):
        EvidenceDraft("note", "r", "  not normalized ")


def repository(**changes: Any) -> GitHubRepository:
    values: dict[str, Any] = dict(
        full_name="synthetic/demo",
        html_url="https://github.example.invalid/synthetic/demo",
        description="Demo service with FastAPI",
        topics=("api",),
        languages=("Python",),
        fork=False,
        archived=False,
        pushed_at="2025-01-02T00:00:00Z",
        readme=None,
    )
    return GitHubRepository(**(values | changes))


def test_readme_summary_takes_the_first_prose_paragraph() -> None:
    readme = (
        "# Title\n\n![badge](x)\n\n```\ncode here\n```\n\n"
        "Uses [PyTorch](https://x) and `SQL` daily.\nSecond line.\n\nLater paragraph.\n"
    )
    assert readme_summary(readme) == "Uses PyTorch and SQL daily. Second line."
    assert readme_summary("# Only a heading\n") is None
    assert readme_summary("word " * 300).endswith("…")


def test_repository_drafts_skip_forks_and_empty_repositories() -> None:
    drafts = repository_drafts(
        [
            repository(),
            repository(full_name="synthetic/fork", fork=True),
            repository(full_name="synthetic/empty", description=None, readme=None),
            repository(
                full_name="synthetic/old", archived=True, readme="Archived notes about Docker."
            ),
        ]
    )
    assert [item.source_ref for item in drafts] == ["github:synthetic/demo", "github:synthetic/old"]
    assert drafts[0].text == "demo: Demo service with FastAPI. Languages: Python. Topics: api."
    assert drafts[1].context == "GitHub repository (archived)"


class FakeGitHub:
    def __init__(self, responses: dict[str, tuple[int, bytes]]) -> None:
        self.responses = responses
        self.requested: list[str] = []

    def get(self, url: str, allowed_statuses: frozenset[int] = frozenset()) -> SourceResponse:
        self.requested.append(url)
        if url not in self.responses:
            raise SourceTransportError("Source returned an unsuccessful status")
        status, body = self.responses[url]
        if status != 200 and status not in allowed_statuses:
            raise SourceTransportError("Source returned an unsuccessful status")
        return SourceResponse(body=body, final_url=url, status=status)


def test_fetch_github_reads_repositories_languages_and_readmes() -> None:
    api = "https://api.github.com"
    listing = [
        {
            "full_name": "synthetic/a",
            "html_url": "https://github.example.invalid/synthetic/a",
            "description": "A",
            "fork": False,
            "pushed_at": "2025-02-01T00:00:00Z",
            "topics": [],
        },
        {
            "full_name": "synthetic/b",
            "html_url": "https://github.example.invalid/synthetic/b",
            "description": "B",
            "fork": False,
            "pushed_at": "2025-03-01T00:00:00Z",
            "topics": [],
        },
        {"full_name": "synthetic/f", "html_url": "x", "fork": True},
    ]
    encoded = base64.b64encode(b"Readme about Docker.").decode()
    fake = FakeGitHub(
        {
            f"{api}/users/synthetic/repos?type=owner&sort=pushed&per_page=100": (
                200,
                json.dumps(listing).encode(),
            ),
            f"{api}/repos/synthetic/b/languages": (200, b'{"Python": 10, "Shell": 20}'),
            f"{api}/repos/synthetic/b/readme": (
                200,
                json.dumps({"encoding": "base64", "content": encoded}).encode(),
            ),
            f"{api}/repos/synthetic/a/languages": (200, b"{}"),
            f"{api}/repos/synthetic/a/readme": (404, b'{"message": "Not Found"}'),
        }
    )
    repositories = fetch_github("synthetic", fake)
    assert [item.full_name for item in repositories] == ["synthetic/b", "synthetic/a"]
    assert repositories[0].languages == ("Shell", "Python")
    assert repositories[0].readme == "Readme about Docker."
    assert repositories[1].readme is None
    assert not any("/repos/synthetic/f/" in url for url in fake.requested)


@pytest.mark.parametrize("username", ["", "-bad", "a" * 40, "a/b", "a b"])
def test_invalid_github_usernames_are_refused_before_requests(username: str) -> None:
    fake = FakeGitHub({})
    with pytest.raises(EvidenceError):
        fetch_github(username, fake)
    assert fake.requested == []


def test_github_failures_stop_the_import() -> None:
    with pytest.raises(SourceTransportError):
        fetch_github("synthetic", FakeGitHub({}))
    api = "https://api.github.com"
    malformed = FakeGitHub(
        {
            f"{api}/users/synthetic/repos?type=owner&sort=pushed&per_page=100": (
                200,
                b'{"not": "a list"}',
            )
        }
    )
    with pytest.raises(EvidenceError):
        fetch_github("synthetic", malformed)


PAGE = (
    "<html><head><script>var tracking = 'not evidence at all, long enough to count';"
    "</script></head>\n<body><nav><p>Navigation paragraph long enough to be counted if it "
    "were included.</p></nav>\n<p>Outside main paragraph that is long enough to be counted "
    "as evidence.</p>\n<main><h2>Projects</h2><p>Built a <b>PyTorch</b> model &amp; served "
    "it with FastAPI daily.</p><p>Too short.</p>\n<ul><li>Shipped Docker images for three "
    "internal services every week.</li></ul></main>\n<footer><p>Footer paragraph long enough "
    "to be counted if it were included.</p></footer></body></html>"
)


def test_portfolio_paragraphs_are_scoped_to_main_content() -> None:
    drafts = parse_portfolio(PAGE, "https://portfolio.example/")
    assert [(item.context, item.text) for item in drafts] == [
        ("Projects", "Built a PyTorch model & served it with FastAPI daily."),
        ("Projects", "Shipped Docker images for three internal services every week."),
    ]
    assert drafts[0].url == "https://portfolio.example/"
    without_main = parse_portfolio(
        PAGE.replace("<main>", "<div>").replace("</main>", "</div>"), "page.html"
    )
    assert any(item.text.startswith("Outside main") for item in without_main)
    assert all(item.url is None for item in without_main)


@pytest.mark.parametrize(
    "url",
    [
        "http://portfolio.example/",
        "https://user:pw@portfolio.example/",
        "https://127.0.0.1/",
        "https://localhost/",
        "ftp://x",
    ],
)
def test_unsafe_portfolio_urls_are_refused(url: str) -> None:
    with pytest.raises(EvidenceError):
        portfolio_host(url)


def test_portfolio_fetch_uses_the_given_transport() -> None:
    class Page:
        def get(self, url: str) -> SourceResponse:
            return SourceResponse(body=PAGE.encode(), final_url=url)

    drafts = fetch_portfolio_page("https://portfolio.example/", Page())
    assert len(drafts) == 2


def test_profile_commands_import_list_and_review_persona(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text('data_dir = "."\n', encoding="utf-8", newline="\n")
    runner = CliRunner()
    result = runner.invoke(
        app,
        [
            "profile",
            "import",
            "--cv",
            str(PERSONA_ROOT / "cv.md"),
            "--linkedin",
            str(PERSONA_ROOT / "linkedin"),
            "--github-fixtures",
            str(PERSONA_ROOT / "github"),
            "--portfolio",
            str(PERSONA_ROOT / "portfolio" / "index.html"),
            "--notes",
            str(PERSONA_ROOT / "notes"),
            "--config",
            str(config),
        ],
    )
    assert result.exit_code == 0, result.output
    summary = json.loads(result.stdout)
    assert sum(item["created"] for item in summary["evidence"]) == 35
    assert summary["connections"] == 50
    listed = json.loads(
        runner.invoke(
            app, ["evidence", "list", "--source", "github", "--config", str(config)]
        ).stdout
    )
    assert len(listed) == 3 and all(item["review_status"] == "pending" for item in listed)
    confirmed = runner.invoke(
        app, ["evidence", "confirm", listed[0]["id"], "--config", str(config)]
    )
    assert json.loads(confirmed.stdout)[0]["review_status"] == "confirmed"
    refused = runner.invoke(app, ["evidence", "reject", "EV-999", "--config", str(config)])
    assert refused.exit_code == 2 and "Unknown evidence ID" in refused.output
    both = runner.invoke(
        app,
        [
            "profile",
            "import",
            "--github-user",
            "x",
            "--github-fixtures",
            "y",
            "--config",
            str(config),
        ],
    )
    assert both.exit_code == 2
    none = runner.invoke(app, ["profile", "import", "--config", str(config)])
    assert none.exit_code == 2


def test_connections_replace_the_previous_export(connection: sqlite3.Connection) -> None:
    from jobcopilot.profile.linkedin_export import ConnectionRecord

    store_connections(
        connection,
        [ConnectionRecord("A", "X", None, None), ConnectionRecord("B", None, None, None)],
    )
    store_connections(connection, [ConnectionRecord("C", "Y", "Engineer", "01 Jan 2025")])
    rows = connection.execute("SELECT name, company_raw, position FROM connections").fetchall()
    assert [tuple(row) for row in rows] == [("C", "Y", "Engineer")]


def test_upgrade_keeps_existing_evidence_pending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    earlier = tmp_path / "migrations"
    earlier.mkdir()
    for path in sorted(database.MIGRATIONS_DIRECTORY.glob("00[1-6]_*.sql")):
        (earlier / path.name).write_text(
            path.read_text(encoding="utf-8"), encoding="utf-8", newline="\n"
        )
    storage = tmp_path / "upgrade.sqlite3"
    with monkeypatch.context() as patch:
        patch.setattr(database, "MIGRATIONS_DIRECTORY", earlier)
        with closing(connect_database(storage)) as opened:
            assert migrate_database(opened) == 6
            opened.execute(
                "INSERT INTO evidence (id, source, text) VALUES ('EV-001', 'note', 'Old')"
            )
            opened.commit()
    with closing(connect_database(storage)) as opened:
        assert migrate_database(opened) == len(
            list(database.MIGRATIONS_DIRECTORY.glob("[0-9]*_*.sql"))
        )
        row = opened.execute("SELECT review_status, source_ref FROM evidence").fetchone()
        assert tuple(row) == ("pending", None)
        opened.execute(
            "INSERT INTO evidence (id, source, text, source_ref) "
            "VALUES ('EV-002', 'note', 'A', 'r')"
        )
        with pytest.raises(sqlite3.IntegrityError):
            opened.execute(
                "INSERT INTO evidence (id, source, text, source_ref) "
                "VALUES ('EV-003', 'note', 'B', 'r')"
            )


def test_skill_detection_keeps_unicode_case_insensitive_matches(
    connection: sqlite3.Connection,
) -> None:
    # Case-insensitive matching equates İ with i and the Kelvin sign with k; the
    # substring pre-check must not drop such matches.
    patterns = build_patterns(connection)
    assert detect_skills("AİRFLOW pipelines on KUBERNETES", patterns) == {
        "Airflow",
        "Kubernetes",
    }


def test_cv_headings_of_any_level_and_plain_lists() -> None:
    from jobcopilot.profile.cv import parse_cv

    level_one = parse_cv("# Sam Example\n# Experience\n- Built a model.\n# Education\n- MSc.\n")
    assert [(item.context, item.text) for item in level_one] == [
        ("Experience", "Built a model."),
        ("Education", "MSc."),
    ]
    sections_first = parse_cv("# Experience\n- Built a model.\n")
    assert [item.context for item in sections_first] == ["Experience"]
    plain = parse_cv("Sam Example\nsam@example.invalid\n\n- Built a model.\n- Shipped an API.\n")
    assert [(item.context, item.text) for item in plain] == [
        (None, "Built a model."),
        (None, "Shipped an API."),
    ]
    with pytest.raises(EvidenceError, match="No CV entries"):
        parse_cv("Sam Example\nI build models and ship APIs.\n")


def test_portfolio_pages_with_the_same_file_name_stay_apart(
    tmp_path: Path, connection: sqlite3.Connection
) -> None:
    paragraph = "<main><p>Built a fraud scoring service in Python for a fictional bank.</p></main>"
    drafts = []
    for folder in ("about", "projects"):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "index.html").write_text(paragraph, encoding="utf-8", newline="\n")
        drafts += read_portfolio_file(tmp_path / folder / "index.html")
    summary = store_evidence(connection, "portfolio", drafts, "2026-11-15T00:00:00+00:00")
    assert summary.created == 2


def test_failed_profile_import_changes_nothing(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text('data_dir = "."\n', encoding="utf-8", newline="\n")
    github = tmp_path / "github"
    github.mkdir()
    for path in (PERSONA_ROOT / "github").rglob("*"):
        target = github / path.relative_to(PERSONA_ROOT / "github")
        if path.is_dir():
            target.mkdir(exist_ok=True)
        else:
            target.write_bytes(path.read_bytes())
    listing = json.loads((github / "repos.json").read_text(encoding="utf-8"))
    (github / "repos.json").write_text(
        json.dumps(listing + listing[:1]), encoding="utf-8", newline="\n"
    )
    result = CliRunner().invoke(
        app,
        [
            "profile",
            "import",
            "--cv",
            str(PERSONA_ROOT / "cv.md"),
            "--github-fixtures",
            str(github),
            "--config",
            str(config),
        ],
    )
    assert result.exit_code == 2
    with closing(connect_database(tmp_path / "jobcopilot.sqlite3")) as opened:
        assert opened.execute("SELECT COUNT(*) FROM evidence").fetchone()[0] == 0


@pytest.mark.parametrize(
    "name", ["../../outside", "/outside", "..", "safe/other", r"safe\other", "wrong"]
)
def test_github_fixture_names_cannot_escape_or_disagree(tmp_path: Path, name: str) -> None:
    root = tmp_path / "fixtures"
    root.mkdir()
    (root / "repos.json").write_text(
        json.dumps(
            [
                {
                    "name": name,
                    "full_name": "synthetic/safe-repo",
                    "html_url": "https://example.invalid",
                }
            ]
        ),
        encoding="utf-8",
        newline="\n",
    )
    with pytest.raises(EvidenceError, match="malformed"):
        read_github_fixtures(root)


@pytest.mark.parametrize(
    "folder,suffix,content",
    [("readmes", "md", "Synthetic outside text."), ("languages", "json", '{"Python": 1}')],
)
def test_github_fixtures_reject_symlinks_outside_root(
    tmp_path: Path, folder: str, suffix: str, content: str
) -> None:
    root = tmp_path / "fixtures"
    root.mkdir()
    (root / folder).mkdir()
    (root / "repos.json").write_text(
        json.dumps(
            [
                {
                    "name": "safe-repo",
                    "full_name": "synthetic/safe-repo",
                    "html_url": "https://example.invalid",
                }
            ]
        ),
        encoding="utf-8",
        newline="\n",
    )
    outside = tmp_path / ("outside." + suffix)
    outside.write_text(content, encoding="utf-8", newline="\n")
    (root / folder / ("safe-repo." + suffix)).symlink_to(outside)
    with pytest.raises(EvidenceError, match="inside"):
        read_github_fixtures(root)


@pytest.mark.parametrize(
    ("source", "context", "text", "label"),
    [
        (
            "cv",
            "Experience > Data Scientist, Acme Analytics (fictional), 2021 to present",
            "Built churn models.",
            "CV · Data Scientist, Acme Analytics",
        ),
        ("cv", "Skills", "Python, SQL", "CV · Skills"),
        ("github", "GitHub repository", "churn-model: Predicts churn", "GitHub · churn-model"),
        ("linkedin", "LinkedIn skills", "Lists SQL as a skill.", "LinkedIn · Skills"),
        (
            "linkedin",
            "LinkedIn position",
            "Data Scientist at Acme. Built models.",
            "LinkedIn · Data Scientist at Acme",
        ),
        ("note", "Launch review", "Led the review.", "Note · Launch review"),
        (
            "portfolio",
            None,
            "A short page about forecasting work",
            "Portfolio · A short page about forecasting work",
        ),
    ],
)
def test_evidence_labels_name_the_source_and_section(
    source: str, context: str | None, text: str, label: str
) -> None:
    from jobcopilot.profile.evidence import evidence_label

    assert evidence_label(source, context, text) == label
