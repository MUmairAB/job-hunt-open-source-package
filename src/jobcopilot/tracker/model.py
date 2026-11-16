"""Ask a local model to label job-related email that the rules leave undecided."""

import json
from collections.abc import Callable

from jobcopilot.runtime import GenerationRequest, Generator
from jobcopilot.tracker.mbox import MailMessage
from jobcopilot.tracker.rules import LABELS, Classification, Label, classify

PROMPT_VERSION = "tracker-labels-v1"
MAX_EMAIL_CHARACTERS = 4000
SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {"label": {"type": "string", "enum": list(LABELS)}},
    "required": ["label"],
    "additionalProperties": False,
}
INSTRUCTIONS = (
    "You label email received by a job applicant. Choose exactly one label:\n"
    "- received: an application was submitted or acknowledged.\n"
    "- assessment: an invitation to, or reminder about, a take-home task, coding test or "
    "online assessment.\n"
    "- interview: an invitation to schedule, a confirmation or a reschedule of an interview "
    "or recruiter call about one of the applicant's applications.\n"
    "- rejection: an application will not proceed, at any stage.\n"
    "- offer: a job offer.\n"
    "- other: anything else, including job alerts, newsletters and recruiter outreach about "
    "roles the applicant did not apply for.\n"
    "Answer with JSON only.\n\nEmail:\n"
)


def model_label(
    message: MailMessage, generator: Generator, model: str, timeout_seconds: float = 120.0
) -> Label:
    """Return the model's label; an invalid answer raises ValueError."""
    email = (
        f"From: {message.sender_name} <{message.sender_address}>\nSubject: {message.subject}\n\n"
    )
    email += message.body_text[:MAX_EMAIL_CHARACTERS]
    result = generator.generate(
        GenerationRequest(
            INSTRUCTIONS + email,
            model,
            max_output_tokens=32,
            timeout_seconds=timeout_seconds,
            output_schema=SCHEMA,
        )
    )
    answer = json.loads(result.text)
    label = answer.get("label") if isinstance(answer, dict) else None
    if label not in LABELS:
        raise ValueError("Model returned an unknown label")
    return label  # type: ignore[no-any-return]


def rules_then_model(
    generator: Generator, model: str
) -> Callable[[MailMessage, frozenset[str]], Classification | None]:
    """Classify by rules, asking the model only when the rules cannot decide."""

    def classifier(message: MailMessage, known: frozenset[str]) -> Classification | None:
        decision = classify(message, known)
        if decision is not None:
            return decision
        return Classification(model_label(message, generator, model), "model")

    return classifier
