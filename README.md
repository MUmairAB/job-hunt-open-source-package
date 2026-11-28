# Job-Hunt Copilot

Local job-search tools for finding relevant roles, explaining matches with
evidence, preparing application drafts, and tracking applications.

The project is in early development. It includes posting import, experimental
public ATS collection, local extraction, evidence-based matching, mailbox
tracking, checked drafting and a local browser workspace. Optional local speech
provides editable transcripts and spoken answers. Assistant and speech quality
remain experimental; see the [evaluation summary](eval/reports/summary.md).
No current command submits applications.

## Development setup

Install Python 3.12 or newer and [uv](https://docs.astral.sh/uv/getting-started/installation/),
then run from the repository root:

```sh
uv sync --locked
uv run jhc --help
uv run jhc doctor
uv run jhc eval
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy
```

Dependencies are declared in `pyproject.toml`; `uv.lock` pins the development
environment. For a standard pip installation, run `python -m pip install .`.

The default test suite blocks network sockets and does not load models or require
a GPU. Dependency installation needs network access on the first run. Optional
live and hardware checks are explicitly marked and excluded from ordinary tests.

`jhc doctor` checks configuration and reports the host platform. It does not
probe GPU runtimes or claim that a model can execute. `jhc eval` validates 30
synthetic questions, 20 labelled synthetic postings and 100 synthetic
deduplication pairs, then scores the model-free deduplication methods on the
development pairs. It prints the results and writes nothing by default. In a
source checkout, refresh the reports and the combined
[evaluation summary](eval/reports/summary.md) with:

```sh
uv run jhc eval --reports-dir eval/reports --include-test
```

`--include-test` also scores the held-out synthetic test pairs; leave it off
while changing a method. `--live --config data/config.toml` additionally runs
the 20 synthetic postings through the configured local model; with
`--reports-dir`, its report is saved under the model and prompt version. Owner-labelled extraction runs use
private data and are run separately; their aggregate report is included in the
summary. See the [fixture rubric](eval/README.md) and
[deduplication rubric](eval/dedupe.md).

To create local storage, create the `data` directory, copy `config.example.toml`
to `data/config.toml`, then run:

```sh
uv run jhc config-check --config data/config.toml
uv run jhc init --config data/config.toml
```

Paths inside the config are relative to that file. Omitting `data_dir` uses the
config's own directory. Omitting `database_path` places `jobcopilot.sqlite3` inside
`data_dir`. `jhc init` is safe to repeat and applies transactional schema
migrations. It does not import real data.

Save manually pasted posting text as UTF-8 in `data/posting.txt`, then import it:

```sh
uv run jhc import-text data/posting.txt --company "Example Company" --title "ML Engineer" --url "https://example.org/jobs/example"
uv run jhc search Python
```

The reference URL is never fetched by `import-text`, including LinkedIn and
Indeed links. Without a URL, employer or title, input remains a raw snapshot
until those facts are supplied; searchable jobs require all three.

For a company whose public ATS board permits access, supply its verified board
token and employer name explicitly:

```sh
uv run jhc fetch --source lever --board your-board-token --company "Example Company"
```

To collect an explicitly reviewed directory with shared request budgets:

```sh
uv run jhc fetch-directory --boards config/source-boards.json
```

The bundled directory contains 60 board references. Collection reports successful,
empty and failed boards separately; partial failure exits with status 1 and keeps
completed imports. References do not establish that every posting fits Canada or
the target roles.

Supported public sources are `greenhouse`, `lever` and `ashby`; Lever EU boards
use `--lever-region eu`. Fetching uses bounded HTTPS requests to exact API hosts.
Only a complete successful collection enters storage. Repeating imports preserves
source snapshots and updates observations; older snapshots do not overwrite newer
job facts. A posting joins an existing job when it repeats a stored provider
identity, shares its canonical URL, or has exactly one confirmed identity match
among the same employer's jobs. A requisition code would confirm a match only if
a second source supplied one; Greenhouse is currently the only source that does.
A canonical URL reused with a conflicting employer, provider identity or
requisition refuses that whole import, so no posting from that board read is
stored. A matching title and location from another
source is never merged automatically; the pair is queued for review, and
`uv run jhc duplicates` lists the queue without modifying storage. An explicit
`jhc scan-duplicates` can propose same-employer description matches using local
embeddings; its default threshold is unmeasured and it never merges jobs.
`jhc review-duplicate` records an explicit review verdict. Search uses literal text and opens storage read-only. It
does not rank results or imply that a job matches the profile.

Each complete board read, including an empty one, counts one missed fetch for
every stored job from that board that it no longer lists. After
`close_after_missed_fetches` consecutive misses (default 3, set under
`[sources]`), the job is marked closed. A failed or incomplete read never counts.
Misses are counted separately for each board, so a job listed on several boards closes only after every one of them has missed it that many consecutive times. A closed job that reappears on any board is reopened. A board read older than or equal to the
board's previous recorded read is refused. Closing means the board stopped
listing the job; it does not confirm that the vacancy was filled.

Read [source conditions](docs/sources.md) and
[transport boundaries](docs/source-transport.md) before collection. Job Bank
network access is deferred; Adzuna and Jooble require resolved terms and local
credentials before activation. Manually pasted text remains available.

After following the [local model setup](docs/local-models.md), use the local job
ID returned by search to extract one description:

```sh
uv run jhc extract 1
```

The model supplies exact source quotes; the application calculates and verifies
their Unicode offsets. Stored fields include the verified model digest. Source
changes invalidate old fields, and stale in-flight results are refused. Output
remains `NOT_REVIEWED` for semantic correctness until evaluated or reviewed.
No model is downloaded by these commands.

Extracted required and preferred skills with a verified source quote are also
stored as canonical skills for the same extractor version. A curated list of 77 common skills and their
aliases ships with the package; for example, "NLP" and "Natural Language
Processing (NLP)" both resolve to Natural language processing. A name with no
known alias is kept as a pending skill rather than dropped. Review the queue,
most frequently used first:

```sh
uv run jhc skills list
uv run jhc skills approve "Prompt evaluation"
uv run jhc skills alias "Pytorch framework" --to PyTorch
uv run jhc skills reject "Customer mindset"
```

Approving makes a pending skill canonical. Aliasing folds a pending skill into
an approved one, moving its job links and keeping its name as an alias.
Rejected skills retain their stored links but are excluded from matching evidence,
related-skill credit and gap advice. In the
frozen 14B runs on the 60 owner-labelled postings, 74 of 377 distinct predicted
skill names matched the curated list, and the rest would create about 290
pending skills, mostly single-use phrases.

Import candidate evidence from local files and permitted public sources, then
review it. See [candidate evidence](docs/profile.md) for the rules and limits:

```sh
uv run jhc profile import --cv data/profile/cv.md --linkedin data/linkedin --notes data/notes
uv run jhc evidence list
```

A fictional candidate, Avery Synthetic, lives in `demo/persona/` for tests and the
demo; its evidence is checked against a fixed synthetic reference by `jhc eval`.

Rank stored jobs against confirmed evidence and your target settings, see which
skills wanted jobs ask for, and list connections who work at a job's employer.
Each match cites the evidence behind it; referral requests are drafted for you to
send yourself. See [matching, gaps and referrals](docs/matching.md) for the
settings, the hard filters and the score, and [referrals](docs/profile.md#referrals)
for connection matching and its measured accuracy:

```sh
uv run jhc match --limit 20
uv run jhc gaps
uv run jhc referrals find 42
uv run jhc referrals draft 42 7
```

Track applications from a local mailbox export, such as a Google Takeout `.mbox`
file. Job-related email is labelled (received, assessment, interview, rejection,
offer or other) and linked to applications; see [application tracker](docs/tracker.md):

```sh
uv run jhc track import --mbox data/mail/Takeout.mbox
uv run jhc track reminders
```

Use an installed local generation model and confirmed evidence to ask questions
or prepare drafts. Each draft preserves complete cited facts for review; legal
answers require an exact approved answer-bank entry. The daily digest uses no
model. Open the workspace on the same computer as the server:

```sh
uv run jhc ask "Which saved jobs are remote?" --config data/config.toml
uv run jhc draft 42 --kind cv_bullet --config data/config.toml
uv run jhc digest --config data/config.toml
uv run jhc serve --config data/config.toml
```

Read the [interface guide](docs/interface.md), [drafting rules](docs/drafting.md)
and [optional speech setup](docs/voice.md). The interface binds to loopback and
supports Manual preparation. Record requests microphone access; transcription
always waits for transcript review and explicit Send. Local speech engines and
weights are installed separately. Text remains available without them.

The [candidate company list](docs/company-seeds.md) contains 100 proposals for
review. It does not establish available jobs or permission to collect postings.

Build and check an installable release locally with:

```sh
uv build
uv run python scripts/check_distribution.py --install
```

The archive check restricts included paths and verifies SQL/fixture resources.
The optional installation check creates a temporary environment, installs runtime
dependencies, then exercises the wheel outside the source tree with sockets
disabled. This does not publish a release.

## Hardware design

The application separates domain logic from local inference and speech adapters.
Apple Silicon, NVIDIA GPUs and CPU execution use shared contracts. Platform
libraries will be optional; an unavailable requested device must produce a clear
error or an explicitly permitted fallback. Hardware compatibility and model
quality will be measured separately from fixture tests.

Read the [architecture](docs/architecture.md) and
[evaluation strategy](docs/evaluation.md) for the boundaries and planned checks.

## Data and application controls

Keep real profiles, mail, connection exports, credentials and databases under
`data/`, which is excluded from version control. Public examples and test fixtures
use synthetic records. Inspect files before sharing them.

`jhc apply JOB_ID` prepares a Manual packet from current saved drafts and leaves
missing documents on a review checklist. It opens no browser. Use `--output` with
a new path inside the configured private data directory to save the packet.
The local web UI offers **Prepare Manual packet** on a role's details. The
`jhc answers` commands save your written answers and require separate approval
of their current content before legal answers can be used.
See [application preparation](docs/applications.md) for the optional saved-form
browser checks. Live Assisted and Auto application workflows are still pending;
the current browser driver operates on saved local files. LinkedIn and Indeed
are not scraped or automated. Evidence must support claims about the applicant.

## License

MIT. Model weights, voices and imported datasets retain their own licenses and
must be checked separately before use or redistribution.
