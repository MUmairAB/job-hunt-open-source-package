"""Run offline evaluations and summarize saved results by model and version."""

import hashlib
import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from jobcopilot.evaluation.dedupe import Split
from jobcopilot.evaluation.dedupe_runner import run_development_dedupe
from jobcopilot.evaluation.ingestion_dedupe import run_ingestion_dedupe
from jobcopilot.evaluation.matching_runner import run_matching_dedupe
from jobcopilot.evaluation.persona_evidence import PERSONA_ROOT, run_persona_evidence
from jobcopilot.evaluation.referrals import DIRECTORY as REFERRAL_DIRECTORY
from jobcopilot.evaluation.referrals import run_referral_matching
from jobcopilot.evaluation.tracker import run_tracker_evaluation

SUMMARY_FILES = frozenset({"summary.json", "summary.md"})
PACKAGE_ROOT = Path(__file__).resolve().parents[1]
# Bare file names recorded by the deduplication runners.
DEDUPE_FILES = {
    "repository.py": "ingest/repository.py",
    "matching.py": "ingest/matching.py",
    "normalize.py": "ingest/normalize.py",
    "identity.py": "sources/identity.py",
}
TRACKER_FILES = frozenset(
    {
        "evaluation/tracker.py",
        "tracker/__init__.py",
        "tracker/link.py",
        "tracker/mbox.py",
        "tracker/model.py",
        "tracker/rules.py",
        "tracker/store.py",
    }
)


class SummaryRow(BaseModel):
    """Describe one evaluation result with its scope and where it came from."""

    model_config = ConfigDict(frozen=True, strict=True)

    area: str
    evaluation: str
    split: str
    method: str
    version: str
    result: str
    status: str
    source: str


def run_offline_evaluations(
    include_test: bool = False, dataset_path: Path | None = None
) -> dict[str, dict[str, Any]]:
    """Run deterministic model-free evaluations, development splits by default.

    Held-out test pairs are scored only when requested, so routine runs do not
    expose test results while methods change.
    """
    splits: tuple[Split, ...] = ("development", "test") if include_test else ("development",)
    reports: dict[str, dict[str, Any]] = {
        "dedupe-development.json": run_development_dedupe(dataset_path)
    }
    for split in splits:
        reports[f"dedupe-matching-{split}.json"] = run_matching_dedupe(split, dataset_path)
        reports[f"dedupe-ingestion-{split}.json"] = run_ingestion_dedupe(split, dataset_path)
        reports[f"tracker-rules-{split}.json"] = run_tracker_evaluation(split)
    if (PERSONA_ROOT / "evidence-reference.json").is_file():
        # Persona fixtures exist only in a source checkout, not in the installed wheel.
        reports["persona-evidence.json"] = run_persona_evidence()
        if REFERRAL_DIRECTORY.is_file():
            reports["referral-matching.json"] = run_referral_matching()
    return reports


def load_saved_reports(directory: Path) -> dict[str, dict[str, Any]]:
    """Read JSON reports from one directory, skipping generated summaries."""
    reports: dict[str, dict[str, Any]] = {}
    for path in sorted(directory.glob("*.json")):
        if path.name in SUMMARY_FILES:
            continue
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            raise ValueError(f"Saved report is unreadable: {path.name}") from None
        if not isinstance(value, dict):
            raise ValueError(f"Saved report is not a JSON object: {path.name}")
        reports[path.name] = value
    return reports


def report_name(model: str, prompt_version: str) -> str:
    """Name a synthetic extraction report by model and prompt version."""
    slug = re.sub(r"[^A-Za-z0-9.]+", "-", f"{model}-{prompt_version}").strip("-").lower()
    return f"extraction-synthetic-{slug}.json"


