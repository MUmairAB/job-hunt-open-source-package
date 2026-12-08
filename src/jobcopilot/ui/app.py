"""Expose bounded local browser requests to an injected application backend."""

import asyncio
import hmac
import ipaddress
import json
import secrets
import sqlite3
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException

from jobcopilot import __version__
from jobcopilot.sources.capture import CapturedPage, CaptureError, ReviewedPosting
from jobcopilot.ui.pairing import PairingError, is_extension_origin
from jobcopilot.workspace_filters import JobFilters

ASSETS = Path(__file__).with_name("assets")
MAX_JSON_BYTES = 32_768
MAX_AUDIO_BYTES = 1_920_044
# A captured page carries visible text, a selection and structured data.
MAX_CAPTURE_BYTES = 3_000_000
EXTENSION_PREFIX = "/api/extension/"


class UiBackend(Protocol):
    """Supply private application data without exposing configuration secrets."""

    def session_info(self) -> dict[str, Any]: ...
    def jobs(
        self, query: str, limit: int, filters: JobFilters | None = None
    ) -> list[dict[str, Any]]: ...
    def job_facets(self, query: str = "", filters: JobFilters | None = None) -> dict[str, Any]: ...
    def job(self, job_id: int) -> dict[str, Any]: ...
    def application_packet(self, job_id: int) -> dict[str, Any]: ...
    def evidence(self) -> list[dict[str, Any]]: ...
    def tracker(self) -> dict[str, Any]: ...
    def ask(self, question: str) -> dict[str, Any]: ...
    def draft(self, job_id: int, kind: str, question: str = "") -> dict[str, Any]: ...
    def drafts(self) -> list[dict[str, Any]]: ...
    def digest(self) -> str: ...
    def digest_view(self) -> dict[str, Any]: ...
    def transcribe(self, audio: bytes, cancel: threading.Event) -> dict[str, Any]: ...
    def synthesize(self, run_id: str, cancel: threading.Event) -> bytes: ...
    def pair_extension(self, code: str, origin: str) -> str: ...
    def authorize_extension(self, token: str, origin: str) -> bool: ...
    def unpair_extension(self, token: str, origin: str) -> bool: ...
    def preview_capture(self, page: CapturedPage) -> dict[str, Any]: ...
    def save_posting(self, fields: ReviewedPosting) -> dict[str, Any]: ...


