"""Compute profile and role similarities with a local embedding model and a cache.

Embeddings are cached in a separate SQLite file keyed by model digest, context
size and a hash of the exact input, so the main database stays read-only and
deleting the cache only costs time.
"""

import hashlib
import sqlite3
from array import array
from collections.abc import Sequence
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from jobcopilot.llm.embeddings import Embedding, EmbeddingModel, OllamaEmbedder, cosine
from jobcopilot.llm.ollama import OllamaError
from jobcopilot.match.facts import JobFacts

MAX_JOB_CHARACTERS = 16_000


@dataclass(frozen=True)
class Instructions:
    """Prefixes a model family expects for queries and documents."""

    profile: str
    role: str
    document: str


INSTRUCTIONS = {
    "nomic-bert": Instructions("search_query: ", "search_query: ", "search_document: "),
    "qwen3": Instructions(
        "Instruct: Given a candidate's profile, retrieve job postings that suit the candidate"
        "\nQuery: ",
        "Instruct: Given a target job role, retrieve job titles for the same kind of role\nQuery: ",
        "",
    ),
}
PLAIN = Instructions("", "", "")


@dataclass(frozen=True)
class Similarities:
    profile: dict[int, float]
    role: dict[int, float]
    model: EmbeddingModel
    context: int
    truncated_jobs: int
    profile_truncated: bool


def profile_text(connection: sqlite3.Connection, roles: Sequence[str]) -> str:
    """Describe the candidate from target roles and confirmed evidence, in ID order."""
    lines = ["Target roles: " + "; ".join(roles) + "."] if roles else []
    lines += [
        str(row[0])
        for row in connection.execute(
            "SELECT text FROM evidence WHERE review_status = 'confirmed' "
            "ORDER BY CAST(substr(id, 4) AS INTEGER)"
        )
    ]
    return "\n".join(lines)


def _full_job_text(job: JobFacts) -> str:
    return f"{job.title}\n\n{job.description}"


def job_text(job: JobFacts) -> str:
    """Return the posting text to embed, cut at MAX_JOB_CHARACTERS."""
    return _full_job_text(job)[:MAX_JOB_CHARACTERS]


class EmbeddingCache:
    """Store vectors as little-endian 32-bit floats in a local SQLite file."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def _connect(self) -> sqlite3.Connection:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self._path)
        connection.execute(
            "CREATE TABLE IF NOT EXISTS embeddings (model_digest TEXT NOT NULL, "
            "num_ctx INTEGER NOT NULL, input_sha256 TEXT NOT NULL, vector BLOB NOT NULL, "
            "tokens INTEGER NOT NULL, truncated INTEGER NOT NULL, "
            "PRIMARY KEY (model_digest, num_ctx, input_sha256))"
        )
        return connection

    def embed(
        self,
        embedder: OllamaEmbedder,
        texts: Sequence[str],
        expected_digest: str | None = None,
    ) -> list[Embedding]:
        """Return embeddings in input order, computing only the missing ones."""
        model = embedder.describe()
        if expected_digest is not None and model.digest != expected_digest:
            raise OllamaError("Installed embedding model changed during similarity calculation")
        context = embedder.context
        keys = [hashlib.sha256(text.encode("utf-8")).hexdigest() for text in texts]
        found: dict[str, Embedding] = {}
        with closing(self._connect()) as connection:
            for key in dict.fromkeys(keys):
                row = connection.execute(
                    "SELECT vector, tokens, truncated FROM embeddings "
                    "WHERE model_digest = ? AND num_ctx = ? AND input_sha256 = ?",
                    (model.digest, context, key),
                ).fetchone()
                if row is not None:
                    values = array("f")
                    values.frombytes(row[0])
                    if len(values) == model.dimensions:
                        found[key] = Embedding(tuple(values), int(row[1]), bool(row[2]))
            missing = [index for index, key in enumerate(keys) if key not in found]
            unique = list(dict.fromkeys(keys[index] for index in missing))
            first_text = {keys[index]: texts[index] for index in reversed(missing)}
            computed = (
                embedder.embed_all([first_text[key] for key in unique], model.digest)
                if unique
                else []
            )
            for key, embedding in zip(unique, computed, strict=True):
                # Round to 32-bit floats now, so cached and fresh vectors are identical.
                stored = array("f", embedding.vector)
                embedding = Embedding(tuple(stored), embedding.tokens, embedding.truncated)
                found[key] = embedding
                connection.execute(
                    "INSERT OR REPLACE INTO embeddings VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        model.digest,
                        context,
                        key,
                        stored.tobytes(),
                        embedding.tokens,
                        int(embedding.truncated),
                    ),
                )
            connection.commit()
        return [found[key] for key in keys]


def compute_similarities(
    embedder: OllamaEmbedder,
    cache: EmbeddingCache,
    profile: str,
    roles: Sequence[str],
    jobs: Sequence[JobFacts],
    expected_digest: str | None = None,
) -> Similarities:
    """Embed the profile, target roles, job texts and titles, then compare them."""
    model = embedder.describe()
    if expected_digest is not None and model.digest != expected_digest:
        raise OllamaError("Installed embedding model differs from the frozen one")
    style = INSTRUCTIONS.get(model.family, PLAIN)
    documents = cache.embed(
        embedder, [style.document + job_text(job) for job in jobs], model.digest
    )
    titles = cache.embed(embedder, [style.document + job.title for job in jobs], model.digest)
    profile_embedding = cache.embed(embedder, [style.profile + profile], model.digest)[0]
    profile_vector = profile_embedding.vector
    role_vectors = [
        item.vector for item in cache.embed(embedder, [style.role + r for r in roles], model.digest)
    ]
    if embedder.describe() != model:
        raise OllamaError("Installed embedding model changed during similarity calculation")
    return Similarities(
        profile={
            job.job_id: cosine(profile_vector, document.vector)
            for job, document in zip(jobs, documents, strict=True)
        },
        role={
            job.job_id: max((cosine(vector, title.vector) for vector in role_vectors), default=0.0)
            for job, title in zip(jobs, titles, strict=True)
        },
        model=model,
        context=embedder.context,
        truncated_jobs=sum(
            document.truncated or len(_full_job_text(job)) > MAX_JOB_CHARACTERS
            for job, document in zip(jobs, documents, strict=True)
        ),
        profile_truncated=profile_embedding.truncated,
    )
