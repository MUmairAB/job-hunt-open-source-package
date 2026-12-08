"""Exercise the browser service with synthetic data and no network sockets."""

import asyncio
import socket
import threading
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import pytest
import pytest_socket

from jobcopilot.ui import create_app
from jobcopilot.ui.app import MAX_AUDIO_BYTES, MAX_JSON_BYTES
from jobcopilot.workspace_filters import JobFilters

TOKEN = "synthetic-session-token"
HEADERS = {"X-JHC-Session": TOKEN}


class Backend:
    """Return synthetic payloads without opening databases or model connections."""

    def __init__(self) -> None:
        self.calls: list[Any] = []

    def session_info(self) -> dict[str, Any]:
        return {"mode": "manual", "voice": {"enabled": False}}

    def jobs(self, query: str, limit: int, filters: Any = None) -> list[dict[str, Any]]:
        self.calls.append((query, limit))
        if filters is not None and filters != JobFilters():
            self.calls.append(filters)
        return [{"id": 1, "title": "<script>untrusted</script>"}]

    def job_facets(self, query: str = "", filters: Any = None) -> dict[str, Any]:
        self.calls.append(("facets", query, filters))
        return {"total": 1, "matching": 1, "passing": 1, "employers": [], "work_types": {}}

    def job(self, job_id: int) -> dict[str, Any]:
        return {"id": job_id, "description_text": "Synthetic role"}

    def application_packet(self, job_id: int) -> dict[str, Any]:
        self.calls.append(("manual packet", job_id))
        if job_id == 2:
            raise ValueError("PRIVATE SYNTHETIC DRAFT")
        return {"job_id": job_id, "mode": "manual", "owner_review_required": True}

    def evidence(self) -> list[dict[str, Any]]:
        return [{"id": "EV-001", "text": "Built a synthetic test."}]

    def tracker(self) -> dict[str, Any]:
        return {"applications": [], "reminders": [], "unresolved": []}

    def ask(self, question: str) -> dict[str, Any]:
        self.calls.append(question)
        if question == "fail":
            raise RuntimeError("PRIVATE IMPORTED CONTENT AND SECRET")
        return {"status": "answered", "text": "Synthetic answer", "references": ["EV-001"]}

    def draft(self, job_id: int, kind: str, question: str = "") -> dict[str, Any]:
        self.calls.append((job_id, kind, question))
        return {"status": "ready_for_review", "sentences": []}

    def drafts(self) -> list[dict[str, Any]]:
        return []

    def digest(self) -> str:
        return "Synthetic digest"

    def digest_view(self) -> dict[str, Any]:
        return {"roles": [], "gaps": {"basis": "top_matches", "items": []}, "referrals": []}

    def transcribe(self, audio: bytes, cancel: threading.Event) -> dict[str, Any]:
        self.calls.append(audio)
        return {"text": "Editable synthetic transcript", "model": "fake", "device": "cpu"}

    def synthesize(self, run_id: str, cancel: threading.Event) -> bytes:
        self.calls.append(run_id)
        return b"RIFF-synthetic-WAV"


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


def request(path: str, *, backend: Backend | None = None, **kwargs: Any) -> httpx.Response:
    async def run() -> httpx.Response:
        transport = httpx.ASGITransport(app=create_app(backend or Backend(), TOKEN))
        async with httpx.AsyncClient(
            transport=transport, base_url="http://127.0.0.1:8123"
        ) as client:
            return await client.request(kwargs.pop("method", "GET"), path, **kwargs)

    return offline_run(run)


