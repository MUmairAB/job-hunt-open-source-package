"""Exercise the extension routes against a synthetic demo workspace, offline."""

import asyncio
import json
import sqlite3
from collections.abc import Awaitable, Callable
from contextlib import closing
from pathlib import Path
from typing import Any

import httpx
import pytest
import pytest_socket

from jobcopilot.config import load_settings
from jobcopilot.db import connect_database
from jobcopilot.demo import build_demo
from jobcopilot.ui import create_app
from jobcopilot.ui.app import MAX_CAPTURE_BYTES
from jobcopilot.ui.pairing import (
    create_pairing_code,
    list_extension_clients,
    revoke_extension_client,
)
from jobcopilot.workspace import Workspace

SESSION = "synthetic-session-token"
ORIGIN = "chrome-extension://" + "c" * 32
POSTING_URL = "https://careers.copperwren.example/jobs/ml-evaluation-engineer"
DESCRIPTION = (
    "<p>Copperwren AI is hiring a machine learning engineer to build evaluation "
    "pipelines.</p><ul><li>Python</li><li>PyTorch</li><li>SQL</li><li>Docker</li></ul>"
)


def offline_run(function: Callable[[], Awaitable[Any]]) -> Any:
    """Allow only creation of asyncio's internal wakeup pipe before blocking sockets."""
    pytest_socket.enable_socket()
    try:
        loop = asyncio.new_event_loop()
    finally:
        pytest_socket.disable_socket()
    try:
        return loop.run_until_complete(function())
    finally:
        loop.run_until_complete(loop.shutdown_default_executor())
        loop.close()


class Client:
    """Send requests to one app over an in-memory transport."""

    def __init__(self, config: Path) -> None:
        self.config = config
        self.database = config.parent / "jobcopilot.sqlite3"
        self.app = create_app(Workspace(load_settings(config)), SESSION)
        self.token = ""

    def send(
        self,
        method: str,
        path: str,
        *,
        origin: str | None = ORIGIN,
        token: str | None = None,
        **kwargs: Any,
    ) -> httpx.Response:
        headers = dict(kwargs.pop("headers", {}))
        if origin is not None:
            headers["Origin"] = origin
        if (token if token is not None else self.token) and path != "/api/extension/pair":
            headers["X-JHC-Extension"] = token if token is not None else self.token

        async def run() -> httpx.Response:
            transport = httpx.ASGITransport(app=self.app)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://127.0.0.1:8765"
            ) as client:
                return await client.request(method, path, headers=headers, **kwargs)

        return offline_run(run)

    def code(self) -> str:
        with closing(connect_database(self.database, must_exist=True)) as connection:
            return create_pairing_code(connection)

    def pair(self) -> None:
        response = self.send("POST", "/api/extension/pair", json={"code": self.code()})
        assert response.status_code == 200, response.text
        self.token = response.json()["token"]


@pytest.fixture
def client(tmp_path: Path) -> Client:
    paired = Client(build_demo(tmp_path / "demo").config)
    paired.pair()
    return paired


def _capture(**fields: Any) -> dict[str, Any]:
    posting = {
        "@context": "https://schema.org",
        "@type": "JobPosting",
        "title": "Machine Learning Evaluation Engineer",
        "hiringOrganization": {"name": "Copperwren AI"},
        "jobLocation": {"address": {"addressLocality": "Toronto", "addressCountry": "CA"}},
        "description": DESCRIPTION,
    }
    return {
        "url": POSTING_URL + "#overview",
        "title": "ML Evaluation Engineer - Copperwren AI",
        "text": "Copperwren AI careers",
        "json_ld": [json.dumps(posting)],
    } | fields


def _reviewed(**fields: Any) -> dict[str, Any]:
    return {
        "url": POSTING_URL,
        "title": "Machine Learning Evaluation Engineer",
        "company": "Copperwren AI",
        "location": "Toronto, CA",
        "text": "Build evaluation pipelines in Python, PyTorch, SQL and Docker for ML systems.",
    } | fields


