"""Expose local language-model adapters without optional GPU dependencies."""

from jobcopilot.llm.ollama import OllamaError, OllamaGenerator

__all__ = ["OllamaError", "OllamaGenerator"]