@pytest.mark.parametrize(
    ("path", "headers", "status"),
    [
        ("/", {"Sec-Fetch-Site": "none", "Sec-Fetch-Mode": "navigate"}, 200),
        ("/", {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate"}, 200),
        ("/", {"Sec-Fetch-Site": "none", "Sec-Fetch-Mode": "cors"}, 403),
        ("/", {"Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "no-cors"}, 403),
        ("/api/jobs", {**HEADERS, "Sec-Fetch-Site": "same-origin"}, 200),
        ("/api/jobs", {**HEADERS, "Sec-Fetch-Site": "none"}, 403),
        ("/api/jobs", {**HEADERS, "Sec-Fetch-Site": "same-site"}, 403),
        ("/api/jobs", {**HEADERS, "Sec-Fetch-Site": "cross-site"}, 403),
    ],
)
def test_capability_page_and_session_api_require_their_browser_context(
    path: str, headers: dict[str, str], status: int
) -> None:
    """Keep other browser extensions from fetching the page that carries the capability."""
    assert request(path, headers=headers).status_code == status


@pytest.mark.parametrize("host", ["example.com", "127.0.0.1.example.com", "0.0.0.0", "192.168.1.2"])
def test_reject_nonloopback_hosts(host: str) -> None:
    assert request("/", headers={"Host": host}).status_code == 403


@pytest.mark.parametrize("host", ["localhost:8123", "127.0.0.1:8123", "[::1]:8123"])
def test_accept_loopback_hosts(host: str) -> None:
    assert request("/", headers={"Host": host}).status_code == 200


@pytest.mark.parametrize(
    "origin", ["http://evil.example", "null", "http://localhost:8123", "https://127.0.0.1:8123"]
)
def test_reject_wrong_origins_even_with_token(origin: str) -> None:
    assert request("/api/session", headers={**HEADERS, "Origin": origin}).status_code == 403


def test_accept_same_origin_and_require_token_on_reads() -> None:
    assert request("/api/session").status_code == 403
    assert request("/api/session", headers={"X-JHC-Session": "wrong"}).status_code == 403
    response = request("/api/session", headers={**HEADERS, "Origin": "http://127.0.0.1:8123"})
    assert response.json()["mode"] == "manual"


def test_html_security_headers_and_local_assets() -> None:
    response = request("/")
    assert f'name="jhc-session" content="{TOKEN}"' in response.text
    assert response.headers["cache-control"] == "no-store"
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert request("/assets/app.js").status_code == 200
    assert request("/assets/style.css").status_code == 200
    assert request("/assets/missing").status_code == 404
    assert request("/openapi.json").status_code == 404
    assert request("/docs").status_code == 404
    assert request("/redoc").status_code == 404


@pytest.mark.parametrize(
    "path", ["session", "jobs", "jobs/1", "evidence", "tracker", "drafts", "digest"]
)
def test_read_api_routes(path: str) -> None:
    assert request(f"/api/{path}", headers=HEADERS).status_code == 200


def test_manual_application_packet_is_a_protected_read() -> None:
    backend = Backend()
    path = "/api/jobs/1/application"
    assert request(path, backend=backend).status_code == 403
    assert (
        request(
            path, backend=backend, headers={**HEADERS, "Origin": "https://external.example"}
        ).status_code
        == 403
    )
    assert request(path, backend=backend, headers=HEADERS, method="POST").status_code == 405
    assert request("/api/jobs/0/application", backend=backend, headers=HEADERS).status_code == 422
    assert request("/api/jobs/1", backend=backend, headers=HEADERS).status_code == 200
    assert not backend.calls
    response = request(path, backend=backend, headers=HEADERS)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {"job_id": 1, "mode": "manual", "owner_review_required": True}
    assert backend.calls == [("manual packet", 1)]
    failed = request("/api/jobs/2/application", backend=backend, headers=HEADERS)
    assert failed.status_code >= 400
    assert "PRIVATE" not in failed.text


def test_ask_and_draft_accept_only_bounded_typed_fields() -> None:
    backend = Backend()
    response = request(
        "/api/ask",
        backend=backend,
        method="POST",
        headers=HEADERS,
        json={"question": "Which jobs?"},
    )
    assert response.json()["text"] == "Synthetic answer"
    assert backend.calls == ["Which jobs?"]
    response = request(
        "/api/draft",
        backend=backend,
        method="POST",
        headers=HEADERS,
        json={"job_id": 1, "kind": "cover_letter"},
    )
    assert response.status_code == 200
    assert backend.calls[-1] == (1, "cover_letter", "")
    for payload in [
        {"question": ""},
        {"question": "x" * 8001},
        {"question": "ok", "mode": "auto"},
        {"question": 2},
    ]:
        assert request("/api/ask", method="POST", headers=HEADERS, json=payload).status_code == 422
    for payload in [
        {"job_id": 1, "kind": "submit"},
        {"job_id": -1, "kind": "cover_letter"},
        {"job_id": 1, "kind": "cover_letter", "legal_attestation": True},
    ]:
        assert (
            request("/api/draft", method="POST", headers=HEADERS, json=payload).status_code == 422
        )


def test_stream_size_limit_and_malformed_json() -> None:
    assert (
        request(
            "/api/ask",
            method="POST",
            headers={**HEADERS, "Content-Type": "application/json"},
            content=b"x" * (MAX_JSON_BYTES + 1),
        ).status_code
        == 413
    )
    assert (
        request(
            "/api/ask",
            method="POST",
            headers={**HEADERS, "Content-Type": "application/json"},
            content=b"{",
        ).status_code
        == 422
    )
    assert (
        request("/api/ask", method="POST", headers=HEADERS, content="question=text").status_code
        == 415
    )
    assert request("/api/jobs?limit=101", headers=HEADERS).status_code == 422
    assert request("/api/jobs?query=" + "x" * 201, headers=HEADERS).status_code == 422


def test_backend_failures_never_echo_private_content() -> None:
    response = request("/api/ask", method="POST", headers=HEADERS, json={"question": "fail"})
    assert response.status_code == 500
    assert "PRIVATE" not in response.text
    assert "Traceback" not in response.text
    assert response.headers["cache-control"] == "no-store"


def test_voice_bytes_and_run_reference_only() -> None:
    backend = Backend()
    response = request(
        "/api/voice/transcribe",
        backend=backend,
        method="POST",
        headers={**HEADERS, "Content-Type": "audio/wav"},
        content=b"RIFF-synthetic",
    )
    assert response.json()["text"] == "Editable synthetic transcript"
    assert backend.calls == [b"RIFF-synthetic"]
    response = request(
        "/api/voice/synthesize",
        backend=backend,
        method="POST",
        headers=HEADERS,
        json={"run_id": "run-123"},
    )
    assert response.content == b"RIFF-synthetic-WAV"
    assert backend.calls[-1] == "run-123"
    assert (
        request(
            "/api/voice/synthesize",
            method="POST",
            headers=HEADERS,
            json={"run_id": "run-123", "text": "unchecked claim"},
        ).status_code
        == 422
    )
    assert (
        request(
            "/api/voice/transcribe",
            method="POST",
            headers={**HEADERS, "Content-Type": "audio/wav"},
            content=b"x" * (MAX_AUDIO_BYTES + 1),
        ).status_code
        == 413
    )
    assert (
        request("/api/voice/transcribe", method="POST", headers=HEADERS, content=b"x").status_code
        == 415
    )


def test_socket_creation_stays_blocked_inside_app() -> None:
    class SocketBackend(Backend):
        def session_info(self) -> dict[str, Any]:
            with pytest.raises(pytest_socket.SocketBlockedError):
                socket.socket()
            return {"mode": "manual"}

    assert request("/api/session", backend=SocketBackend(), headers=HEADERS).status_code == 200


def test_telemetry_stays_disabled_with_hostile_environment_and_global_providers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fastapi.telemetry import _runtime
    from opentelemetry import _logs, metrics, trace

    def forbidden(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("Browser requests must not use telemetry providers or exporters")

    monkeypatch.setenv("FASTAPI_OTEL_AUTO_CONFIGURE", "true")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "https://example.invalid")
    monkeypatch.setattr(trace, "get_tracer_provider", forbidden)
    monkeypatch.setattr(metrics, "get_meter_provider", forbidden)
    monkeypatch.setattr(_logs, "get_logger_provider", forbidden)
    monkeypatch.setattr(_runtime, "_load_otlp_exporters", forbidden, raising=False)
    assert request("/api/session", headers=HEADERS).status_code == 200
    assert (
        request("/api/ask", method="POST", headers=HEADERS, json={"question": "fail"}).status_code
        == 500
    )
    assert request("/api/jobs/not-an-integer", headers=HEADERS).status_code == 422


def test_disconnect_signals_voice_cancellation() -> None:
    from fastapi import HTTPException

    from jobcopilot.ui.app import _voice

    finished = threading.Event()

    class DisconnectedRequest:
        async def is_disconnected(self) -> bool:
            return True

    def process(cancel: threading.Event) -> str:
        assert cancel.wait(timeout=2)
        finished.set()
        return "cancelled"

    async def run() -> None:
        with pytest.raises(HTTPException) as caught:
            await _voice(DisconnectedRequest(), process)  # type: ignore[arg-type]
        assert caught.value.status_code == 499

    offline_run(run)
    assert finished.is_set()


def test_chunked_upload_cannot_bypass_limit_without_content_length() -> None:
    backend = Backend()

    async def run() -> None:
        async def chunks() -> Any:
            for _ in range(5):
                yield b"x" * 8000

        transport = httpx.ASGITransport(app=create_app(backend, TOKEN))
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
            response = await client.post(
                "/api/ask",
                headers={**HEADERS, "Content-Type": "application/json"},
                content=chunks(),
            )
            assert response.status_code == 413

    offline_run(run)
    assert not backend.calls


@pytest.mark.parametrize("origin", ["http://[", "http://127.0.0.1:8123/path"])
def test_malformed_origins_fail_closed(origin: str) -> None:
    assert request("/api/session", headers={**HEADERS, "Origin": origin}).status_code == 403


def test_job_filters_reach_the_backend_and_bad_values_are_refused() -> None:
    backend = Backend()
    response = request(
        "/api/jobs?passes=true&employer=Acme&work_type=remote&min_fit=70",
        backend=backend,
        headers=HEADERS,
    )
    assert response.status_code == 200
    assert JobFilters(passes=True, employer="Acme", work_type="remote", min_fit=70) in backend.calls
    facets = request("/api/job-facets?work_type=hybrid", backend=backend, headers=HEADERS)
    assert facets.status_code == 200 and facets.json()["total"] == 1
    for query in ("work_type=moon", "min_fit=101", "min_fit=-1", "employer=" + "x" * 201):
        assert request(f"/api/jobs?{query}", headers=HEADERS).status_code == 422
        assert request(f"/api/job-facets?{query}", headers=HEADERS).status_code == 422
