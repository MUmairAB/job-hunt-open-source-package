"""Check Ollama locality and generation contracts with synthetic local replies."""

import io
import socket
from copy import deepcopy
from typing import Any, cast

import pytest

from jobcopilot.config import ModelSettings
from jobcopilot.llm.ollama import (
    LoopbackJSONClient,
    OllamaError,
    OllamaGenerator,
    _LocalConnection,
)
from jobcopilot.runtime import Device, GenerationRequest, Generator

MODEL = "synthetic-instruct:small"
DIGEST = "a" * 64


def settings(**changes: Any) -> ModelSettings:
    return ModelSettings(backend="ollama", model=MODEL, allow_cpu_fallback=True, **changes)


def replies() -> list[dict[str, object]]:
    return [
        {"cloud": {"disabled": True}},
        {"models": [{"name": MODEL, "digest": DIGEST, "size": 100, "details": {"format": "gguf"}}]},
        {"details": {"format": "gguf"}, "capabilities": ["completion"]},
        {"cloud": {"disabled": True}},
        {"models": [{"name": MODEL, "digest": DIGEST, "size": 100, "details": {"format": "gguf"}}]},
        {
            "model": MODEL,
            "response": '{"skills": ["Python"]}',
            "done": True,
            "done_reason": "stop",
            "eval_count": 8,
        },
        {"models": [{"name": MODEL, "digest": DIGEST, "size": 100, "details": {"format": "gguf"}}]},
    ]


class FakeClient:
    def __init__(self, responses: list[dict[str, object] | Exception] | None = None) -> None:
        self.responses = deepcopy(replies()) if responses is None else responses
        self.calls: list[tuple[str, str, dict[str, object] | None, float]] = []

    def request(
        self, method: str, path: str, payload: dict[str, object] | None, timeout_seconds: float
    ) -> dict[str, object]:
        self.calls.append((method, path, payload, timeout_seconds))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def test_generator_obeys_runtime_contract_after_locality_preflight() -> None:
    client = FakeClient()
    generator: Generator = OllamaGenerator(settings(), client=client)
    schema: dict[str, object] = {"type": "object", "properties": {"skills": {"type": "array"}}}
    result = generator.generate(
        GenerationRequest(
            "Synthetic posting",
            MODEL,
            max_output_tokens=32,
            output_schema=schema,
            model_revision=DIGEST,
        )
    )
    assert result.text == '{"skills": ["Python"]}'
    assert result.model == MODEL
    assert result.device.requested == Device.AUTO
    assert result.device.selected is None and result.device.observed is None
    assert [call[1] for call in client.calls] == [
        "/api/status",
        "/api/tags",
        "/api/show",
        "/api/status",
        "/api/tags",
        "/api/generate",
        "/api/tags",
    ]
    payload = client.calls[-2][2]
    assert payload == {
        "model": MODEL,
        "prompt": "Synthetic posting",
        "stream": False,
        "think": False,
        "keep_alive": 0,
        "truncate": False,
        "shift": False,
        "options": {"num_predict": 32, "temperature": 0, "seed": 0},
        "format": schema,
    }
    assert all(
        "Synthetic posting" not in str(call[2])
        for call in client.calls
        if call[1] != "/api/generate"
    )


@pytest.mark.parametrize(
    "status",
    [
        {},
        {"cloud": {}},
        {"cloud": {"disabled": False}},
        {"cloud": {"disabled": "true"}},
        {"cloud": {"disabled": 1}},
        {"cloud": None},
    ],
)
def test_unobservable_or_enabled_cloud_blocks_before_prompt(status: dict[str, object]) -> None:
    client = FakeClient([status])
    with pytest.raises(OllamaError, match="cloud"):
        OllamaGenerator(settings(), client=client).generate(GenerationRequest("secret", MODEL))
    assert len(client.calls) == 1
    assert client.calls[0][2] is None


def test_unavailable_status_endpoint_fails_closed_and_redacts_errors() -> None:
    client = FakeClient([OllamaError("secret daemon error")])
    with pytest.raises(OllamaError) as error:
        OllamaGenerator(settings(), client=client).generate(GenerationRequest("secret", MODEL))
    assert "secret" not in str(error.value)
    assert len(client.calls) == 1


