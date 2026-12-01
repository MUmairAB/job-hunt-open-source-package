"""Run the Lever Assisted fill protocol in visible isolated browsers.

Synthetic fixtures always run. The saved real copy runs only when its private
files are present and match the dataset hashes. Detailed outcomes stay in the
private directory; the public report holds aggregates and hashes only.
"""

import argparse
import hashlib
import json
import platform
import re
import sys
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from typing import Any

from jobcopilot.apply.browser import _PlaywrightPage
from jobcopilot.apply.handlers.lever_fill import (
    LeverAssistedSession,
    LeverFillPlan,
    create_lever_assisted_session,
    plan_lever_fill,
)
from jobcopilot.evaluation import lever_assisted

ROOT = Path(__file__).resolve().parents[1]
PROTOCOL = ROOT / "eval/apply-lever-assisted.md"
DATASET = ROOT / "eval/datasets/apply-lever-assisted.json"
SOURCES = (
    "src/jobcopilot/apply/handlers/lever_fill.py",
    "src/jobcopilot/apply/handlers/lever.py",
    "src/jobcopilot/apply/browser.py",
    "src/jobcopilot/apply/forms.py",
    "src/jobcopilot/apply/policy.py",
    "src/jobcopilot/apply/schema.py",
    "src/jobcopilot/attestation.py",
    "src/jobcopilot/evaluation/lever_assisted.py",
    "scripts/check_lever_assisted.py",
)


