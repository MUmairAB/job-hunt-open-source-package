"""Inspect release archives and optionally smoke-test an isolated wheel install."""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import tarfile
import tempfile
import venv
import zipfile
from pathlib import Path, PurePosixPath

SOURCE_ROOTS = {
    "src",
    "tests",
    "eval",
    "docs",
    "config",
    "scripts",
    "training",
    "demo",
    "extension",
    "pyproject.toml",
    "uv.lock",
    "README.md",
    "LICENSE",
    "config.example.toml",
    ".python-version",
    ".gitignore",
    "PKG-INFO",
}
DEMO_FIXTURES = {
    "demo/jobs.json",
    "demo/connections/Connections.csv",
    "demo/persona/brief.md",
    "demo/persona/cv.md",
    "demo/persona/evidence-reference.json",
    "demo/persona/referral-reference.json",
    "demo/persona/target.toml",
    "demo/persona/github/repos.json",
    "demo/persona/github/readmes/clinical-text-classifier.md",
    "demo/persona/github/readmes/fraud-detection-pipeline.md",
    "demo/persona/github/readmes/policy-qa-rag.md",
    "demo/persona/github/languages/clinical-text-classifier.json",
    "demo/persona/github/languages/fraud-detection-pipeline.json",
    "demo/persona/github/languages/policy-qa-rag.json",
    "demo/persona/linkedin/Connections.csv",
    "demo/persona/linkedin/Education.csv",
    "demo/persona/linkedin/Positions.csv",
    "demo/persona/linkedin/Profile.csv",
    "demo/persona/linkedin/Skills.csv",
    "demo/persona/portfolio/index.html",
    "demo/persona/notes/fraud-model-launch.md",
    "demo/persona/notes/mentoring.md",
    "demo/persona/mail/persona.mbox",
}
# Paths inside the extension folder; the toolbar icons live in a subfolder.
EXTENSION_FILES = {
    "manifest.json",
    "popup.html",
    "popup.css",
    "popup.js",
    "api.js",
    "capture.js",
    "icons/icon-16.png",
    "icons/icon-32.png",
    "icons/icon-48.png",
    "icons/icon-128.png",
}
SMOKE_CODE = """
from contextlib import closing
import hashlib
from pathlib import Path
import socket
import sys

class RejectNetwork(socket.socket):
    def __new__(cls, *arguments, **keywords):
        raise RuntimeError('Network access is disabled during the package smoke check')

socket.socket = RejectNetwork
from jobcopilot import __version__
from jobcopilot.config import Settings, load_settings
from jobcopilot.db import connect_database, database, migrate_database
from jobcopilot.evaluation import validate_datasets
from jobcopilot.runtime import BackendCapabilities, Device, select_device

assert load_settings().application.mode == 'manual'
assert not Path('data').exists()
with closing(connect_database(Path('smoke.sqlite3'))) as connection:
    # Every packaged migration must apply, including job lifecycle tracking.
    packaged = sorted(database.MIGRATIONS_DIRECTORY.glob('[0-9]*_*.sql'))
    assert len(packaged) >= 2
    assert migrate_database(connection) == len(packaged)
    tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master")}
    assert 'board_observations' in tables
    assert 'application_attempts' in tables
    assert 'answer_bank_metadata' in tables
    assert 'extension_clients' in tables
from jobcopilot.ui.extension import extension_directory
extension_root = extension_directory()
assert sorted(
    path.relative_to(extension_root).as_posix()
    for path in extension_root.rglob('*')
    if path.is_file()
) == [
    'api.js', 'capture.js', 'icons/icon-128.png', 'icons/icon-16.png', 'icons/icon-32.png',
    'icons/icon-48.png', 'manifest.json', 'popup.css', 'popup.html', 'popup.js'
]
from jobcopilot.apply.answer_bank import LocalAnswerBank
bank = LocalAnswerBank(Settings(data_dir=Path.cwd(), database_path=Path('smoke.sqlite3')))
question = 'May the fictional workshop display the mock sample?'
choices = bank.save(question, ('Paper Moon',), is_legal=True)
assert not choices.approved_by_user
bank.approve(question, fingerprint=choices.fingerprint)
assert bank.get(question, include_answer=True).value == ('Paper Moon',)
scalar = bank.save(question, '["Paper Moon"]', is_legal=True)
assert not scalar.approved_by_user and scalar.fingerprint != choices.fingerprint
bank.approve(question, fingerprint=scalar.fingerprint)
bank.withdraw(question)
assert not bank.get(question).approved_by_user
from jobcopilot.apply.handlers.lever import inspect_lever_native_controls
from jobcopilot.apply.bootstrap import BootstrapLimits, BootstrapRefusal, HostedBootstrap
assert BootstrapLimits().seconds > 0
try:
    BootstrapLimits(seconds=0)
except BootstrapRefusal:
    pass
else:
    raise AssertionError('Packaged bootstrap limits did not refuse an invalid budget')
assert HostedBootstrap.__module__ == 'jobcopilot.apply.bootstrap'
lever_source = b'<form><label>Workshop name<input name="workshop_name"></label></form>'
lever_url = 'https://jobs.lever.co/synthetic/01234567-89ab-cdef-0123-456789abcdef/apply'
lever_form = inspect_lever_native_controls(
    lever_source, lever_url, hashlib.sha256(lever_source).hexdigest()
)
assert lever_form.controls[0].label == 'Workshop name'
assert lever_form.challenge_state == 'unknown'
assert validate_datasets()['model_quality_status'] == 'NOT_RUN'
from jobcopilot.extract.normalization import load_seed_skills
assert len(load_seed_skills()) >= 70
from importlib import resources
assert resources.files('jobcopilot.evaluation').joinpath('ranking_page.html').is_file()
from jobcopilot.graph.skills import load_relations
assert len(load_relations()) >= 40
from jobcopilot.evaluation.tracker import load_mailbox
assert len(load_mailbox()['emails']) == 100
from jobcopilot.evaluation.voice import load_voice_dataset
assert len(load_voice_dataset()['items']) == 30
from jobcopilot.evaluation.apply import run_apply_evaluation
apply_data = resources.files('jobcopilot.evaluation').joinpath('datasets', 'apply.json')
apply_report = run_apply_evaluation(Path(str(apply_data)))
assert apply_report['field_fill']['status'] == 'NOT_RUN'
assert apply_report['gate_policy']['passed'] == 66
assert apply_report['ledger_sequences']['passed'] == 6
assert 'playwright.sync_api' not in sys.modules
from jobcopilot.agent import AgentLoop
from jobcopilot.draft import CheckedDraft
from jobcopilot.voice.service import VoiceService
from jobcopilot.ui.app import create_app
from jobcopilot.workspace import Workspace
application = create_app(Workspace(load_settings()))
assert application.openapi_url is None
assert not Path('data').exists()
from jobcopilot.demo import build_demo
demo = build_demo(Path('demo-workspace'))
assert demo.jobs == 30 and demo.applications > 0
assert load_settings(demo.config).match.extractor_version == 'demo-authored-labels-v1'
for asset in ('index.html', 'app.js', 'style.css'):
    assert resources.files('jobcopilot.ui').joinpath('assets', asset).is_file()
selection = select_device(Device.CPU, BackendCapabilities('smoke', (Device.CPU,)))
assert selection.selected == Device.CPU
assert 'torch' not in sys.modules and 'mlx' not in sys.modules
print('Isolated wheel smoke check passed:', __version__)
"""