@pytest.mark.parametrize(
    "index,change",
    [
        (1, {"remote_host": "https://remote.example"}),
        (1, {"remote_model": "remote-model"}),
        (1, {"remote_host": None}),
        (1, {"size": 0}),
        (1, {"digest": "invalid"}),
        (1, {"details": {"format": "remote"}}),
        (2, {"remote_host": "https://remote.example"}),
        (2, {"remote_model": "remote"}),
        (2, {"capabilities": ["embedding"]}),
        (2, {"details": {"format": "remote"}}),
    ],
)
def test_invalid_or_remote_metadata_never_receives_prompt(
    index: int, change: dict[str, object]
) -> None:
    responses = replies()
    if index == 1:
        models = responses[1]["models"]
        assert isinstance(models, list)
        models[0].update(change)
    else:
        responses[index].update(change)
    client = FakeClient(responses)
    with pytest.raises(OllamaError):
        OllamaGenerator(settings(), client=client).generate(GenerationRequest("secret", MODEL))
    assert all(call[1] != "/api/generate" for call in client.calls)


@pytest.mark.parametrize("models", [[], [{"name": "other"}], "invalid"])
def test_missing_exact_installed_tag_is_not_downloaded(models: object) -> None:
    responses = replies()
    responses[1] = {"models": models}
    client = FakeClient(responses)
    with pytest.raises(OllamaError):
        OllamaGenerator(settings(), client=client).generate(GenerationRequest("secret", MODEL))
    assert [call[1] for call in client.calls] == ["/api/status", "/api/tags"]


def test_revision_mismatch_and_cloud_change_are_refused() -> None:
    client = FakeClient()
    with pytest.raises(OllamaError, match="revision"):
        OllamaGenerator(settings(), client=client).generate(
            GenerationRequest("secret", MODEL, model_revision="b" * 64)
        )
    assert all(call[1] != "/api/generate" for call in client.calls)
    responses = replies()
    responses[3] = {"cloud": {"disabled": False}}
    client = FakeClient(responses)
    with pytest.raises(OllamaError, match="cloud"):
        OllamaGenerator(settings(), client=client).generate(GenerationRequest("secret", MODEL))
    assert all(call[1] != "/api/generate" for call in client.calls)


@pytest.mark.parametrize("values", [[True], [0, True], [], None])
def test_thinking_models_must_explicitly_allow_false(values: object) -> None:
    responses = replies()
    responses[2] |= {"capabilities": ["completion", "thinking"], "thinking": {"values": values}}
    client = FakeClient(responses)
    with pytest.raises(OllamaError, match="thinking"):
        OllamaGenerator(settings(), client=client).generate(GenerationRequest("secret", MODEL))
    assert all(call[1] != "/api/generate" for call in client.calls)


def test_thinking_can_be_disabled_when_metadata_supports_it() -> None:
    responses = replies()
    responses[2] |= {
        "capabilities": ["completion", "thinking"],
        "thinking": {"values": [False, True]},
    }
    OllamaGenerator(settings(), client=FakeClient(responses)).generate(
        GenerationRequest("text", MODEL)
    )


def test_thinking_capability_without_options_relies_on_disabled_request_and_response() -> None:
    responses = replies()
    responses[2] |= {"capabilities": ["completion", "thinking"]}
    responses[2].pop("thinking", None)
    client = FakeClient(responses)
    OllamaGenerator(settings(), client=client).generate(GenerationRequest("text", MODEL))
    [payload] = [call[2] for call in client.calls if call[1] == "/api/generate"]
    assert payload["think"] is False
    for reasoning in ({"thinking": "unrequested reasoning"}, {"response": "<think>plan</think>ok"}):
        responses = replies()
        responses[2] |= {"capabilities": ["completion", "thinking"]}
        responses[5].update(reasoning)
        with pytest.raises(OllamaError, match="contract"):
            OllamaGenerator(settings(), client=FakeClient(responses)).generate(
                GenerationRequest("text", MODEL)
            )


