<h1 align="center"><img src="docs/images/logo.png" alt="Job-Hunt Copilot" width="480"></h1>

Job-Hunt Copilot is a local job-search assistant. It collects postings, extracts
their requirements with a local language model, ranks them against evidence from
your CV and projects, finds connections at each employer, tracks applications
from your mailbox, and drafts application text in which every claim cites its
evidence. Everything runs on your computer; no cloud model is used, and no
command submits an application.

The project is in early development. Assistant and speech quality remain
experimental; see the [results](docs/results.md).

## See it working

[![Title frame of the demo video: Job-Hunt Copilot, a local job-search assistant](docs/images/demo-poster.png)](docs/media/demo.mp4)

The [five-and-a-half-minute demo video](docs/media/demo.mp4) (MP4, 15 MB) shows the whole
flow: installing it from a terminal, the two ways to use it, a tour of the
browser workspace, setting up the Chrome extension, and using it with real
postings. The demo uses sample postings and a fictional candidate; the last part
uses real public postings from Anthropic's careers board as an example, with no
affiliation.

<table>
<tr>
<td width="50%"><a href="docs/images/workspace-jobs.png"><img src="docs/images/workspace-jobs.png" alt="Web workspace, Jobs view: job 19, Machine Learning Engineer, LLM Applications at Copperwren AI, with a 100% fit gauge, all three filters passing, and the skills its evidence covers with their evidence IDs"></a><br>Each match lists the evidence behind every skill.</td>
<td width="50%"><a href="docs/images/workspace-filter.png"><img src="docs/images/workspace-filter.png" alt="Job 28, Perception Machine Learning Engineer at Kestrel Mobility in Ottawa: 64% fit, the location filter fails, and the missing skills C++, Computer vision and CUDA are listed"></a><br>Failed filters and missing skills are shown, not hidden.</td>
</tr>
<tr>
<td width="50%"><a href="docs/images/workspace-evidence.png"><img src="docs/images/workspace-evidence.png" alt="Profile and evidence view with confirmed evidence cards from the fictional candidate's CV, each showing its source"></a><br>Evidence comes from your own files, and you confirm it.</td>
<td width="50%"><a href="docs/images/workspace-tracker.png"><img src="docs/images/workspace-tracker.png" alt="Application tracker with 31 applications, status filters, the applications table and the follow-ups due"></a><br>Applications rebuilt from a mailbox export.</td>
</tr>
<tr>
<td width="50%"><a href="docs/images/workspace-digest.png"><img src="docs/images/workspace-digest.png" alt="Daily digest: counts of top roles, skill gaps, people to ask and follow-ups, then the top roles with their fit and the skill gaps grouped by action"></a><br>A daily digest of roles, gaps, referrals and follow-ups.</td>
<td width="50%"><a href="docs/images/terminal-match.png"><img src="docs/images/terminal-match.png" alt="Terminal output of jhc match on the demo workspace: a table of the top five synthetic jobs with fit, filters, matched skills and missing skills"></a><br>The same results as a table in the terminal.</td>
</tr>
</table>

[![The synthetic Copperwren AI posting in Chrome with the extension popup open under its toolbar button after saving it as job 31: 100% fit, passes the filters, and matched skills with evidence IDs](docs/images/extension-popup.png)](docs/images/extension-popup.png)

The [Chrome extension](docs/extension.md) saves the posting in the open tab and
shows its fit and the people you know at the employer.

[![A real Anthropic posting open in Chrome with the extension popup after saving it: 63% fit for the fictional candidate, the location filter fails, and the skills come from a keyword scan. Example only; not affiliated with Anthropic.](docs/images/real-posting.png)](docs/images/real-posting.png)

It works the same way on real careers pages. Here a real Anthropic posting is
scored against the fictional demo candidate; the example implies no
affiliation.