class Question(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    question: str = Field(min_length=1, max_length=8000)


class DraftRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    job_id: int = Field(gt=0)
    kind: str = Field(pattern=r"^(cover_letter|cv_bullet|why_company|short_answer)$")
    question: str = Field(default="", max_length=8000)


class PairingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    code: str = Field(min_length=1, max_length=32)


class SpeechRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    run_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")


def _loopback_host(value: str) -> bool:
    try:
        parsed = urlsplit(f"http://{value}")
        if parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment:
            return False
        host = parsed.hostname
        _ = parsed.port
        return host == "localhost" or bool(host and ipaddress.ip_address(host).is_loopback)
    except ValueError:
        return False


async def _body(request: Request, maximum: int) -> bytes:
    content = bytearray()
    async for chunk in request.stream():
        if len(content) + len(chunk) > maximum:
            raise HTTPException(413, "Request exceeds the local size limit.")
        content.extend(chunk)
    return bytes(content)


async def _json(request: Request, schema: type[BaseModel], maximum: int = MAX_JSON_BYTES) -> Any:
    if request.headers.get("content-type", "").split(";")[0] != "application/json":
        raise HTTPException(415, "Use application/json.")
    raw = await _body(request, maximum)
    try:
        return schema.model_validate(json.loads(raw))
    except (ValueError, ValidationError):
        raise HTTPException(422, "Invalid request fields.") from None


async def _voice[T](request: Request, function: Callable[[threading.Event], T]) -> T:
    cancel = threading.Event()
    task = asyncio.create_task(asyncio.to_thread(function, cancel))

    def consume_failure(completed: asyncio.Task[T]) -> None:
        # A disconnected browser must not leave a private exception in asyncio logs.
        if not completed.cancelled():
            completed.exception()

    task.add_done_callback(consume_failure)
    try:
        while not task.done():
            await asyncio.sleep(0.05)
            if await request.is_disconnected():
                cancel.set()
                raise HTTPException(499, "Request cancelled.")
        return await task
    finally:
        cancel.set()


async def _extension_reply(function: Callable[..., dict[str, Any]], *arguments: Any) -> Response:
    """Run an extension request off the event loop and return only safe messages."""
    try:
        return JSONResponse(await asyncio.to_thread(function, *arguments))
    except CaptureError as error:
        return JSONResponse({"detail": str(error)}, 422)
    except (ValueError, sqlite3.Error):
        return JSONResponse(
            {"detail": "Local request could not be completed; check the workspace."}, 409
        )


def create_app(backend: UiBackend, session_token: str | None = None) -> FastAPI:
    """Create a loopback-only app with a fresh browser-session capability."""
    token = session_token or secrets.token_urlsafe(32)
    if not token.isascii() or not token.replace("-", "").replace("_", "").isalnum():
        raise ValueError("Session token must contain only URL-safe letters and digits.")
    app = FastAPI(
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        telemetry={
            "tracing": False,
            "metrics": False,
            "logs": False,
            "operation_spans": False,
            "auto_configure": False,
        },
    )

    @app.middleware("http")
    async def boundary(request: Request, call_next: Any) -> Response:
        host = request.headers.get("host", "")
        origin = request.headers.get("origin")
        rejected = not _loopback_host(host)
        unavailable = False
        if request.url.path.startswith(EXTENSION_PREFIX):
            # Extension routes accept only a paired extension, never a web page or
            # the browser session token; pairing itself needs only the extension origin.
            # Chrome omits Origin from an extension's GET requests, so every route is a
            # POST or DELETE and always carries the origin the token is bound to.
            rejected = rejected or not is_extension_origin(origin)
            if not rejected and request.url.path != EXTENSION_PREFIX + "pair":
                supplied = request.headers.get("x-jhc-extension", "")
                try:
                    rejected = not await asyncio.to_thread(
                        backend.authorize_extension, supplied, str(origin)
                    )
                except (OSError, ValueError, sqlite3.Error):
                    # A missing or outdated workspace is not a pairing problem.
                    unavailable = True
        elif origin:
            try:
                parsed = urlsplit(origin)
                rejected = (
                    rejected
                    or parsed.scheme != request.url.scheme
                    or parsed.netloc != host
                    or bool(parsed.path or parsed.query or parsed.fragment)
                )
            except ValueError:
                rejected = True
        # Browsers label each request with Sec-Fetch headers. The page that carries
        # the session capability must be a navigation, and session API calls must come
        # from that page; this keeps other extensions from fetching the capability.
        fetch_site = request.headers.get("sec-fetch-site")
        if request.url.path == "/" and fetch_site is not None:
            rejected = rejected or request.headers.get("sec-fetch-mode") != "navigate"
        if request.url.path.startswith("/api") and not request.url.path.startswith(
            EXTENSION_PREFIX
        ):
            supplied = request.headers.get("x-jhc-session", "")
            rejected = rejected or not hmac.compare_digest(supplied.encode(), token.encode())
            rejected = rejected or fetch_site not in {None, "same-origin"}
        if rejected:
            response: Response = JSONResponse({"detail": "Local session access required."}, 403)
        elif unavailable:
            response = JSONResponse(
                {"detail": "The local workspace is unavailable; check jhc serve."}, 503
            )
        else:
            try:
                response = await call_next(request)
            except Exception:
                response = JSONResponse(
                    {"detail": "Local operation failed. Check setup and retry."}, 500
                )
        response.headers.update(
            {
                "Cache-Control": "no-store",
                "Content-Security-Policy": "default-src 'self'; script-src 'self'; "
                "style-src 'self'; "
                "connect-src 'self'; img-src 'none'; media-src 'self' blob:; "
                "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'",
                "X-Content-Type-Options": "nosniff",
                "X-Frame-Options": "DENY",
                "Referrer-Policy": "no-referrer",
                "Permissions-Policy": "microphone=(self), camera=(), geolocation=()",
            }
        )
        return response

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, error: StarletteHTTPException) -> JSONResponse:
        detail = "Local request could not be completed."
        if request.url.path.startswith(EXTENSION_PREFIX):
            detail = {
                413: "The page is too large to send; select the posting text and try again.",
                422: "The page could not be read; paste the posting instead.",
            }.get(error.status_code, detail)
        return JSONResponse({"detail": detail}, error.status_code)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, error: RequestValidationError) -> JSONResponse:
        return JSONResponse({"detail": "Invalid request fields."}, 422)

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        return (ASSETS / "index.html").read_text(encoding="utf-8").replace("SESSION_TOKEN", token)

    @app.get("/assets/{name}")
    def asset(name: str) -> Response:
        if name not in {"app.js", "style.css"}:
            raise HTTPException(404)
        media = "text/javascript" if name.endswith(".js") else "text/css"
        return Response((ASSETS / name).read_text(encoding="utf-8"), media_type=media)

    @app.get("/api/session")
    def session() -> dict[str, Any]:
        return backend.session_info()

    def _filters(passes: bool, employer: str, work_type: str, min_fit: int) -> JobFilters:
        try:
            return JobFilters(
                passes=passes, employer=employer, work_type=work_type, min_fit=min_fit
            )
        except ValueError:
            raise HTTPException(422) from None

    @app.get("/api/jobs")
    def jobs(
        query: str = "",
        limit: int = 50,
        passes: bool = False,
        employer: str = "",
        work_type: str = "",
        min_fit: int = 0,
    ) -> list[dict[str, Any]]:
        if len(query) > 200 or not 1 <= limit <= 100:
            raise HTTPException(422)
        return backend.jobs(query, limit, _filters(passes, employer, work_type, min_fit))

    @app.get("/api/job-facets")
    def job_facets(
        query: str = "",
        passes: bool = False,
        employer: str = "",
        work_type: str = "",
        min_fit: int = 0,
    ) -> dict[str, Any]:
        if len(query) > 200:
            raise HTTPException(422)
        return backend.job_facets(query, _filters(passes, employer, work_type, min_fit))

    @app.get("/api/jobs/{job_id}")
    def job(job_id: int) -> dict[str, Any]:
        if job_id < 1:
            raise HTTPException(422)
        return backend.job(job_id)

    @app.get("/api/jobs/{job_id}/application")
    def application_packet(job_id: int) -> dict[str, Any]:
        if job_id < 1:
            raise HTTPException(422)
        try:
            return backend.application_packet(job_id)
        except ValueError:
            raise HTTPException(409) from None

    @app.get("/api/evidence")
    def evidence() -> list[dict[str, Any]]:
        return backend.evidence()

    @app.get("/api/tracker")
    def tracker() -> dict[str, Any]:
        return backend.tracker()

    @app.post("/api/ask")
    async def ask(request: Request) -> dict[str, Any]:
        fields = await _json(request, Question)
        return await asyncio.to_thread(backend.ask, fields.question)

    @app.post("/api/draft")
    async def draft(request: Request) -> dict[str, Any]:
        fields = await _json(request, DraftRequest)
        return await asyncio.to_thread(backend.draft, fields.job_id, fields.kind, fields.question)

    @app.get("/api/drafts")
    def drafts() -> list[dict[str, Any]]:
        return backend.drafts()

    @app.get("/api/digest")
    def digest() -> dict[str, Any]:
        return backend.digest_view()

    @app.post("/api/voice/transcribe")
    async def transcribe(request: Request) -> dict[str, Any]:
        if request.headers.get("content-type") != "audio/wav":
            raise HTTPException(415)
        audio = await _body(request, MAX_AUDIO_BYTES)
        return await _voice(request, lambda cancel: backend.transcribe(audio, cancel))

    @app.post("/api/voice/synthesize")
    async def synthesize(request: Request) -> Response:
        fields = await _json(request, SpeechRequest)
        audio = await _voice(request, lambda cancel: backend.synthesize(fields.run_id, cancel))
        if len(audio) > 20_000_000:
            raise HTTPException(413)
        return Response(audio, media_type="audio/wav")

    @app.post("/api/extension/pair")
    async def extension_pair(request: Request) -> Response:
        fields = await _json(request, PairingRequest)
        origin = request.headers.get("origin", "")
        try:
            paired = await asyncio.to_thread(backend.pair_extension, fields.code, origin)
        except PairingError as error:
            return JSONResponse({"detail": str(error)}, 403)
        except (OSError, ValueError, sqlite3.Error):
            return JSONResponse(
                {"detail": "Local request could not be completed; check the workspace."}, 409
            )
        return JSONResponse({"token": paired})

    @app.delete("/api/extension/pairing")
    async def extension_unpair(request: Request) -> dict[str, bool]:
        supplied = request.headers.get("x-jhc-extension", "")
        origin = request.headers.get("origin", "")
        return {"revoked": await asyncio.to_thread(backend.unpair_extension, supplied, origin)}

    @app.post("/api/extension/status")
    def extension_status() -> dict[str, Any]:
        return {"connected": True, "version": __version__}

    @app.post("/api/extension/preview")
    async def extension_preview(request: Request) -> Response:
        page = await _json(request, CapturedPage, MAX_CAPTURE_BYTES)
        return await _extension_reply(backend.preview_capture, page)

    @app.post("/api/extension/jobs")
    async def extension_save(request: Request) -> Response:
        fields = await _json(request, ReviewedPosting, MAX_CAPTURE_BYTES)
        return await _extension_reply(backend.save_posting, fields)

    return app
