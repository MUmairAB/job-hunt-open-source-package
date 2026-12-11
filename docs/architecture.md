# Architecture

Job-Hunt Copilot is one Python package, `jobcopilot`, that runs on the user's
own computer. It has two front ends, the `jhc` command line and a FastAPI web
workspace bound to `127.0.0.1`, plus an unpacked Chrome extension that talks to
the web server. All state lives in SQLite. Language models run in a local
Ollama daemon, speech runs in local executables, and saved application forms
open in a Playwright-controlled Chromium with outbound requests blocked.

This page describes the system as three structures, following Bass, Clements
and Kazman's *Documenting Software Architectures: Views and Beyond*:

- the [module structure](#module-structure): how the code is divided and which
  parts may use which;
- the [component-and-connector structure](#component-and-connector-structure):
  the processes and services that exist at run time and how they talk;
- the [allocation structure](#allocation-structure): where the software runs,
  how the repository and the installed package are laid out, and how work on it
  can be divided.

The reasons behind the main choices, the quality goals they serve and the open
risks are in [architecture design](design.md).

## Overview

Postings, candidate evidence and mail enter through importers, end up in one
SQLite file, and are read back by matching, the assistant and drafting. Models
and speech are optional services on the side.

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

## Module structure

### Decomposition

The package lives in `src/jobcopilot/`. Each subpackage owns one part of the
job search; a few top-level modules hold shared policy and the entry points.

| Package or module | Responsibility | Main modules |
| --- | --- | --- |
| `config.py` | Validate the TOML configuration with Pydantic, resolve its paths relative to the config file, and accept only credential-free loopback model endpoints. No environment overrides. | `Settings`, `load_settings` |
| `runtime/` | Framework-free inference contracts: devices, generation requests and results, and the `Generator`, `Transcriber` and `Synthesizer` protocols. Imports no model framework. | `runtime/__init__.py` |
| `db/` | Open SQLite connections with foreign keys on, and apply numbered SQL migrations in one transaction. | `database.py`, `migrations/*.sql` |
| `attestation.py` | Recognize legal and attestation questions (work authorization, sponsorship, EEO and similar) with one shared pattern. | `contains_attestation`, `attestation_question` |
| `sources/` | Source records and everything that reads the outside world: pasted text, the bounded HTTPS transport and its larger limits for whole boards, Greenhouse, Lever and Ashby parsers, complete-board fetching, the reviewed board directory, and parsing of pages captured by the extension. | `models.py`, `paste.py`, `transport.py`, `boards.py`, `fetch.py`, `directory.py`, `capture.py`, `identity.py` |
| `ingest/` | Normalize text, employers and URLs; store postings as jobs; queue possible duplicates for review; open and close jobs from complete board reads; propose duplicates by description similarity. | `normalize.py`, `repository.py`, `matching.py`, `lifecycle.py`, `similarity.py`, `dedupe.py` |
| `extract/` | Ask a local model for posting fields with exact quotes, verify every quote, validate the result, and resolve skill names against the curated vocabulary and its review queue. | `extractor.py`, `schema.py`, `normalization.py`, `skills.py`, `repository.py`, `skill_seeds.json` |
| `profile/` | Import candidate evidence from a CV, a LinkedIn export, GitHub, portfolio pages and notes; give items stable IDs and review status; detect the skills each item states; name each item for people with a readable label such as "CV · Skills". | `cv.py`, `linkedin_export.py`, `github.py`, `portfolio.py`, `notes.py`, `evidence.py`, `skill_scan.py` |
| `graph/` | Build the in-memory NetworkX graph of jobs, employers, skills, evidence and connections for each command. | `skills.py`, `skill_relations.json` |
| `match/` | Load job facts, apply hard filters, score coverage and similarities, explain gaps, match connections to employers and draft referral requests. | `facts.py`, `filters.py`, `locations.py`, `scorer.py`, `similarity.py`, `gaps.py`, `referrals.py`, `messages.py`, `baselines.py` |
| `tracker/` | Read an mbox export, keep job-related mail, label it by rules with an optional model fallback, and link it to applications. | `mbox.py`, `rules.py`, `model.py`, `link.py`, `store.py` |
| `draft/` | Have the model choose confirmed evidence IDs, render the evidence verbatim with citations, and remove anything else. | `writer.py`, `citation_check.py`, `schema.py` |
| `agent/` | Run the bounded assistant loop over eight read-only SQL tools and an optional drafting callback; fingerprint the tables those tools can see. | `loop.py`, `tools.py`, `policy.py` |
| `apply/` | Manual application packets, the answer bank, the pure application policy, trusted state snapshots, the SQLite attempt ledger, saved-form inspection and filling, and the Lever handlers. | `manual.py`, `answer_bank.py`, `policy.py`, `schema.py`, `state.py`, `store.py`, `controller.py`, `browser.py`, `forms.py`, `targets.py`, `bootstrap.py`, `handlers/` |
| `llm/` | The Ollama adapters: a loopback JSON client, `OllamaGenerator`, `OllamaEmbedder`, and `PinnedGenerator`, which keeps one model revision across a multi-step request. | `ollama.py`, `embeddings.py`, `session.py` |
| `voice/` | Validate recordings and run whisper.cpp and eSpeak NG as subprocesses. | `service.py`, `adapters.py` |
| `ui/` | The FastAPI application, its middleware and routes (including the job list and its filter counts), the static workspace page, extension pairing storage, and the lookup of the bundled extension folder. | `app.py`, `pairing.py`, `extension.py`, `assets/` |
| `workspace.py` | `Workspace`, the backend behind the web UI, the extension routes and the `jhc ask`, `jhc draft` and `jhc digest` commands; `jhc apply` reaches it through `apply.manual`. It opens connections, keeps the ranking of every open job until the database changes, counts the job filters' options, serializes model work and records assistant runs and drafts. | `Workspace` |
| `cli.py` | The Typer application installed as `jhc`. | `app` |
| `terminal.py` | Print `match`, `gaps`, `referrals find` and `track list` results as Rich tables in an interactive terminal, and as JSON with `--json` or when standard output is not a terminal. | `emit`, `render_matches` |
| `workspace_filters.py` | Narrow the ranked job list by passing filters, employer, work type and minimum fit; shared by `Workspace` and the web routes. | `JobFilters`, `work_type` |
| `demo.py` | Build a self-contained demo workspace from bundled synthetic data. | `build_demo` |
| `evaluation/` | Validate datasets, score methods, summarize reports, prepare blind review packets, and build and score the distillation pool. Nothing here runs during ordinary use except one parser the demo borrows. | `validation.py`, `suite.py`, `extraction.py`, `ranking.py`, `tracker.py`, `apply.py`, `distillation.py` and others |

Domain packages do not open databases. `ingest`, `extract`, `profile`, `match`,
`tracker` and the pairing functions in `ui/pairing.py` receive an open
`sqlite3.Connection` from their caller and own their SQL. Only `cli`,
`workspace`, `demo`, `apply` and `evaluation` import `db` to open connections or
run migrations.

### Uses relation and layers

The layers below come from parsing every `from jobcopilot.X import` statement
and every relative import under `src/jobcopilot`. A package may use packages in
its own layer or below. The figure and the diagram are summaries; the table
after them is the complete package-level relation.

![Module view: the packages in five layers, entry points, services, domain, adapters and foundation, with the main uses relations, the UiBackend protocol between ui and workspace, and the imports that go against the layering](images/architecture-module-view.png)

```mermaid
flowchart TB
  subgraph L4["Entry points"]
    cli["cli and terminal"]
    ui["ui"]
    demo["demo"]
    evaluation["evaluation"]
  end
  subgraph L3["Application services"]
    workspace["workspace and workspace_filters"]
    apply["apply"]
    agent["agent"]
  end
  subgraph L2["Domain"]
    ingest["ingest"]
    extract["extract"]
    profile["profile"]
    match["match and graph"]
    tracker["tracker"]
    draft["draft"]
  end
  subgraph L1["Adapters"]
    sources["sources"]
    llm["llm"]
    voice["voice"]
  end
  subgraph L0["Foundation"]
    config["config"]
    runtime["runtime"]
    db["db"]
    attestation["attestation"]
  end
  L4 --> L3
  L3 --> L2
  L2 --> L1
  L1 --> L0
```

| Package | Imports from these `jobcopilot` packages |
| --- | --- |
| `runtime`, `db`, `attestation`, `terminal`, `workspace_filters` | none |
| `config` | `runtime` |
| `llm` | `config`, `runtime` |
| `voice` | `runtime` |
| `sources` | `ingest` (only `sources/directory.py`) |
| `ingest` | `sources`, `llm`, `match` (only `ingest/similarity.py`) |
| `extract` | `ingest`, `runtime` |
| `profile` | `extract`, `ingest`, `sources` |
| `graph` | `match` |
| `match` | `config`, `graph`, `ingest`, `llm`, `profile` |
| `tracker` | `ingest`, `runtime`, `sources` |
| `draft` | `attestation`, `llm`, `runtime` |
| `agent` | `apply`, `attestation`, `draft`, `runtime` |
| `apply` | `agent`, `attestation`, `config`, `db`, `draft`, `graph`, `ingest`, `match`, `sources`, `workspace` |
| `workspace` | `agent`, `apply`, `config`, `db`, `draft`, `graph`, `ingest`, `llm`, `match`, `profile`, `runtime`, `sources`, `tracker`, `ui`, `voice`, `workspace_filters` |
| `ui` | `sources`, `workspace_filters` |
| `demo` | `config`, `db`, `evaluation`, `extract`, `ingest`, `profile`, `sources`, `tracker` |
| `evaluation` | `agent`, `apply`, `config`, `db`, `draft`, `extract`, `graph`, `ingest`, `llm`, `match`, `profile`, `runtime`, `sources`, `tracker` |
| `cli` | `apply`, `config`, `db`, `demo`, `evaluation`, `extract`, `graph`, `ingest`, `llm`, `match`, `profile`, `sources`, `terminal`, `tracker`, `ui`, `workspace` |

Third-party imports follow the same split. Only `ui` imports FastAPI and
Starlette, `cli` and `terminal` import Typer, only `cli` imports Uvicorn, only
`terminal` imports Rich, only `graph` imports NetworkX, and
`apply/browser.py` and `apply/handlers/lever_fill.py` load Playwright with
`importlib` inside the functions that launch a browser, so the optional
`browser` extra is needed only there.
Pydantic is used across the package for boundary models. No module imports
PyTorch, MLX or CUDA libraries; the distribution check asserts that `torch` and
`mlx` stay out of `sys.modules` after a smoke run.

The web UI depends on its backend through a protocol, not an import.
`ui/app.py` declares `UiBackend`, `Workspace` implements it, and `jhc serve`
passes a `Workspace` to `create_app`. `ui` therefore never imports `workspace`.

No module imports itself back through a chain of top-level imports, but five
pairs of packages use each other. Each pair is resolved at module level:

| Packages | Why each side imports the other |
| --- | --- |
| `sources` and `ingest` | `sources/directory.py` runs board collections through `ingest.lifecycle`; `ingest` validates `sources.models.RawPosting` and reads `sources.identity`. |
| `ingest` and `match` | `ingest/similarity.py` reuses `match.similarity.EmbeddingCache` for duplicate proposals; `match/referrals.py` uses `ingest.normalize` for employer names. `ingest/repository.py` imports `ingest.similarity` inside a function. |
| `graph` and `match` | `graph/skills.py` reads `match.facts.JobFacts` and `match.referrals.load_directory`; `match/scorer.py` and `match/gaps.py` query the graph. In practice `graph` sits between the lower and upper halves of `match`. |
| `agent` and `apply` | `agent/tools.py` reads approved legal answers from `apply.answer_bank`; `apply/manual.py` and `apply/state.py` use `agent.ToolRegistry` only for its `source_fingerprint()`. |
| `apply` and `workspace` | `apply/manual.py` reads jobs and drafts through `Workspace`; `Workspace.application_packet` imports `apply.manual` inside the method. |

A few other dependencies break the layering and are worth knowing before a
refactor:

- `ingest/normalize.py` acts as the shared text utility. Outside `ingest` it is
  imported by 23 modules in `apply`, `evaluation`, `extract`, `match`,
  `profile`, `sources`, `tracker` and `workspace`, and importing it also runs
  `ingest/__init__.py`, which loads `ingest.repository`.
- `workspace.py` imports `ui.pairing` for extension token storage, so the
  service layer reaches into an entry-point package.
- `demo.py` imports `evaluation.distillation.parse_generation` to read its
  hand-written labels exactly as live extraction reads model output.
- `draft/writer.py` catches `llm.ollama.OllamaError`, and `match/similarity.py`
  and `ingest/similarity.py` take the concrete `OllamaEmbedder` rather than a
  protocol.
- The Assisted and Auto parts of `apply` (`policy`, `state`, `store`,
  `controller`, `bootstrap` and the Lever handlers) are reached only from
  `evaluation`, `scripts/` and tests. The user-facing commands use
  `apply.manual`, `apply.answer_bank`, and `apply.browser` for
  `jhc eval --application-browser`.

### Data model and migrations

The schema is plain SQL in `src/jobcopilot/db/migrations/`, one numbered file
per change, from `001_initial.sql` to `013_extension_clients.sql`.
`db/database.py` loads the files in order and refuses a gap in the numbering.
`migrate_database` takes a write lock with `BEGIN IMMEDIATE`, defers foreign-key
checks, runs every pending file, sets `PRAGMA user_version` after each one, runs
`PRAGMA foreign_key_check` on the result and commits once. Any failure rolls the
whole upgrade back. A database newer than the installed migrations is refused.
Most commands that write migrate first: `jhc init`, the import, fetch and
review commands, `jhc serve` at start-up, the `jhc extension` commands, and
`Workspace` when it records an assistant run or a draft. The `jhc answers`
commands, read-only commands and views instead check that `user_version` equals
the latest version and stop otherwise.

| Area | Tables |
| --- | --- |
| Postings | `companies`, `raw_postings`, `jobs`, `job_sources`, `job_fields`, `board_observations`, `job_board_states`, `duplicate_candidates` |
| Skills | `skills`, `skill_aliases`, `job_skills` |
| Candidate | `evidence`, `evidence_skills`, `connections`, `user_labels` |
| Tracker | `emails`, `applications`, `application_events` |
| Assistant and drafts | `agent_runs`, `tool_calls`, `drafts`, `draft_sentences` |
| Applications | `answer_bank`, `answer_bank_metadata`, `submissions`, `application_attempts` |
| Extension | `extension_pairing_codes`, `extension_clients` |

`raw_postings` keeps each source payload as canonical JSON with a content hash, and
`job_fields` and `job_skills` keep the character span of every extracted value
together with the extractor version. Drafts store the request, the checked
payload, a snapshot of the cited evidence and the model revision.
`application_attempts` has partial unique indexes so that at most one active
attempt exists per job, target and idempotency key.

Evidence labels are not stored. When the web workspace or the extension lists
evidence, `profile.evidence.evidence_label` builds a label from the item's
source, context and text, such as "CV · Skills" or "GitHub ·
fraud-detection-pipeline". The label is for people; matches, drafts and JSON
output still cite evidence IDs.

Embedding vectors are not in the main database. `match.similarity.EmbeddingCache`
keeps them in `embeddings.sqlite3` in the data directory, keyed by model digest,
context size and a hash of the exact input. The file has its own one-table
schema, created on first use, and can be deleted at the cost of recomputing.

## Component-and-connector structure

![Component and connector view: the browser with the web workspace page and the Chrome extension popup talks to jhc serve over loopback HTTP; jhc serve and the jhc CLI share the SQLite files and the loopback Ollama server; jhc serve runs speech engines as subprocesses; only the CLI reads public boards over HTTPS and drives Chromium for saved forms](images/architecture-runtime-view.png)

### Components

| Component | Runs as | Code |
| --- | --- | --- |
| `jhc` CLI | A short-lived Python process per command | `cli.py` |
| Web server | `jhc serve`: Uvicorn on `127.0.0.1`, port 8765 by default, serving the FastAPI app with a `Workspace` backend that keeps the current job ranking in memory | `ui/app.py`, `workspace.py`, `workspace_filters.py` |
| Web workspace page | Static HTML, JavaScript and CSS in the user's browser | `ui/assets/` |
| Chrome extension | A Manifest V3 popup with `activeTab`, `scripting` and `storage` permissions and host access to `http://127.0.0.1/*` only | `extension/` |
| Main database | One SQLite file, `jobcopilot.sqlite3` in `data_dir` unless configured | `db/` |
| Embedding cache | A second SQLite file, `embeddings.sqlite3` in `data_dir` | `match/similarity.py` |
| Ollama daemon | A separately installed local server, by default `http://127.0.0.1:11434` | adapters in `llm/` |
| Speech engines | `whisper-cli` and `espeak-ng` executables, started per request | `voice/adapters.py` |
| Saved-form browser | Chromium launched through Playwright with a fresh context | `apply/browser.py`, `apply/handlers/lever_fill.py` |
| Public job boards | Greenhouse, Lever and Ashby posting APIs | `sources/fetch.py` |
| Other public reads | `api.github.com` and the portfolio hosts the user names | `profile/github.py`, `profile/portfolio.py` |
| Local files | CV, LinkedIn export, notes, mbox, answer files, saved HTML | importers in `profile/` and `tracker/` |

```mermaid
flowchart LR
  subgraph machine["User's computer"]
    page["Web workspace page"]
    ext["Chrome extension"]
    cli["jhc CLI"]
    server["jhc serve: FastAPI and Workspace"]
    db[("jobcopilot.sqlite3")]
    cache[("embeddings.sqlite3")]
    ollama["Ollama daemon"]
    speech["whisper-cli and espeak-ng"]
    pw["Playwright Chromium"]
    files[/"CV, exports, mbox, saved forms"/]
  end
  boards["Greenhouse, Lever, Ashby APIs"]
  public["api.github.com and portfolio hosts"]

  page -->|"loopback HTTP, session capability"| server
  ext -->|"loopback HTTP, paired token"| server
  server -->|"SQL transactions"| db
  cli -->|"SQL transactions, migrations"| db
  cli -->|"SQL"| cache
  server -->|"loopback JSON"| ollama
  cli -->|"loopback JSON"| ollama
  server -->|"subprocess"| speech
  cli -->|"HTTPS GET, transport limits"| boards
  cli -->|"HTTPS GET, one exact host"| public
  cli -->|"file reads"| files
  cli -.->|"saved forms, outbound blocked"| pw
```

### Connectors

**Browser page to web server.** Plain HTTP over loopback. `jhc serve` binds
`127.0.0.1` with proxy headers, the server header and access logs off. Each
server run creates a random session capability with `secrets.token_urlsafe(32)`
and writes it into the `jhc-session` meta tag of the page; the page sends it as
`X-JHC-Session` on every `/api` request, and the middleware compares it in
constant time. The middleware also rejects any Host header that is not loopback
and any Origin that does not match the request's own scheme and host. When the
browser sends Sec-Fetch headers, the page itself must arrive by navigation and
API calls must be `same-origin`, which keeps another extension from fetching the
page to read the capability. Request bodies are streamed with size limits
(32,768 bytes of JSON, 1,920,044 bytes of WAV audio) and validated against
strict Pydantic models. Every response carries `Cache-Control: no-store`, a
self-only Content Security Policy, `X-Frame-Options: DENY` and
`Referrer-Policy: no-referrer`. Errors return fixed messages. OpenAPI pages and
FastAPI telemetry are switched off. The capability is a guard against
cross-site requests, not an account system: software running as the same user
can still read the database file. See the [interface guide](interface.md).

**Extension to web server.** The same server, on routes under
`/api/extension/`, with a separate credential. Every extension route is a POST
or DELETE, because Chrome omits Origin from an extension's GET requests, and the
middleware requires an Origin of the form `chrome-extension://` plus 32 letters
from `a` to `p`. Pairing works once: `jhc extension pair` stores the SHA-256
hash of an eight-character code that lasts ten minutes and ends after five wrong
guesses; `POST /api/extension/pair` redeems it inside a `BEGIN IMMEDIATE`
transaction and returns a random token. The database keeps only the token's
hash, bound to the extension origin that paired; pairing again revokes the
earlier token. Every other extension route must present the token in
`X-JHC-Extension` from that same origin. The session capability does not open
these routes and the token opens no other route. Captured pages may be up to
3,000,000 bytes and are parsed as untrusted data by `sources/capture.py`. Extension
requests never migrate the schema, so an unpaired caller cannot change it. See
[Chrome extension](extension.md).

**Processes to SQLite.** In-process `sqlite3` connections through
`connect_database`, which turns foreign keys on for each connection and can
open the file read-only (`mode=ro`) or require that it exists (`mode=rw`).
Transactions belong to the caller: `ingest_postings` and board collection work
inside a savepoint and leave the commit to the command, while pairing-code
redemption and the application ledger take `BEGIN IMMEDIATE` themselves. `Workspace` opens
a fresh connection per request, read-only for views. The CLI and `jhc serve`
can use the same file at once; SQLite's file locking and Python's default lock
wait arbitrate, with the default rollback journal.

**Adapters to Ollama.** JSON over HTTP to a loopback address only.
`LoopbackJSONClient` connects to a validated numeric loopback address
(`localhost` becomes `127.0.0.1`), uses `http.client` so no environment proxy
applies, treats any non-200 response as a failure rather than following a
redirect, and accepts only five method and path pairs: `GET /api/status`,
`GET /api/tags`, `POST /api/show`, `POST /api/generate` and `POST /api/embed`.
Requests are capped at 1,000,000 bytes and responses at 4,000,000. Before any
prompt is sent, `OllamaGenerator` requires `cloud.disabled` to be exactly `true`
in `/api/status`, one exact installed tag with a GGUF format and a SHA-256
digest, local metadata from `/api/show`, and no remote host or model fields. It
checks cloud status again before generating and the model inventory before and
after. Generation runs with streaming, thinking, truncation and context shifting
off, temperature 0 and a fixed seed, and the response must report `done_reason`
`stop`. `OllamaEmbedder` applies the same locality checks and sends one text per
request so truncation is visible per input. There is no cloud fallback: when a
check fails, the command fails. See [local generation](local-models.md).

**Workspace to speech engines.** Child processes started with
`subprocess.Popen`, without a shell, from an absolute executable path, with
every proxy variable removed from the environment and standard output and error
discarded. Audio and text pass through private files under `data_dir/voice/`
(text to eSpeak NG goes through standard input). Each run has a timeout, a
cancel event set when the browser disconnects, and a cap on output size; files
are removed afterwards. whisper.cpp runs with `-ng`, so recognition uses the CPU.
See [optional local speech](voice.md).

**Source transport to public boards.** Unauthenticated HTTPS GET through
`SourceTransport`. Hosts must be on an exact allowlist, by default
`boards-api.greenhouse.io`, `api.lever.co`, `api.eu.lever.co` and
`api.ashbyhq.com`. Each attempt resolves the host once, refuses the destination
if any address is not global, and connects to the validated address while TLS
checks the original hostname. Redirects are followed by hand and pass the same
checks. A transport instance enforces a deadline for each exchange (15 seconds
by default), a body limit (5,000,000 bytes by default), capped retries with
`Retry-After`, one second between requests to a host and a budget of 100
exchanges. `jhc fetch` and `jhc fetch-directory` build their transport from
`board_policy()`, which allows 40,000,000 bytes and 60 seconds per exchange,
because a board returns every posting with its description in one response; a
675-role Greenhouse board is about 9 MB. In `jhc fetch-directory` every board
shares one transport, so the budget and the host spacing cover the whole run.
`fetch_board` returns a whole board or fails, so a partial read never closes
jobs. Profile import uses the same transport with an allowlist of exactly
`api.github.com` (45 requests), or exactly the portfolio page's host (5
requests per page).
Whatever the allowlist says, the shared check in `sources/blocked.py` refuses
LinkedIn and Indeed hosts, their country domains, `lnkd.in`, proxies and
archived copies of their pages. See [source transport](source-transport.md) and
[job sources](sources.md).

**Saved-form browser.** Playwright's synchronous API driving a Chromium the
user installed. The page is a hash-checked local copy with scripts and event
handlers removed and a blocking Content Security Policy inserted; the browser
context blocks service workers and downloads, aborts every network route and
closes every WebSocket. The fill session stops before Submit and has no
submission path. It runs only from `jhc eval --application-browser`,
`scripts/check_saved_application_integration.py` and
`scripts/check_lever_assisted.py`. See
[application preparation](applications.md).

### Runtime scenarios

**Saving a posting from the extension.** The popup reads the open tab only after
the user clicks, and the server never fetches the posting's address.

```mermaid
sequenceDiagram
  actor U as User
  participant P as Extension popup
  participant T as Open tab
  participant S as Server middleware
  participant W as Workspace
  participant D as SQLite
  U->>P: Click the toolbar button
  P->>S: POST /api/extension/status with token and extension Origin
  S->>W: authorize_extension(token, origin)
  W->>D: Find token hash for this origin, record last use
  S-->>P: connected
  P->>T: chrome.scripting.executeScript runs readPage once
  T-->>P: Address, title, JSON-LD, selection and visible text
  P->>S: POST /api/extension/preview with the captured page
  Note over S,W: Every extension route repeats the token check
  S->>W: preview_capture(page)
  W->>W: read_captured_page treats every field as untrusted
  W->>D: Look up the canonical URL
  S-->>P: Fields to review, or the saved job's fit
  U->>P: Edit the fields and choose Save job
  P->>S: POST /api/extension/jobs with the reviewed fields
  S->>W: save_posting(fields)
  W->>D: ingest_postings inside a savepoint, then commit
  W->>D: Load facts, build the graph, rank, find referrers
  W->>D: Read the cited evidence and build its labels
  S-->>P: Fit, filters, matched skills with evidence labels, missing skills, contacts
```

![Saving a posting from a careers page, step by step: the popup reads the tab once, sends it to jhc serve with the paired token, the user reviews the fields and saves, the posting is stored in SQLite, and the popup shows the fit, filters, matched skills and people. Screenshots show the popup on the synthetic demo posting and on a real public posting.](images/how-it-works-save-posting.png)

**Ranking jobs.** `jhc match` opens the database read-only. Embeddings are used
only when `[models] embedding_model` is set.

```mermaid
sequenceDiagram
  actor U as User
  participant C as jhc match
  participant D as SQLite read-only
  participant E as Embedding cache
  participant O as Ollama
  U->>C: Rank open jobs
  C->>D: Check schema version and extractor version
  C->>D: load_job_facts, then build_graph
  opt An embedding model is configured
    C->>O: GET /api/status and require cloud.disabled true
    C->>O: GET /api/tags and POST /api/show for one exact GGUF tag
    C->>E: Look up vectors by digest, context and input hash
    C->>O: POST /api/embed for each missing text
    C->>E: Store the new vectors
    C->>O: Read the digest again and refuse a changed model
  end
  C->>C: rank_jobs applies filters, coverage and similarities
  C-->>U: A table in a terminal, otherwise JSON with evidence IDs and red flags
```

The web workspace, the extension popup and `jhc digest` rank through
`Workspace`, which calls `rank_jobs` without similarities, so their order can
differ from `jhc match` when an embedding model is configured.

![Ranking a job and explaining the fit: confirmed evidence, posting requirements and the user's settings feed the ranking, which applies the hard filters, scores skill coverage and title match, and orders failing roles last; connections give the people the user knows at the employer. Screenshots show a job's fit, filters and evidence labels in the web workspace, and jhc match in a terminal.](images/how-it-works-rank-and-explain.png)

**Filtering the job list.** The Jobs view sends the same search and filter
choices to two routes at once: `/api/jobs` for the roles and `/api/job-facets`
for the counts. Both reuse one ranking.

```mermaid
sequenceDiagram
  actor U as User
  participant B as Jobs view
  participant S as Server middleware
  participant W as Workspace
  participant D as SQLite read-only
  U->>B: Choose an employer, work type, minimum fit or Passes my filters
  B->>S: GET /api/jobs and GET /api/job-facets with the same choices
  S->>S: Check loopback Host, Origin, capability and Sec-Fetch-Site
  S->>W: jobs(query, 100, JobFilters) and job_facets(query, JobFilters)
  W->>D: Read the file's change counter, size and modification time
  alt The stored data changed since the kept ranking
    W->>D: load_job_facts, build_graph, rank_jobs for every open job
    W->>W: Keep the new ranking with that storage state
  else Nothing changed
    W->>W: Reuse the kept ranking
  end
  W->>W: Keep roles that match the search and every chosen filter
  W->>W: Count each menu's options under the other choices
  S-->>B: Up to 100 roles, the total, matching and passing counts, and menu counts
```

The ranking lives in the `jhc serve` process and is never written to disk. Its
key combines the change counter in the SQLite file header, which rises with
every committed write in the default rollback journal, with the size and
modification time of the database file and of a write-ahead log if one exists.
A write by another process, such as `jhc fetch`, therefore makes the next
request rank again. `JobFilters` in `workspace_filters.py` accepts an employer
name of up to 200 characters, a work type of `remote`, `hybrid` or `onsite`, and
a whole-number minimum fit from 0 to 100; the routes answer anything else with
status 422. A job's work type is its extracted remote type, or else "remote" or
"hybrid" found in its location text; a job with neither counts as unknown. Each
menu counts the roles the other choices keep, so the number beside an option is
what the list shows when that option is picked. A single job's view, the
extension popup and the digest rank on each request without the cache.

![Collecting a public board, then filtering it: jhc fetch reads a whole board through the allowlisted transport and stores it in one transaction; jhc serve ranks the stored jobs once and filters that ranking. The screenshot shows the Jobs view filtered to 4 of 706 roles.](images/how-it-works-collect-and-filter.png)

**Preparing a Manual application packet.** The same code serves the web
workspace's **Prepare Manual packet** and `jhc apply`. Nothing is written, no
model is called and no browser opens.

```mermaid
sequenceDiagram
  actor U as User
  participant B as Workspace page
  participant S as Server middleware
  participant W as Workspace
  participant M as apply.manual
  participant D as SQLite read-only
  U->>B: Prepare Manual packet for job 42
  B->>S: GET /api/jobs/42/application with X-JHC-Session
  S->>S: Check loopback Host, Origin, capability and Sec-Fetch-Site
  S->>W: application_packet(42)
  W->>M: prepare_manual_packet(settings, 42)
  M->>D: Check the schema version
  M->>D: Fingerprint every table the assistant tools can read
  M->>W: job(42) and drafts()
  W->>D: Rank the job and mark drafts whose sources changed
  M->>M: Refuse LinkedIn and Indeed hosts, keep current ready drafts
  M->>D: Fingerprint again and refuse if anything changed
  M-->>B: Documents, evidence IDs, missing drafts, checklist
  Note over U,B: The user opens the employer page and applies
```

## Allocation structure

### Deployment

Everything runs on the user's computer. There is no hosted service, account or
telemetry; the network is used only for the source and profile reads above and
for installing software and models, which are separate, explicit steps.

![Allocation view: on the user's computer, the Python package with jhc serve and the jhc CLI, the private data_dir with config.toml, jobcopilot.sqlite3, embeddings.sqlite3, voice files, digests and packets, the browser with the workspace tab and the Chrome extension, Ollama, optional speech programs and Chromium, the CPU and an optional GPU used through Ollama; on the internet, the public job boards and profile hosts read by the CLI; kept apart, the one-off distillation training on a GPU cluster, whose weights are not published](images/architecture-deployment-view.png)

```mermaid
flowchart TB
  subgraph pc["User's computer: macOS, Linux or Windows"]
    pkg["Python 3.12+ with job-hunt-copilot"]
    data[("data_dir: config, SQLite files, private outputs")]
    ollama["Ollama daemon, cloud features off"]
    gpu["Optional GPU: Apple Metal or NVIDIA CUDA"]
    speech["Optional whisper-cli and espeak-ng"]
    chrome["Chrome 116+ with the unpacked extension"]
    pw["Optional Playwright Chromium"]
  end
  subgraph cluster["GPU cluster, used once and offline"]
    teacher["Teacher labelling on four H100 GPUs"]
    tune["LoRA fine-tuning on one H100"]
  end
  boards["Public ATS APIs"]
  pkg --> data
  pkg --> ollama
  ollama -.-> gpu
  pkg --> speech
  chrome --> pkg
  pkg -.-> pw
  pkg -->|"HTTPS GET"| boards
  cluster -.->|"merged Q4_K_M weights, not published"| ollama
```

Private files stay under `data_dir`: the configuration, both SQLite files,
transient speech files in `voice/`, and the digests and application packets
that `jhc digest --output` and `jhc apply --output` refuse to write anywhere
else. Packet files and directories get owner-only permissions on POSIX
systems.

The distillation work in `training/` is not part of the runtime. A teacher model
labelled public postings once on a GPU cluster, a LoRA adapter was trained
there, and the merged, quantized student was imported into the owner's local
Ollama by hand. The weights are not published, and the application treats any
model, including that one, as an Ollama tag named in the configuration. See the
[distillation protocol](../eval/distillation.md).

#### Hardware portability

Apple Silicon and NVIDIA are target platforms, and CPU execution is the portable
baseline. A target is not a claim of measured model performance: each adapter
has to pass its own execution and quality checks.

| Layer | Contract | What exists |
| --- | --- | --- |
| Text generation | `runtime.Generator`: typed request, optional JSON output schema, token and time limits | `OllamaGenerator`. The configuration also accepts `pytorch`, `mlx` and `native` backend names, but they have no adapter; `jhc doctor` reports them as not implemented. |
| Embeddings | `OllamaEmbedder.embed_all`: ordered texts, vectors, token counts, truncation flags, model digest | `OllamaEmbedder`. The `runtime.Embedder` protocol is declared but not used by it. |
| Reranking | `runtime.Reranker` | Contract only; `[models] reranker_model` is accepted and unused. |
| Speech recognition | `runtime.Transcriber` plus `VoiceService` limits | `WhisperCppTranscriber`, CPU only (`-ng`); explicit CUDA, MPS or Metal requests fail. |
| Speech synthesis | `runtime.Synthesizer` | `EspeakSynthesizer`, built-in English voices. Other local engines can replace it through the protocol. |
| Persistence and scoring | Python records, SQLite, deterministic metrics | No accelerator needed. |

Ollama documents both NVIDIA and Apple Metal support; check its hardware and
driver requirements for the release in use
([Ollama hardware support](https://docs.ollama.com/gpu)). The daemon decides
placement, so the Ollama adapters accept only `device = "auto"` with explicit
`allow_cpu_fallback = true`, and report the selected and observed devices as
unknown rather than guessing. A client setting alone does not prove GPU use.

`runtime` keeps backend names separate from device names: `ollama` or `mlx` is a
backend; `metal`, `mps`, `cuda` and `cpu` are devices. `DeviceSelection` records
requested, selected and observed devices separately, an explicit device request
fails when unavailable, and CPU fallback needs explicit permission and a reason.
A future in-process adapter must probe its runtime and execute a small workload
before it reports a device usable, because PyTorch's MPS and CUDA paths differ
in availability and operation support
([MPS](https://docs.pytorch.org/docs/2.15/notes/mps.html),
[CUDA](https://docs.pytorch.org/docs/2.15/notes/cuda.html)).

Importing the package, running CLI help, migrating SQLite and validating the
datasets work without PyTorch, MLX, CUDA, speech models, a microphone or a
running model server.

### Implementation and install structure

| Path | Contents |
| --- | --- |
| `src/jobcopilot/` | The package, including SQL migrations, UI assets, `skill_seeds.json`, `skill_relations.json`, the ranking labelling page and `py.typed` |
| `extension/` | The unpacked Chrome extension: `manifest.json`, `popup.html`, `popup.js`, `popup.css`, `api.js`, `capture.js` |
| `demo/` | The fictional candidate in `demo/persona/`, 30 synthetic postings in `demo/jobs.json`, and connections |
| `eval/` | Evaluation protocols, `eval/datasets/` fixtures and the saved reports in `eval/reports/` |
| `tests/` | The offline pytest suite, saved form and extension fixtures in `tests/fixtures/`, and `ui_browser_checks.mjs` |
| `scripts/` | Distribution check, live source check, saved-application and Lever integration checks, and distillation helpers (`m6_*.py`) |
| `training/` | Cluster job scripts for teacher labelling, LoRA training, merging and quantization |
| `config/` | The reviewed board directory `source-boards.json` and `companies.json` |
| `docs/` | User and architecture documentation |
| `.github/workflows/` | `ci.yml` for checks, `publish.yml` for tagged releases |
| `pyproject.toml`, `uv.lock` | Hatchling build settings, dependencies and the locked environment |

The wheel contains only `jobcopilot/` and its metadata. Hatchling
force-includes the rest of what the package needs at run time:
`eval/datasets` as `jobcopilot/evaluation/datasets`,
`tests/fixtures/forms` as `jobcopilot/evaluation/tests/fixtures/forms`, the demo
postings, connections and persona under `jobcopilot/demo_data/`, and the
extension as `jobcopilot/extension`. `default_dataset_dir()`, `demo_data()` and
`extension_directory()` look for the packaged copy first and fall back to the
source tree, so the same code runs from a checkout and from an installation.
`config/`, `scripts/`, `training/`, `docs/` and `eval/reports/` are in the
source archive but not in the wheel, so `jhc fetch-directory --boards
config/source-boards.json` needs a checkout or a copy of that file.

The `jhc` entry point is `jobcopilot.cli:app`. Runtime dependencies are FastAPI,
NetworkX, Pydantic, Rich, Typer and Uvicorn. The `browser` extra adds
Playwright. The development group adds build, httpx, mypy, pytest,
pytest-socket, ruff and networkx type stubs.

CI (`.github/workflows/ci.yml`) runs on every push and pull request on Ubuntu,
macOS and Windows with Python 3.12 and 3.14. Each job installs the locked
environment, runs ruff, mypy in strict mode, the offline test suite and
`jhc eval`, builds both archives, and runs `scripts/check_distribution.py
--install`, which restricts archive members, installs the wheel in a temporary
environment and exercises it, including a demo build, with sockets disabled.
`publish.yml` runs on a version tag, checks that the tag matches the package
version, repeats the offline tests and archive checks, and publishes to PyPI
through trusted publishing, with no stored token.

### Work assignment

Most areas can change independently because they meet at typed records and at
the database schema. A change that alters a shared contract (a table, a
Pydantic model in `schema.py`, a protocol in `runtime`) touches every area that
reads it. A schema change is always a new migration file, never an edit to a
released one. Every area must keep the ground rules in
[CONTRIBUTING.md](../CONTRIBUTING.md).

| Area | Code | Offline tests | Opt-in or manual checks |
| --- | --- | --- | --- |
| Job sources and transport | `sources/` except `capture.py`, `config/source-boards.json` | `test_source_transport`, `test_sources`, `test_board_sources`, `test_board_fetch`, `test_board_directory`, `test_source_identity`, `test_company_seeds` | `scripts/check_sources.py --live` |
| Ingestion and duplicates | `ingest/` | `test_ingestion`, `test_ingestion_cli`, `test_job_lifecycle`, `test_duplicate_matching`, `test_duplicate_review`, `test_duplicate_similarity`, `test_duplicate_cli`, `test_dedupe_baseline`, `test_dedupe_evaluation`, `test_ingestion_dedupe`, `test_ingestion_dedupe_runner`, `test_matching_runner` | `jhc eval --include-test` for held-out pairs |
| Extraction and skill vocabulary | `extract/` | `test_extractor`, `test_extraction_schema`, `test_extraction_repository`, `test_extraction_cli`, `test_skill_normalization`, `test_skills`, `test_rejected_skills`, `test_extraction_evaluation`, `test_owner_extraction` | `jhc eval --live` with a local model |
| Candidate evidence and referrals | `profile/`, `match/referrals.py`, `match/messages.py` | `test_profile`, `test_referrals` | |
| Matching, gaps and the skills graph | `match/`, `graph/` | `test_matcher`, `test_match_filters`, `test_match_locations`, `test_match_cli`, `test_embeddings`, `test_ranking_evaluation`, `test_ranking_packet` | |
| Application tracker | `tracker/` | `test_tracker`, `test_tracker_mbox`, `test_tracker_review_cli`, `test_tracker_evaluation` | |
| Drafting and the assistant | `draft/`, `agent/`, `attestation.py` | `test_draft_writer`, `test_legal_approval`, `test_agent`, `test_m4_cli` | |
| Local model adapters and runtime contracts | `llm/`, `runtime/`, `config.py` | `test_ollama`, `test_embeddings`, `test_generation_session`, `test_runtime`, `test_config` | `jhc eval --live` against an installed model |
| Application preparation and gates | `apply/` | `test_apply_*` (13 files), `test_answer_bank_cli`, `test_lever_native_inspection`, `test_lever_assisted`, `test_saved_application_integration` | `jhc eval --applications`, `jhc eval --application-browser`, `scripts/check_saved_application_integration.py`, `scripts/check_lever_assisted.py` |
| Web workspace | `ui/app.py`, `ui/assets/`, `workspace.py`, `workspace_filters.py` | `test_ui`, `test_workspace`, and the ranking reuse test in `test_demo` | `node tests/ui_browser_checks.mjs` (not run by CI) |
| Chrome extension | `extension/`, `ui/pairing.py`, `sources/capture.py` | `test_extension_files`, `test_extension_api`, `test_extension_pairing`, `test_capture` | `pytest --run-browser tests/test_extension_browser.py` |
| Speech | `voice/` | `test_voice` | the protocol in [voice evaluation](../eval/voice.md) |
| Storage | `db/` | `test_database`, and every test that builds a migrated database | |
| Evaluation harness and datasets | `evaluation/`, `eval/` | `test_evaluation`, `test_evaluation_suite`, `test_annotation`, `test_distillation_pool`, `test_distillation_scores` | `jhc eval --reports-dir eval/reports` |
| Demo, CLI and packaging | `demo.py`, `cli.py`, `terminal.py`, `pyproject.toml`, `scripts/check_distribution.py` | `test_demo`, `test_cli`, `test_terminal`, `test_offline` | `uv build` and the distribution check |
| Distillation training | `training/`, `scripts/m6_*.py` | none | needs a GPU cluster; see [training/README.md](../training/README.md) |

The default suite blocks sockets (`--disable-socket` in `pyproject.toml`) and
needs no model, GPU, browser or credentials; tests inject clocks, resolvers,
connection factories and model clients instead. `tests/conftest.py` registers
`live`, `hardware` and `browser` markers that are skipped unless `--run-live`,
`--run-hardware` or `--run-browser` is given. Only the extension browser test
uses one today; live board reads and model runs are separate scripts and
`jhc eval` options.

## Verification status

Job fetching, the local model adapters, matching, mailbox tracking, drafting and
optional speech have scoped measurements, collected in [results](results.md),
and the [evaluation summary](../eval/reports/summary.md) lists every report. The
web UI and the extension call the same `Workspace` operations as `jhc ask`,
`jhc draft` and `jhc digest`.
Application preparation and saved synthetic form checks are implemented.
Assisted filling has been measured on one saved real Lever page; Greenhouse and
Ashby pages, other Lever accounts and any live submission remain pending, and
no user-facing command runs Assisted or Auto. CI runs the offline suite on
Ubuntu, macOS and Windows with fixtures and fake adapters; it does not run a
model. Models were measured on one Apple M3 Pro, and the application's own
runtime has not been measured on NVIDIA hardware, so no Apple and NVIDIA
comparison exists. See [the evaluation strategy](evaluation.md).