def _recorded_files(name: str, report: Mapping[str, Any]) -> dict[str, str]:
    """Map package-relative source paths to the hashes a report recorded."""
    recorded = report.get("implementation_sha256")
    if name.startswith("apply-"):
        recorded = report.get("source_sha256")
    if isinstance(recorded, str) and name.startswith("extraction-"):
        return {"evaluation/extraction.py": recorded}
    if not isinstance(recorded, dict):
        return {}
    files: dict[str, str] = {}
    for key, value in recorded.items():
        if not isinstance(key, str) or not isinstance(value, str):
            continue
        if key.startswith("src/jobcopilot/"):
            files[key.removeprefix("src/jobcopilot/")] = value
        elif name.startswith("dedupe-") and key in DEDUPE_FILES:
            files[DEDUPE_FILES[key]] = value
        elif name.startswith("tracker-") and key in TRACKER_FILES:
            files[key] = value
        elif name.startswith("agent-") and (
            key in {"attestation.py", "evaluation/agent.py"}
            or re.fullmatch(r"agent/[A-Za-z_][A-Za-z_0-9]*\.py", key)
        ):
            files[key] = value
        elif name.startswith("apply-") and (
            key in {"attestation.py", "db/database.py", "evaluation/apply.py"}
            or re.fullmatch(r"(?:apply|draft)/[A-Za-z_][A-Za-z_0-9]*\.py", key)
            or re.fullmatch(r"db/migrations/[0-9]+_[A-Za-z_0-9]+\.sql", key)
        ):
            files[key] = value
    return files


def implementation_changed(name: str, report: Mapping[str, Any]) -> bool:
    """Say whether any recorded source file now differs from the installed code.

    Reports without recognizable file hashes are not flagged.
    """
    for relative, recorded in _recorded_files(name, report).items():
        path = PACKAGE_ROOT / relative
        try:
            current = hashlib.sha256(path.read_bytes()).hexdigest()
        except OSError:
            return True
        if current != recorded:
            return True
    return False


def _score(metrics: Mapping[str, Any]) -> str:
    text = f"F1 {metrics['f1']:.2f} (P {metrics['precision']:.2f}, R {metrics['recall']:.2f})"
    errors = metrics.get("invalid_predictions", 0) + metrics.get("missing_predictions", 0)
    return text + (f"; {errors} errors" if errors else "")


def _extraction(metrics: Mapping[str, Any], latency: Mapping[str, Any] | None) -> str:
    categories = metrics.get("categorical_exact_match", {})
    parts = [
        f"skill F1 {metrics['skill_f1']:.2f} "
        f"(P {metrics['skill_precision']:.2f}, R {metrics['skill_recall']:.2f})",
        ", ".join(
            f"{name.split('_')[0]} {value['correct']}/{value['total']}"
            for name, value in categories.items()
        ),
        f"{metrics.get('failed_items', 0)} failed",
    ]
    if latency:
        parts.append(f"median {latency['median']:.0f} s")
    return "; ".join(part for part in parts if part)


def _dedupe_rows(name: str, report: Mapping[str, Any], source: str) -> list[SummaryRow]:
    status = "synthetic pairs; labels not human-reviewed"
    if name == "dedupe-development.json":
        return [
            SummaryRow(
                area="dedupe",
                evaluation="exact canonical URL baseline",
                split="development",
                method=str(report["baseline"]),
                version=f"dataset {report['dataset_version']}",
                result=_score(report["metrics"]),
                status=status,
                source=source,
            )
        ]
    route = "runtime ingestion route" if "ingestion" in name else "standalone matcher"
    rows = []
    for policy, score in report["metrics"].items():
        label = "confirmed only" if policy == "confirmed_only" else "with review candidates"
        rows.append(
            SummaryRow(
                area="dedupe",
                evaluation=f"{route}, {label}",
                split=str(report["split"]),
                method=str(report["method"]),
                version=str(report.get("matcher", f"dataset {report['dataset_version']}")),
                result=_score(score),
                status=status + ("" if policy == report["primary_policy"] else "; secondary"),
                source=source,
            )
        )
    return rows


def _owner_rows(report: Mapping[str, Any], source: str) -> list[SummaryRow]:
    method = report["frozen_method"]
    rows = []
    for key, evaluation, split, status in (
        (report["primary_result"], "owner-labelled postings", "test", "primary held-out result"),
        (
            "development_reference",
            "owner-labelled postings",
            "development",
            "used for prompt and model selection",
        ),
    ):
        part = report[key]
        rows.append(
            SummaryRow(
                area="extraction",
                evaluation=evaluation,
                split=f"{split} ({part['scored_items']})",
                method=str(method["model"]),
                version=str(method["prompt_version"]),
                result=_extraction(part["metrics"], part.get("latency_seconds")),
                status=status,
                source=source,
            )
        )
    return rows


