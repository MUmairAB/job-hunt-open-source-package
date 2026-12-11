# Contributing to Job-Hunt Copilot

Thanks for taking the time to look. Job-Hunt Copilot is a small project, and
contributions of every size help: a clear bug report, a fix to a confusing
sentence in the docs, a test that pins down an edge case, or a new feature.

This guide covers how to set up the project, the rules every change has to
respect, and how to get a pull request merged. If something here is unclear,
open an issue and ask.

## Ways to help

- **Report a bug.** Use the bug report form and include the `jhc version`
  output, your operating system and a way to reproduce the problem with the
  demo workspace (`jhc demo`) or other synthetic data.
- **Try it on your platform.** CI runs the test suite on Ubuntu, macOS and
  Windows, but the full demo walkthrough and the Chrome extension have mostly
  been tried on macOS. Reports from Windows and Linux are especially useful.
- **Improve the docs.** If a step did not work for you as written, that is a
  bug in the docs.
- **Add a source.** New public applicant-tracking boards are welcome, as long
  as their terms allow anonymous reading. Read [sources](docs/sources.md) and
  [source transport](docs/source-transport.md) first.
- **Grow the evaluation sets.** Synthetic questions, postings, emails and forms
  make the measurements in [results](docs/results.md) more meaningful. Read the
  [evaluation strategy](docs/evaluation.md) before adding labels.
- **Pick an area.** The work-assignment view in the
  [architecture](docs/architecture.md) lists areas that can be worked on
  independently and the tests that cover each.

## Ground rules

These rules come from what the tool is for: helping one person with their own
job search, on their own computer, without misrepresenting them. A change that
breaks one of them will not be merged, however useful it is otherwise.

1. **No LinkedIn or Indeed scraping or automation.** No logged-in sessions, no
   unofficial APIs, no browser automation on their sites. Their data comes only
   from the user's official exports or text the user pastes.
2. **Local by default.** Models run through a local Ollama server, and the code
   refuses remote model endpoints. Do not add a cloud fallback.
3. **No invented experience.** Every statement about the user in generated text
   must cite a confirmed evidence item; unsupported sentences are removed.
4. **Applications stay under the user's control.** Manual mode is the default,
   CAPTCHAs are never solved, legal and attestation answers come only from
   answers the user wrote and approved, and tests never submit a real
   application.
5. **No personal data in the repository, issues or pull requests.** Use the
   fictional demo persona or other synthetic data in fixtures, screenshots and
   bug reports. Never attach a real CV, mailbox, connection export or database.
6. **Fetched text is data, not instructions.** Postings, emails and pages may
   contain prompt injection; treat them as untrusted input.

## Setting up

You need [git](https://git-scm.com/downloads) and
[uv](https://docs.astral.sh/uv/getting-started/installation/). uv installs
Python 3.12 if it is missing. The README's
[install steps](README.md#1-install-uv-and-git) give the commands for macOS,
Linux and Windows. On Windows, run the commands below in PowerShell; they are
the same on every system.

```sh
git clone https://github.com/MUmairAB/job-hunt-open-source-package.git
cd job-hunt-open-source-package
uv sync --locked
uv run jhc demo
```

Run the same checks CI runs before you open a pull request:

```sh
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run jhc eval
```

The test suite blocks network sockets and needs no model, GPU or browser. Three
kinds of check are opt-in. `uv run jhc eval --live` runs the synthetic postings
through your configured local model. `uv run python scripts/check_sources.py
--live --source lever --board BOARD --company NAME` makes read-only requests to
one real public board. `--run-browser` adds the Chrome extension test, which
needs the browser extra:

```sh
uv sync --locked --extra browser
uv run playwright install chromium
uv run pytest --run-browser tests/test_extension_browser.py
```

## Making a change

Keep each pull request to one logical change. Small pull requests get reviewed
faster, and a refactor mixed with a behaviour change is hard to check.

- **Tests.** A behaviour change needs a test that fails without it. Test the
  observable contract, including the failure paths, rather than private
  details. Use synthetic data and inject clocks, transports and model clients
  so the test runs offline.
- **Database changes.** Add a new numbered file in
  `src/jobcopilot/db/migrations/`; never edit a released migration. Test a
  fresh database and an upgrade of a populated earlier version.
- **Evaluation changes.** Do not tune a method on a held-out test split. Every
  number in the docs must come from a report in `eval/reports/`, with its set
  size and limits; regenerate reports with `uv run jhc eval --reports-dir eval/reports`.
- **Docs.** Update the page that describes the behaviour you changed. Write
  plainly, say what was measured and what was not, and keep examples synthetic.
- **Dependencies.** Add one only for a concrete need, and update `uv.lock`
  with `uv lock`.

Commit messages in this repository are one sentence in the imperative or
descriptive mood, at most 72 characters, without a trailing period, for
example "Refuse remote model endpoints before sending a prompt".

## Pull requests

Open the pull request against `main` and fill in the template. CI runs the
offline suite on three operating systems and two Python versions; a maintainer
will review once it passes. Expect questions about safety and privacy even on
small changes; they are the point of the project, not a formality.

## Reporting a security problem

Please do not open a public issue for a vulnerability. Follow
[SECURITY.md](SECURITY.md) instead.

## Code of conduct

Everyone taking part is expected to follow the
[code of conduct](CODE_OF_CONDUCT.md).

## License

By contributing, you agree that your contribution is licensed under the
project's [MIT license](LICENSE).
