"""Check directory boundaries and partial collection outcomes offline."""

import json
from contextlib import closing
from pathlib import Path

import pytest
from pydantic import ValidationError

from jobcopilot.db import connect_database, migrate_database
from jobcopilot.sources.directory import BoardDirectory, collect_directory, load_directory
from jobcopilot.sources.transport import SourceResponse


def board(company: str, token: str) -> dict[str, object]:
    return {
        "company": company,
        "source": "lever",
        "board_token": token,
        "region": "global",
        "reference_url": f"https://jobs.lever.co/{token}",
        "checked_date": "2026-11-13",
        "canada_relevance_evidence_url": f"https://jobs.lever.co/{token}",
        "verification_status": "verified_board_reference",
    }


def test_checked_directory_has_distinct_employers_and_supported_boards() -> None:
    path = Path(__file__).resolve().parents[1] / "config/source-boards.json"
    directory = load_directory(path)
    assert len(directory.boards) >= 50
    assert len({item.company.casefold() for item in directory.boards}) == len(directory.boards)


@pytest.mark.parametrize(
    "mutation", ["duplicate_company", "duplicate_board", "wrong_host", "wrong_token", "credentials"]
)
def test_invalid_directory_rejected(mutation: str) -> None:
    boards = [board("First", "first"), board("Second", "second")]
    if mutation == "duplicate_company":
        boards[1]["company"] = " FIRST "
    elif mutation == "duplicate_board":
        boards[1].update(board("Second", "first"))
    elif mutation == "wrong_host":
        boards[0]["reference_url"] = "https://linkedin.com/first"
    elif mutation == "wrong_token":
        boards[0]["reference_url"] = "https://jobs.lever.co/other"
    else:
        boards[0]["reference_url"] = "https://user:secret@jobs.lever.co/first"
    with pytest.raises(ValidationError):
        BoardDirectory.model_validate_json(json.dumps({"schema_version": 1, "boards": boards}))


def test_failed_and_empty_boards_remain_distinct_without_losing_successes(tmp_path: Path) -> None:
    class Transport:
        calls: list[str] = []

        def get(self, url: str) -> SourceResponse:
            self.calls.append(url)
            if "/broken?" in url:
                return SourceResponse(body=b"not JSON", final_url=url)
            if "/empty?" in url:
                return SourceResponse(body=b"[]", final_url=url)
            return SourceResponse(
                body=json.dumps(
                    [
                        {
                            "id": "one",
                            "text": "ML Engineer",
                            "description": "Python",
                            "hostedUrl": "https://jobs.lever.co/listed/one",
                        }
                    ]
                ).encode(),
                final_url=url,
            )

    directory = BoardDirectory.model_validate_json(
        json.dumps(
            {
                "schema_version": 1,
                "boards": [
                    board("Listed", "listed"),
                    board("Broken", "broken"),
                    board("Empty", "empty"),
                ],
            }
        )
    )
    transport = Transport()
    with closing(connect_database(tmp_path / "jobs.sqlite3")) as connection:
        migrate_database(connection)
        outcomes = collect_directory(connection, directory, transport)
        assert [result["status"] for result in outcomes] == ["SUCCESS", "FAILED", "EMPTY"]
        assert len(transport.calls) == 3
        assert connection.execute("SELECT count(*) FROM jobs").fetchone()[0] == 1
        assert connection.execute("SELECT status FROM jobs").fetchone()[0] == "open"
        assert not connection.in_transaction


def test_constructed_directory_is_revalidated_before_any_request(tmp_path: Path) -> None:
    from jobcopilot.sources.directory import BoardReference

    reference = BoardReference.model_construct(**board("First", "first"))
    directory = BoardDirectory.model_construct(schema_version=1, boards=(reference, reference))

    class NoTransport:
        def get(self, url: str) -> SourceResponse:
            raise AssertionError("Unexpected request")

    with closing(connect_database(tmp_path / "jobs.sqlite3")) as connection:
        migrate_database(connection)
        with pytest.raises(ValidationError, match="unique"):
            collect_directory(connection, directory, NoTransport())
        invalid = BoardReference.model_construct(
            **(
                board("First", "first")
                | {
                    "reference_url": "https://jobs.lever.co/wrong",
                }
            )
        )
        directory = BoardDirectory.model_construct(schema_version=1, boards=(invalid,))
        with pytest.raises(ValidationError, match="Reference"):
            collect_directory(connection, directory, NoTransport())
