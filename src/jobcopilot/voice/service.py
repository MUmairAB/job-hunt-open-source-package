"""Validate private recordings and return editable text without executing it."""

import io
import math
import re
import sys
import tempfile
import wave
from array import array
from dataclasses import dataclass
from pathlib import Path
from threading import Event
from typing import Protocol, runtime_checkable

from jobcopilot.runtime import (
    SynthesisRequest,
    SynthesisResult,
    Synthesizer,
    Transcriber,
    TranscriptionRequest,
    TranscriptionResult,
)


@runtime_checkable
class CancellableTranscriber(Protocol):
    def transcribe_with_cancel(
        self, request: TranscriptionRequest, cancel: Event | None
    ) -> TranscriptionResult: ...


@runtime_checkable
class CancellableSynthesizer(Protocol):
    def synthesize_with_cancel(
        self, request: SynthesisRequest, cancel: Event | None
    ) -> "SynthesisResult": ...


class VoiceError(ValueError):
    """Report a speech failure while preserving the text interface."""


MAX_RECORDING_SECONDS = 60.0
MAX_RECORDING_BYTES = 2_000_000
# A fixed floor near -66 dBFS rejects silence without classifying speech or noise.
MIN_CENTERED_RMS_PCM16 = 16
NON_SPEECH_LABELS = frozenset(
    {
        "blank audio",
        "silence",
        "no speech",
        "noise",
        "background noise",
        "static",
        "music",
        "instrumental music",
        "applause",
        "laughter",
        "laughing",
        "humming",
        "blender whirring",
        "inaudible",
        "unintelligible",
        "sound of silence",
    }
)


def validate_transcript(text: str) -> None:
    """Reject empty text or wholly recognized non-speech annotations."""
    stripped = text.strip()
    annotations = re.findall(r"\([^()]*\)|\[[^\[\]]*\]", stripped)
    remainder = re.sub(r"\([^()]*\)|\[[^\[\]]*\]", "", stripped)
    labels = [" ".join(re.findall(r"[^\W_]+", value.casefold())) for value in annotations]
    if not stripped or (
        labels
        and not remainder.strip(" \t\r\n.,;!?")
        and all(label in NON_SPEECH_LABELS for label in labels)
    ):
        raise VoiceError("No speech recognized; edit or type your request")


def validate_signal(samples: bytes) -> None:
    """Reject centered RMS below 16 PCM16 units; this is not voice detection."""
    values = array("h")
    values.frombytes(samples)
    if sys.byteorder != "little":
        values.byteswap()
    count = len(values)
    total = sum(values)
    centered_energy = count * sum(value * value for value in values) - total * total
    if centered_energy < MIN_CENTERED_RMS_PCM16**2 * count**2:
        raise VoiceError("Recording is silent or too quiet; record again or type your request")


def validate_recording_limits(max_seconds: float, max_bytes: int) -> None:
    """Reject invalid budgets and keep the first speech release bounded."""
    if (
        isinstance(max_seconds, bool)
        or not math.isfinite(max_seconds)
        or not (0 < max_seconds <= MAX_RECORDING_SECONDS)
    ):
        raise VoiceError(
            "Recording duration limit must be greater than zero and at most 60 seconds"
        )
    if (
        isinstance(max_bytes, bool)
        or not isinstance(max_bytes, int)
        or not (0 < max_bytes <= MAX_RECORDING_BYTES)
    ):
        raise VoiceError("Recording size limit must be an integer between 1 and 2000000 bytes")