def test_capture_preview_save_and_reopen_show_fit_and_contacts(client: Client) -> None:
    status = client.send("POST", "/api/extension/status")
    assert status.status_code == 200 and status.json()["connected"] is True
    preview = client.send("POST", "/api/extension/preview", json=_capture())
    assert preview.status_code == 200, preview.text
    fields = preview.json()["preview"]
    assert fields["url"] == POSTING_URL
    assert (fields["title"], fields["company"], fields["location"]) == (
        "Machine Learning Evaluation Engineer",
        "Copperwren AI",
        "Toronto, CA",
    )
    assert fields["text_source"] == "structured_data" and preview.json()["saved"] is None

    saved = client.send("POST", "/api/extension/jobs", json=_reviewed(text=fields["text"]))
    assert saved.status_code == 200, saved.text
    job = saved.json()
    assert job["job_id"] > 30 and job["company"] == "Copperwren AI"
    assert job["extracted"] is False and job["match"]["requirement_source"] == "scan"
    matched = {item["skill"]: item["evidence_ids"] for item in job["match"]["matched"]}
    assert "Python" in matched and all(matched.values())
    assert "Nadia Benali" in [referrer["name"] for referrer in job["referrers"]]

    again = client.send("POST", "/api/extension/preview", json=_capture())
    assert again.json()["saved"]["job_id"] == job["job_id"]
    assert again.json()["saved"]["referrers"] == job["referrers"]
    resaved = client.send("POST", "/api/extension/jobs", json=_reviewed(text=fields["text"]))
    assert resaved.json()["job_id"] == job["job_id"]


def test_pasted_reference_to_linkedin_is_saved_but_never_captured(client: Client) -> None:
    linkedin = "https://www.linkedin.com/jobs/view/123"
    refused = client.send("POST", "/api/extension/preview", json=_capture(url=linkedin))
    assert refused.status_code == 422 and "LinkedIn or Indeed" in refused.json()["detail"]
    saved = client.send("POST", "/api/extension/jobs", json=_reviewed(url=linkedin))
    assert saved.status_code == 200 and saved.json()["url"] == linkedin


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"url": "http://careers.copperwren.example/jobs/1"}, "https address"),
        ({"title": "   "}, "title and the employer"),
        ({"text": "Too short."}, "too short"),
    ],
)
def test_save_explains_fields_that_cannot_be_saved(
    client: Client, fields: dict[str, str], message: str
) -> None:
    response = client.send("POST", "/api/extension/jobs", json=_reviewed(**fields))
    assert response.status_code == 422 and message in response.json()["detail"]


def test_extension_routes_refuse_web_pages_and_unpaired_callers(client: Client) -> None:
    path = "/api/extension/status"
    assert client.send("POST", path, origin=None).status_code == 403
    assert client.send("GET", path, origin=None).status_code == 403
    assert client.send("POST", path, origin="http://127.0.0.1:8765").status_code == 403
    assert client.send("POST", path, origin="https://evil.example").status_code == 403
    assert client.send("POST", path, origin="chrome-extension://" + "d" * 32).status_code == 403
    assert client.send("POST", path, token="wrong-token-of-plausible-length").status_code == 403
    session_only = client.send(
        "POST", path, token="", headers={"X-JHC-Session": SESSION, "X-JHC-Extension": ""}
    )
    assert session_only.status_code == 403
    assert client.send("POST", path, headers={"Host": "example.com"}).status_code == 403
    web_pairing = client.send(
        "POST", "/api/extension/pair", origin="http://127.0.0.1:8765", json={"code": "ABCD-EFGH"}
    )
    assert web_pairing.status_code == 403


def test_extension_token_does_not_open_session_routes(client: Client) -> None:
    assert client.send("GET", "/api/jobs").status_code == 403
    with_session = client.send("GET", "/api/jobs", headers={"X-JHC-Session": SESSION})
    assert with_session.status_code == 403
    assert client.send("GET", "/api/jobs", origin=None, token="").status_code == 403
    assert (
        client.send(
            "GET", "/api/jobs", origin=None, token="", headers={"X-JHC-Session": SESSION}
        ).status_code
        == 200
    )