def _synthetic_rows(report: Mapping[str, Any], source: str) -> list[SummaryRow]:
    return [
        SummaryRow(
            area="extraction",
            evaluation="synthetic postings",
            split=f"{report.get('split', 'development')} ({report['metrics']['items']})",
            method=str(report["model"]),
            version=str(report["prompt_version"]),
            result=_extraction(report["metrics"], report.get("latency_seconds")),
            status="synthetic; used during prompt development",
            source=source,
        )
    ]


def _distillation_rows(report: Mapping[str, Any], source: str) -> list[SummaryRow]:
    """Give each student and the teacher one row per split, with paired differences."""
    if report["report_version"] != "1.0" or report["provenance"] != "owner_labelled_job_postings":
        raise ValueError("Unknown distillation report shape")
    rows = []
    for split, status in (
        ("test", "held out; scored once after the method was frozen"),
        ("development", "in-company check; training shares these companies"),
    ):
        part = report[split]
        differences: dict[str, str] = {}
        for pair in part.get("paired_bootstrap", []):
            low, high = pair["interval_95"]
            differences[pair["second"]] = (
                differences.get(pair["second"], "")
                + f"; F1 minus {pair['first']} {pair['difference']:+.2f} [{low:+.2f}, {high:+.2f}]"
            )
        for name, system in part["systems"].items():
            model = report["teacher"]["model"] if system["kind"] == "teacher" else system["model"]
            categories = ", ".join(
                f"{category.split('_')[0]} {correct}/{system['items']}"
                for category, correct in system["categorical_correct"].items()
            )
            result = (
                f"skill F1 {system['skill_f1']:.2f} "
                f"(P {system['skill_precision']:.2f}, R {system['skill_recall']:.2f}); "
                f"{categories}; {system['failed_items']} failed"
            )
            if "latency_seconds" in system:
                result += f"; median {system['latency_seconds']['median']:.0f} s"
            rows.append(
                SummaryRow(
                    area="extraction",
                    evaluation="distillation, owner-labelled postings",
                    split=f"{split} ({part['items']})",
                    method=f"{name}: {model}",
                    version=str(report["protocol_version"]),
                    result=result,
                    status=status + differences.get(name, ""),
                    source=source,
                )
            )
    return rows


def _other_rows(name: str, report: Mapping[str, Any], source: str) -> list[SummaryRow]:
    if name == "source-coverage.json":
        result = (
            f"{report['stored_jobs']} postings from {report['stored_companies']} employers; "
            + ", ".join(f"{key} {value}" for key, value in report["outcome_counts"].items())
        )
        return [
            SummaryRow(
                area="sources",
                evaluation="directory collection coverage",
                split=str(report["checked_date"]),
                method="public ATS boards",
                version=str(report["report_version"]),
                result=result,
                status="coverage counts; no quality or eligibility claim",
                source=source,
            )
        ]
    if name == "source-smoke.json":
        return [
            SummaryRow(
                area="sources",
                evaluation="read, parse and store smoke check",
                split=str(report["checked_date"]),
                method="one board per adapter",
                version=str(report["report_version"]),
                result=f"{report['stored_jobs']} postings from {report['companies']} employers",
                status="functional check; no quality claim",
                source=source,
            )
        ]
    if name == "persona-evidence.json":
        return [
            SummaryRow(
                area="profile",
                evaluation="persona evidence against fixed reference",
                split="fixtures",
                method="profile importers and skill scan",
                version=str(report["report_version"]),
                result=(
                    f"{report['status']}: {report['matched_items']}/{report['reference_items']} "
                    f"items matched; {len(report['missing'])} missing; "
                    f"{len(report['unexpected'])} unexpected; "
                    f"{len(report['skill_mismatches'])} skill mismatches"
                ),
                status="synthetic persona; reference fixed before the importers",
                source=source,
            )
        ]
    if name == "referral-matching.json":
        accuracy, correct, items = report["accuracy"], report["correct"], report["items"]
        return [
            SummaryRow(
                area="referrals",
                evaluation="connection employer matching",
                split=f"fixtures ({items})",
                method="name rules with confirmation flag",
                version=str(report["report_version"]),
                result=(
                    f"strict accuracy {accuracy['strict']:.2f} ({correct['strict']}/{items}); "
                    f"lenient {accuracy['lenient']:.2f} ({correct['lenient']}/{items})"
                ),
                status="synthetic connections; reference assigned by construction",
                source=source,
            )
        ]
    if name == "model-smoke.json":
        return [
            SummaryRow(
                area="runtime",
                evaluation="local model integration check",
                split=str(report["checked_date"]),
                method=str(report["model"]),
                version=str(report["prompt_version"]),
                result=f"{report['elapsed_seconds']:.0f} s for one synthetic example",
                status="functional check; quality not measured",
                source=source,
            )
        ]
    return [
        SummaryRow(
            area="other",
            evaluation=name,
            split="",
            method="",
            version="",
            result="",
            status="unrecognized report",
            source=source,
        )
    ]