def check_source(source: Path) -> None:
    """Reject files outside the declared source release roots."""
    expected_prefix = source.name.removesuffix(".tar.gz")
    found_demo: set[str] = set()
    found_extension: set[str] = set()
    with tarfile.open(source) as archive:
        for member in archive.getmembers():
            parts = PurePosixPath(member.name).parts
            if (
                len(parts) < 2
                or parts[0] != expected_prefix
                or parts[1] not in SOURCE_ROOTS
                or ".." in parts
                or any(part.startswith(".") for part in parts[2:])
                or not member.isfile()
            ):
                raise ValueError(f"Unexpected source archive member: {member.name}")
            relative = PurePosixPath(*parts[1:]).as_posix()
            if parts[1] == "demo":
                if relative not in DEMO_FIXTURES:
                    raise ValueError(f"Unexpected demo fixture: {member.name}")
                found_demo.add(relative)
            if parts[1] == "extension":
                inside = PurePosixPath(*parts[2:]).as_posix() if len(parts) > 2 else ""
                if inside not in EXTENSION_FILES:
                    raise ValueError(f"Unexpected extension file: {member.name}")
                found_extension.add(inside)
    if found_extension != EXTENSION_FILES:
        raise ValueError("Source archive is missing extension files")
    missing = DEMO_FIXTURES - found_demo
    if missing:
        raise ValueError(f"Missing synthetic demo fixtures: {', '.join(sorted(missing))}")