def test_pairing_errors_are_safe_and_codes_are_single_use(tmp_path: Path) -> None:
    client = Client(build_demo(tmp_path / "demo").config)
    none_active = client.send("POST", "/api/extension/pair", json={"code": "ABCD-EFGH"})
    assert none_active.status_code == 403
    assert "jhc extension pair" in none_active.json()["detail"]
    code = client.code()
    wrong = "2222-2222" if code != "2222-2222" else "3333-3333"
    assert client.send("POST", "/api/extension/pair", json={"code": wrong}).status_code == 403
    assert client.send("POST", "/api/extension/pair", json={"code": code}).status_code == 200
    assert client.send("POST", "/api/extension/pair", json={"code": code}).status_code == 403


def test_extension_can_unpair_itself(client: Client) -> None:
    other = client.send("DELETE", "/api/extension/pairing", origin="chrome-extension://" + "e" * 32)
    assert other.status_code == 403
    unpaired = client.send("DELETE", "/api/extension/pairing")
    assert unpaired.status_code == 200 and unpaired.json() == {"revoked": True}
    assert client.send("POST", "/api/extension/status").status_code == 403


def test_revoked_extension_is_refused(client: Client) -> None:
    with closing(connect_database(client.database, must_exist=True)) as connection:
        [paired] = list_extension_clients(connection)
        revoke_extension_client(connection, paired.id)
    assert client.send("POST", "/api/extension/status").status_code == 403


def test_oversized_and_malformed_captures_explain_what_to_do(client: Client) -> None:
    oversized = client.send(
        "POST",
        "/api/extension/preview",
        content=b'{"url": "' + b"x" * MAX_CAPTURE_BYTES + b'"}',
        headers={"Content-Type": "application/json"},
    )
    assert oversized.status_code == 413 and "select the posting" in oversized.json()["detail"]
    malformed = client.send("POST", "/api/extension/preview", json={"url": 3})
    assert malformed.status_code == 422 and "paste the posting" in malformed.json()["detail"]
    assert client.send("POST", "/api/extension/job", json={"job_id": 1}).status_code == 404


def test_save_refuses_before_writing_when_matching_cannot_summarize(tmp_path: Path) -> None:
    config = build_demo(tmp_path / "demo").config
    pinned = 'extractor_version = "demo-authored-labels-v1"\n'
    text = config.read_text(encoding="utf-8")
    assert pinned in text
    config.write_text(text.replace(pinned, ""), encoding="utf-8", newline="\n")
    client = Client(config)
    with closing(connect_database(client.database, must_exist=True)) as connection:
        connection.execute(
            "INSERT INTO job_fields(job_id, field, value, span_start, span_end, extractor_version)"
            " VALUES (1, 'seniority', '\"mid\"', 0, 0, 'second-version')"
        )
        connection.commit()
    client.pair()
    assert client.send("POST", "/api/extension/jobs", json=_reviewed()).status_code == 409
    with closing(connect_database(client.database, must_exist=True)) as connection:
        assert connection.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 30


def test_unpaired_requests_never_migrate_storage(client: Client) -> None:
    with closing(connect_database(client.database, must_exist=True)) as connection:
        latest = connection.execute("PRAGMA user_version").fetchone()[0]
        connection.execute(f"PRAGMA user_version = {latest - 1}")
    for token in ("made-up-token-of-a-plausible-length", client.token):
        response = client.send("POST", "/api/extension/status", token=token)
        assert response.status_code == 503
    pairing = client.send("POST", "/api/extension/pair", json={"code": "ABCD-EFGH"})
    assert pairing.status_code == 409
    with closing(connect_database(client.database, must_exist=True)) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == latest - 1


def test_missing_storage_refuses_extension_requests(tmp_path: Path) -> None:
    client = Client(build_demo(tmp_path / "demo").config)
    client.pair()
    client.database.unlink()
    unavailable = client.send("POST", "/api/extension/status")
    assert unavailable.status_code == 503 and "jhc serve" in unavailable.json()["detail"]
    with pytest.raises(sqlite3.OperationalError):
        connect_database(client.database, must_exist=True)
