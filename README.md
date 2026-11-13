# Job-Hunt Copilot

Local job-search tools for finding relevant roles, explaining matches with
evidence, preparing application drafts, and tracking applications.

The project is in its foundation stage. Live job collection, model inference, the
web dashboard, voice interaction and application handling are planned features.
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
probe GPU runtimes or claim that a model can execute. `jhc eval` currently
validates 30 synthetic questions, 20 labelled synthetic postings and 100 synthetic
deduplication pairs. Model and deduplication quality remain `NOT_RUN`. See the
[fixture rubric](eval/README.md) and [deduplication rubric](eval/dedupe.md).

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

Application preparation defaults to Manual mode. Planned Assisted and Auto modes
must pass their respective review and safety controls. LinkedIn and Indeed are
not scraped or automated. Evidence must support claims about the applicant.

## License

MIT. Model weights, voices and imported datasets retain their own licenses and
must be checked separately before use or redistribution.
