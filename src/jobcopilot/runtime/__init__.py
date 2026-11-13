"""Expose portable local inference contracts without importing model frameworks."""

import math
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Protocol


class Device(StrEnum):
    AUTO = "auto"
    CPU = "cpu"
    CUDA = "cuda"
    MPS = "mps"
    METAL = "metal"


@dataclass(frozen=True)
class BackendCapabilities:
    """Describe verified backend capabilities supplied by its future adapter.

    OS or architecture names alone do not establish accelerator availability.
    A server-managed backend reports observations separately after execution.
    """

    backend: str
    available_devices: tuple[Device, ...]
    manages_device: bool = False

    def __post_init__(self) -> None:
        """Reject policy values presented as verified hardware capabilities."""
        if Device.AUTO in self.available_devices:
            raise ValueError("auto is a policy, not an available device")


@dataclass(frozen=True)
class DeviceSelection:
    """Keep requested policy and candidate selection separate from actual observation.

    A selected device is a candidate, not evidence of successful execution.
    Server-managed auto selection remains unknown until an adapter observes it;
    that adapter must enforce CPU fallback permission before returning a result.
    """

    requested: Device
    selected: Device | None
    observed: Device | None = None
    fallback_reason: str | None = None


def select_device(
    requested: Device,
    capabilities: BackendCapabilities,
    *,
    allow_cpu_fallback: bool = False,
) -> DeviceSelection:
    """Select a verified device or defer auto selection to a local server.

    None selected means server-managed, not proof of GPU execution. Adapters
    must disable daemon-side cloud use and redirects before sending content.
    """
    available = capabilities.available_devices
    if requested != Device.AUTO:
        if requested not in available:
            raise ValueError(f"{capabilities.backend} cannot use requested device {requested}")
        return DeviceSelection(requested, requested)
    if capabilities.manages_device:
        return DeviceSelection(requested, None)
    for candidate in (Device.CUDA, Device.MPS, Device.METAL):
        if candidate in available:
            return DeviceSelection(requested, candidate)
    if Device.CPU in available and allow_cpu_fallback:
        return DeviceSelection(requested, Device.CPU, fallback_reason="No accelerator available")
    raise ValueError("No accelerator available; CPU fallback requires explicit configuration")


@dataclass(frozen=True)
class TextRequest:
    text: str
    model: str


@dataclass(frozen=True)
class GenerationRequest:
    """Bound generation and optionally request a JSON-schema-constrained response."""

    text: str
    model: str
    max_output_tokens: int = 1024
    timeout_seconds: float = 120.0
    output_schema: dict[str, object] | None = None
    model_revision: str | None = None

    def __post_init__(self) -> None:
        """Reject invalid token and time budgets before execution."""
        if isinstance(self.max_output_tokens, bool) or not isinstance(self.max_output_tokens, int):
            raise ValueError("max_output_tokens must be an integer")
        if not 1 <= self.max_output_tokens <= 131072:
            raise ValueError("max_output_tokens must be between 1 and 131072")
        if (
            isinstance(self.timeout_seconds, bool)
            or not isinstance(self.timeout_seconds, (int, float))
            or not math.isfinite(self.timeout_seconds)
            or not 0 < self.timeout_seconds <= 3600
        ):
            raise ValueError("timeout_seconds must be finite and between 0 and 3600")


@dataclass(frozen=True)
class GenerationResult:
    text: str
    model: str
    device: DeviceSelection


@dataclass(frozen=True)
class EmbeddingResult:
    vector: tuple[float, ...]
    model: str
    device: DeviceSelection


@dataclass(frozen=True)
class RerankRequest:
    query: str
    documents: tuple[str, ...]
    model: str


@dataclass(frozen=True)
class RerankResult:
    scores: tuple[float, ...]
    model: str
    device: DeviceSelection


@dataclass(frozen=True)
class TranscriptionRequest:
    audio_path: Path
    model: str
    language: str = "en"


@dataclass(frozen=True)
class TranscriptionResult:
    text: str
    model: str
    device: DeviceSelection


@dataclass(frozen=True)
class SynthesisRequest:
    text: str
    voice: str


@dataclass(frozen=True)
class SynthesisResult:
    audio_path: Path
    voice: str
    device: DeviceSelection


class Generator(Protocol):
    def generate(self, request: GenerationRequest) -> GenerationResult:
        """Generate text within the request limits using a local model."""
        ...


class Embedder(Protocol):
    def embed(self, request: TextRequest) -> EmbeddingResult:
        """Embed text using a local model."""
        ...


class Reranker(Protocol):
    def rerank(self, request: RerankRequest) -> RerankResult:
        """Score each document against the query in input order."""
        ...


class Transcriber(Protocol):
    def transcribe(self, request: TranscriptionRequest) -> TranscriptionResult:
        """Transcribe local audio without sending it to a remote service."""
        ...


class Synthesizer(Protocol):
    def synthesize(self, request: SynthesisRequest) -> SynthesisResult:
        """Synthesize text into a local audio artifact."""
        ...
