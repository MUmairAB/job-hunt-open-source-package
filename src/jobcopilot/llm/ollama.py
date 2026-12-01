"""Generate bounded text only after observable local Ollama guards pass."""

import http.client
import ipaddress
import json
import math
import re
import socket
import ssl
import threading
import time
from collections.abc import Callable
from typing import Protocol
from urllib.parse import urlsplit

from pydantic import ValidationError

from jobcopilot.config import ModelSettings
from jobcopilot.runtime import Device, DeviceSelection, GenerationRequest, GenerationResult

_MAX_REQUEST_BYTES = 1_000_000
_MAX_RESPONSE_BYTES = 4_000_000


class OllamaError(ValueError):
    """Report local setup or inference failures without private request data."""


class LocalJSONClient(Protocol):
    def request(
        self, method: str, path: str, payload: dict[str, object] | None, timeout_seconds: float
    ) -> dict[str, object]:
        """Make a bounded local JSON request without redirects or proxies."""
        ...


def _origin(endpoint: str) -> tuple[str, str, str, int]:
    if (
        not isinstance(endpoint, str)
        or any(ord(char) < 33 or ord(char) == 127 for char in endpoint)
        or "\\" in endpoint
    ):
        raise OllamaError("Ollama requires a credential-free loopback origin")
    try:
        validated = ModelSettings(endpoint=endpoint).endpoint
        parsed = urlsplit(validated)
        hostname = parsed.hostname
        if hostname is None:
            raise ValueError
        address = "127.0.0.1" if hostname == "localhost" else hostname
        if not ipaddress.ip_address(address).is_loopback or "%" in address:
            raise ValueError
        return (
            parsed.scheme,
            hostname,
            address,
            parsed.port or (443 if parsed.scheme == "https" else 80),
        )
    except (ValidationError, ValueError):
        raise OllamaError("Ollama requires a credential-free loopback origin") from None


class _LocalConnection(http.client.HTTPConnection):
    def __init__(self, endpoint: str, timeout: float) -> None:
        scheme, hostname, address, port = _origin(endpoint)
        super().__init__(hostname, port, timeout=timeout)
        self._scheme = scheme
        self._address = address
        self._timeout_seconds = timeout
        self._receiving_response = False
        self._timer: threading.Timer | None = None

    def connect(self) -> None:
        started = time.monotonic()
        address = ipaddress.ip_address(self._address)
        raw_socket = socket.socket(
            socket.AF_INET6 if address.version == 6 else socket.AF_INET, socket.SOCK_STREAM
        )
        self.sock = raw_socket
        raw_socket.settimeout(self._timeout_seconds)
        try:
            raw_socket.connect((self._address, self.port))
            if self._scheme == "https":
                remaining = self._timeout_seconds - (time.monotonic() - started)
                if remaining <= 0:
                    raise TimeoutError
                raw_socket.settimeout(remaining)
                self.sock = ssl.create_default_context().wrap_socket(
                    raw_socket, server_hostname=self.host
                )
            remaining = self._timeout_seconds - (time.monotonic() - started)
            if remaining <= 0:
                raise TimeoutError
            self._timer = threading.Timer(remaining, self.abort)
            self._timer.daemon = True
            self._timer.start()
        except (OSError, ValueError):
            self.close()
            raise

    def abort(self) -> None:
        # The deadline timer runs on its own thread; the main thread may close
        # the connection and clear self.sock at any moment, so read it once.
        sock = self.sock
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            sock.close()

    def getresponse(self) -> http.client.HTTPResponse:
        self._receiving_response = True
        try:
            return super().getresponse()
        finally:
            self._receiving_response = False

    def close(self) -> None:
        if self._receiving_response:
            return
        if self._timer is not None:
            self._timer.cancel()
        super().close()