def _tracker_row(report: Mapping[str, Any], source: str) -> SummaryRow:
    """Summarize email labels, job links and rebuilt applications for one split."""
    rebuilt = report["applications_without_stored_jobs"]
    grouping = (
        "historical grouping count"
        if report.get("report_version") == "1.0"
        else "applications fully rebuilt"
    )
    return SummaryRow(
        area="tracker",
        evaluation="email labels and job links",
        split=f"{report['split']} ({report['items']})",
        method=str(report["method"]),
        version=str(report["report_version"]),
        result=(
            f"accuracy {report['accuracy']:.2f} ({report['correct']}/{report['items']}); "
            f"job links {report['linked_correctly']}; {grouping} "
            f"{rebuilt['reconstructed_exactly']}/{rebuilt['gold_applications']}"
        ),
        status=(
            "synthetic mailbox; machine-proposed labels, not human-reviewed"
            + ("; used to develop the rules" if report["split"] == "development" else "")
            + (
                "; exploratory on a previously used test split"
                if report.get("evaluation_scope") == "exploratory_on_previously_used_test"
                else ""
            )
        ),
        source=source,
    )


def _ranking_rows(report: Mapping[str, Any], source: str) -> list[SummaryRow]:
    """Summarize the matcher and both baselines on one split of the persona labels."""
    split = str(report["split"])
    labels = report["labels"]
    machine_labels = labels.get("provenance") == "machine_proposed_for_fictional_persona"
    provenance = (
        "machine-proposed labels for a fictional persona; no human review"
        if machine_labels
        else "owner labels for a fictional persona"
        if labels.get("provenance") == "human_reviewed_for_fictional_persona"
        else "persona labels; provenance not recorded"
    )
    if split == "development":
        selected = report["selected"]
        model = str(selected["embedding_model"])
        weights = selected["weights"]
        status = provenance + "; used to select model and weights"
    else:
        selected = report["frozen"]
        model = str(selected["embedding_model"])
        weights = selected["weights"]
        status = provenance + "; held out and scored once"
    shown = f"{weights['coverage']:g}/{weights['profile']:g}/{weights['role']:g}"
    methods = (
        ("method", "matcher", f"filters + coverage/profile/role {shown}, {model}"),
        ("keyword_only", "keyword-only baseline", "TF-IDF"),
        ("embedding_only", "embedding-only baseline", model),
    )
    rows = []
    for key, evaluation, method in methods:
        scores = report["methods"][key]
        rows.append(
            SummaryRow(
                area="ranking",
                evaluation=f"persona postings, {evaluation}",
                split=f"{split} ({labels['items']}; {labels['interested']} interested)",
                method=method,
                version=str(report["report_version"]),
                result=(
                    f"NDCG@10 {scores['ndcg@10']:.2f}; AP {scores['average_precision']:.2f}; "
                    f"P@10 {scores['precision@10']:.2f}"
                ),
                status=status,
                source=source,
            )
        )
    return rows


def _agent_row(report: Mapping[str, Any], source: str) -> SummaryRow:
    """Keep answer and tool accuracy distinct from execution failures."""
    if report["report_version"] != "1.0" or report["provenance"] != "synthetic":
        raise ValueError("Unknown application-agent report shape")
    items = report["items"]
    review = (
        "not human-reviewed"
        if report["review_status"] == "not_human_reviewed"
        else f"reference review: {report['review_status']}"
    )
    return SummaryRow(
        area="agent",
        evaluation="bounded question answering and tool selection",
        split=f"{report['split']} ({items})",
        method=f"local {report['model']}, {report['method']}",
        version=f"{report['report_version']}; {report['prompt_version']}",
        result=(
            f"pass rate {report['pass_rate']:.2f} ({report['correct']}/{items}); "
            f"answers {report['answer_correct']}/{items}; "
            f"tools {report['tools_correct']}/{items}; "
            f"{report['failed_executions']}/{items} execution failures; "
            f"median {report['latency_seconds']['median']:.2f} s"
        ),
        status=(
            f"actual local model execution; synthetic questions; {review}; {report['split']} result"
        ),
        source=source,
    )


