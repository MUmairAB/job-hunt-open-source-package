# Job-Hunt Copilot

Job-Hunt Copilot is a local job-search assistant. It collects postings, extracts
their requirements with a local language model, ranks them against evidence from
your CV and projects, finds connections at each employer, tracks applications
from your mailbox, and drafts application text in which every claim cites its
evidence. Everything runs on your computer; no cloud model is used, and no
command submits an application.

The project is in early development. Assistant and speech quality remain
experimental; see the [results](docs/results.md).

## Try the demo

The demo needs [git](https://git-scm.com/downloads) and
[uv](https://docs.astral.sh/uv/getting-started/installation/). uv installs
Python 3.12 if it is missing. Installing dependencies needs network access; the
demo itself does not.

```sh
git clone https://github.com/MUmairAB/job-hunt-open-source-package.git
cd job-hunt-open-source-package
uv sync --locked
uv run jhc demo
```

`jhc demo` creates a `jhc-demo/` directory holding a configuration and a
database for a fictional candidate, Avery Synthetic: 30 synthetic postings at
fictional employers, the candidate's CV, LinkedIn export, GitHub projects and
notes, 56 connections, and a mailbox of application email. The postings' fields
come from labels written with the postings, so the demo runs without a model.

Rank the postings for the candidate. Each result lists the matched and missing
skills, the evidence IDs behind each match, and any filter a posting fails, such
as location or years of experience:

```sh
uv run jhc match --config jhc-demo/config.toml --limit 5
```

See which skills the best matches ask for that the candidate lacks, and who the
candidate knows at Copperwren AI, the employer of job 19:

```sh
uv run jhc gaps --config jhc-demo/config.toml
uv run jhc referrals find 19 --config jhc-demo/config.toml
```

List the applications rebuilt from the mailbox, and print the daily digest:

```sh
uv run jhc track list --config jhc-demo/config.toml
uv run jhc digest --config jhc-demo/config.toml
```

Open the browser workspace, then visit the address it prints,
`http://127.0.0.1:8765`. Stop the server with Ctrl+C.

```sh
uv run jhc serve --config jhc-demo/config.toml
```

While the server runs, the [Chrome extension](docs/extension.md) can save the
posting in your current tab and show its fit and the people the candidate knows
there. Load the `extension/` folder from `chrome://extensions` with Developer
mode on. Then, in another terminal, print a one-time code and enter it in the
extension:

```sh
uv run jhc extension pair --config jhc-demo/config.toml
```

The assistant (`jhc ask`) and drafting (`jhc draft`) need a local model; follow
the [local model setup](docs/local-models.md) and add its `[models]` settings to
`jhc-demo/config.toml`. Delete `jhc-demo/` to remove the demo. To build it
elsewhere, pass a new or empty directory: `uv run jhc demo path/to/dir`.

## How it works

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

Postings come from public applicant-tracking boards (Greenhouse, Lever and
Ashby), from pasted text, or from the page open in Chrome through the extension. A local model extracts each posting's title, skills,
seniority, remote type, location, years of experience and visa terms, quoting the
posting for each value it reports. Candidate evidence comes from your own files and
exports, and you confirm each item before it counts. Matching applies hard
filters, then scores skill coverage and role fit, and cites the evidence behind
each matched skill; `jhc match` also scores profile similarity when an embedding
model is configured. Drafts may state only facts from cited
evidence, and a checker removes sentences it cannot support.

SQLite holds all state. Models run through a local Ollama server, and the
application refuses to send it data unless its cloud features are disabled. LinkedIn and Indeed are never fetched or automated; use their
exports or paste text. Read the [architecture](docs/architecture.md) for the
boundaries and hardware design.

## Results

The [results page](docs/results.md) reports every evaluation area with its set,
baseline and limits. Most sets are small and synthetic. On 36 held-out real
postings labelled by the owner, Qwen2.5 14B reached a skill F1 of 0.38, and a
Qwen3 4B model fine-tuned on a larger model's outputs reached 0.36, up from 0.30
before fine-tuning ([distillation](eval/distillation.md)). The apply policy
refused all 58 unsafe synthetic cases, and the owner found no unsupported claims
in 20 reviewed synthetic drafts.

## Use your own data

Keep real profiles, mail, connection exports, credentials and databases under
`data/`, which git ignores. Create the directory, copy `config.example.toml` to
`data/config.toml`, edit the `[target]` settings, then create the database:

```sh
uv run jhc config-check --config data/config.toml
uv run jhc init --config data/config.toml
```

Paths inside the config are relative to that file. Omitting `data_dir` uses the
config's own directory, and omitting `database_path` places `jobcopilot.sqlite3`
inside `data_dir`. `jhc init` is safe to repeat; it applies transactional schema
migrations and imports no data. The commands below use `data/config.toml`, the
default location.

### Collect postings

Save a posting's text as UTF-8 in `data/posting.txt`, then import it:

```sh
uv run jhc import-text data/posting.txt --company "Example Company" --title "ML Engineer" --url "https://example.org/jobs/example"
uv run jhc search Python
```

`import-text` never fetches the reference URL, including LinkedIn and Indeed
links. A job becomes searchable once it has a URL, an employer and a title.

For a company whose public board permits access, supply its verified board token
and employer name, or collect a reviewed directory of boards with shared request
budgets:

```sh
uv run jhc fetch --source lever --board your-board-token --company "Example Company"
uv run jhc fetch-directory --boards config/source-boards.json
```

Supported sources are `greenhouse`, `lever` and `ashby`; Lever EU boards use
`--lever-region eu`. The bundled directory lists 60 boards, and collection
reports successful, empty and failed boards separately. Only a complete board
read enters storage. Repeated imports update existing jobs, and a job is closed
after it is missing from a fixed number of consecutive complete reads. Possible
duplicates across sources are queued for review and never merged automatically;
`jhc duplicates` lists the queue, and
[duplicate similarity](docs/duplicate-similarity.md) covers optional description
matching and review verdicts. Read [source conditions](docs/sources.md) and
[transport boundaries](docs/source-transport.md) before collecting.

### Extract fields

After the [local model setup](docs/local-models.md), extract a stored job by the
ID that search returns:

```sh
uv run jhc extract 1
```

The model supplies exact quotes; the application verifies their offsets and
stores the model digest with the fields. A source change invalidates old fields.
Extracted fields are not reviewed for correctness. Skill names resolve against a
curated list of 77 skills and their aliases; other names wait in a review queue:

```sh
uv run jhc skills list
uv run jhc skills approve "Prompt evaluation"
uv run jhc skills alias "Pytorch framework" --to PyTorch
uv run jhc skills reject "Customer mindset"
```

### Build your profile, then match and track

Import your evidence from local files and permitted public sources, then review
it; see [candidate evidence](docs/profile.md):

```sh
uv run jhc profile import --cv data/profile/cv.md --linkedin data/linkedin --notes data/notes
uv run jhc evidence list
```

Rank jobs, review skill gaps, and find and draft referral requests to send
yourself; see [matching, gaps and referrals](docs/matching.md):

```sh
uv run jhc match --limit 20
uv run jhc gaps
uv run jhc referrals find 42
uv run jhc referrals draft 42 7
```

Track applications from a mailbox export, such as a Google Takeout `.mbox` file;
see the [application tracker](docs/tracker.md):

```sh
uv run jhc track import --mbox data/mail/Takeout.mbox
uv run jhc track reminders
```

### Ask, draft and apply

With a local generation model and confirmed evidence, ask questions or prepare
drafts. Each draft keeps the complete cited facts for your review, and legal
answers require an exact entry you approved in the answer bank:

```sh
uv run jhc ask "Which saved jobs are remote?"
uv run jhc draft 42 --kind cv_bullet
uv run jhc digest
uv run jhc serve
```

Read the [interface guide](docs/interface.md), [drafting rules](docs/drafting.md)
and [optional speech setup](docs/voice.md). The interface binds to loopback.
Speech always produces an editable transcript that waits for an explicit Send.

`jhc apply JOB_ID` prepares a Manual packet from current saved drafts and lists
missing documents for review. It opens no browser. The web UI offers the same
action on a role's details, and the `jhc answers` commands save your written
answers, which need separate approval before legal answers can use them. Assisted
form filling so far runs only on saved copies of forms; live Assisted and Auto
workflows are pending. See [application preparation](docs/applications.md).

## Development

```sh
uv sync --locked
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run jhc eval
```

The test suite blocks network sockets and needs no model or GPU. Checks that
need a browser, a model or the network are opt-in; see
[contributing](CONTRIBUTING.md). `jhc eval` validates the
synthetic evaluation sets and scores the model-free methods, writing nothing by
default. To refresh the saved reports and the
[evaluation summary](eval/reports/summary.md):

```sh
uv run jhc eval --reports-dir eval/reports
```

Add `--include-test` to also score the held-out synthetic deduplication pairs;
leave it off while changing a method. `uv run pytest --run-browser` also runs
the Chrome extension test, after `uv sync --locked --extra browser` and
`uv run playwright install chromium`. `--live` also runs the synthetic postings
through the configured local model. See the
[evaluation strategy](docs/evaluation.md) and the [fixture rubric](eval/README.md).

For a standard installation, run `python -m pip install .`. To build and check
the release archives without publishing them:

```sh
uv build
uv run python scripts/check_distribution.py --install
```

The installation check installs the wheel and its dependencies in a temporary
environment, then exercises it, including a demo build, with network sockets
disabled.

## License

MIT. Model weights, voices and imported datasets keep their own licenses; check
them before use or redistribution.