def _pairs(items: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in items:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def _invalid_constant(value: str) -> None:
    raise ValueError


class LoopbackJSONClient:
    """Contact only a validated numeric loopback origin using the standard library."""

    def __init__(self, endpoint: str) -> None:
        _origin(endpoint)
        self._endpoint = endpoint

    def request(
        self, method: str, path: str, payload: dict[str, object] | None, timeout_seconds: float
    ) -> dict[str, object]:
        if (
            (method, path)
            not in {
                ("GET", "/api/status"),
                ("GET", "/api/tags"),
                ("POST", "/api/show"),
                ("POST", "/api/generate"),
                ("POST", "/api/embed"),
            }
            or isinstance(timeout_seconds, bool)
            or not math.isfinite(timeout_seconds)
            or not 0 < timeout_seconds <= 3600
        ):
            raise OllamaError("Unsupported local model request")
        try:
            body = (
                None
                if payload is None
                else json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
            )
            if body is not None and len(body) > _MAX_REQUEST_BYTES:
                raise OllamaError("Local model request exceeds the input limit")
        except (TypeError, ValueError, OverflowError, RecursionError):
            raise OllamaError("Invalid local model request") from None
        connection = _LocalConnection(self._endpoint, timeout_seconds)
        response: http.client.HTTPResponse | None = None
        try:
            connection.request(
                method,
                path,
                body=body,
                headers={
                    "Content-Type": "application/json",
                    "Accept-Encoding": "identity",
                    "Connection": "close",
                },
            )
            response = connection.getresponse()
            if response.status != 200:
                raise OllamaError("Local Ollama request failed; check local daemon setup")
            headers: dict[str, str] = {}
            for name, value in response.getheaders():
                key = name.lower()
                if key in headers and key in {
                    "content-length",
                    "content-encoding",
                    "transfer-encoding",
                }:
                    raise OllamaError("Invalid local model response")
                headers[key] = value
            if headers.get("content-encoding", "identity").lower() != "identity":
                raise OllamaError("Encoded local model responses are unsupported")
            length = headers.get("content-length")
            transfer = headers.get("transfer-encoding")
            # Mirror http.client exactly: it decodes chunks only for this unpadded value.
            if transfer is not None and (
                length is not None
                or transfer.lower() != "chunked"
                or getattr(response, "chunked", True) is not True
            ):
                raise OllamaError("Invalid local model response")
            if length is not None and (
                not length.isascii()
                or not length.isdigit()
                or len(length) > 10
                or int(length) > _MAX_RESPONSE_BYTES
            ):
                raise OllamaError("Local model response exceeds the size limit")
            data = response.read(_MAX_RESPONSE_BYTES + 1)
            if len(data) > _MAX_RESPONSE_BYTES:
                raise OllamaError("Local model response exceeds the size limit")
            if length is not None and len(data) != int(length):
                raise OllamaError("Local model response was incomplete")
            value = json.loads(data, object_pairs_hook=_pairs, parse_constant=_invalid_constant)
            if not isinstance(value, dict):
                raise OllamaError("Invalid local model response")
            return value
        except OllamaError:
            raise
        except (OSError, http.client.HTTPException, ValueError, TypeError, RecursionError):
            raise OllamaError("Local model connection or response failed") from None
        finally:
            try:
                if response is not None:
                    response.close()
            finally:
                connection.close()


def _object(value: object) -> dict[str, object]:
    if not isinstance(value, dict) or any(not isinstance(key, str) for key in value):
        raise OllamaError("Invalid local model metadata")
    return value


def _local_metadata(metadata: dict[str, object]) -> None:
    for key in ("remote_host", "remote_model"):
        if key in metadata and metadata[key] != "":
            raise OllamaError("Remote or ambiguous model metadata is prohibited")


class OllamaGenerator:
    """Implement Generator with installed-model and daemon cloud-disable checks."""

    def __init__(
        self,
        settings: ModelSettings,
        *,
        client: LocalJSONClient | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        _origin(settings.endpoint)
        if settings.backend != "ollama":
            raise OllamaError("Select the Ollama backend explicitly")
        if settings.device != Device.AUTO:
            raise OllamaError("Ollama adapter supports server-managed auto placement only")
        if not settings.allow_cpu_fallback:
            raise OllamaError("Server-managed placement requires explicit CPU fallback permission")
        self._settings = settings.model_copy(deep=True)
        self._client = client if client is not None else LoopbackJSONClient(settings.endpoint)
        self._clock = clock
        self._validated_model_digest: str | None = None

    @property
    def validated_model_digest(self) -> str | None:
        """Return the digest checked during the most recent generation preflight."""
        return self._validated_model_digest

    def generate(self, request: GenerationRequest) -> GenerationResult:
        """Check locality before sending any prompt, then enforce generation limits."""
        self._validated_model_digest = None
        try:
            ModelSettings(model=request.model)
            if (
                not isinstance(request.text, str)
                or not request.text.strip()
                or len(request.text.encode("utf-8")) > 500_000
            ):
                raise ValueError
            if self._settings.model is not None and request.model != self._settings.model:
                raise ValueError
            if request.output_schema is not None:
                encoded_schema = json.dumps(request.output_schema, allow_nan=False).encode("utf-8")
                if len(encoded_schema) > 100_000 or not isinstance(request.output_schema, dict):
                    raise ValueError
        except (ValidationError, TypeError, ValueError, OverflowError, RecursionError):
            raise OllamaError("Invalid or oversized generation request") from None
        deadline = self._clock() + request.timeout_seconds

        def call(
            method: str, path: str, payload: dict[str, object] | None = None
        ) -> dict[str, object]:
            remaining = deadline - self._clock()
            if remaining <= 0:
                raise OllamaError("Local generation deadline exhausted")
            try:
                result = self._client.request(method, path, payload, remaining)
            except (OSError, ValueError):
                raise OllamaError(
                    "Local model request failed; verify local-only daemon setup"
                ) from None
            if self._clock() >= deadline:
                raise OllamaError("Local generation deadline exhausted")
            return _object(result)

        def require_cloud_disabled() -> None:
            status = call("GET", "/api/status")
            cloud = status.get("cloud")
            if not isinstance(cloud, dict) or cloud.get("disabled") is not True:
                raise OllamaError(
                    "Disable Ollama cloud features and restart a daemon exposing cloud status"
                )

        require_cloud_disabled()
        tags = call("GET", "/api/tags").get("models")
        if not isinstance(tags, list):
            raise OllamaError("Invalid installed-model inventory")
        matches: list[dict[str, object]] = []
        for item in tags:
            tag = _object(item)
            if tag.get("name") == request.model:
                matches.append(tag)
        if len(matches) != 1:
            raise OllamaError("Choose an exact installed local model tag")
        tag = matches[0]
        _local_metadata(tag)
        digest = tag.get("digest")
        size = tag.get("size")
        if (
            not isinstance(digest, str)
            or re.fullmatch(r"[a-f0-9]{64}", digest) is None
            or type(size) is not int
            or size <= 0
            or _object(tag.get("details")).get("format") != "gguf"
        ):
            raise OllamaError("Installed local GGUF model metadata is required")
        if request.model_revision is not None and request.model_revision != digest:
            raise OllamaError("Installed model revision does not match the requested digest")
        details = call("POST", "/api/show", {"model": request.model})
        _local_metadata(details)
        capabilities = details.get("capabilities")
        if (
            _object(details.get("details")).get("format") != "gguf"
            or not isinstance(capabilities, list)
            or "completion" not in capabilities
        ):
            raise OllamaError("A local GGUF completion model is required")
        # Declared thinking options must include False. Without that metadata, the
        # request still disables thinking and the response check refuses any reasoning.
        if "thinking" in capabilities and "thinking" in details:
            values = _object(details.get("thinking")).get("values")
            if not isinstance(values, list) or not any(value is False for value in values):
                raise OllamaError("Choose a model that supports disabling thinking")

        def require_unchanged_inventory() -> None:
            inventory = call("GET", "/api/tags").get("models")
            if not isinstance(inventory, list):
                raise OllamaError("Invalid installed-model inventory")
            current = [_object(item) for item in inventory]
            matches = [item for item in current if item.get("name") == request.model]
            if len(matches) != 1:
                raise OllamaError("Installed model changed during generation")
            actual = matches[0]
            _local_metadata(actual)
            if (
                actual.get("digest") != digest
                or actual.get("size") != size
                or _object(actual.get("details")).get("format") != "gguf"
            ):
                raise OllamaError("Installed model changed during generation")

        require_cloud_disabled()
        require_unchanged_inventory()
        payload: dict[str, object] = {
            "model": request.model,
            "prompt": request.text,
            "stream": False,
            "think": False,
            "keep_alive": 0,
            "truncate": False,
            "shift": False,
            "options": {"num_predict": request.max_output_tokens, "temperature": 0, "seed": 0},
        }
        if request.output_schema is not None:
            payload["format"] = request.output_schema
        generated = call("POST", "/api/generate", payload)
        _local_metadata(generated)
        text = generated.get("response")
        count = generated.get("eval_count")
        if (
            generated.get("model") != request.model
            or generated.get("done") is not True
            or generated.get("done_reason") != "stop"
            or not isinstance(text, str)
            or not text.strip()
            or generated.get("thinking", "") != ""
            or text.lstrip().startswith("<think>")
            or type(count) is not int
            or not 0 <= count <= request.max_output_tokens
        ):
            raise OllamaError("Local generation was incomplete or violated the response contract")
        require_unchanged_inventory()
        self._validated_model_digest = digest
        return GenerationResult(
            text=text,
            model=request.model,
            device=DeviceSelection(requested=Device.AUTO, selected=None, observed=None),
        )