[![The Jobs view on a workspace with 676 real Anthropic roles and the demo postings, filtered to Anthropic, remote work and roles that pass the user's filters: 4 of 706 roles match](docs/images/workspace-filters.png)](docs/images/workspace-filters.png)

With hundreds of roles saved, filter them by employer, work type, minimum fit or
only the roles that pass your own settings.

## Install

Job-Hunt Copilot runs on macOS, Linux and Windows and needs Python 3.12 or
later. Type the commands below in a terminal: **Terminal** on macOS, your
terminal app on Linux, or **PowerShell** (or Windows Terminal) on Windows. Only
the setup in step 1 differs between systems; every `jhc` command after it is the
same on all three.

### 1. Install uv and git

[uv](https://docs.astral.sh/uv/getting-started/installation/) installs Python
for you if it is missing.

**macOS and Linux**

```sh
curl -LsSf https://astral.sh/uv/install.sh | sh
```

**Windows (PowerShell)**

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

Then close the terminal and open a new one, so it can find `uv`.

Installing from GitHub also needs [git](https://git-scm.com/install/), if you
do not have it yet:

| System | Command |
| --- | --- |
| macOS | `xcode-select --install` (or `brew install git`) |
| Linux | your package manager, for example `sudo apt install git` or `sudo dnf install git` |
| Windows | `winget install --id Git.Git -e --source winget`, or the [Git for Windows installer](https://git-scm.com/install/windows) |

### 2. Install Job-Hunt Copilot

Any one of these commands installs the `jhc` command straight from GitHub; they
work the same on every system:

```sh
uv tool install git+https://github.com/MUmairAB/job-hunt-open-source-package
pipx install git+https://github.com/MUmairAB/job-hunt-open-source-package
python -m pip install git+https://github.com/MUmairAB/job-hunt-open-source-package
```

On Windows, use `py -m pip` if the `python` command is not found.

To try it without installing anything permanently, run it through `uvx`:

```sh
uvx --from git+https://github.com/MUmairAB/job-hunt-open-source-package jhc demo
```

Installing needs network access; the demo and everything below run offline. To
work on the code, clone the repository and run each command through `uv run`
instead, for example `uv run jhc demo`; [contributing](CONTRIBUTING.md) has the
details.

## Try the demo

Build a demo workspace in the current directory:

```sh
jhc demo
```

Paths such as `jhc-demo/config.toml` below work as written on Windows too.

`jhc demo` creates a `jhc-demo/` directory holding a configuration and a
database for a fictional candidate, Avery Synthetic: 30 synthetic postings at
fictional employers, the candidate's CV, LinkedIn export, GitHub projects and
notes, 56 connections, and a mailbox of application email. The postings' fields
come from labels written with the postings, so the demo runs without a model.

Rank the postings for the candidate. Each result lists the matched and missing
skills, the evidence IDs behind each match, and any filter a posting fails, such
as location or years of experience:

```sh
jhc match --config jhc-demo/config.toml --limit 5
```

In a terminal, `match`, `gaps`, `referrals find` and `track list` print readable
tables. Add `--json`, or pipe the output to another program, to get JSON with
every field, including the evidence IDs.

See which skills the best matches ask for that the candidate lacks, and who the
candidate knows at Copperwren AI, the employer of job 19:

```sh
jhc gaps --config jhc-demo/config.toml
jhc referrals find 19 --config jhc-demo/config.toml
```

List the applications rebuilt from the mailbox, and print the daily digest:

```sh
jhc track list --config jhc-demo/config.toml
jhc digest --config jhc-demo/config.toml
```

Open the browser workspace, then visit the address it prints,
`http://127.0.0.1:8765`. Stop the server with Ctrl+C.

```sh
jhc serve --config jhc-demo/config.toml
```

While the server runs, the [Chrome extension](docs/extension.md) can save the
posting in your current tab and show its fit and the people the candidate knows
there. Open `chrome://extensions`, turn on Developer mode, choose Load unpacked
and select the folder that `jhc extension path` prints (the `extension/` folder
in a clone). Then, in another terminal, print a one-time code and enter it in
the extension:

```sh
jhc extension pair --config jhc-demo/config.toml
```

The assistant (`jhc ask`) and drafting (`jhc draft`) need a local model; follow
the [local model setup](docs/local-models.md) and add its `[models]` settings to
`jhc-demo/config.toml`. Delete `jhc-demo/` to remove the demo. To build it
elsewhere, pass a new or empty directory: `jhc demo path/to/dir`.

## How it works

Postings come from public applicant-tracking boards (Greenhouse, Lever and
Ashby), from pasted text, or from the page open in Chrome through the extension. A local model extracts each posting's title, skills,
seniority, remote type, location, years of experience and visa terms, quoting the
posting for each value it reports. Candidate evidence comes from your own files and
exports, and you confirm each item before it counts. Matching applies hard
filters, then scores skill coverage and role fit, and cites the evidence behind
each matched skill; `jhc match` also scores profile similarity when an embedding
model is configured. Drafts may state only facts from cited evidence, and a
checker removes sentences it cannot support.

SQLite holds all state. Models run through a local Ollama server, and the
application refuses to send it data unless its cloud features are disabled.
LinkedIn and Indeed are never fetched or automated; use their exports or paste
text.

## Architecture

Job-Hunt Copilot is one Python package, `jobcopilot`, with a `jhc` command line,
a local web workspace and a Chrome extension. The
[architecture](docs/architecture.md) describes it in three views, with the
complete tables and a sequence diagram for each
[runtime scenario](docs/architecture.md#runtime-scenarios), and
[architecture design](docs/design.md) explains the decisions and open risks.

### Module View

![Module view: the packages in src/jobcopilot in five layers, entry points, services, domain, adapters and foundation, with the main uses relations](docs/images/architecture-module-view.png)

Each package owns one part of the job search, and a package uses packages in
its own layer or below. The real imports follow that rule except where the
figure marks them in rose: `workspace` imports `ui.pairing`, and five pairs of
packages, including `sources` and `ingest`, import each other. The web UI
reaches `Workspace` through the `UiBackend` protocol rather than an import.
Domain packages take an open SQLite connection and own their SQL; the schema
lives in numbered files in `src/jobcopilot/db/migrations/`.

### Component & Connector View (Runtime)

![Component and connector view: the browser with the web workspace page and the Chrome extension, jhc serve, the jhc CLI, the SQLite files, Ollama, speech subprocesses, Chromium for saved forms and the public job boards, joined by numbered connectors](docs/images/architecture-runtime-view.png)

`jhc serve` binds `127.0.0.1` and accepts browser requests only with a
capability created for each run, after checking the Host, Origin and Sec-Fetch
headers; the extension uses its own token from a one-time pairing code. The
server and the CLI share the SQLite files and call a loopback Ollama server
that must report its cloud features disabled, and speech engines run as local
subprocesses. Only the CLI reaches the internet, through an HTTPS transport
with an exact host allowlist and size limits; LinkedIn and Indeed are never
fetched.

### Allocation View (Deployment)

![Allocation view: on your computer, the Python package, the private data_dir, the browser with the Chrome extension, Ollama, optional speech programs and Chromium, the CPU and an optional GPU; on the internet, the public job boards; kept apart, the one-off distillation training](docs/images/architecture-deployment-view.png)

Everything runs on your computer, there is no hosted service, and private
files stay in `data_dir`: the SQLite database, the embeddings cache, temporary
speech files, digests and application packets, and by default the
configuration. A GPU is optional and used only through Ollama. The distillation
experiment that fine-tuned a small extraction model ran once on a GPU cluster;
it is not part of the runtime, and its weights are not published. Contributors
can pick an area from the
[work-assignment table](docs/architecture.md#work-assignment), which lists the
tests that cover each.

### How it works at run time

![Saving a posting from a careers page, step by step, with screenshots of the extension popup](docs/images/how-it-works-save-posting.png)

The extension reads the open tab once after you click, `jhc serve` checks the
paired token and stores the posting you reviewed, and the popup shows its fit,
filters, evidence and the people you know there.

![Collecting a public board with jhc fetch, then filtering the stored roles in the web workspace, with a screenshot of the Jobs view](docs/images/how-it-works-collect-and-filter.png)

`jhc fetch` stores a whole public board in one transaction or nothing, and the
web workspace ranks the stored jobs once and filters that ranking by fit,
employer and work type.

![Ranking a job and explaining its fit, with screenshots of a job in the web workspace and jhc match in a terminal](docs/images/how-it-works-rank-and-explain.png)

Skill coverage backed by confirmed evidence and a title match give each job its
fit, roles that fail a hard filter rank last, and every matched skill names the
evidence behind it.

## Results

The [results page](docs/results.md) reports every evaluation area with its set,
baseline and limits. Most sets are small and synthetic. On 36 held-out real
postings labelled by the owner, Qwen2.5 14B reached a skill F1 of 0.38, and a
Qwen3 4B model fine-tuned on a larger model's outputs reached 0.36, up from 0.30
before fine-tuning ([distillation](eval/distillation.md)). The apply policy
refused all 58 unsafe synthetic cases, and the owner found no unsupported claims
in 20 reviewed synthetic drafts.

## Use your own data

Keep real profiles, mail, connection exports, credentials and databases in a
private folder such as `data/`; in a clone, git ignores `data/`. Create the
directory, copy [`config.example.toml`](config.example.toml) from a clone or
from GitHub to `data/config.toml`, edit the `[target]` settings, then create the
database:

```sh
jhc config-check --config data/config.toml
jhc init --config data/config.toml
```

Paths inside the config are relative to that file. Omitting `data_dir` uses the
config's own directory, and omitting `database_path` places `jobcopilot.sqlite3`
inside `data_dir`. `jhc init` is safe to repeat; it applies transactional schema
migrations and imports no data. The commands below use `data/config.toml`, the
default location.

### Collect postings

Save a posting's text as UTF-8 in `data/posting.txt`, then import it:

```sh
jhc import-text data/posting.txt --company "Example Company" --title "ML Engineer" --url "https://example.org/jobs/example"
jhc search Python
```

`import-text` never fetches the reference URL, including LinkedIn and Indeed
links. A job becomes searchable once it has a URL, an employer and a title.

For a company whose public board permits access, supply its verified board token
and employer name, or collect a reviewed directory of boards with shared request
budgets:

```sh
jhc fetch --source lever --board your-board-token --company "Example Company"
jhc fetch-directory --boards config/source-boards.json
```

Supported sources are `greenhouse`, `lever` and `ashby`; Lever EU boards use
`--lever-region eu`. The reviewed directory,
[`config/source-boards.json`](config/source-boards.json), lists 60 boards;
without a clone, download it first. Collection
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
jhc extract 1
```

The model supplies exact quotes; the application verifies their offsets and
stores the model digest with the fields. A source change invalidates old fields.
Extracted fields are not reviewed for correctness. Skill names resolve against a
curated list of 77 skills and their aliases; other names wait in a review queue:

```sh
jhc skills list
jhc skills approve "Prompt evaluation"
jhc skills alias "Pytorch framework" --to PyTorch
jhc skills reject "Customer mindset"
```

### Build your profile, then match and track

Import your evidence from local files and permitted public sources, then review
it; see [candidate evidence](docs/profile.md):

```sh
jhc profile import --cv data/profile/cv.md --linkedin data/linkedin --notes data/notes
jhc evidence list
```

Rank jobs, review skill gaps, and find and draft referral requests to send
yourself; see [matching, gaps and referrals](docs/matching.md):

```sh
jhc match --limit 20
jhc gaps
jhc referrals find 42
jhc referrals draft 42 7
```

Track applications from a mailbox export, such as a Google Takeout `.mbox` file;
see the [application tracker](docs/tracker.md):

```sh
jhc track import --mbox data/mail/Takeout.mbox
jhc track reminders
```

### Ask, draft and apply

With a local generation model and confirmed evidence, ask questions or prepare
drafts. Each draft keeps the complete cited facts for your review, and legal
answers require an exact entry you approved in the answer bank:

```sh
jhc ask "Which saved jobs are remote?"
jhc draft 42 --kind cv_bullet
jhc digest
jhc serve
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

[Contributing](CONTRIBUTING.md) covers setup, the ground rules and how to open a
pull request. The checks CI runs are:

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

## Contributing

Bug reports, documentation fixes, new public job sources, evaluation data and
code are all welcome. Start with [contributing](CONTRIBUTING.md), which explains
the ground rules (no LinkedIn or Indeed automation, local models by default, no
personal data in the repository) and how to get a change merged. Everyone taking
part follows the [code of conduct](CODE_OF_CONDUCT.md). Please report security
problems privately as described in [SECURITY.md](SECURITY.md).

## License

MIT. Model weights, voices and imported datasets keep their own licenses; check
them before use or redistribution.