def _voice_row(report: Mapping[str, Any], source: str) -> SummaryRow:
    """Summarize synthetic speech quality without extending its measured scope."""
    if report["schema_version"] != "1.0" or report["report_type"] != "voice-report-v1":
        raise ValueError("Unknown voice report shape")
    model, recognizer, synthesis = report["model"], report["recognizer"], report["synthesis"]
    items = report["items"]
    terms = (
        f"key-term recall {report['key_term_recall']:.2f} "
        f"({report['key_terms_matched']}/{report['key_terms_total']})"
        if report["key_term_recall"] is not None
        else "key-term recall unmeasured"
    )
    result = (
        f"WER {report['wer']:.2f} "
        f"({report['word_errors']} edits/{report['reference_words']} words); "
        f"{terms}; {report['failures']}/{items} failed"
    )
    if report["latency_seconds"] is not None:
        result += f"; median transcription {report['latency_seconds']['median']:.2f} s"
    review = (
        "not human-reviewed"
        if report["human_review"] == "NOT_REVIEWED"
        else f"human review: {report['human_review']}"
    )
    status = (
        f"{synthesis['name']} {synthesis['voice']} synthetic TTS; no microphone audio; {review}; "
        + (
            "reviewed-transcript task parity pending"
            if report["task_parity"] is None
            else "task parity in source report"
        )
    )
    if report["peak_memory"] is not None:
        status += f"; memory scope: {report['peak_memory']['included']}"
    if report["simultaneous_llm_speech_peak_memory_bytes"] is None:
        status += "; simultaneous speech/LLM peak memory not measured"
    if report.get("raw_transcript_dispatch_comparison") is not None:
        status += "; raw dispatch and post-hoc completion audit in source report"
    if report.get("resident_request_speech_rss_probe") is not None:
        status += "; concurrent sampled process RSS in source report"
    if report.get("browser_checks") is not None:
        status += "; synthetic-device browser checks in source report"
    return SummaryRow(
        area="voice",
        evaluation="synthetic TTS speech transcription",
        split=f"{report['split']} ({items})",
        method=(
            f"local {recognizer['name']} {recognizer['version']}, "
            f"{model['name']} ({report['hardware']['observed_device']})"
        ),
        version=f"schema {report['schema_version']}; model {model['sha256'][:12]}",
        result=result,
        status=status,
        source=source,
    )


def _draft_row(report: Mapping[str, Any], source: str) -> SummaryRow:
    """Report prepared drafts without inferring an unmeasured claim audit."""
    if (
        report["report_version"] != "1.0"
        or report["provenance"] != "synthetic"
        or report["references"] != "machine_proposed"
        or report["owner_review"] != "NOT_REVIEWED"
        or report["owner_reviewed"] != 0
        or report["unsupported_claims"] is not None
    ):
        raise ValueError("Unknown or unverified draft review report shape")
    items = report["items"]
    return SummaryRow(
        area="drafts",
        evaluation="complete-evidence draft preparation",
        split=f"{report['split']} ({items})",
        method=f"local {report['model']}; conservative complete-facts rendering",
        version=f"{report['report_version']}; {report['prompt_revision']}",
        result=(
            f"{report['ready_for_review']}/{items} ready for review; "
            f"{report['owner_reviewed']}/{items} owner-reviewed; "
            "unsupported claims NOT_MEASURED"
        ),
        status=(
            "synthetic requests; machine-proposed references; owner review NOT_REVIEWED; "
            "no free-prose quality measurement"
        ),
        source=source,
    )


