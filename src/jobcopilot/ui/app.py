"""Expose bounded local browser requests to an injected application backend."""

import asyncio
import hmac
import ipaddress
import json
import secrets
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

ASSETS = Path(__file__).with_name("assets")
MAX_JSON_BYTES = 32_768
MAX_AUDIO_BYTES = 1_920_044


class UiBackend(Protocol):
    """Supply private application data without exposing configuration secrets."""

    def session_info(self) -> dict[str, Any]: ...
    def jobs(self, query: str, limit: int) -> list[dict[str, Any]]: ...
    def job(self, job_id: int) -> dict[str, Any]: ...
    def application_packet(self, job_id: int) -> dict[str, Any]: ...
    def evidence(self) -> list[dict[str, Any]]: ...
    def tracker(self) -> dict[str, Any]: ...
    def ask(self, question: str) -> dict[str, Any]: ...
    def draft(self, job_id: int, kind: str, question: str = "") -> dict[str, Any]: ...
    def drafts(self) -> list[dict[str, Any]]: ...
    def digest(self) -> str: ...
    def transcribe(self, audio: bytes, cancel: threading.Event) -> dict[str, Any]: ...
    def synthesize(self, run_id: str, cancel: threading.Event) -> bytes: ...


class Question(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    question: str = Field(min_length=1, max_length=8000)


class DraftRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    job_id: int = Field(gt=0)
    kind: str = Field(pattern=r"^(cover_letter|cv_bullet|why_company|short_answer)$")
    question: str = Field(default="", max_length=8000)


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


async def _json(request: Request, schema: type[BaseModel]) -> Any:
    if request.headers.get("content-type", "").split(";")[0] != "application/json":
        raise HTTPException(415, "Use application/json.")
    raw = await _body(request, MAX_JSON_BYTES)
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
        if origin:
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
        if request.url.path.startswith("/api"):
            supplied = request.headers.get("x-jhc-session", "")
            rejected = rejected or not hmac.compare_digest(supplied.encode(), token.encode())
        if rejected:
            response: Response = JSONResponse({"detail": "Local session access required."}, 403)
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
        return JSONResponse({"detail": "Local request could not be completed."}, error.status_code)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, error: RequestValidationError) -> JSONResponse:
        return JSONResponse({"detail": "Invalid request fields."}, 422)

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        return (ASSETS / "index.html").read_text().replace("SESSION_TOKEN", token)

    @app.get("/assets/{name}")
    def asset(name: str) -> Response:
        if name not in {"app.js", "style.css"}:
            raise HTTPException(404)
        media = "text/javascript" if name.endswith(".js") else "text/css"
        return Response((ASSETS / name).read_text(), media_type=media)

    @app.get("/api/session")
    def session() -> dict[str, Any]:
        return backend.session_info()

    @app.get("/api/jobs")
    def jobs(query: str = "", limit: int = 50) -> list[dict[str, Any]]:
        if len(query) > 200 or not 1 <= limit <= 100:
            raise HTTPException(422)
        return backend.jobs(query, limit)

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
    def digest() -> dict[str, str]:
        return {"text": backend.digest()}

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

    return app
