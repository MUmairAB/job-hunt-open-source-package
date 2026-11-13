"""Verify portable device selection and bounded generation contracts."""

import pytest

from jobcopilot.runtime import BackendCapabilities, Device, GenerationRequest, select_device


@pytest.mark.parametrize("accelerator", [Device.CUDA, Device.MPS, Device.METAL])
def test_auto_uses_verified_accelerator(accelerator: Device) -> None:
    capabilities = BackendCapabilities("fake", (Device.CPU, accelerator))
    selection = select_device(Device.AUTO, capabilities)
    assert selection.selected == accelerator
    assert selection.observed is None
    assert selection.fallback_reason is None


def test_absent_gpu_fails_without_cpu_permission() -> None:
    with pytest.raises(ValueError, match="fallback"):
        select_device(Device.AUTO, BackendCapabilities("fake", (Device.CPU,)))


def test_cpu_fallback_is_visible() -> None:
    selection = select_device(
        Device.AUTO, BackendCapabilities("fake", (Device.CPU,)), allow_cpu_fallback=True
    )
    assert selection.selected == Device.CPU
    assert selection.fallback_reason


@pytest.mark.parametrize("requested", [Device.CUDA, Device.MPS, Device.METAL])
def test_explicit_unavailable_device_never_silently_falls_back(requested: Device) -> None:
    with pytest.raises(ValueError, match="requested device"):
        select_device(
            requested, BackendCapabilities("fake", (Device.CPU,)), allow_cpu_fallback=True
        )


def test_explicit_cpu_does_not_require_fallback() -> None:
    assert (
        select_device(Device.CPU, BackendCapabilities("fake", (Device.CPU,))).selected == Device.CPU
    )


def test_server_manages_auto_without_claiming_observed_gpu() -> None:
    selection = select_device(Device.AUTO, BackendCapabilities("ollama", (), manages_device=True))
    assert selection.requested == Device.AUTO
    assert selection.selected is None
    assert selection.observed is None


def test_auto_is_not_a_capability() -> None:
    with pytest.raises(ValueError):
        BackendCapabilities("fake", (Device.AUTO,))


def test_fallback_permission_cannot_invent_cpu_capability() -> None:
    with pytest.raises(ValueError):
        select_device(Device.AUTO, BackendCapabilities("fake", ()), allow_cpu_fallback=True)


@pytest.mark.parametrize("limit", [0, -1, 131073, True, 1.5])
def test_generation_rejects_invalid_output_limits(limit: int) -> None:
    with pytest.raises(ValueError, match="max_output_tokens"):
        GenerationRequest("synthetic question", "local-model", max_output_tokens=limit)


@pytest.mark.parametrize("timeout", [0, -1, 3601, float("nan"), float("inf"), True])
def test_generation_rejects_invalid_timeouts(timeout: float) -> None:
    with pytest.raises(ValueError, match="timeout_seconds"):
        GenerationRequest("synthetic question", "local-model", timeout_seconds=timeout)


def test_generation_carries_schema_and_revision() -> None:
    schema: dict[str, object] = {"type": "object", "required": ["skills"]}
    request = GenerationRequest(
        "synthetic question", "local-model", output_schema=schema, model_revision="test-revision"
    )
    assert request.output_schema == schema
    assert request.model_revision == "test-revision"
    assert request.max_output_tokens > 0
    assert request.timeout_seconds > 0