def digest(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


@dataclass
class PageActivity:
    """Count request outcomes for one page without recording URLs or bodies."""

    source_sha256: str
    attempted: int = 0
    extra_pages: int = 0
    blocked_by_policy: int = 0
    aborted_by_route: int = 0
    other_failures: int = 0
    finished: int = 0
    navigations: int = 0
    page_errors: int = 0

    def failed(self, failure: str | None) -> None:
        text = (failure or "").casefold()
        if text == "csp" or "blocked_by_csp" in text:
            self.blocked_by_policy += 1
        elif "err_failed" in text or "err_aborted" in text:
            self.aborted_by_route += 1
        else:
            self.other_failures += 1


@dataclass
class BrowserEvents:
    browser_version: str | None = None
    sessions: list[LeverAssistedSession] = field(default_factory=list)
    activity: list[PageActivity] = field(default_factory=list)


def make_factory(executable: str | None, events: BrowserEvents, screenshots: Path | None) -> Any:
    def factory(plan: LeverFillPlan) -> LeverAssistedSession:
        session = create_lever_assisted_session(plan, visible=True, executable_path=executable)
        port = session.page
        if not isinstance(port, _PlaywrightPage):
            session.close()
            raise RuntimeError("browser_unavailable")
        browser_version = str(port._browser.version)
        events.browser_version = (
            browser_version if re.fullmatch(r"[0-9.]+", browser_version) else None
        )
        page = port._page
        context = port._context
        activity = PageActivity(plan.source_sha256)
        events.activity.append(activity)

        def count(name: str) -> Any:
            return lambda _event: setattr(activity, name, getattr(activity, name) + 1)

        # Context listeners also cover any popup page the saved copy might open.
        context.on("page", count("extra_pages"))
        context.on("request", count("attempted"))
        context.on("requestfailed", lambda request: activity.failed(request.failure))
        context.on("requestfinished", count("finished"))
        page.on(
            "framenavigated",
            lambda _event: setattr(activity, "navigations", activity.navigations + 1),
        )
        page.on(
            "pageerror", lambda _event: setattr(activity, "page_errors", activity.page_errors + 1)
        )
        if screenshots is not None:
            original_close = session.close

            def close_with_screenshot() -> None:
                if session._opened:
                    # Let pending request outcome events arrive before the counts are read.
                    page.wait_for_timeout(500)
                    path = screenshots / f"filled-{len(events.sessions)}.png"
                    port.screenshot(path)
                    path.chmod(0o600)
                original_close()

            session.close = close_with_screenshot  # type: ignore[method-assign]
        events.sessions.append(session)
        return session

    return factory


def run_real_copy(data: dict[str, Any], private: Path, copy: Path, factory: Any) -> dict[str, Any]:
    [record] = data["real_copies"]
    files = {
        "source": copy,
        "answers": private / "answers.json",
        "reference": private / "reference.json",
    }
    if not all(path.is_file() for path in files.values()):
        raise SystemExit("real_copy_inputs_missing")
    content = {name: path.read_bytes() for name, path in files.items()}
    for name, key in (
        ("source", "source_sha256"),
        ("answers", "answers_sha256"),
        ("reference", "reference_sha256"),
    ):
        if digest(content[name]) != record[key]:
            raise SystemExit(f"{name}_hash_mismatch")
    answers = json.loads(content["answers"])["answers"]
    reference = json.loads(content["reference"])
    plan = plan_lever_fill(content["source"], record["logical_url"], record["source_sha256"])
    case = {
        "expected_assisted": reference["expected_assisted"],
        "expected_auto": reference["expected_auto"],
    }
    return {
        "id": record["id"],
        "plan": {
            "questions": len(plan.controls),
            "resolved_blockers": list(plan.resolved_blockers),
            "unverified_validation": len(plan.unverified_validation),
            "untouched_controls": len(plan.untouched),
            "document_sha256": plan.document_sha256,
        },
    } | lever_assisted.run_scored_case(
        record["id"],
        plan,
        case,
        answers,
        reference["fields"],
        lever_assisted.dataset_upload(data),
        factory,
    )


def public_row(row: dict[str, Any]) -> dict[str, Any]:
    """Keep aggregate results; drop observed values and field names."""
    if "plan_refusal" in row:
        return row
    kinds = Counter(item["kind"] for item in row["field_outcomes"])
    passed = Counter(item["kind"] for item in row["field_outcomes"] if item["passed"])
    return {
        "id": row["id"],
        "status": row.get("status", "COMPLETED"),
        "error_type": row.get("error_type"),
        "plan": row["plan"],
        "assisted": row["assisted"],
        "auto": row["auto"],
        "fields": row["fields"],
        "fields_by_kind": {
            kind: {"items": kinds[kind], "passed": passed[kind]} for kind in sorted(kinds)
        },
        "behavior_passed": row["behavior_passed"],
        "auto_refusal_passed": row["auto_refusal_passed"],
        "visibility_passed": row["visibility_passed"],
        "complete_form_passed": row["complete_form_passed"],
        "passed": row["passed"],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser-executable")
    parser.add_argument("--private-dir", type=Path, required=True)
    parser.add_argument("--real-copy", type=Path)
    parser.add_argument("--public-report", type=Path)
    arguments = parser.parse_args()
    private = arguments.private_dir.resolve()
    started = datetime.now(UTC)
    output = private / f"run-{started:%Y%m%dT%H%M%SZ}"
    screenshots = output / "screenshots"
    screenshots.mkdir(mode=0o700, parents=True)
    data = lever_assisted.load_dataset(DATASET, repository_root=ROOT)
    upload = lever_assisted.dataset_upload(data)
    events = BrowserEvents()
    factory = make_factory(arguments.browser_executable, events, screenshots)
    rows = [lever_assisted.run_fixture(record, upload, factory) for record in data["fixtures"]]
    real = (
        run_real_copy(data, private, arguments.real_copy, factory) if arguments.real_copy else None
    )
    if real is not None:
        rows.append(real)
    cases = {record["sha256"]: record["id"] for record in data["fixtures"]}
    cases[data["real_copies"][0]["source_sha256"]] = data["real_copies"][0]["id"]
    activity: list[dict[str, Any]] = []
    for item in events.activity:
        counts = {key: value for key, value in asdict(item).items() if key != "source_sha256"}
        accounted = item.blocked_by_policy + item.aborted_by_route
        no_egress = (
            item.finished == 0
            and item.extra_pages == 0
            and item.other_failures == 0
            and accounted == item.attempted
            and item.navigations == 0
            and item.page_errors == 0
        )
        activity.append(
            {"case": cases.get(item.source_sha256)}
            | counts
            | {"version_1_zero_requests": item.attempted == 0, "version_1_1_no_egress": no_egress}
        )
    passed = all(row["passed"] is True for row in rows) and all(
        item["version_1_1_no_egress"] for item in activity
    )
    report = {
        "schema_version": "1.0",
        "component": "apply-lever-assisted",
        "protocol_version": "1.1",
        "protocol_sha256": digest(PROTOCOL.read_bytes()),
        "dataset_sha256": digest(DATASET.read_bytes()),
        "dataset_version": data["version"],
        "review_status": data["review_status"],
        "started_utc": started.isoformat(),
        "real_copy_run": real is not None,
        "browser": {
            "visible": True,
            "version": events.browser_version,
            "playwright": version("playwright"),
            "sessions": len(events.sessions),
        },
        "page_activity": activity,
        "python": platform.python_version(),
        "platform": platform.system(),
        "source_sha256": {name: digest((ROOT / name).read_bytes()) for name in SOURCES},
        "passed": passed,
    }
    private_report = output / "report.json"
    private_report.write_text(
        json.dumps(report | {"cases": rows}, indent=2, ensure_ascii=False) + "\n"
    )
    private_report.chmod(0o600)
    public = report | {"cases": [public_row(row) for row in rows]}
    if arguments.public_report is not None:
        arguments.public_report.write_text(json.dumps(public, indent=2, ensure_ascii=False) + "\n")
    print(json.dumps(public, indent=2, ensure_ascii=False))
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