@pytest.mark.parametrize("device", [Device.CPU, Device.CUDA, Device.MPS, Device.METAL])
def test_unsupported_explicit_device_overrides_fail_before_any_call(device: Device) -> None:
    client = FakeClient()
    with pytest.raises(OllamaError, match="placement"):
        OllamaGenerator(settings(device=device), client=client)
    assert not client.calls


def test_automatic_cpu_fallback_requires_explicit_permission() -> None:
    with pytest.raises(OllamaError, match="CPU fallback"):
        OllamaGenerator(ModelSettings(backend="ollama", model=MODEL))


@pytest.mark.parametrize(
    "change",
    [
        {"done": False},
        {"done_reason": "length"},
        {"eval_count": 999999},
        {"eval_count": True},
        {"response": ""},
        {"thinking": "unrequested reasoning"},
        {"response": "  <think>unrequested reasoning</think>"},
        {"model": "other"},
        {"remote_host": "https://remote.example"},
    ],
)
def test_incomplete_or_contract_violating_generation_is_rejected(change: dict[str, object]) -> None:
    responses = replies()
    responses[5].update(change)
    with pytest.raises(OllamaError):
        OllamaGenerator(settings(), client=FakeClient(responses)).generate(
            GenerationRequest("text", MODEL)
        )


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://remote.example",
        "http://localhost.evil.example:11434",
        "http://127.0.0.1@remote.example",
        "http://127.0.0.1:0",
        "http://127.0.0.1:11434/path",
        "http://127.0.0.1:11434?secret=1",
        "http://127.0.0.1:11434/\\",
        " http://127.0.0.1:11434",
        "http://[fe80::1]:11434",
    ],
)
def test_client_requires_strict_loopback_origin(endpoint: str) -> None:
    with pytest.raises(OllamaError):
        LoopbackJSONClient(endpoint)


@pytest.mark.parametrize(
    "generation",
    [
        GenerationRequest("", MODEL),
        GenerationRequest("secret" * 100000, MODEL),
        GenerationRequest("text", "other"),
        GenerationRequest("text", "remote:cloud"),
        GenerationRequest("text", MODEL, output_schema={"bad": float("nan")}),
    ],
)
def test_invalid_generation_request_is_refused_before_metadata_calls(
    generation: GenerationRequest,
) -> None:
    client = FakeClient()
    with pytest.raises(OllamaError):
        OllamaGenerator(settings(), client=client).generate(generation)
    assert not client.calls


def test_timeout_is_shared_across_metadata_and_generation() -> None:
    client = FakeClient()
    now = iter([0.0, 0.0, 0.1, 0.2, 1.1])
    generator = OllamaGenerator(settings(), client=client, clock=lambda: next(now))
    with pytest.raises(OllamaError, match="deadline"):
        generator.generate(GenerationRequest("text", MODEL, timeout_seconds=1))
    assert all(call[1] != "/api/generate" for call in client.calls)


def test_real_client_uses_numeric_loopback_and_never_environment_proxy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connections: list[tuple[str, int]] = []
    written: list[bytes] = []
    closed: list[bool] = []

    class FakeSocket:
        def settimeout(self, timeout: float) -> None:
            pass

        def connect(self, address: tuple[str, int]) -> None:
            connections.append(address)

        def sendall(self, data: bytes) -> None:
            written.append(data)

        def makefile(self, mode: str) -> io.BytesIO:
            return io.BytesIO(
                b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: 2\r\n\r\n{}"
            )

        def close(self) -> None:
            closed.append(True)

    monkeypatch.setattr(socket, "socket", lambda *args: FakeSocket())
    monkeypatch.setattr(
        socket, "getaddrinfo", lambda *args, **kwargs: pytest.fail("unexpected DNS")
    )
    monkeypatch.setenv("HTTP_PROXY", "http://remote.example:8080")
    assert LoopbackJSONClient("http://localhost:11434").request("GET", "/api/status", None, 5) == {}
    assert connections == [("127.0.0.1", 11434)]
    assert b"GET /api/status HTTP/1.1" in b"".join(written)
    assert closed


