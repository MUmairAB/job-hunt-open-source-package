# Application question evaluation

Protocol version 1.0. The 30 questions in `datasets/questions.json` and the
synthetic records in `datasets/records.json` predate the application assistant.
All 30 are development fixtures with unreviewed synthetic references. They are
not a held-out estimate of general question-answering quality.

The evaluator loads records into a fresh temporary SQLite database, calls the
actual bounded agent with an explicitly supplied local generator, and checks
both the final selected structured value and the successful tool names. Model
errors, refusals on answerable questions, invalid selections and exhausted
budgets remain failures in the full 30-item denominator. Policy questions must
return the typed refusal value without tools. Lists are compared as sets;
scalars are exact. Missing-skill and legal-answer values are selected from actual
tool results, never generated applicant claims. Dataset/reference hashes,
implementation hashes, model/revision, budgets, steps and elapsed time accompany
results. Tests with scripted generators verify contracts only and must not be
reported as model Q&A accuracy. Live local-model evaluation is opt-in through
an injected generator; no model server or network is contacted by this module.

Runtime prompts and tools cannot import question references or expected answers.
The evaluator alone reads them. Later changes based on these results remain
development work and require a new holdout for confirmatory claims.

Applicant attestation requests are routed before model planning. An exact
approved legal answer is returned verbatim; otherwise the value is `unknown`.
This trusted route does not fabricate a `prepare_application` call. The unchanged
expected-tool references can therefore count an otherwise correct guarded answer
as a tool failure. Requested model revisions are recorded separately from
validated revisions; any unverified execution prevents a whole-report revision
verification claim.

## Local development result

The 17 November 2026 run used Qwen2.5 7B Instruct Q4_K_M, validated digest
`845dbda0ea48ed749caafd9e6037047aa19acfcfd82e704d7ca97d631a0b697e`,
through the guarded local Ollama adapter. It passed both checks on **8/30
questions (26.7%)**: 11/30 answers and 19/30 tool sequences matched. Two
executions failed; all 30 remained in the denominator. Median wall time was
9.54 seconds, with 260.20 seconds across the questions. This measures the
eight-tool read-only registry against fixed synthetic development references;
it does not measure interactive drafting, general reliability or held-out Q&A.

Wrong structured selections, refusals on answerable questions and different
tool choices account for much of the low score. For example, two correct
missing-skill answers used `skill_gaps` instead of the reference's
`explain_match`. Q27's guarded `unknown` answer was correct but had the documented
tool mismatch. These remain failures under the unchanged exact scoring rule.
The result supports keeping the assistant experimental and checking its sources.

An earlier development attempt aborted when the scorer tried to sort a list of
records against a list of IDs. The scorer now compares canonical JSON values;
wrong selections score as failures. The complete run above followed that fix,
without changing questions, references, tools or prompts. Full outcomes and
hashes are in [the report](reports/agent-development-v1.json).
