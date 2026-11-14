# Local generation

`OllamaGenerator` implements the lightweight generation contract without GPU
framework dependencies. It contacts a numeric loopback address directly, uses no
environment proxy, follows no redirects, and bounds request size, response size
and total inference time. The source-fetching transport is separate.

Before sending posting text, the adapter requires an exact boolean `true` in
`GET /api/status` at `cloud.disabled`, an exact installed model tag with a positive
local GGUF size and digest, and local completion metadata from `/api/show`.
Remote model metadata is refused. Cloud status is checked again before sending
the prompt. Model inventory is checked before and after generation; detected
changes fail without recording a validated revision. The daemon is trusted local
software: these checks are not an atomic digest lock. Do not pull, copy or replace
models concurrently with an extraction run.

The cloud-status endpoint is experimental in upstream code. Unsupported daemons
fail closed. The interface was verified against Ollama **v0.40.16**, released on
9 November 2026: [status types](https://github.com/ollama/ollama/blob/v0.40.16/api/types.go),
[routes](https://github.com/ollama/ollama/blob/v0.40.16/server/routes.go), and
[generation options](https://docs.ollama.com/api/generate).

## Setup

Install an appropriate local Ollama release, then start the daemon in a separate
terminal with cloud features disabled. For example, on macOS or Linux:

```sh
OLLAMA_NO_CLOUD=1 OLLAMA_CONTEXT_LENGTH=16384 ollama serve
```

The [upstream local-only instructions](https://docs.ollama.com/faq#how-do-i-disable-ollamas-cloud-features)
also describe server configuration and restarting after changes. Windows users
should set the same environment values for the daemon process using the upstream
platform instructions. Bind the service to loopback and keep its logs private.

An initial candidate is
[`qwen3:4b-instruct-2507-q4_K_M`](https://ollama.com/library/qwen3:4b-instruct-2507-q4_K_M):
4.02 billion parameters, approximately 2.5 GB of quantized weights, and an Apache
2.0 model license on its registry page. Installation is a separate download:

```sh
ollama pull qwen3:4b-instruct-2507-q4_K_M
```

The application never pulls models automatically. Ollama's code has its own
[MIT license](https://github.com/ollama/ollama/blob/v0.40.16/LICENSE); model weights
retain their separate license. Weight size is not peak inference memory.
This candidate is not a quality or hardware recommendation established by a
completed benchmark.

Configure an installed tag in private `data/config.toml`:

```toml
[models]
backend = "ollama"
endpoint = "http://127.0.0.1:11434"
model = "qwen3:4b-instruct-2507-q4_K_M"
device = "auto"
allow_cpu_fallback = true
```

This adapter delegates placement to the server, so it requires explicit CPU
fallback permission and reports selected and observed devices as unknown. It
rejects explicit CPU/CUDA/MPS/Metal overrides because it cannot enforce those
requests through this interface. Apple and NVIDIA deployment use the same
contract; their actual placement and performance require separate measurements.

## Extraction boundary

`extract_description` wraps the unchanged source as untrusted JSON data and
requests the extraction schema. It bounds attempts, output tokens and total wall
time. The synchronous adapter must honor the remaining per-request deadline;
late results are refused. Duplicate JSON keys, nonfinite numbers, malformed
fields and incorrect Unicode spans fail validation. Exact quote equality proves
mechanical provenance, not that the quote supports the model's interpretation.

Generation disables thinking, streaming, prompt truncation and context shifting,
and refuses incomplete or token-limit-stopped output. An input that exceeds the
daemon's context must fail rather than silently dropping source text. Real
quality, latency and memory remain separate evaluation tasks. Never report
synthetic schema tests as measured extraction accuracy.