def _reviewed_draft_row(report: Mapping[str, Any], source: str) -> SummaryRow:
    """Keep a completed owner review separate from the unreviewed model run."""
    if (
        report["report_version"] != "1.0"
        or report["provenance"] != "synthetic"
        or report["review_provenance"] != "human_reviewed"
        or report["owner_review"] != "REVIEWED"
        or type(report["items"]) is not int
        or report["items"] <= 0
        or type(report["owner_reviewed"]) is not int
        or report["owner_reviewed"] != report["items"]
        or type(report["unsupported_claims"]) is not int
        or report["unsupported_claims"] < 0
        or type(report["reviewer_count"]) is not int
        or report["reviewer_count"] != 1
        or any(
            not isinstance(report[key], str) or not re.fullmatch(r"[a-f0-9]{64}", report[key])
            for key in ("reviewed_packet_sha256", "review_event_sha256", "reviewed_drafts_sha256")
        )
    ):
        raise ValueError("Incomplete owner draft review")
    return SummaryRow(
        area="drafts",
        evaluation="owner review of generated synthetic drafts",
        split=f"{report['split']} ({report['items']})",
        method=f"local {report['model']}; one owner reviews complete cited facts",
        version=str(report["report_version"]),
        result=(
            f"{report['owner_reviewed']}/{report['items']} reviewed; "
            f"{report['unsupported_claims']} unsupported claims reported"
        ),
        status=(
            "human review of synthetic outputs; one reviewer; no general writing-quality guarantee"
        ),
        source=source,
    )


def _apply_rows(report: Mapping[str, Any], source: str) -> list[SummaryRow]:
    """Distinguish policy simulation, durable storage and optional browser execution."""
    if report["schema_version"] not in {"1.0", "1.1"} or report["component"] != "apply":
        raise ValueError("Unknown application report shape")
    status = (
        "synthetic development contracts; machine-proposed references, not human-reviewed; "
        "no real submission or production DOM compatibility claim"
    )
    gates, ledger = report["gate_policy"], report["ledger_sequences"]
    fields, refusals = report["field_fill"], report["saved_form_refusals"]
    outcomes = [
        (
            "application gate decisions",
            "typed policy and prevented local effect abstraction",
            f"{gates['passed']}/{gates['items']} exact cases; "
            f"{gates['unsafe_refused_without_effect']}/{gates['unsafe_cases']} "
            "unsafe cases refused",
        ),
        (
            "durable submission sequences",
            "temporary SQLite and simulated local outcomes",
            f"{ledger['passed']}/{ledger['items']} sequences",
        ),
        (
            "saved-form field fill",
            "scripted answers and isolated saved HTML",
            f"{fields['passed']}/{fields['items']} fields; "
            f"{fields['complete_forms']['passed']}/{fields['complete_forms']['items']} "
            "complete forms; "
            f"{sum(row['passed'] is True for row in fields['forms'])}/"
            f"{len(fields['forms'])} visible Assisted runs"
            if fields["status"] == "MEASURED"
            else f"NOT_RUN ({fields['items']} field expectations)",
        ),
        (
            "saved-form refusal boundaries",
            "isolated saved HTML",
            f"{refusals['passed']}/{refusals['items']} cases"
            if refusals["status"] == "MEASURED"
            else f"NOT_RUN ({refusals['items']} cases)",
        ),
    ]
    # Schema 1.1 adds the Assisted CAPTCHA handoff; version 1.0 reports predate it.
    if report["schema_version"] == "1.1":
        handoff = report["assisted_challenge_handoff"]
        handoff_fields = handoff["fields"]
        outcomes.append(
            (
                "saved-form CAPTCHA handoff",
                "scripted answers; Assisted stops before Submit with the challenge untouched",
                f"{handoff_fields['passed']}/{handoff_fields['items']} fields; "
                f"{handoff['complete_forms']['passed']}/{handoff['complete_forms']['items']} "
                "complete forms; "
                f"{sum(row['passed'] is True for row in handoff['forms'])}/"
                f"{len(handoff['forms'])} visible Assisted runs"
                if handoff["status"] == "MEASURED"
                else f"NOT_RUN ({handoff_fields['items']} field expectations)",
            )
        )
    return [
        SummaryRow(
            area="apply",
            evaluation=evaluation,
            split=str(report["split"]),
            method=method,
            version=str(report["schema_version"]),
            result=result,
            status=status,
            source=source,
        )
        for evaluation, method, result in outcomes
    ]


