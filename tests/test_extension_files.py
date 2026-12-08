"""Check the extension's declared permissions and its page-handling rules offline."""

import json
import re
from pathlib import Path

from typer.testing import CliRunner

from jobcopilot import __version__
from jobcopilot.cli import app
from jobcopilot.sources.capture import BLOCKED_HOST, BLOCKED_REFERENCE
from jobcopilot.ui.extension import extension_directory

EXTENSION = Path(__file__).parents[1] / "extension"


def test_manifest_asks_only_for_the_current_tab_and_the_local_server() -> None:
    manifest = json.loads((EXTENSION / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["manifest_version"] == 3
    assert manifest["version"] == __version__
    assert sorted(manifest["permissions"]) == ["activeTab", "scripting", "storage"]
    assert manifest["host_permissions"] == ["http://127.0.0.1/*"]
    for broad in ("content_scripts", "background", "externally_connectable", "key"):
        assert broad not in manifest
    assert "content_security_policy" not in manifest


def test_manifest_icons_are_bundled_pngs_of_their_declared_size() -> None:
    manifest = json.loads((EXTENSION / "manifest.json").read_text(encoding="utf-8"))
    declared = {**manifest["icons"], **manifest["action"]["default_icon"]}
    assert set(manifest["icons"]) == {"16", "32", "48", "128"}
    for size, relative in declared.items():
        content = (EXTENSION / relative).read_bytes()
        # A PNG starts with its signature and an IHDR chunk holding width and height.
        assert content[:8] == b"\x89PNG\r\n\x1a\n", relative
        assert content[12:16] == b"IHDR", relative
        width, height = int.from_bytes(content[16:20]), int.from_bytes(content[20:24])
        assert (width, height) == (int(size), int(size)), relative


def test_scripts_render_text_and_load_no_remote_code() -> None:
    for path in EXTENSION.glob("*.js"):
        source = path.read_text(encoding="utf-8")
        assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|eval\(|new Function", source)
        assert not re.search(r"https?://(?!127\.0\.0\.1)", source), path.name
    page = (EXTENSION / "popup.html").read_text(encoding="utf-8")
    assert re.findall(r"<script[^>]*>", page) == ['<script type="module" src="popup.js">']


def test_blocked_patterns_match_the_server() -> None:
    capture = (EXTENSION / "capture.js").read_text(encoding="utf-8")
    for name, pattern in (("BLOCKED_HOST", BLOCKED_HOST), ("BLOCKED_REFERENCE", BLOCKED_REFERENCE)):
        found = re.search(rf"const {name} = /(.+)/;", capture)
        assert found is not None and found.group(1) == pattern.pattern, name


def test_cli_prints_the_folder_to_load() -> None:
    result = CliRunner().invoke(app, ["extension", "path"])
    assert result.exit_code == 0
    assert Path(result.output.strip()) == extension_directory()
    assert (extension_directory() / "manifest.json").is_file()
