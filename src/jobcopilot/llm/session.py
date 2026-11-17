"""Pin a local generator revision across a multi-step application request."""

import re
from dataclasses import replace

from jobcopilot.llm.ollama import OllamaError
from jobcopilot.runtime import GenerationRequest, GenerationResult, Generator


class PinnedGenerator:
    """Check model identity and retain one validated revision across calls.

    Generators without revision diagnostics remain explicitly unverified. The
    local Ollama adapter validates the forwarded revision before sending text.
    """

    def __init__(self, generator: Generator, expected_revision: str | None = None) -> None:
        if expected_revision is not None and not re.fullmatch(r"[a-f0-9]{64}", expected_revision):
            raise ValueError("Expected a SHA-256 model revision")
        self.generator = generator
        self.pinned_revision = expected_revision
        self.validated_model_digest: str | None = None
        self.unverified_failures = 0

    def generate(self, request: GenerationRequest) -> GenerationResult:
        """Forward a bounded request and reject identity or revision changes."""
        if (
            request.model_revision is not None
            and self.pinned_revision is not None
            and request.model_revision != self.pinned_revision
        ):
            raise OllamaError("Generation request conflicts with the pinned model revision")
        revision = self.pinned_revision or request.model_revision
        self.validated_model_digest = None
        try:
            result = self.generator.generate(replace(request, model_revision=revision))
        except (ValueError, OSError, RuntimeError):
            self.unverified_failures += 1
            raise
        if (
            not isinstance(result, GenerationResult)
            or result.model != request.model
            or not isinstance(result.text, str)
        ):
            raise OllamaError("Local generator returned a different model or invalid response")
        observed = getattr(self.generator, "validated_model_digest", None)
        if observed is not None:
            if not isinstance(observed, str) or not re.fullmatch(r"[a-f0-9]{64}", observed):
                raise OllamaError("Invalid local model revision diagnostic")
            if revision is not None and observed != revision:
                raise OllamaError("Local model revision changed during this request")
            self.pinned_revision = observed
            self.validated_model_digest = observed
        return result
