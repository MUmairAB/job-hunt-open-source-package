"""Embed text with an installed local Ollama model after locality checks.

The checks mirror generation: the daemon must report cloud features disabled,
the model must be one exact installed GGUF tag with a digest, and it must
declare the embedding capability. The installed digest is checked again after
a batch, so one batch never mixes model revisions.
"""

import math
import re
from collections.abc import Sequence
from dataclasses import dataclass

from pydantic import ValidationError

from jobcopilot.config import ModelSettings
from jobcopilot.llm.ollama import (
    LocalJSONClient,
    LoopbackJSONClient,
    OllamaError,
    _local_metadata,
    _object,
    _origin,
)
from jobcopilot.runtime import Device

MAX_INPUT_BYTES = 200_000


@dataclass(frozen=True)
class EmbeddingModel:
    name: str
    digest: str
    family: str
    context_length: int
    dimensions: int


@dataclass(frozen=True)
class Embedding:
    vector: tuple[float, ...]
    tokens: int
    truncated: bool


class OllamaEmbedder:
    """Embed one text per request so truncation is visible for each input."""

    def __init__(
        self,
        settings: ModelSettings,
        model: str,
        *,
        client: LocalJSONClient | None = None,
        max_context: int = 8192,
        timeout_seconds: float = 120.0,
    ) -> None:
        _origin(settings.endpoint)
        if settings.backend != "ollama":
            raise OllamaError("Select the Ollama backend explicitly")
        if settings.device != Device.AUTO or not settings.allow_cpu_fallback:
            raise OllamaError("Server-managed placement requires auto device and CPU fallback")
        try:
            ModelSettings(embedding_model=model)
        except ValidationError:
            raise OllamaError("Choose an installed local embedding model") from None
        if not 128 <= max_context <= 131_072 or not 0 < timeout_seconds <= 3600:
            raise OllamaError("Invalid embedding limits")
        self._model = model
        self._client = client if client is not None else LoopbackJSONClient(settings.endpoint)
        self._max_context = max_context
        self._timeout = timeout_seconds
        self._described: EmbeddingModel | None = None

    def _call(self, method: str, path: str, payload: dict[str, object] | None) -> dict[str, object]:
        try:
            return _object(self._client.request(method, path, payload, self._timeout))
        except OllamaError:
            raise
        except (OSError, ValueError):
            raise OllamaError("Local embedding request failed; check the local daemon") from None

    def _installed(self) -> dict[str, object]:
        status = self._call("GET", "/api/status", None)
        cloud = status.get("cloud")
        if not isinstance(cloud, dict) or cloud.get("disabled") is not True:
            raise OllamaError("Disable Ollama cloud features and restart the daemon")
        tags = self._call("GET", "/api/tags", None).get("models")
        if not isinstance(tags, list):
            raise OllamaError("Invalid installed-model inventory")
        matches = [_object(item) for item in tags if _object(item).get("name") == self._model]
        if len(matches) != 1:
            raise OllamaError("Choose an exact installed local embedding model tag")
        tag = matches[0]
        _local_metadata(tag)
        digest = tag.get("digest")
        if (
            not isinstance(digest, str)
            or re.fullmatch(r"[a-f0-9]{64}", digest) is None
            or _object(tag.get("details")).get("format") != "gguf"
        ):
            raise OllamaError("Installed local GGUF model metadata is required")
        return tag

    def describe(self) -> EmbeddingModel:
        """Check locality and capabilities, and report the model's limits."""
        tag = self._installed()
        details = self._call("POST", "/api/show", {"model": self._model})
        _local_metadata(details)
        capabilities = details.get("capabilities")
        info = _object(details.get("model_info"))
        family = _object(details.get("details")).get("family")
        if (
            not isinstance(capabilities, list)
            or "embedding" not in capabilities
            or _object(details.get("details")).get("format") != "gguf"
            or not isinstance(family, str)
        ):
            raise OllamaError("A local GGUF embedding model is required")
        context = info.get(f"{family}.context_length")
        dimensions = info.get(f"{family}.embedding_length")
        if (
            type(context) is not int
            or type(dimensions) is not int
            or context <= 0
            or dimensions <= 0
        ):
            raise OllamaError("Embedding model metadata lacks its context or dimensions")
        self._described = EmbeddingModel(
            name=self._model,
            digest=str(tag["digest"]),
            family=family,
            context_length=context,
            dimensions=dimensions,
        )
        return self._described

    @property
    def context(self) -> int:
        """Return the context window used for each request."""
        model = self._described or self.describe()
        return min(model.context_length, self._max_context)

    def embed_all(
        self, texts: Sequence[str], expected_digest: str | None = None
    ) -> list[Embedding]:
        """Embed texts in order; inputs that fill the context are marked truncated.

        Some model families report one token fewer than the context when they
        truncate, so an input reaching the context minus one counts as truncated.
        With `expected_digest`, a different installed model is refused.
        """
        model = self.describe()
        if expected_digest is not None and model.digest != expected_digest:
            raise OllamaError("Installed embedding model changed during the batch")
        context = min(model.context_length, self._max_context)
        results = []
        for text in texts:
            if not isinstance(text, str) or not text.strip():
                raise OllamaError("Embedding input must be nonempty text")
            if len(text.encode("utf-8")) > MAX_INPUT_BYTES:
                raise OllamaError("Embedding input exceeds the size limit")
            response = self._call(
                "POST",
                "/api/embed",
                {
                    "model": self._model,
                    "input": [text],
                    "truncate": True,
                    "keep_alive": "5m",
                    "options": {"num_ctx": context},
                },
            )
            _local_metadata(response)
            vectors = response.get("embeddings")
            tokens = response.get("prompt_eval_count")
            if (
                response.get("model") != self._model
                or not isinstance(vectors, list)
                or len(vectors) != 1
                or not isinstance(vectors[0], list)
                or len(vectors[0]) != model.dimensions
                or type(tokens) is not int
                or tokens < 0
            ):
                raise OllamaError("Local embedding violated the response contract")
            vector = []
            for value in vectors[0]:
                if isinstance(value, bool) or not isinstance(value, int | float):
                    raise OllamaError("Local embedding violated the response contract")
                if not math.isfinite(value):
                    raise OllamaError("Local embedding violated the response contract")
                vector.append(float(value))
            results.append(Embedding(tuple(vector), tokens, tokens >= context - 1))
        if str(self._installed()["digest"]) != model.digest:
            raise OllamaError("Installed embedding model changed during the batch")
        return results


def cosine(left: Sequence[float], right: Sequence[float]) -> float:
    """Return cosine similarity; a zero vector has similarity 0."""
    if len(left) != len(right):
        raise ValueError("Vectors differ in length")
    dot = sum(a * b for a, b in zip(left, right, strict=True))
    norm = math.sqrt(sum(a * a for a in left)) * math.sqrt(sum(b * b for b in right))
    return dot / norm if norm else 0.0