@pytest.mark.parametrize(
    "status,body,headers",
    [
        (302, b"{}", [("Location", "https://remote.example")]),
        (500, b'{"error":"secret"}', []),
        (200, b'{"cloud":true,"cloud":false}', []),
        (200, b'{"bad":NaN}', []),
        (200, b"[]", []),
        (200, b"broken secret JSON", []),
        (200, b"{}", [("Content-Encoding", "gzip")]),
        (200, b"{}", [("Content-Length", "99999999")]),
    ],
)
def test_client_refuses_redirects_malformed_or_oversized_responses(
    monkeypatch: pytest.MonkeyPatch,
    status: int,
    body: bytes,
    headers: list[tuple[str, str]],
) -> None:
    class FakeResponse:
        def __init__(self) -> None:
            self.status = status

        def getheaders(self) -> list[tuple[str, str]]:
            return headers

        def read(self, amount: int) -> bytes:
            return body[:amount]

        def close(self) -> None:
            pass

    monkeypatch.setattr(_LocalConnection, "request", lambda *args, **kwargs: None)
    monkeypatch.setattr(_LocalConnection, "getresponse", lambda *args: FakeResponse())
    with pytest.raises(OllamaError) as error:
        LoopbackJSONClient("http://127.0.0.1:11434").request("GET", "/api/status", None, 1)
    assert "secret" not in str(error.value)


def test_client_exposes_no_model_pull_or_arbitrary_url_operation() -> None:
    client = LoopbackJSONClient("http://127.0.0.1:11434")
    with pytest.raises(OllamaError):
        client.request("POST", "/api/pull", {"model": "missing"}, 1)
    with pytest.raises(OllamaError):
        client.request("GET", "https://remote.example", None, 1)


@pytest.mark.parametrize("index", [4, 6])
def test_model_revision_changes_are_refused_and_not_reported_as_valid(index: int) -> None:
    responses = replies()
    responses[index] = {
        "models": [{"name": MODEL, "digest": "b" * 64, "size": 100, "details": {"format": "gguf"}}]
    }
    client = FakeClient(responses)
    generator = OllamaGenerator(settings(), client=client)
    with pytest.raises(OllamaError, match="changed"):
        generator.generate(GenerationRequest("text", MODEL, model_revision=DIGEST))
    assert generator.validated_model_digest is None
    if index == 4:
        assert all(call[1] != "/api/generate" for call in client.calls)


@pytest.mark.parametrize(
    "raw",
    [
        b"HTTP/1.1 200 OK\r\nContent-Length: 100\r\nConnection: close\r\n\r\n"
        b'{"cloud":{"disabled":true}}',
        b"HTTP/1.1 200 OK\r\nContent-Length: 27\r\nTransfer-Encoding: chunked\r\n\r\n"
        b'1b\r\n{"cloud":{"disabled":true}}\r\n0\r\n\r\n',
        b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked \r\nConnection: close\r\n\r\n"
        b'{"cloud":{"disabled":true}}',
        b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\t\r\nConnection: close\r\n\r\n"
        b'{"cloud":{"disabled":true}}',
    ],
)
def test_client_refuses_incomplete_or_ambiguously_framed_wire_responses(
    monkeypatch: pytest.MonkeyPatch, raw: bytes
) -> None:
    import http.client
    import io

    class WireSocket:
        def makefile(self, mode: str) -> io.BytesIO:
            return io.BytesIO(raw)

    def respond(*args: object) -> http.client.HTTPResponse:
        response = http.client.HTTPResponse(WireSocket())  # type: ignore[arg-type]
        response.begin()
        return response

    monkeypatch.setattr(_LocalConnection, "request", lambda *args, **kwargs: None)
    monkeypatch.setattr(_LocalConnection, "getresponse", respond)
    with pytest.raises(OllamaError):
        LoopbackJSONClient("http://127.0.0.1:11434").request("GET", "/api/status", None, 1)


def test_deadline_abort_tolerates_a_concurrent_close() -> None:
    connection = _LocalConnection("http://127.0.0.1:11435", 1.0)
    closed: list[bool] = []

    class ClosingElsewhere:
        def shutdown(self, how: int) -> None:
            # The main thread closes the connection between the timer's check and its close.
            connection.sock = None

        def close(self) -> None:
            closed.append(True)

    connection.sock = cast(Any, ClosingElsewhere())
    connection.abort()
    assert closed == [True]
