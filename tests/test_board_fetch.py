"""Exercise board orchestration without source services or network sockets."""

import json
from datetime import UTC, datetime

import pytest

from jobcopilot.sources.boards import SourcePayloadError
from jobcopilot.sources.fetch import BoardFetchError, fetch_board
from jobcopilot.sources.transport import SourceResponse


class FakeTransport:
    def __init__(self, responses: list[bytes]) -> None:
        self.responses = responses
        self.urls: list[str] = []

    def get(self, url: str) -> SourceResponse:
        self.urls.append(url)
        return SourceResponse(body=self.responses.pop(0), final_url=url, status=200)


def lever_page(count: int, offset: int = 0) -> bytes:
    return json.dumps(
        [
            {
                "id": str(offset + index),
                "text": "Synthetic ML Engineer",
                "hostedUrl": f"https://jobs.lever.co/example/{offset + index}",
                "description": "<p>Python required.</p>",
            }
            for index in range(count)
        ]
    ).encode()


def test_lever_collects_pages_with_one_snapshot_time() -> None:
    transport = FakeTransport([lever_page(100), lever_page(3, offset=100)])
    timestamp = datetime(2026, 1, 1, tzinfo=UTC)
    postings = fetch_board(
        "lever", "example", "Synthetic Company", transport, now=lambda: timestamp
    )
    assert len(postings) == 103
    assert "skip=100" in transport.urls[1]
    assert all(posting.fetched_at == timestamp for posting in postings)


def test_page_limit_and_repeated_pages_fail_instead_of_returning_partial_data() -> None:
    with pytest.raises(BoardFetchError, match="incomplete"):
        fetch_board("lever", "example", "Company", FakeTransport([lever_page(100)]), max_pages=1)
    with pytest.raises(BoardFetchError, match="repeat"):
        fetch_board("lever", "example", "Company", FakeTransport([lever_page(100)] * 2))


def test_region_and_known_board_endpoints() -> None:
    transport = FakeTransport([b"[]"])
    assert fetch_board("lever", "example", "Company", transport, lever_region="eu") == []
    assert transport.urls[0].startswith("https://api.eu.lever.co/")
    for source, fragment in (
        ("greenhouse", "/v1/boards/example/"),
        ("ashby", "/job-board/example"),
    ):
        transport = FakeTransport([b'{"jobs": []}'])
        assert fetch_board(source, "example", "Company", transport) == []  # type: ignore[arg-type]
        assert fragment in transport.urls[0]


@pytest.mark.parametrize("source", ["jobbank", "adzuna", "jooble", "paste"])
def test_disabled_sources_do_not_make_requests(source: str) -> None:
    transport = FakeTransport([])
    with pytest.raises(BoardFetchError, match="disabled"):
        fetch_board(source, "example", "Company", transport)  # type: ignore[arg-type]
    assert transport.urls == []


@pytest.mark.parametrize("board", ["../private", "a?key=secret", "a/b", "", "example.org", "a\n"])
def test_invalid_board_tokens_never_enter_request_urls(board: str) -> None:
    transport = FakeTransport([])
    with pytest.raises(BoardFetchError):
        fetch_board("lever", board, "Company", transport)
    assert transport.urls == []


@pytest.mark.parametrize(
    "payload", [b"bad", b"\xff", b'{"jobs": [], "jobs": []}', b'{"jobs": NaN}']
)
def test_malformed_json_fails_cleanly(payload: bytes) -> None:
    with pytest.raises(BoardFetchError):
        fetch_board("greenhouse", "example", "Company", FakeTransport([payload]))


def test_missing_job_fields_are_not_fabricated() -> None:
    with pytest.raises(SourcePayloadError):
        fetch_board("lever", "example", "Company", FakeTransport([b'[{"id":"1"}]']))
