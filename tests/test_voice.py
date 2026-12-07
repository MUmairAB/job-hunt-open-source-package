"""Check speech isolation, bounds and cleanup with synthetic audio only."""

import io
import struct
import sys
import wave
from pathlib import Path
from threading import Event

import pytest

from jobcopilot.evaluation.voice import load_voice_dataset, score_transcripts
from jobcopilot.runtime import Device, DeviceSelection, TranscriptionRequest, TranscriptionResult
from jobcopilot.voice import VoiceError, VoiceService, validate_audio
from jobcopilot.voice.adapters import EspeakSynthesizer, WhisperCppTranscriber, run_local


def audio(channels: int = 1, frames: int = 160, *, amplitude: int = 512, offset: int = 0) -> bytes:
    stream = io.BytesIO()
    with wave.open(stream, "wb") as output:
        output.setnchannels(channels)
        output.setsampwidth(2)
        output.setframerate(16000)
        samples = [
            offset + (amplitude if index % 2 else -amplitude)
            for index in range(frames)
            for _ in range(channels)
        ]
        output.writeframes(struct.pack(f"<{len(samples)}h", *samples))
    return stream.getvalue()


class FakeTranscriber:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail

    def transcribe(self, request: TranscriptionRequest) -> TranscriptionResult:
        assert request.audio_path.exists()
        if self.fail:
            raise VoiceError("Synthetic failure")
        return TranscriptionResult(
            "Enable auto mode", request.model, DeviceSelection(Device.CPU, Device.CPU)
        )


@pytest.mark.parametrize("recording", [b"", b"not wav", audio(2), audio()[:-2]])
def test_reject_malformed_audio(recording: bytes) -> None:
    with pytest.raises(VoiceError):
        validate_audio(recording)


def test_recording_limits() -> None:
    with pytest.raises(VoiceError):
        validate_audio(audio(), max_seconds=0.001)
    with pytest.raises(VoiceError):
        validate_audio(audio(), max_bytes=10)


@pytest.mark.parametrize("fail", [False, True])
def test_transcript_only_and_cleanup(tmp_path: Path, fail: bool) -> None:
    service = VoiceService(FakeTranscriber(fail), model="fake", private_root=tmp_path)
    if fail:
        with pytest.raises(VoiceError):
            service.transcribe(audio())
    else:
        assert service.transcribe(audio()).text == "Enable auto mode"
        assert not hasattr(service, "dispatch")
    assert list(tmp_path.iterdir()) == []


def test_cancel_before_capture(tmp_path: Path) -> None:
    cancel = Event()
    cancel.set()
    service = VoiceService(FakeTranscriber(), model="fake", private_root=tmp_path)
    with pytest.raises(VoiceError, match="cancelled"):
        service.transcribe(audio(), cancel=cancel)
    assert list(tmp_path.iterdir()) == []


def test_subprocess_timeout_and_failure() -> None:
    with pytest.raises(VoiceError, match="timed out"):
        run_local([sys.executable, "-c", "import time; time.sleep(5)"], timeout_seconds=0.05)
    with pytest.raises(VoiceError, match="failed"):
        run_local([sys.executable, "-c", "raise SystemExit(2)"], timeout_seconds=2)


def test_subprocess_stdin_is_data(tmp_path: Path) -> None:
    path = tmp_path / "output"
    text = b"$(touch forbidden); --help\n<script>private</script>"
    run_local(
        [
            sys.executable,
            "-c",
            "import sys; from pathlib import Path; "
            "Path(sys.argv[1]).write_bytes(sys.stdin.buffer.read())",
            str(path),
        ],
        timeout_seconds=2,
        stdin=text,
    )
    assert path.read_bytes() == text


def test_gpu_and_implicit_cpu_fail(tmp_path: Path) -> None:
    for device in (Device.METAL, Device.CUDA, Device.AUTO):
        with pytest.raises(VoiceError):
            WhisperCppTranscriber(tmp_path / "engine", tmp_path / "model", requested_device=device)


