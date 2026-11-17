"""Provide optional local speech without dispatching application commands."""

from jobcopilot.voice.service import SpeechAudio, VoiceError, VoiceService, validate_audio

__all__ = ["SpeechAudio", "VoiceError", "VoiceService", "validate_audio"]
