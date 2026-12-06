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

A working setup example is
[`qwen2.5:7b-instruct-q4_K_M`](https://ollama.com/library/qwen2.5:7b-instruct-q4_K_M):
7.62 billion parameters, approximately 4.7 GB of quantized weights, and an Apache
2.0 model license on its registry page. Installation is a separate download:

```sh
ollama pull qwen2.5:7b-instruct-q4_K_M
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
model = "qwen2.5:7b-instruct-q4_K_M"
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
includes its output schema in the prompt as well as the generation constraint.
The model supplies exact, unique quotes; application code computes Unicode
offsets and then validates the full extraction schema. An entry whose quote is
missing or ambiguous is removed, and a scalar fact with such a quote becomes
null; callers can collect the removed field names. Unverified evidence is never
kept. Before giving up on a quote, the application retries once without a short
leading section heading such as "Desired:"; the remainder must still match
exactly and uniquely. Malformed evidence and model-supplied numeric offsets fail
the whole extraction. It bounds attempts, output
tokens and total wall
time. The synchronous adapter must honor the remaining per-request deadline;
late results are refused. Duplicate JSON keys, nonfinite numbers, malformed
fields and incorrect Unicode spans fail validation. Exact quote equality proves
mechanical provenance, not that the quote supports the model's interpretation.

Generation disables thinking, streaming, prompt truncation and context shifting,
and refuses incomplete or token-limit-stopped output. An input that exceeds the
daemon's context must fail rather than silently dropping source text. Real
quality, latency and memory remain separate evaluation tasks. Never report
synthetic schema tests as measured extraction accuracy.


The initial Qwen3 4B instruct candidate was refused on the tested daemon because
its metadata advertised thinking capability without reporting supported controls.
Since 1 December 2026 such a model is accepted only under two remaining checks:
every request disables thinking, and a response with a thinking field or a
leading `<think>` tag fails the response contract. A model that reports
thinking options without `false` is still refused. Untagged reasoning in plain
text cannot be detected by these checks. Qwen2.5 7B completed a synthetic quote-based integration
check; this single development example does not establish extraction accuracy.
See the [functional pilot record](../eval/reports/model-smoke.json) for its scope.

The same model and prompt version then ran once on each of the 20 synthetic
development postings. Twelve items produced no validated extraction; the scorer
counts them as missed skills and incorrect categories rather than dropping them.
Skill F1 was 0.57 and remote-type, seniority and visa exact match were 0.40, 0.40
and 0.10. These are synthetic development results, not human-labelled or holdout
accuracy. See the [development run record](../eval/reports/extraction-qwen25-7b-development.json).

All 12 failures had one cause: the model quoted the experience line but omitted
both numeric bounds, which validation rejects, so the whole extraction was lost.
Prompt version `unique-quotes-v4` makes the bound keys required (still nullable)
in the generation schema; final validation is unchanged. On the same 20
development postings, one item failed, skill F1 was 0.97 and remote-type,
seniority and visa exact match were 0.95, 0.95 and 0.45. The fix was chosen from
these same development items, so this shows the defect was removed, not
generalization. See the [v4 run record](../eval/reports/extraction-qwen25-7b-development-v4.json).


## Owner-labelled evaluation

A review packet holds 60 stored postings selected by an AI/ML title-keyword
pattern, and the owner reviewed all of them. One development item's labels were
machine-proposed and confirmed unchanged by the owner. Postings were split by
company into development (24) and test (36) sets; rare labels were placed in
both sets by hand before any model run. Prompt versions v5 to v7 and the choice
of Qwen2.5 14B over 7B were made on development items only, while 23 of them
were reviewed. The method was then frozen and run on the test set.

The first test run had three timeouts while the machine was swapping heavily.
A rerun with the same method was decided before its scores were read. In the
rerun, no item failed; skill precision, recall and F1 were 0.36, 0.41 and 0.38;
seniority, remote type and visa sponsorship matched the owner on 22, 25 and 36
of 36 postings. On all 24 development postings the frozen method gave skill F1
0.52, which reflects tuning on those items. Pooling all 60 postings gives skill
F1 0.44; the test result is the primary held-out result for this cohort.
Skills count only when wording matches after case and whitespace
normalization, so equivalent names such as "ML" and "Machine learning" count as
errors. Rare categories have one or two test postings each, and 34 of 36 visa
labels are unknown. Labels come from a single annotator. Median time per posting
was 73 seconds on an Apple M3 Pro with 18 GB of memory, with all layers on the
GPU. See the [aggregate report](../eval/reports/extraction-owner-qwen25-14b-test.json);
postings and labels remain private.

A later exploratory run with the same frozen method reproduced the rerun's
primary metrics exactly and added secondary skill scores. Matching common
aliases and experience phrasing raised test skill F1 from 0.38 to 0.39;
ignoring whether a skill was listed as required or preferred raised it to 0.43.
On development the same changes raised F1 from 0.52 to 0.64, partly because the
alias rules were written from development errors. Most remaining test errors
are skills the owner did not label and different choices of skill granularity.

## Distilled student

The [distillation protocol](../eval/distillation.md) fine-tuned
Qwen3-4B-Instruct-2507 with a LoRA adapter on 1,502 public postings labelled by
Qwen3-235B-A22B-Instruct-2507 in FP8. Every test company was removed from the training
pool first. The adapter was merged into the weights and quantized to Q4_K_M
for Ollama. The unmodified base went through the same conversion as the
comparison row.

On the same 36 test postings, strict skill F1 was 0.36 for the fine-tuned
student, 0.30 for the converted base and 0.36 for the teacher. The paired
difference from the converted base was 0.062, with a 95% interval of 0.008 to
0.121. The gain came from recall; precision stayed at 0.28. Median time per
posting was 31 seconds on the same Mac. The frozen Qwen2.5 14B method scored
0.38 at 73 seconds per posting, measured under its own protocol. The fine-tuned
weights are not published. See the
[aggregate report](../eval/reports/distillation-v1.json).
