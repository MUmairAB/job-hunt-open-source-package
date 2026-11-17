"""Check identity and revision consistency without a local model server."""

from typing import Any

import pytest

from jobcopilot.llm.ollama import OllamaError
from jobcopilot.llm.session import PinnedGenerator
from jobcopilot.runtime import Device, DeviceSelection, GenerationRequest, GenerationResult


class Generator:
    def __init__(self) -> None:
        self.validated_model_digest: str | None = "a" * 64
        self.requests: list[GenerationRequest] = []
        self.model = "synthetic"
        self.failure: Exception | None = None

    def generate(self, request: GenerationRequest) -> GenerationResult:
        self.requests.append(request)
        if self.failure is not None:
            raise self.failure
        return GenerationResult("{}", self.model, DeviceSelection(Device.CPU, Device.CPU))


def test_success_pins_later_requests_and_rejects_revision_changes() -> None:
    delegate = Generator()
    generator = PinnedGenerator(delegate)
    request = GenerationRequest("Synthetic prompt", "synthetic")
    generator.generate(request)
    assert generator.pinned_revision == "a" * 64
    generator.generate(request)
    assert delegate.requests[-1].model_revision == "a" * 64
    delegate.validated_model_digest = "b" * 64
    with pytest.raises(OllamaError, match="changed"):
        generator.generate(request)
    assert generator.validated_model_digest is None
    assert generator.pinned_revision == "a" * 64


def test_conflicting_explicit_revision_fails_before_a_call() -> None:
    delegate = Generator()
    generator = PinnedGenerator(delegate, "a" * 64)
    with pytest.raises(OllamaError, match="conflicts"):
        generator.generate(GenerationRequest("Synthetic", "synthetic", model_revision="b" * 64))
    assert delegate.requests == []


def test_failed_call_does_not_claim_a_validated_revision() -> None:
    delegate = Generator()
    generator = PinnedGenerator(delegate)
    generator.generate(GenerationRequest("Synthetic", "synthetic"))
    delegate.failure = ValueError("Synthetic model failure")
    with pytest.raises(ValueError):
        generator.generate(GenerationRequest("Synthetic", "synthetic"))
    assert generator.validated_model_digest is None
    assert generator.unverified_failures == 1
    assert generator.pinned_revision == "a" * 64


@pytest.mark.parametrize("revision", [None, "invalid"])
def test_diagnostics_never_invent_a_model_revision(revision: Any) -> None:
    delegate = Generator()
    delegate.validated_model_digest = revision
    generator = PinnedGenerator(delegate)
    if revision is None:
        generator.generate(GenerationRequest("Synthetic", "synthetic"))
        assert generator.validated_model_digest is None and generator.pinned_revision is None
    else:
        with pytest.raises(OllamaError, match="Invalid"):
            generator.generate(GenerationRequest("Synthetic", "synthetic"))


def test_model_name_mismatch_is_rejected() -> None:
    delegate = Generator()
    delegate.model = "different-model"
    with pytest.raises(OllamaError, match="different model"):
        PinnedGenerator(delegate).generate(GenerationRequest("Synthetic", "synthetic"))