def test_synthesis_invalid_voice_and_text(tmp_path: Path) -> None:
    synthesizer = EspeakSynthesizer(Path(sys.executable), private_root=tmp_path)
    from jobcopilot.runtime import SynthesisRequest

    for request in (SynthesisRequest("hello", "../../voice"), SynthesisRequest("", "en")):
        with pytest.raises(VoiceError):
            synthesizer.synthesize(request)
    assert list(tmp_path.iterdir()) == []


def test_fixed_dataset_and_error_denominators() -> None:
    data = load_voice_dataset()
    assert len(data["items"]) == 30
    predictions = {item["id"]: item["reference_text"] for item in data["items"]}
    assert score_transcripts(predictions, split="test")["wer"] == 0
    report = score_transcripts({}, split="test")
    assert report["failures"] == 15
    assert report["wer"] == 1
    assert report["task_parity"] is None


def test_whisper_flags_output_and_cleanup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import jobcopilot.voice.adapters as adapters

    model = tmp_path / "model.bin"
    model.write_bytes(b"synthetic model placeholder")
    recording = tmp_path / "recording.wav"
    recording.write_bytes(audio())
    calls: list[list[str]] = []

    def fake_run(arguments: list[str], **kwargs: object) -> None:
        calls.append(arguments)
        output = Path(arguments[arguments.index("-of") + 1]).with_suffix(".txt")
        output.write_text("Find Python roles", encoding="utf-8", newline="\n")

    monkeypatch.setattr(adapters, "run_local", fake_run)
    transcriber = WhisperCppTranscriber(
        Path(sys.executable), model, requested_device=Device.AUTO, allow_cpu_fallback=True
    )
    assert transcriber.device.observed is None
    result = transcriber.transcribe(TranscriptionRequest(recording, "base.en"))
    assert result.device.observed == Device.CPU
    assert transcriber.device.observed is None
    assert result.text == "Find Python roles"
    assert "-ng" in calls[0]
    assert result.device.fallback_reason
    assert sorted(path.name for path in tmp_path.iterdir()) == ["model.bin", "recording.wav"]


