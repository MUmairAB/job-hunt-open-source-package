"""Run explicitly configured offline executables with bounded private artifacts."""

import os
import re
import subprocess
import tempfile
import time
from pathlib import Path
from threading import Event, Thread

from jobcopilot.runtime import (
    Device,
    DeviceSelection,
    SynthesisRequest,
    SynthesisResult,
    TranscriptionRequest,
    TranscriptionResult,
)
from jobcopilot.voice.service import (
    VoiceError,
    validate_audio,
    validate_recording_limits,
    validate_transcript,
)


def run_local(
    arguments: list[str],
    *,
    timeout_seconds: float,
    cancel: Event | None = None,
    stdin: bytes | None = None,
    output_path: Path | None = None,
    max_output_bytes: int = 16_000_000,
) -> None:
    """Run without shell or inherited network proxies; discard process diagnostics."""
    if not 0 < timeout_seconds <= 600:
        raise VoiceError("Speech timeout must be between zero and 600 seconds")
    if cancel is not None and cancel.is_set():
        raise VoiceError("Speech processing cancelled")
    executable = Path(arguments[0])
    if (
        not executable.is_absolute()
        or not executable.is_file()
        or not os.access(executable, os.X_OK)
    ):
        raise VoiceError("Configure an absolute path to an installed local speech executable")
    environment = {key: value for key, value in os.environ.items() if "proxy" not in key.lower()}
    with subprocess.Popen(
        arguments,
        stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        shell=False,
        env=environment,
    ) as process:

        def write_input() -> None:
            if process.stdin is not None:
                try:
                    process.stdin.write(stdin or b"")
                    process.stdin.close()
                except (BrokenPipeError, OSError):
                    pass

        writer = Thread(target=write_input, daemon=True)
        writer.start()
        started = time.monotonic()
        try:
            while process.poll() is None:
                if cancel is not None and cancel.is_set():
                    raise VoiceError("Speech processing cancelled")
                if time.monotonic() - started >= timeout_seconds:
                    raise VoiceError("Speech processing timed out")
                if (
                    output_path is not None
                    and output_path.exists()
                    and output_path.stat().st_size > max_output_bytes
                ):
                    raise VoiceError("Speech engine output exceeds its size limit")
                time.sleep(0.02)
            if process.returncode:
                raise VoiceError("Local speech engine failed; use the text interface")
        finally:
            if process.poll() is None:
                process.kill()
            process.wait()
            writer.join(timeout=1)


class WhisperCppTranscriber:
    """Use the CPU baseline; GPU selection requires a separate verified adapter."""

    def __init__(
        self,
        executable: Path,
        model_path: Path,
        *,
        requested_device: Device = Device.CPU,
        max_seconds: float = 60,
        max_bytes: int = 2_000_000,
        allow_cpu_fallback: bool = False,
        timeout_seconds: float = 120,
        cancel: Event | None = None,
    ) -> None:
        validate_recording_limits(max_seconds, max_bytes)
        self.max_seconds = max_seconds
        self.max_bytes = max_bytes
        if requested_device not in (Device.CPU, Device.AUTO):
            raise VoiceError("This speech adapter has no verified accelerator capability")
        if requested_device == Device.AUTO and not allow_cpu_fallback:
            raise VoiceError("Automatic CPU speech requires explicit fallback permission")
        if not executable.is_absolute() or not model_path.is_absolute():
            raise VoiceError("Configure absolute local executable and model paths")
        self.executable = executable.resolve()
        self.model_path = model_path.resolve()
        self.timeout_seconds = timeout_seconds
        self.cancel = cancel
        self.device = DeviceSelection(
            requested_device,
            Device.CPU,
            None,
            "CPU-only speech adapter" if requested_device == Device.AUTO else None,
        )

    def transcribe(self, request: TranscriptionRequest) -> TranscriptionResult:
        """Transcribe an English WAV and remove all generated sidecar files."""
        return self.transcribe_with_cancel(request, self.cancel)

    def transcribe_with_cancel(
        self, request: TranscriptionRequest, cancel: Event | None
    ) -> TranscriptionResult:
        """Transcribe with a per-operation cancellation signal."""
        if request.language != "en" or not self.model_path.is_file():
            raise VoiceError("An installed local English model is required")
        if request.audio_path.stat().st_size > self.max_bytes:
            raise VoiceError("Recording exceeds the size limit")
        validate_audio(
            request.audio_path.read_bytes(), max_seconds=self.max_seconds, max_bytes=self.max_bytes
        )
        with tempfile.TemporaryDirectory(dir=request.audio_path.parent) as directory:
            output = Path(directory) / "transcript"
            run_local(
                [
                    str(self.executable),
                    "-m",
                    str(self.model_path),
                    "-f",
                    str(request.audio_path),
                    "-l",
                    "en",
                    "-ng",
                    "-otxt",
                    "-of",
                    str(output),
                ],
                timeout_seconds=self.timeout_seconds,
                cancel=cancel,
                output_path=output.with_suffix(".txt"),
                max_output_bytes=100_000,
            )
            transcript = output.with_suffix(".txt")
            if not transcript.is_file() or transcript.stat().st_size > 100_000:
                raise VoiceError("Speech engine did not produce a bounded transcript")
            text = transcript.read_text(encoding="utf-8").strip()
            validate_transcript(text)
            return TranscriptionResult(
                text,
                request.model,
                DeviceSelection(
                    self.device.requested,
                    self.device.selected,
                    Device.CPU,
                    self.device.fallback_reason,
                ),
            )


class EspeakSynthesizer:
    """Write private WAV with an installed eSpeak NG built-in English voice."""

    def __init__(
        self,
        executable: Path,
        *,
        private_root: Path = Path("data/voice"),
        timeout_seconds: float = 60,
        cancel: Event | None = None,
    ) -> None:
        if not executable.is_absolute():
            raise VoiceError("Configure an absolute local speech executable path")
        self.executable = executable.resolve()
        self.private_root = private_root
        self.timeout_seconds = timeout_seconds
        self.cancel = cancel

    def synthesize(self, request: SynthesisRequest) -> SynthesisResult:
        """Return a private output that the caller must consume and delete."""
        return self.synthesize_with_cancel(request, self.cancel)

    def synthesize_with_cancel(
        self, request: SynthesisRequest, cancel: Event | None
    ) -> SynthesisResult:
        """Synthesize with a per-operation cancellation signal."""
        if not re.fullmatch(r"en(?:-[a-z]{2})?", request.voice):
            raise VoiceError("Select an installed built-in English voice")
        if not request.text.strip() or len(request.text) > 12000 or "\x00" in request.text:
            raise VoiceError("Spoken answer is empty, invalid or too long")
        self.private_root.mkdir(parents=True, exist_ok=True, mode=0o700)
        descriptor, name = tempfile.mkstemp(suffix=".wav", dir=self.private_root)
        os.close(descriptor)
        output = Path(name)
        try:
            run_local(
                [
                    str(self.executable),
                    "--stdin",
                    "-v",
                    request.voice,
                    "-w",
                    str(output),
                ],
                timeout_seconds=self.timeout_seconds,
                cancel=cancel,
                output_path=output,
                stdin=request.text.encode("utf-8"),
            )
            if not 44 < output.stat().st_size <= 16_000_000:
                raise VoiceError("Speech engine did not produce bounded audio")
            return SynthesisResult(output, request.voice, DeviceSelection(Device.CPU, Device.CPU))
        except BaseException:
            output.unlink(missing_ok=True)
            raise