def check_wheel(wheel: Path) -> None:
    """Verify portable package resources and restrict wheel contents."""
    metadata_root = wheel.name.split("-", 2)
    metadata_prefix = f"{metadata_root[0]}-{metadata_root[1]}.dist-info"
    with zipfile.ZipFile(wheel) as archive:
        for name in archive.namelist():
            parts = PurePosixPath(name).parts
            if (
                parts[0] not in {"jobcopilot", metadata_prefix}
                or ".." in parts
                or any(part.startswith(".") for part in parts)
            ):
                raise ValueError(f"Unexpected wheel member: {name}")
        archive.read("jobcopilot/db/migrations/001_initial.sql")
        archive.read("jobcopilot/py.typed")
        for name, count in (("questions", 30), ("postings", 20)):
            document = json.loads(archive.read(f"jobcopilot/evaluation/datasets/{name}.json"))
            if document["provenance"] != "synthetic" or len(document["items"]) != count:
                raise ValueError("Bundled evaluation fixtures do not match the expected contract")
        archive.read("jobcopilot/evaluation/datasets/records.json")
        archive.read("jobcopilot/db/migrations/010_application_workspace.sql")
        archive.read("jobcopilot/db/migrations/012_answer_bank_metadata.sql")
        for asset in ("index.html", "app.js", "style.css"):
            archive.read(f"jobcopilot/ui/assets/{asset}")
        drafts = json.loads(archive.read("jobcopilot/evaluation/datasets/drafts.json"))
        voice = json.loads(archive.read("jobcopilot/evaluation/datasets/voice.json"))
        if len(drafts["requests"]) != 20 or len(voice["items"]) != 30:
            raise ValueError("Bundled drafting or speech fixtures have unexpected counts")
        applications = json.loads(archive.read("jobcopilot/evaluation/datasets/apply.json"))
        expected_forms = {
            "greenhouse.html",
            "lever.html",
            "ashby.html",
            "captcha.html",
            "unknown-question.html",
            "changed-form.html",
        }
        found_forms = set()
        for record in applications["forms"]:
            relative = PurePosixPath(record["path"])
            if relative.parent != PurePosixPath("tests/fixtures/forms"):
                raise ValueError("Unexpected bundled application form path")
            content = archive.read(f"jobcopilot/evaluation/{relative}")
            if hashlib.sha256(content).hexdigest() != record["sha256"]:
                raise ValueError("Bundled application form hash changed")
            found_forms.add(relative.name)
        if found_forms != expected_forms:
            raise ValueError("Bundled application form set is incomplete")
        dedupe = json.loads(archive.read("jobcopilot/evaluation/datasets/dedupe.json"))
        if dedupe["provenance"] != "synthetic" or len(dedupe["pairs"]) != 100:
            raise ValueError("Bundled dedupe references do not match the expected contract")
        demo = json.loads(archive.read("jobcopilot/demo_data/jobs.json"))
        if demo["provenance"] != "synthetic" or len(demo["jobs"]) != 30:
            raise ValueError("Bundled demo postings do not match the expected contract")
        for fixture in DEMO_FIXTURES - {"demo/jobs.json"}:
            archive.read(f"jobcopilot/demo_data/{fixture.removeprefix('demo/')}")
        bundled = {
            PurePosixPath(name).relative_to("jobcopilot/extension").as_posix()
            for name in archive.namelist()
            if name.startswith("jobcopilot/extension/") and not name.endswith("/")
        }
        manifest = json.loads(archive.read("jobcopilot/extension/manifest.json"))
        if bundled != EXTENSION_FILES or manifest["host_permissions"] != ["http://127.0.0.1/*"]:
            raise ValueError("Bundled extension files do not match the expected contract")


def check_install(wheel: Path) -> None:
    """Install dependencies, then execute without sockets outside the source tree."""
    executable = shutil.which("uv")
    if executable is None:
        raise RuntimeError("uv is required for the isolated installation check")
    with tempfile.TemporaryDirectory(prefix="jhc-distribution-") as directory:
        root = Path(directory)
        environment_path = root / "environment"
        venv.EnvBuilder(with_pip=False).create(environment_path)
        python_path = environment_path / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        environment = os.environ.copy()
        environment.pop("PYTHONPATH", None)
        environment.pop("PYTHONHOME", None)
        subprocess.run(
            [executable, "pip", "install", "--python", str(python_path), str(wheel)],
            check=True,
            cwd=root,
            env=environment,
        )
        subprocess.run(
            [str(python_path), "-I", "-c", SMOKE_CODE], check=True, cwd=root, env=environment
        )
        subprocess.run(
            [str(python_path), "-I", "-m", "jobcopilot.cli", "version"],
            check=True,
            cwd=root,
            env=environment,
        )


def main() -> None:
    """Check one freshly built release pair and its optional isolated installation."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dist", type=Path, default=Path("dist"))
    parser.add_argument("--install", action="store_true")
    options = parser.parse_args()
    wheels = list(options.dist.glob("*.whl"))
    sources = list(options.dist.glob("*.tar.gz"))
    if len(wheels) != 1 or len(sources) != 1:
        raise ValueError("Build into a clean directory containing one wheel and one source archive")
    check_source(sources[0])
    check_wheel(wheels[0])
    if options.install:
        check_install(wheels[0].resolve())
    print("Distribution archive checks passed.")


if __name__ == "__main__":
    main()
