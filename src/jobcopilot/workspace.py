"""Connect the local interface to private records and bounded model operations."""

import hashlib
import html
import json
import re
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, replace
from datetime import UTC, date, datetime
from typing import Any
from uuid import uuid4

from jobcopilot.agent import AgentLoop, SQLiteToolContext, ToolRegistry
from jobcopilot.agent.loop import TraceEvent
from jobcopilot.agent.tools import DraftDocumentRequest, DraftDocumentResult, numeric_id
from jobcopilot.apply.answer_bank import read_approved_scalar_attestation
from jobcopilot.config import Settings
from jobcopilot.db import (
    connect_database,
    get_database_version,
    latest_schema_version,
    migrate_database,
)
from jobcopilot.draft import write_draft
from jobcopilot.draft.schema import (
    ApprovedAnswer,
    DraftContext,
    DraftEvidence,
    DraftRequest,
)
from jobcopilot.graph.skills import build_graph
from jobcopilot.ingest.normalize import canonicalize_url
from jobcopilot.ingest.repository import ingest_postings
from jobcopilot.llm.ollama import OllamaGenerator
from jobcopilot.llm.session import PinnedGenerator
from jobcopilot.match.facts import extractor_versions, load_job_facts
from jobcopilot.match.gaps import gap_report
from jobcopilot.match.referrals import referrers_for_company
from jobcopilot.match.scorer import rank_jobs
from jobcopilot.profile.evidence import evidence_label
from jobcopilot.runtime import Generator
from jobcopilot.sources.capture import (
    CapturedPage,
    CaptureError,
    ReviewedPosting,
    read_captured_page,
    reviewed_raw_posting,
)
from jobcopilot.tracker.store import follow_ups, list_unresolved_messages
from jobcopilot.ui.pairing import (
    find_extension_client,
    record_extension_use,
    redeem_pairing_code,
    revoke_extension_token,
)
from jobcopilot.voice import VoiceService
from jobcopilot.voice.adapters import EspeakSynthesizer, WhisperCppTranscriber
from jobcopilot.workspace_filters import JobFilters, work_type


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def _markdown(value: object) -> str:
    text = html.escape(str(value), quote=True)
    return re.sub(r"([\\`*_{}\[\]()#+.!|>~-])", r"\\\1", text).replace("\n", " ")