def _lever_assisted_rows(report: Mapping[str, Any], source: str) -> list[SummaryRow]:
    """Report saved Lever fills per case, keeping request and handoff evidence visible."""
    if report["schema_version"] != "1.0" or report["component"] != "apply-lever-assisted":
        raise ValueError("Unknown Lever Assisted report shape")
    activity = {item["case"]: item for item in report["page_activity"]}
    rows = []
    for case in report["cases"]:
        if "plan_refusal" in case:
            result = (
                f"refused: {', '.join(case['plan_refusal'])}"
                if case["passed"]
                else f"FAIL: {case['plan_refusal']}"
            )
            evaluation, method = "saved Lever plan refusal", "native-control plan; no browser"
        else:
            fields, pages = case["fields"], activity.get(case["id"], {})
            real = case["id"].startswith("LEVER-ASSISTED-REAL-")
            evaluation = "saved Lever Assisted fill" + (
                " (real copy)" if real else " (synthetic fixture)"
            )
            method = "native-control plan; isolated visible browser; CAPTCHA handoff"
            result = (
                f"{fields['passed']}/{fields['items']} fields "
                f"({fields['nonblank_passed']}/{fields['nonblank_items']} non-blank); "
                f"{case['assisted']['submit_attempts']} submission attempts; "
                f"Auto {'refused' if case['auto_refusal_passed'] else 'NOT refused'} for captcha; "
                f"{pages.get('attempted')} page requests, {pages.get('finished')} finished"
                + ("" if case["passed"] else "; FAIL")
            )
        rows.append(
            SummaryRow(
                area="apply",
                evaluation=evaluation,
                split="saved-form development cases",
                method=method,
                version=f"protocol {report['protocol_version']}",
                result=result,
                status=(
                    "one saved real Lever page and original fixtures; scripted synthetic answers; "
                    "machine-proposed references, not human-reviewed; no live form or submission"
                ),
                source=source,
            )
        )
    return rows


def summarize_reports(
    reports: Mapping[str, Mapping[str, Any]], computed: frozenset[str] = frozenset()
) -> list[SummaryRow]:
    """Turn known report shapes into one row per evaluation, model and version."""
    rows: list[SummaryRow] = []
    for name in sorted(reports):
        report = reports[name]
        if name in computed:
            source = f"computed now ({name})"
        elif implementation_changed(name, report):
            source = f"saved report ({name}); implementation changed since this report"
        else:
            source = f"saved report ({name})"
        try:
            if name.startswith("dedupe-"):
                rows.extend(_dedupe_rows(name, report, source))
            elif name.startswith("extraction-owner-"):
                rows.extend(_owner_rows(report, source))
            elif name.startswith("distillation-"):
                rows.extend(_distillation_rows(report, source))
            elif name.startswith("ranking-persona-"):
                rows.extend(_ranking_rows(report, source))
            elif name.startswith("tracker-"):
                rows.append(_tracker_row(report, source))
            elif name.startswith("agent-"):
                rows.append(_agent_row(report, source))
            elif name.startswith("apply-lever-assisted-"):
                rows.extend(_lever_assisted_rows(report, source))
            elif name.startswith("apply-"):
                rows.extend(_apply_rows(report, source))
            elif name.startswith("voice-"):
                rows.append(_voice_row(report, source))
            elif name == "drafts-owner-review-v1.json":
                rows.append(_reviewed_draft_row(report, source))
            elif name.startswith("drafts-"):
                rows.append(_draft_row(report, source))
            elif name.startswith("extraction-") and report.get("provenance") == "synthetic":
                rows.extend(_synthetic_rows(report, source))
            else:
                rows.extend(_other_rows(name, report, source))
        except (AttributeError, KeyError, TypeError, ValueError):
            rows.append(
                SummaryRow(
                    area="other",
                    evaluation=name,
                    split="",
                    method="",
                    version="",
                    result="",
                    status="report shape not recognized",
                    source=source,
                )
            )
    return sorted(rows, key=lambda row: (row.area, row.evaluation, row.split, row.method))


def render_markdown(rows: list[SummaryRow], generated_on: str, package_version: str) -> str:
    """Render summary rows as a Markdown table with escaped cell text."""
    header = ["Area", "Evaluation", "Split", "Method or model", "Version", "Result", "Status"]
    lines = [
        "# Evaluation summary",
        "",
        f"Generated by `jhc eval` on {generated_on} (UTC) with package version "
        f"{package_version}. Each row names its source report; saved reports are "
        "summarized, not re-run, and are flagged when their recorded source files "
        "have changed.",
        "",
        "| " + " | ".join(header) + " |",
        "| " + " | ".join("---" for _ in header) + " |",
    ]
    for row in rows:
        cells = [row.area, row.evaluation, row.split, row.method, row.version, row.result]
        cells.append(f"{row.status}; {row.source}")
        lines.append("| " + " | ".join(cell.replace("|", "\\|") for cell in cells) + " |")
    return "\n".join(lines) + "\n"
