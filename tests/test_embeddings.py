"""Check the local embedding adapter, the vector cache and similarity scores offline."""

import math
from dataclasses import replace
from pathlib import Path

import pytest

from jobcopilot.config import ModelSettings
from jobcopilot.llm.embeddings import OllamaEmbedder, cosine
from jobcopilot.llm.ollama import OllamaError
from jobcopilot.match.facts import JobFacts
from jobcopilot.match.similarity import EmbeddingCache, compute_similarities, job_text

MODEL = "synthetic-embed:small"
DIGEST = "b" * 64
SETTINGS = ModelSettings(backend="ollama", allow_cpu_fallback=True)


def vector_for(text: str) -> list[float]:
    """Give each text a fixed direction: shared words make vectors closer."""
    words = text.casefold().split()
    return [
        float(sum("python" in word for word in words)) + 0.1,
        float(sum("sales" in word for word in words)) + 0.1,
        float(len(words) % 3) + 0.1,
    ]


class FakeDaemon:
    def __init__(self, family: str = "nomic-bert", context: int = 64) -> None:
        self.family = family
        self.context = context
        self.digests = [DIGEST]
        self.capabilities = ["embedding"]
        self.cloud = {"disabled": True}
        self.embedded: list[str] = []
        self.payloads: list[dict[str, object]] = []
        self.bad_vector: object = None

    def request(
        self, method: str, path: str, payload: dict[str, object] | None, timeout_seconds: float
    ) -> dict[str, object]:
        if path == "/api/status":
            return {"cloud": self.cloud}
        if path == "/api/tags":
            digest = self.digests.pop(0) if len(self.digests) > 1 else self.digests[0]
            return {"models": [{"name": MODEL, "digest": digest, "details": {"format": "gguf"}}]}
        if path == "/api/show":
            return {
                "capabilities": self.capabilities,
                "details": {"format": "gguf", "family": self.family},
                "model_info": {
                    f"{self.family}.context_length": self.context,
                    f"{self.family}.embedding_length": 3,
                },
            }
        assert path == "/api/embed" and payload is not None
        self.payloads.append(payload)
        text = payload["input"][0]  # type: ignore[index]
        self.embedded.append(str(text))
        vector = self.bad_vector if self.bad_vector is not None else vector_for(str(text))
        return {"model": MODEL, "embeddings": [vector], "prompt_eval_count": len(str(text).split())}


def test_embedding_checks_locality_and_marks_truncation() -> None:
    daemon = FakeDaemon(context=4)
    embedder = OllamaEmbedder(SETTINGS, MODEL, client=daemon, max_context=8192)
    model = embedder.describe()
    assert (model.digest, model.family, model.context_length, model.dimensions) == (
        DIGEST,
        "nomic-bert",
        4,
        3,
    )
    short, long = embedder.embed_all(["python code", "one two three four five"])
    assert short.tokens == 2 and not short.truncated
    assert long.truncated
    assert daemon.payloads[0]["truncate"] is True
    assert daemon.payloads[0]["options"] == {"num_ctx": 4}


@pytest.mark.parametrize(
    "change,message",
    [
        (lambda daemon: setattr(daemon, "cloud", {"disabled": False}), "cloud"),
        (lambda daemon: setattr(daemon, "capabilities", ["completion"]), "embedding model"),
        (lambda daemon: setattr(daemon, "bad_vector", [1.0, 2.0]), "response contract"),
        (lambda daemon: setattr(daemon, "bad_vector", [1.0, math.inf, 2.0]), "response contract"),
        (lambda daemon: setattr(daemon, "bad_vector", [True, 1.0, 2.0]), "response contract"),
        (lambda daemon: setattr(daemon, "digests", [DIGEST, "c" * 64]), "changed"),
    ],
)
def test_embedding_refuses_unsafe_or_invalid_responses(change: object, message: str) -> None:
    daemon = FakeDaemon()
    change(daemon)  # type: ignore[operator]
    with pytest.raises(OllamaError, match=message):
        OllamaEmbedder(SETTINGS, MODEL, client=daemon).embed_all(["python"])


def test_embedder_requires_explicit_local_settings() -> None:
    with pytest.raises(OllamaError):
        OllamaEmbedder(ModelSettings(), MODEL, client=FakeDaemon())
    with pytest.raises(OllamaError):
        OllamaEmbedder(SETTINGS, "model:cloud", client=FakeDaemon())
    with pytest.raises(OllamaError):
        OllamaEmbedder(SETTINGS, MODEL, client=FakeDaemon()).embed_all([" "])


def test_cache_reuses_vectors_per_model_digest(tmp_path: Path) -> None:
    daemon = FakeDaemon()
    embedder = OllamaEmbedder(SETTINGS, MODEL, client=daemon)
    cache = EmbeddingCache(tmp_path / "cache.sqlite3")
    first = cache.embed(embedder, ["python", "sales", "python"])
    assert daemon.embedded == ["python", "sales"]
    again = cache.embed(embedder, ["sales", "python"])
    assert daemon.embedded == ["python", "sales"]
    assert again[1].vector == pytest.approx(first[0].vector)
    daemon.digests = ["c" * 64]
    cache.embed(embedder, ["python"])
    assert daemon.embedded == ["python", "sales", "python"]


JOB = JobFacts(
    job_id=1,
    company_id=1,
    company="Example",
    title="Python Engineer",
    location=None,
    description="Write python services.",
    extracted=False,
    seniority=None,
    remote_type=None,
    visa=None,
    locations=(),
    years_min=None,
    years_max=None,
    requirements=(),
    requirement_source="scan",
    unrecognized=(),
)


def test_similarities_use_family_prefixes(tmp_path: Path) -> None:
    daemon = FakeDaemon()
    embedder = OllamaEmbedder(SETTINGS, MODEL, client=daemon)
    jobs = [JOB, replace(JOB, job_id=2, title="Sales Lead", description="Sell sales plans.")]
    scores = compute_similarities(
        embedder, EmbeddingCache(tmp_path / "c.sqlite3"), "python python", ["Python dev"], jobs
    )
    assert scores.profile[1] > scores.profile[2]
    assert scores.role[1] > scores.role[2]
    assert "search_query: python python" in daemon.embedded
    assert "search_document: " + job_text(JOB) in daemon.embedded
    assert scores.model.family == "nomic-bert" and scores.truncated_jobs == 0


def test_cosine() -> None:
    assert cosine([1.0, 0.0], [1.0, 0.0]) == pytest.approx(1.0)
    assert cosine([0.0, 0.0], [1.0, 0.0]) == 0.0
    with pytest.raises(ValueError):
        cosine([1.0], [1.0, 2.0])