class Workspace:
    """Use independent connections for views and serialize private inference work."""

    def __init__(
        self,
        settings: Settings,
        generator_factory: Callable[[], Generator] | None = None,
        voice_service: VoiceService | None = None,
    ) -> None:
        self.settings = settings.model_copy(deep=True)
        self.generator_factory = generator_factory
        self.voice_service = voice_service
        self._busy = threading.Lock()
        self._ranking_lock = threading.Lock()
        self._ranking: tuple[tuple[int, ...], list[dict[str, Any]]] | None = None

    @contextmanager
    def _connection(
        self, *, write: bool = False, migrate: bool = True
    ) -> Iterator[sqlite3.Connection]:
        connection = connect_database(
            self.settings.database_path, read_only=not write, must_exist=True
        )
        try:
            if write and migrate:
                migrate_database(connection)
            elif get_database_version(connection) != latest_schema_version():
                raise ValueError("Initialize or upgrade the local database first")
            yield connection
        finally:
            connection.close()

    @contextmanager
    def _inference(self) -> Iterator[None]:
        if not self._busy.acquire(blocking=False):
            raise ValueError("A local model operation is already running")
        try:
            yield
        finally:
            self._busy.release()

    def _generator(self) -> PinnedGenerator:
        if not self.settings.models.model:
            raise ValueError("Configure an installed local model first")
        generator = (
            self.generator_factory()
            if self.generator_factory is not None
            else OllamaGenerator(self.settings.models)
        )
        return PinnedGenerator(generator)

    def _version(self, connection: sqlite3.Connection) -> str | None:
        selected = self.settings.match.extractor_version
        versions = extractor_versions(connection)
        if selected is None and len(versions) > 1:
            raise ValueError("Select one extraction version first")
        return selected or (versions[0] if versions else None)

    def session_info(self) -> dict[str, Any]:
        voice = self.settings.voice
        return {
            "mode": "manual",
            "configured_mode": self.settings.application.mode,
            "model": {
                "configured": bool(self.settings.models.model),
                "backend": self.settings.models.backend,
            },
            "voice": {
                "enabled": voice.enabled,
                "transcription_configured": bool(
                    self.voice_service
                    or (voice.transcription_executable and voice.transcription_model_path)
                ),
                "synthesis_configured": bool(
                    voice.spoken_replies and (self.voice_service or voice.synthesis_executable)
                ),
                "max_recording_seconds": voice.max_recording_seconds,
            },
        }

    def _storage_state(self) -> tuple[int, ...]:
        """Identify the stored data, so a cached ranking is reused only while it is current.

        The header's file change counter rises with every committed write in
        SQLite's default rollback journal; size and modification times also cover
        a write-ahead log, which does not update that counter.
        """
        path = self.settings.database_path
        with path.open("rb") as stream:
            header = stream.read(28)
        state = [int.from_bytes(header[24:28], "big")]
        for candidate in (path, path.with_name(path.name + "-wal")):
            try:
                stat = candidate.stat()
            except FileNotFoundError:
                continue
            state.extend((stat.st_mtime_ns, stat.st_size))
        return tuple(state)

    def _ranked(self, connection: sqlite3.Connection) -> list[dict[str, Any]]:
        """Return every open job ranked, recomputing only after the data changes.

        Ranking every job is the slow part of a search, and a filter change asks
        for the same ranking again. Callers must not modify the returned items.
        """
        state = self._storage_state()
        with self._ranking_lock:
            if self._ranking is not None and self._ranking[0] == state:
                return self._ranking[1]
        ranked = self._jobs(connection)
        with self._ranking_lock:
            self._ranking = (state, ranked)
        return ranked

    def _jobs(self, connection: sqlite3.Connection) -> list[dict[str, Any]]:
        facts = load_job_facts(connection, extractor_version=self._version(connection))
        matches = rank_jobs(
            facts, build_graph(connection, facts), self.settings.target, self.settings.match
        )
        records = {
            int(row["id"]): dict(row)
            for row in connection.execute(
                "SELECT jobs.*, companies.name AS company FROM jobs "
                "JOIN companies ON companies.id = jobs.company_id WHERE jobs.status = 'open'"
            )
        }
        remote_types = {fact.job_id: fact.remote_type for fact in facts}
        return [
            dict(
                records[item.job_id],
                match=asdict(item),
                work_type=work_type(
                    remote_types.get(item.job_id) or records[item.job_id]["remote_type"],
                    records[item.job_id]["location"],
                ),
            )
            for item in matches
        ]

    @staticmethod
    def _search(
        ranked: list[dict[str, Any]], query: str, filters: JobFilters
    ) -> list[dict[str, Any]]:
        wanted = query.casefold()
        return [
            item
            for item in ranked
            if (
                wanted in item["title"].casefold()
                or wanted in item["company"].casefold()
                or any(
                    wanted in skill["skill"].casefold()
                    for skill in (*item["match"]["matched"], *item["match"]["missing"])
                )
            )
            and filters.accepts(item)
        ]

    def jobs(
        self, query: str, limit: int, filters: JobFilters | None = None
    ) -> list[dict[str, Any]]:
        """Rank open jobs, keeping those that match the search and the chosen filters."""
        if len(query) > 200 or type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("Invalid job search")
        with self._connection() as connection:
            return self._search(self._ranked(connection), query, filters or JobFilters())[:limit]

    def job_facets(self, query: str = "", filters: JobFilters | None = None) -> dict[str, Any]:
        """Count all open jobs, the ones the search and filters keep, and each filter's choices."""
        if len(query) > 200:
            raise ValueError("Invalid job search")
        with self._connection() as connection:
            # Rank once: the summary and the kept roles come from the same ranking.
            every = self._ranked(connection)
        chosen = filters or JobFilters()
        kept = self._search(every, query, chosen)
        # Each menu counts the roles the other choices keep, so a number beside an
        # option is what the list shows when that option is picked. Every employer
        # stays listed, so a chosen one never disappears from its menu.
        employers = {item["company"]: 0 for item in every}
        for item in self._search(every, query, replace(chosen, employer="")):
            employers[item["company"]] += 1
        work_types = {"remote": 0, "hybrid": 0, "onsite": 0, "unknown": 0}
        for item in self._search(every, query, replace(chosen, work_type="")):
            work_types[item["work_type"] or "unknown"] += 1
        return {
            "total": len(every),
            "matching": len(kept),
            "passing": sum(item["match"]["passed_filters"] for item in kept),
            "employers": [
                {"name": name, "count": count}
                for name, count in sorted(employers.items(), key=lambda pair: pair[0].casefold())
            ],
            "work_types": work_types,
        }

    def _job(self, connection: sqlite3.Connection, job_id: int) -> dict[str, Any]:
        row = connection.execute(
            "SELECT jobs.*, companies.name AS company FROM jobs "
            "JOIN companies ON companies.id = jobs.company_id WHERE jobs.id = ?",
            (job_id,),
        ).fetchone()
        if row is None:
            raise ValueError("Unknown saved job")
        return dict(row)

    def job(self, job_id: int) -> dict[str, Any]:
        """Return a saved job with its fit, what the posting asks for and known contacts."""
        with self._connection() as connection:
            item = self._job(connection, job_id)
            facts = load_job_facts(connection, [job_id], self._version(connection))
            item["match"] = asdict(
                rank_jobs(
                    facts, build_graph(connection, facts), self.settings.target, self.settings.match
                )[0]
            )
            fact = facts[0]
            item["posting"] = {
                "extracted": fact.extracted,
                "requirement_source": fact.requirement_source,
                "requirements": [
                    {"skill": requirement.name, "level": requirement.level}
                    for requirement in fact.requirements
                ],
                "unrecognized": list(fact.unrecognized),
                "seniority": fact.seniority,
                "remote_type": fact.remote_type,
                "visa": fact.visa,
                "locations": list(fact.locations),
                "years_min": fact.years_min,
                "years_max": fact.years_max,
            }
            item["referrers"] = [
                asdict(referrer)
                for referrer in referrers_for_company(connection, item["company_id"], True)[:10]
            ]
            item["evidence"] = self._evidence_cited(connection, item["match"])
            return item

    # Extension requests never migrate storage: `jhc serve` and `jhc init` do that,
    # and an unpaired caller must not be able to change the schema.
    def pair_extension(self, code: str, origin: str) -> str:
        """Redeem a pairing code for the extension at this origin."""
        with self._connection(write=True, migrate=False) as connection:
            return redeem_pairing_code(connection, code, origin)

    def authorize_extension(self, token: str, origin: str) -> bool:
        """Accept a paired extension token from its own origin."""
        with self._connection() as connection:
            client_id = find_extension_client(connection, token, origin)
        if client_id is None:
            return False
        with self._connection(write=True, migrate=False) as connection:
            record_extension_use(connection, client_id)
        return True

    def unpair_extension(self, token: str, origin: str) -> bool:
        """Revoke the calling extension's own token."""
        with self._connection(write=True, migrate=False) as connection:
            return revoke_extension_token(connection, token, origin)

    def extension_job(self, job_id: int) -> dict[str, Any]:
        """Summarize one saved job's fit and contacts for the extension popup."""
        with self._connection() as connection:
            item = self._job(connection, job_id)
            facts = load_job_facts(connection, [job_id], self._version(connection))
            result = rank_jobs(
                facts, build_graph(connection, facts), self.settings.target, self.settings.match
            )[0]
            referrers = referrers_for_company(connection, item["company_id"], True)
            evidence = self._evidence_cited(connection, asdict(result))
        return {
            "job_id": job_id,
            "title": item["title"],
            "company": item["company"],
            "location": item["location"],
            "url": item["url_canonical"],
            "status": item["status"],
            "extracted": facts[0].extracted,
            "match": asdict(result),
            "referrers": [asdict(referrer) for referrer in referrers[:10]],
            "evidence": evidence,
        }

    def preview_capture(self, page: CapturedPage) -> dict[str, Any]:
        """Read a captured tab and report whether its address is already saved."""
        preview = read_captured_page(page)
        saved = None
        try:
            canonical = canonicalize_url(preview.url)
        except ValueError:
            canonical = None
        if canonical is not None:
            with self._connection() as connection:
                row = connection.execute(
                    "SELECT id FROM jobs WHERE url_canonical = ?", (canonical,)
                ).fetchone()
            saved = None if row is None else self.extension_job(int(row[0]))
        return {"preview": asdict(preview), "saved": saved}

    def save_posting(self, fields: ReviewedPosting) -> dict[str, Any]:
        """Store reviewed fields through the pasted-text import and summarize the job."""
        posting = reviewed_raw_posting(fields)
        # Fail before writing when matching cannot summarize the saved job.
        with self._connection() as connection:
            self._version(connection)
        with self._connection(write=True, migrate=False) as connection:
            try:
                ingest_postings(connection, [posting])
                connection.commit()
            except BaseException:
                connection.rollback()
                raise
            row = connection.execute(
                "SELECT job_sources.job_id FROM job_sources JOIN raw_postings "
                "ON raw_postings.id = job_sources.raw_posting_id "
                "WHERE raw_postings.source = 'paste' AND raw_postings.source_id = ? "
                "ORDER BY raw_postings.id DESC LIMIT 1",
                (posting.source_id,),
            ).fetchone()
        if row is None:
            raise CaptureError("The posting was not saved; check its address, title and employer.")
        return self.extension_job(int(row[0]))

    def application_packet(self, job_id: int) -> dict[str, Any]:
        """Collect current application drafts for manual review."""
        from jobcopilot.apply.manual import prepare_manual_packet

        return asdict(prepare_manual_packet(self.settings, job_id))

    def evidence(self) -> list[dict[str, Any]]:
        with self._connection() as connection:
            return [
                dict(row, label=evidence_label(row["source"], row["context"], row["text"]))
                for row in connection.execute(
                    "SELECT id, source, text, context, url, date, review_status FROM evidence "
                    "WHERE review_status IN ('confirmed', 'pending') ORDER BY id"
                )
            ]

    def _evidence_cited(
        self, connection: sqlite3.Connection, match: dict[str, Any]
    ) -> dict[str, dict[str, str]]:
        """Describe each evidence item a match cites, keyed by its ID."""
        wanted = sorted(
            {evidence_id for skill in match["matched"] for evidence_id in skill["evidence_ids"]}
        )
        described: dict[str, dict[str, str]] = {}
        for start in range(0, len(wanted), 500):
            chunk = wanted[start : start + 500]
            placeholders = ",".join("?" for _ in chunk)
            for row in connection.execute(
                f"SELECT id, source, context, text FROM evidence WHERE id IN ({placeholders})",
                chunk,
            ):
                described[str(row["id"])] = {
                    "source": str(row["source"]),
                    "label": evidence_label(row["source"], row["context"], row["text"]),
                    "text": str(row["text"]),
                }
        return described

    def _tracker(self, connection: sqlite3.Connection) -> dict[str, Any]:
        applications = [
            dict(row)
            for row in connection.execute(
                "SELECT a.id, a.job_id, COALESCE(a.company,c.name) AS company, "
                "COALESCE(a.title,j.title) AS title, a.status, a.mode, a.applied_at, a.channel "
                "FROM applications a LEFT JOIN jobs j ON j.id=a.job_id "
                "LEFT JOIN companies c ON c.id=j.company_id ORDER BY a.id DESC"
            )
        ]
        return {
            "applications": applications,
            "reminders": [
                dict(asdict(item), silent_days=days)
                for item, days in follow_ups(
                    connection, date.today(), self.settings.tracker.follow_up_days
                )
            ],
            "unresolved": list_unresolved_messages(connection),
        }

    def tracker(self) -> dict[str, Any]:
        with self._connection() as connection:
            return self._tracker(connection)

    def ask(self, question: str) -> dict[str, Any]:
        with self._inference(), self._connection(write=True) as connection:
            run_id = uuid4().hex
            started = time.monotonic()
            model = self.settings.models.model or "unconfigured"
            connection.execute(
                "INSERT INTO agent_runs(run_id,question,started_at,status,model) "
                "VALUES(?,?,?,'running',?)",
                (run_id, question, _now(), model),
            )
            connection.commit()
            generator: PinnedGenerator | None = None

            def trace(event: TraceEvent) -> None:
                connection.execute(
                    "INSERT INTO tool_calls(run_id,tool,args_json,result_summary,"
                    "latency_ms,error,step) "
                    "VALUES(?,?,?,?,?,?,?)",
                    (
                        run_id,
                        event.tool,
                        _json(event.arguments),
                        event.result_summary,
                        event.latency_ms,
                        event.error,
                        event.step,
                    ),
                )
                connection.commit()

            try:
                generator = self._generator()

                def draft_document(
                    request: DraftDocumentRequest, timeout_seconds: float
                ) -> DraftDocumentResult:
                    assert generator is not None
                    result = self._draft(
                        connection,
                        numeric_id(request.job_id, "J"),
                        DraftRequest(kind=request.kind, question=request.question),
                        generator,
                        timeout_seconds,
                    )
                    return DraftDocumentResult(
                        draft_id=result.draft_id,
                        draft=result.draft.model_copy(update={"job_id": request.job_id}),
                    )

                answer = AgentLoop(
                    generator,
                    ToolRegistry(
                        SQLiteToolContext(connection, self._version(connection)),
                        draft_document=draft_document,
                    ),
                    model,
                    trace_sink=trace,
                ).run(question)
                result = dict(asdict(answer), run_id=run_id)
            except (ValueError, OSError, RuntimeError, sqlite3.Error):
                result = {
                    "run_id": run_id,
                    "status": "error",
                    "text": "Local answer generation failed. Check configuration and retry.",
                    "error": "local_operation_failed",
                    "steps": 0,
                    "references": [],
                }
            connection.execute(
                "UPDATE agent_runs SET finished_at=?,status=?,steps=?,model_revision=?,"
                "result_json=?,error=?,latency_ms=? WHERE run_id=?",
                (
                    _now(),
                    result["status"],
                    result["steps"],
                    generator.pinned_revision if generator else None,
                    _json(result),
                    result.get("error"),
                    (time.monotonic() - started) * 1000,
                    run_id,
                ),
            )
            connection.commit()
            return result

    def _context(self, connection: sqlite3.Connection, job_id: int, question: str) -> DraftContext:
        job = self._job(connection, job_id)
        evidence = tuple(
            DraftEvidence(
                id=row["id"],
                text=row["text"],
                context=row["context"],
                review_status=row["review_status"],
                source_hash=hashlib.sha256(row["text"].encode()).hexdigest(),
            )
            for row in connection.execute("SELECT * FROM evidence ORDER BY id LIMIT 100")
        )
        approved_text = read_approved_scalar_attestation(connection, question)
        approved = (
            ApprovedAnswer(
                id=hashlib.sha256(question.encode()).hexdigest(),
                question=question,
                text=approved_text,
                approved_by_user=True,
                is_legal=True,
            )
            if approved_text is not None and 1 <= len(approved_text) <= 4000
            else None
        )
        return DraftContext(
            job_id=str(job_id),
            title=job["title"],
            company=job["company"],
            description=job["description_text"],
            evidence=evidence,
            approved_answer=approved,
        )

    def draft(self, job_id: int, kind: str, question: str = "") -> dict[str, Any]:
        request = DraftRequest.model_validate({"kind": kind, "question": question})
        with self._inference(), self._connection(write=True) as connection:
            run_id = uuid4().hex
            started = time.monotonic()
            connection.execute(
                "INSERT INTO agent_runs(run_id,question,started_at,status,model) "
                "VALUES(?,?,?,'running',?)",
                (
                    run_id,
                    _json({"job_id": job_id, **request.model_dump()}),
                    _now(),
                    self.settings.models.model or "unconfigured",
                ),
            )
            connection.commit()
            generator: PinnedGenerator | None = None
            try:
                generator = self._generator()
                result = self._draft(connection, job_id, request, generator, 60)
                payload = dict(
                    result.draft.model_dump(mode="json"),
                    id=result.draft_id,
                    text=result.draft.text,
                    stale_source=False,
                    run_id=run_id,
                )
            except (ValueError, OSError, RuntimeError, sqlite3.Error):
                connection.rollback()
                connection.execute(
                    "UPDATE agent_runs SET finished_at=?,status='error',error=?,latency_ms=? "
                    "WHERE run_id=?",
                    (_now(), "local_draft_failed", (time.monotonic() - started) * 1000, run_id),
                )
                connection.commit()
                raise ValueError(
                    "Local draft failed or sources changed; prepare a new draft"
                ) from None
            connection.execute(
                "UPDATE agent_runs SET finished_at=?,status=?,result_json=?,model_revision=?,"
                "latency_ms=?,steps=1 WHERE run_id=?",
                (
                    _now(),
                    payload["status"],
                    _json(payload),
                    generator.pinned_revision,
                    (time.monotonic() - started) * 1000,
                    run_id,
                ),
            )
            connection.commit()
            return payload

    def _draft(
        self,
        connection: sqlite3.Connection,
        job_id: int,
        request: DraftRequest,
        generator: PinnedGenerator,
        timeout_seconds: float,
    ) -> DraftDocumentResult:
        question, kind = request.question, request.kind
        context = self._context(connection, job_id, question)
        checked = write_draft(
            context,
            request,
            generator,
            self.settings.models.model or "unconfigured",
            timeout_seconds=min(60, timeout_seconds),
        )
        checked = checked.model_copy(update={"model_revision": generator.pinned_revision})
        connection.execute("BEGIN IMMEDIATE")
        try:
            if context != self._context(connection, job_id, question):
                raise ValueError("Draft sources changed; prepare a new draft")
            payload = checked.model_dump(mode="json")
            cursor = connection.execute(
                "INSERT INTO drafts(job_id,kind,created_at,request_json,payload_json,"
                "citation_snapshot_json,source_snapshot_json,model_revision) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (
                    job_id,
                    kind,
                    _now(),
                    request.model_dump_json(),
                    _json(payload),
                    _json(
                        [
                            citation.model_dump()
                            for sentence in checked.sentences
                            for citation in sentence.citations
                        ]
                    ),
                    context.model_dump_json(),
                    generator.pinned_revision,
                ),
            )
            draft_id = cursor.lastrowid
            for index, sentence in enumerate(
                (*checked.sentences, *checked.removed_sentences, *checked.flagged_sentences)
            ):
                connection.execute(
                    "INSERT INTO draft_sentences(draft_id,idx,text,evidence_ids,supported,"
                    "support_status,citations_json,answer_bank_id) VALUES(?,?,?,?,?,?,?,?)",
                    (
                        draft_id,
                        index,
                        sentence.text,
                        _json([citation.evidence_id for citation in sentence.citations]),
                        int(
                            sentence.support_status
                            in {"exact_evidence", "approved_answer", "neutral"}
                        ),
                        sentence.support_status,
                        _json([citation.model_dump() for citation in sentence.citations]),
                        sentence.answer_bank_id,
                    ),
                )
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        assert draft_id is not None
        return DraftDocumentResult(draft_id=draft_id, draft=checked)

    def drafts(self) -> list[dict[str, Any]]:
        with self._connection() as connection:
            records = []
            for row in connection.execute("SELECT * FROM drafts ORDER BY id DESC"):
                payload = (
                    json.loads(row["payload_json"])
                    if row["payload_json"]
                    else {"kind": row["kind"], "status": "legacy_review_required"}
                )
                stale = True
                if row["source_snapshot_json"] and row["request_json"]:
                    try:
                        original = DraftContext.model_validate_json(row["source_snapshot_json"])
                        request = DraftRequest.model_validate_json(row["request_json"])
                        stale = original != self._context(
                            connection, row["job_id"], request.question
                        )
                    except ValueError:
                        stale = True
                records.append(dict(payload, id=row["id"], stale_source=stale))
            return records

    def digest_view(self) -> dict[str, Any]:
        """Collect the daily digest as structured sections for the browser."""
        with self._connection() as connection:
            jobs = self._jobs(connection)
            facts = load_job_facts(connection, extractor_version=self._version(connection))
            interested = {
                int(row[0])
                for row in connection.execute(
                    "SELECT job_id FROM user_labels WHERE label='interested'"
                )
            }
            # Without jobs labelled interested, use the top matches that pass the
            # filters, as `jhc gaps` does.
            basis = "interested"
            if not interested:
                basis = "top_matches"
                passing = [item["id"] for item in jobs if item["match"]["passed_filters"]]
                interested = set(passing[:20])
            gaps = gap_report(
                [item for item in facts if item.job_id in interested],
                build_graph(connection, facts),
            )
            referrals = [
                {
                    "job_id": item["id"],
                    "company": item["company"],
                    "name": ref.name,
                    "position": ref.position,
                    "confidence": ref.confidence,
                }
                for item in jobs[:10]
                for ref in referrers_for_company(connection, item["company_id"])[:3]
            ]
            return {
                "roles": [
                    {
                        "job_id": item["id"],
                        "title": item["title"],
                        "company": item["company"],
                        "location": item["location"],
                        "score": item["match"]["score"],
                        "passed_filters": item["match"]["passed_filters"],
                    }
                    for item in jobs[:10]
                ],
                "gaps": {
                    "basis": basis,
                    "items": [
                        {"skill": gap.skill, "jobs": gap.jobs, "action": gap.action} for gap in gaps
                    ],
                },
                "referrals": referrals,
                "follow_ups": [
                    {"application_id": item["id"], "silent_days": item["silent_days"]}
                    for item in self._tracker(connection)["reminders"]
                ],
            }

    def digest(self) -> str:
        """Render the daily digest as Markdown, escaping every stored value."""
        view = self.digest_view()
        heading = (
            "## Skill gaps across interested jobs"
            if view["gaps"]["basis"] == "interested"
            else "## Skill gaps across your top matches"
        )
        lines = ["# Local job-search digest", "", "## Saved roles"]
        lines.extend(
            f"- {_markdown(item['title'])} at {_markdown(item['company'])} (job {item['job_id']})"
            for item in view["roles"]
        )
        lines.extend(["", heading])
        lines.extend(
            f"- {_markdown(item['skill'])}: {item['jobs']} jobs; {_markdown(item['action'])}"
            for item in view["gaps"]["items"]
        )
        lines.extend(["", "## Referral possibilities"])
        lines.extend(
            f"- {_markdown(item['name'])} at {_markdown(item['company'])}: "
            f"{_markdown(item['position'] or '')}; "
            f"{_markdown(item['confidence'])} employer match"
            for item in view["referrals"]
        )
        lines.extend(["", "## Follow-ups"])
        lines.extend(
            f"- Application {item['application_id']}: {item['silent_days']} days without an event"
            for item in view["follow_ups"]
        )
        return "\n".join(lines)

    def _voice(self) -> VoiceService:
        settings = self.settings.voice
        if not settings.enabled:
            raise ValueError("Voice is disabled; use text")
        if self.voice_service is not None:
            return self.voice_service
        if not settings.transcription_executable or not settings.transcription_model_path:
            raise ValueError("Configure installed local speech engines first")
        root = self.settings.data_dir / "voice"
        transcriber = WhisperCppTranscriber(
            settings.transcription_executable,
            settings.transcription_model_path,
            requested_device=settings.device,
            allow_cpu_fallback=settings.allow_cpu_fallback,
            max_seconds=settings.max_recording_seconds,
            timeout_seconds=settings.processing_timeout_seconds,
        )
        synthesizer = (
            EspeakSynthesizer(
                settings.synthesis_executable,
                private_root=root,
                timeout_seconds=settings.processing_timeout_seconds,
            )
            if settings.synthesis_executable
            else None
        )
        return VoiceService(
            transcriber,
            model=str(settings.transcription_model_path),
            synthesizer=synthesizer,
            voice=settings.output_voice or "en-us",
            private_root=root,
            max_seconds=settings.max_recording_seconds,
        )

    def transcribe(self, audio: bytes, cancel: threading.Event) -> dict[str, Any]:
        with self._inference():
            result = self._voice().transcribe(audio, cancel=cancel)
            return {"text": result.text, "review_required": True}

    def synthesize(self, run_id: str, cancel: threading.Event) -> bytes:
        if not self.settings.voice.spoken_replies:
            raise ValueError("Spoken replies are disabled")
        with self._inference(), self._connection() as connection:
            row = connection.execute(
                "SELECT result_json FROM agent_runs WHERE run_id=? AND status='answered'", (run_id,)
            ).fetchone()
            if row is None or row[0] is None:
                raise ValueError("Select a checked stored answer")
            result = json.loads(row[0])
            if result.get("status") != "answered" or not isinstance(result.get("text"), str):
                raise ValueError("Select a checked stored answer")
            sources = ToolRegistry(SQLiteToolContext(connection))
            fingerprint = result.get("source_fingerprint")
            if not fingerprint or sources.source_fingerprint() != fingerprint:
                raise ValueError("Answer sources changed; ask again before playback")
            audio = self._voice().synthesize(result["text"], cancel=cancel).audio
            if sources.source_fingerprint() != fingerprint:
                raise ValueError("Answer sources changed during speech generation")
            return audio
