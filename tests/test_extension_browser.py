"""Load the unpacked extension in Chromium against a local server and synthetic pages.

Run with `pytest --run-browser` after `playwright install chromium`. The test
opens the popup page in a tab and drives it there; the one step it cannot
automate is the toolbar click that opens the popup over a page.
"""

import functools
import hashlib
import json
import re
import socket
import threading
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest

from jobcopilot.config import load_settings
from jobcopilot.db import connect_database
from jobcopilot.demo import build_demo
from jobcopilot.ui import create_app
from jobcopilot.ui.pairing import create_pairing_code, list_extension_clients
from jobcopilot.workspace import Workspace

pytestmark = [pytest.mark.browser, pytest.mark.enable_socket]

EXTENSION = (Path(__file__).parents[1] / "extension").resolve()
PAGES = Path(__file__).parent / "fixtures" / "extension"
EXPECTED: dict[str, dict[str, str]] = json.loads(
    (PAGES / "expected.json").read_text(encoding="utf-8")
)["pages"]
SAVED_URL = "https://careers.copperwren.example/jobs/ml-evaluation-engineer"


def extension_id(path: Path) -> str:
    """Return the ID Chrome gives an unpacked extension loaded from this folder."""
    digest = hashlib.sha256(str(path).encode("utf-8")).hexdigest()[:32]
    return "".join(chr(ord("a") + int(character, 16)) for character in digest)


def free_port() -> int:
    with closing(socket.socket()) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


@contextmanager
def serve_app(config: Path, port: int) -> Iterator[None]:
    import uvicorn

    app = create_app(Workspace(load_settings(config)))
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", access_log=False)
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 20
    while not server.started:
        if time.monotonic() > deadline or not thread.is_alive():
            raise RuntimeError("Local server did not start")
        time.sleep(0.05)
    try:
        yield
    finally:
        server.should_exit = True
        thread.join(10)