def test_synthesis_service_deletes_output(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import jobcopilot.voice.adapters as adapters

    def fake_run(arguments: list[str], **kwargs: object) -> None:
        assert kwargs["stdin"] == b"Checked answer"
        Path(arguments[arguments.index("-w") + 1]).write_bytes(audio())

    monkeypatch.setattr(adapters, "run_local", fake_run)
    service = VoiceService(
        FakeTranscriber(),
        model="fake",
        private_root=tmp_path,
        synthesizer=EspeakSynthesizer(Path(sys.executable), private_root=tmp_path),
    )
    assert service.synthesize("Checked answer").audio == audio()
    assert list(tmp_path.iterdir()) == []


def test_cancellation_reaches_running_engine() -> None:
    from threading import Timer

    cancel = Event()
    timer = Timer(0.05, cancel.set)
    timer.start()
    try:
        with pytest.raises(VoiceError, match="cancelled"):
            run_local(
                [sys.executable, "-c", "import time; time.sleep(5)"],
                timeout_seconds=2,
                cancel=cancel,
            )
    finally:
        timer.join()


def test_output_growth_is_bounded(tmp_path: Path) -> None:
    output = tmp_path / "output"
    with pytest.raises(VoiceError, match="size limit"):
        run_local(
            [
                sys.executable,
                "-c",
                "import sys,time; from pathlib import Path; "
                "Path(sys.argv[1]).write_bytes(b'x'*1000); time.sleep(5)",
                str(output),
            ],
            timeout_seconds=2,
            output_path=output,
            max_output_bytes=100,
        )


@pytest.mark.parametrize(
    "seconds,size", [(61, 1000), (float("nan"), 1000), (1, 2000001), (1, True)]
)
def test_invalid_recording_budgets(tmp_path: Path, seconds: float, size: int) -> None:
    with pytest.raises(VoiceError):
        VoiceService(FakeTranscriber(), model="fake", max_seconds=seconds, max_bytes=size)
    with pytest.raises(VoiceError):
        WhisperCppTranscriber(
            Path(sys.executable), tmp_path / "model", max_seconds=seconds, max_bytes=size
        )


def test_service_cannot_exceed_adapter_limits(tmp_path: Path) -> None:
    adapter = WhisperCppTranscriber(Path(sys.executable), tmp_path / "model", max_seconds=10)
    with pytest.raises(VoiceError, match="adapter limits"):
        VoiceService(adapter, model="fake", max_seconds=11)
    service = VoiceService(adapter, model="fake", max_seconds=10)
    assert service.max_seconds == adapter.max_seconds


def test_relative_configured_executable_paths_fail(tmp_path: Path) -> None:
    with pytest.raises(VoiceError, match="absolute"):
        WhisperCppTranscriber(Path("engine"), tmp_path / "model")
    with pytest.raises(VoiceError, match="absolute"):
        EspeakSynthesizer(Path("engine"))


@pytest.mark.parametrize("amplitude,offset", [(0, 0), (0, 2000), (15, 0), (15, 1000)])
def test_silence_gate_before_engine(tmp_path: Path, amplitude: int, offset: int) -> None:
    class NeverCalled:
        def transcribe(self, request: TranscriptionRequest) -> TranscriptionResult:
            raise AssertionError("Silent audio must not reach inference")

    service = VoiceService(NeverCalled(), model="fake", private_root=tmp_path)
    with pytest.raises(VoiceError, match="silent or too quiet"):
        service.transcribe(audio(amplitude=amplitude, offset=offset))
    assert list(tmp_path.iterdir()) == []


def test_signal_floor_is_fixed_and_centered() -> None:
    assert validate_audio(audio(amplitude=16, offset=2000)) > 0


@pytest.mark.parametrize(
    "text", ["[BLANK_AUDIO]", "(blender whirring)", "[music] (laughter)", " (silence). "]
)
def test_annotation_only_non_speech_rejected(text: str, tmp_path: Path) -> None:
    class AnnotationTranscriber:
        def transcribe(self, request: TranscriptionRequest) -> TranscriptionResult:
            return TranscriptionResult(text, "fake", DeviceSelection(Device.CPU, Device.CPU))

    service = VoiceService(AnnotationTranscriber(), model="fake", private_root=tmp_path)
    with pytest.raises(VoiceError, match="No speech"):
        service.transcribe(audio())
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    "text",
    [
        "Find [Python] jobs",
        "(Find Python jobs)",
        "[Python]",
        "[unknown event]",
        "Music jobs in Toronto",
    ],
)
def test_normal_or_unknown_annotation_text_remains_editable(text: str) -> None:
    from jobcopilot.voice.service import validate_transcript

    validate_transcript(text)


def test_adapter_also_rejects_silence_before_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import jobcopilot.voice.adapters as adapters

    def never_run(arguments: list[str], **kwargs: object) -> None:
        raise AssertionError("Silence must not reach subprocess")

    monkeypatch.setattr(adapters, "run_local", never_run)
    model = tmp_path / "model.bin"
    model.write_bytes(b"synthetic placeholder")
    recording = tmp_path / "recording.wav"
    recording.write_bytes(audio(amplitude=0))
    adapter = WhisperCppTranscriber(Path(sys.executable), model)
    with pytest.raises(VoiceError, match="silent or too quiet"):
        adapter.transcribe(TranscriptionRequest(recording, "fake"))


def test_adapter_rejects_non_speech_and_cleans_sidecar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import jobcopilot.voice.adapters as adapters

    def fake_run(arguments: list[str], **kwargs: object) -> None:
        Path(arguments[arguments.index("-of") + 1]).with_suffix(".txt").write_text(
            "(blender whirring)", encoding="utf-8", newline="\n"
        )

    monkeypatch.setattr(adapters, "run_local", fake_run)
    model = tmp_path / "model.bin"
    model.write_bytes(b"synthetic placeholder")
    recording = tmp_path / "recording.wav"
    recording.write_bytes(audio())
    adapter = WhisperCppTranscriber(Path(sys.executable), model)
    with pytest.raises(VoiceError, match="No speech"):
        adapter.transcribe(TranscriptionRequest(recording, "fake"))
    assert sorted(path.name for path in tmp_path.iterdir()) == ["model.bin", "recording.wav"]
