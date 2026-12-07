# Architecture

Job-Hunt Copilot is a local job-search application. The core is a Python package
with SQLite persistence, typed boundaries, a CLI, and a local web UI.
Job-source access, model inference, speech, and application forms are adapters.
Domain logic does not import a GPU framework or depend on an operating system.

## Hardware portability

Apple Silicon and NVIDIA are target platforms. CPU execution provides a portable
baseline for supported models. A hardware target is not a claim of tested model
performance: adapters must pass their own execution and quality checks.

| Layer | Shared contract | Initial backend direction |
|---|---|---|
| Text generation | Typed request, output schema, bounded generation, metadata | Local Ollama; optional MLX adapter on Apple Silicon later |
| Embeddings | Ordered texts, vectors, dimensions, model revision | Local adapter supporting CPU, CUDA or MPS as its runtime permits |
| Reranking | Query and candidate IDs, ordered scores | Local adapter with the same device policy |
| Speech recognition | Bounded audio input, transcript, language, timing | Local whisper.cpp adapter |
| Speech synthesis | Text, voice, cancellable audio output | Platform-specific adapters; installed macOS speech is one option |
| Persistence and scoring | Python records, SQLite, deterministic metrics | No accelerator required |

Ollama documents both NVIDIA and Apple Metal support. Its hardware and driver
requirements must be checked for the selected release. The server controls actual
placement; a client configuration alone does not prove GPU use.
[Ollama hardware support](https://docs.ollama.com/gpu).

PyTorch's MPS and CUDA execution paths have different availability and operation
support. An adapter must probe its actual runtime and execute a small workload
before reporting the device usable. OS and CPU architecture are insufficient.
[MPS](https://docs.pytorch.org/docs/2.15/notes/mps.html),
[CUDA](https://docs.pytorch.org/docs/2.15/notes/cuda.html).

Keep backend names separate from device names. `mlx` is a backend; `metal`, `mps`,
`cuda`, and `cpu` identify distinct execution paths. An explicit device request
fails when unavailable. Automatic selection may choose CPU only when fallback is
allowed, and reports the reason. Record requested, selected, and observed devices
separately. An unknown observed device remains unknown.

Heavy packages and platform-specific libraries are optional. Importing the core,
running the CLI help, migrating SQLite, and validating datasets must work without
PyTorch, MLX, CUDA, speech models, a microphone, or a running model server.

## Local execution boundary

Model and speech adapters use local resources. HTTP model endpoints are restricted
to loopback and must not follow redirects to external hosts. A local daemon can
still proxy to a cloud model, so endpoint checks are only one layer. Ollama cloud
features must also be disabled using its documented server setting or
`OLLAMA_NO_CLOUD=1`; adapters must reject remote models and verify the daemon's
local-only behavior before private data is sent.
[Ollama local-only configuration](https://docs.ollama.com/faq#how-do-i-disable-ollamas-cloud-features).

Downloads for software, models and voices are explicit setup operations. The
application does not silently download a model or switch to a cloud service when
a resource is missing. Private profiles, mail, credentials, audio and operational
traces remain under the configured data directory. Public fixtures are synthetic.

External source adapters use verified permitted endpoints, timeouts, caching and
per-host limits. Imported content is untrusted data. LinkedIn and Indeed are not
fetched or automated; user exports and pasted text are supported inputs.

## Application boundaries

```mermaid
flowchart LR
  Boards[Public ATS boards] --> Ingest[Normalize and deduplicate]
  Pasted[Pasted text and Chrome extension captures] --> Ingest
  Ingest --> Extract[Extract fields with exact quotes]
  Profile[CV, LinkedIn export, GitHub, portfolio, notes] --> Evidence[Evidence you confirm]
  Mail[Mailbox export] --> Tracker[Label email and link applications]
  Extract --> Store[(SQLite)]
  Evidence --> Store
  Tracker --> Store
  Store --> Match[Match, gaps, referrals, digest]
  Store --> Assist[Assistant and cited drafts]
  Match --> Interface[CLI, local web UI and Chrome extension]
  Assist --> Interface
  Interface --> Apply[Manual packets and gated form filling]
  Models[Local models through Ollama] -.-> Extract
  Models -.-> Match
  Models -.-> Assist
  Speech[Optional local speech] -.-> Interface
```

All personal claims in drafts require supporting evidence. Application preparation
defaults to Manual mode. Assisted filling stops before submission; optional Auto
mode requires all safety gates. The implemented browser driver handles isolated
saved HTML only; live Assisted and Auto workflows remain pending. A pure policy
evaluates current form, evidence, approvals, configuration, session, ledger and
kill-switch snapshots. SQLite reserves budget before an action and retains
uncertain outcomes for review rather than automatic retry.
Voice uses the same tool and permission boundary,
with an editable transcript and explicit Send. It cannot supply approval for legal
answers or enable automatic submission.

SQLite migrations begin with the initial schema. Multi-table changes are atomic,
foreign keys are enabled per connection, and identifiers survive upgrades. Vector
storage is added behind persistence boundaries when the first embedding pipeline
needs it; no vector library is required for the initial scaffold.

## Verification status

Job fetching, local model adapters, matching, mailbox tracking, drafting and
optional speech have scoped measurements; the [results](results.md) collect
them, and the [evaluation summary](../eval/reports/summary.md) lists every
report. The local UI connects the same workspace operations. Application preparation and
saved synthetic form checks are implemented. Assisted filling has been measured
on one saved real Lever page; Greenhouse and Ashby pages, other Lever accounts
and live submission remain pending. Backend quality and real GPU operation must be
measured on Apple and NVIDIA hardware independently. CPU CI and simulated
device tests do not establish those results. See
[the evaluation strategy](evaluation.md).