class QuietPages(SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        return


@contextmanager
def serve_pages() -> Iterator[int]:
    handler = functools.partial(QuietPages, directory=str(PAGES))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield int(server.server_address[1])
    finally:
        server.shutdown()
        server.server_close()


def start_popup(popup: Any, tab: dict[str, Any] | int) -> str:
    """Run the popup for a tab ID, or for a tab-like object, and return its final state."""
    popup.evaluate(
        """async (tab) => {
            const module = await import("./popup.js");
            await module.start(typeof tab === "number" ? await chrome.tabs.get(tab) : tab);
        }""",
        tab,
    )
    return str(popup.get_attribute("body", "data-state"))


def page_reader() -> tuple[str, str, str]:
    """Return the extension's in-page reader and its two blocked-address patterns."""
    source = (EXTENSION / "capture.js").read_text(encoding="utf-8")
    start = source.index("function readPage(")
    reader = source[start : source.index("\n}\n", start) + 2]
    patterns = [
        re.search(rf"const {name} = /(.+)/;", source)
        for name in ("BLOCKED_HOST", "BLOCKED_REFERENCE")
    ]
    assert all(patterns)
    return reader, *(found.group(1) for found in patterns if found)  # type: ignore[return-value]


def test_extension_pairs_captures_saves_and_shows_fit(tmp_path: Path) -> None:
    # Fail, rather than skip, when --run-browser is given without the browser extra.
    from playwright import sync_api

    demo = build_demo(tmp_path / "demo")
    database = demo.config.parent / "jobcopilot.sqlite3"
    port = free_port()
    with serve_app(demo.config, port), serve_pages() as page_port:
        with sync_api.sync_playwright() as playwright:
            context = playwright.chromium.launch_persistent_context(
                str(tmp_path / "profile"),
                channel="chromium",
                headless=True,
                args=[f"--disable-extensions-except={EXTENSION}", f"--load-extension={EXTENSION}"],
            )
            try:
                # Synthetic pages must not reach the network.
                context.route(
                    re.compile(r"^https?://"),
                    lambda route: (
                        route.continue_()
                        if urlsplit(route.request.url).hostname == "127.0.0.1"
                        else route.abort()
                    ),
                )
                popup = context.new_page()
                popup.goto(f"chrome-extension://{extension_id(EXTENSION)}/popup.html")
                popup.wait_for_selector('body[data-state="setup"]')
                with closing(connect_database(database, must_exist=True)) as connection:
                    code = create_pairing_code(connection)
                popup.fill("#server", f"http://127.0.0.1:{port}")
                popup.fill("#code", code)
                popup.click("#setup-form button")
                # Opened in a tab, the popup is itself the active tab, so it offers paste mode.
                popup.wait_for_selector('body[data-state="paste"]')

                captured: dict[str, dict[str, str]] = {}
                for name, expected in EXPECTED.items():
                    page = context.new_page()
                    page.goto(f"http://127.0.0.1:{page_port}/{name}")
                    if "select" in expected:
                        page.evaluate(
                            """(selector) => {
                                const range = document.createRange();
                                range.selectNodeContents(document.querySelector(selector));
                                getSelection().removeAllRanges();
                                getSelection().addRange(range);
                            }""",
                            expected["select"],
                        )
                    tab_id = popup.evaluate(
                        "async (address) => (await chrome.tabs.query({url: address}))[0].id",
                        page.url,
                    )
                    state = start_popup(popup, tab_id)
                    captured[name] = {
                        "state": state,
                        "message": popup.inner_text("#message"),
                        **{
                            field: popup.input_value(f"#{field}")
                            for field in ("title", "company", "location", "url", "text")
                        },
                        "note": popup.inner_text("#review-note"),
                    }
                    page.close()

                notes = {
                    "structured_data": "structured job data",
                    "selection": "text you selected",
                    "page": "visible text",
                }
                for name, expected in EXPECTED.items():
                    result = captured[name]
                    if "error" in expected:
                        assert result["state"] == "paste", name
                        assert expected["error"] in result["message"], name
                        continue
                    assert result["state"] == "review", (name, result["message"])
                    assert (result["title"], result["company"], result["location"]) == (
                        expected["title"],
                        expected["company"],
                        expected["location"],
                    ), name
                    assert notes[expected["source"]] in result["note"], name
                    if "text_excludes" in expected:
                        assert expected["text_excludes"] not in result["text"], name
                    assert result["url"] == f"http://127.0.0.1:{page_port}/{name}", name
                selected = captured["selection-page.html"]["text"]
                assert selected.startswith("Machine Learning Engineer, Clinical Notes")
                assert "Other roles" not in selected

                page = context.new_page()
                page.goto(f"http://127.0.0.1:{page_port}/greenhouse-style.html")
                tab_id = popup.evaluate(
                    "async (address) => (await chrome.tabs.query({url: address}))[0].id", page.url
                )
                assert start_popup(popup, tab_id) == "review"
                # Paste mode empties the read fields but keeps the tab's address as the reference.
                popup.click("#paste")
                popup.wait_for_selector('body[data-state="paste"]')
                assert popup.input_value("#title") == popup.input_value("#text") == ""
                assert popup.input_value("#url") == page.url
                assert start_popup(popup, tab_id) == "review"
                popup.click("#review-form button")
                assert "https address" in popup.inner_text("#message")
                popup.fill("#url", SAVED_URL)
                popup.click("#review-form button")
                popup.wait_for_selector('body[data-state="job"]')
                assert popup.inner_text("#job-heading") == "Saved as job 31"
                assert "Nadia Benali" in popup.inner_text("#referrers")
                assert "Python" in popup.inner_text("#matched")
                # Evidence is named by where it comes from, not by a bare ID.
                assert "backed by CV · " in popup.inner_text("#matched")
                assert "EV-" not in popup.inner_text("#matched")
                assert "jhc extract 31" in popup.inner_text("#scan-note")

                blocked = {"id": tab_id, "url": "https://www.linkedin.com/jobs/view/1"}
                assert start_popup(popup, blocked) == "paste"
                assert "LinkedIn or Indeed" in popup.inner_text("#message")
                # The address is only a reference: filled in, never read or opened.
                assert popup.input_value("#url") == blocked["url"]
                assert popup.input_value("#text") == ""

                # The page reader refuses LinkedIn even if a tab moves there after a click.
                context.route(
                    "https://www.linkedin.com/**",
                    lambda route: route.fulfill(
                        body=(PAGES / "greenhouse-style.html").read_text(encoding="utf-8"),
                        content_type="text/html",
                    ),
                )
                linkedin = context.new_page()
                linkedin.goto("https://www.linkedin.com/jobs/view/1")
                reader, host_pattern, reference_pattern = page_reader()
                arguments = json.dumps([200000, host_pattern, reference_pattern])[1:-1]
                assert linkedin.evaluate(f"({reader})({arguments})") == {"blocked": True}
                linkedin.close()

                # Another extension's page cannot fetch the workspace page and its capability,
                # while the workspace itself still loads in a tab.
                assert (
                    popup.evaluate(
                        "async (address) => (await fetch(address)).status",
                        f"http://127.0.0.1:{port}/",
                    )
                    == 403
                )
                workspace = context.new_page()
                workspace.goto(f"http://127.0.0.1:{port}/")
                workspace.wait_for_selector("#job-list > *")
                workspace.close()

                popup.click("#unpair")
                popup.wait_for_selector('body[data-state="setup"]')
                assert popup.inner_text("#message") == "Unpaired."
            finally:
                context.close()
    with closing(connect_database(database, must_exist=True)) as connection:
        [client] = list_extension_clients(connection)
        assert client.revoked_at is not None
        assert client.origin == f"chrome-extension://{extension_id(EXTENSION)}"
        saved = connection.execute("SELECT title, url_canonical FROM jobs WHERE id = 31").fetchone()
        assert tuple(saved) == ("Machine Learning Engineer, Evaluation", SAVED_URL)
