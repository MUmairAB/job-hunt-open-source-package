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
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy
```

The default test suite blocks network sockets and does not load models or require
a GPU. Dependency installation needs network access on the first run. Optional
live and hardware checks are explicitly marked and excluded from ordinary tests.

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