def validate_audio(audio: bytes, *, max_seconds: float = 60, max_bytes: int = 2_000_000) -> float:
    """Accept bounded mono 16 kHz PCM16 WAV, returning its duration."""
    validate_recording_limits(max_seconds, max_bytes)
    if not audio or len(audio) > max_bytes:
        raise VoiceError("Recording is empty or exceeds the size limit")
    try:
        with wave.open(io.BytesIO(audio)) as recording:
            if (
                recording.getnchannels() != 1
                or recording.getsampwidth() != 2
                or recording.getframerate() != 16000
                or recording.getcomptype() != "NONE"
            ):
                raise VoiceError("Use mono 16 kHz PCM16 WAV audio")
            frames = recording.getnframes()
            duration = float(frames) / 16000
            if not 0 < duration <= max_seconds:
                raise VoiceError("Recording exceeds the duration limit or contains no samples")
            samples = recording.readframes(frames)
            if len(samples) != frames * 2:
                raise VoiceError("Recording is truncated")
            validate_signal(samples)
            return duration
    except (wave.Error, EOFError) as error:
        raise VoiceError("Recording is not a valid PCM WAV file") from error


@dataclass(frozen=True)
class SpeechAudio:
    audio: bytes
    media_type: str = "audio/wav"


class VoiceService:
    """Stage audio privately; callers must review text and explicitly send it."""

    def __init__(
        self,
        transcriber: Transcriber,
        *,
        model: str,
        synthesizer: Synthesizer | None = None,
        voice: str = "en-us",
        private_root: Path = Path("data/voice"),
        max_seconds: float = 60,
        max_bytes: int = 2_000_000,
    ) -> None:
        validate_recording_limits(max_seconds, max_bytes)
        adapter_seconds = getattr(transcriber, "max_seconds", MAX_RECORDING_SECONDS)
        adapter_bytes = getattr(transcriber, "max_bytes", MAX_RECORDING_BYTES)
        if max_seconds > adapter_seconds or max_bytes > adapter_bytes:
            raise VoiceError("Service recording limits must not exceed the speech adapter limits")
        self.transcriber = transcriber
        self.synthesizer = synthesizer
        self.model = model
        self.voice = voice
        self.private_root = private_root
        self.max_seconds = max_seconds
        self.max_bytes = max_bytes

    def transcribe(self, audio: bytes, *, cancel: Event | None = None) -> TranscriptionResult:
        """Return a draft transcript; never invoke tools or change permissions."""
        if cancel is not None and cancel.is_set():
            raise VoiceError("Speech processing cancelled")
        validate_audio(audio, max_seconds=self.max_seconds, max_bytes=self.max_bytes)
        self.private_root.mkdir(parents=True, exist_ok=True, mode=0o700)
        with tempfile.TemporaryDirectory(dir=self.private_root) as directory:
            path = Path(directory) / "recording.wav"
            path.write_bytes(audio)
            request = TranscriptionRequest(path, self.model)
            if isinstance(self.transcriber, CancellableTranscriber):
                result = self.transcriber.transcribe_with_cancel(request, cancel)
            else:
                result = self.transcriber.transcribe(request)
            if cancel is not None and cancel.is_set():
                raise VoiceError("Speech processing cancelled")
            validate_transcript(result.text)
            return result

    def synthesize(self, checked_text: str, *, cancel: Event | None = None) -> SpeechAudio:
        """Read already-checked answer text and delete the transient output."""
        if self.synthesizer is None:
            raise VoiceError("Local speech output is unavailable")
        if not checked_text.strip() or len(checked_text) > 12000 or "\x00" in checked_text:
            raise VoiceError("Spoken answer is empty, invalid or too long")
        if cancel is not None and cancel.is_set():
            raise VoiceError("Speech processing cancelled")
        request = SynthesisRequest(checked_text, self.voice)
        if isinstance(self.synthesizer, CancellableSynthesizer):
            result = self.synthesizer.synthesize_with_cancel(request, cancel)
        else:
            result = self.synthesizer.synthesize(request)
        path = result.audio_path.resolve()
        if not path.is_relative_to(self.private_root.resolve()):
            raise VoiceError("Speech output must stay in the private voice directory")
        try:
            if cancel is not None and cancel.is_set():
                raise VoiceError("Speech processing cancelled")
            if not 0 < path.stat().st_size <= 16_000_000:
                raise VoiceError("Speech output exceeds its size limit")
            return SpeechAudio(path.read_bytes())
        finally:
            path.unlink(missing_ok=True)
