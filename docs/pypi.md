# Job-Hunt Copilot

Job-Hunt Copilot is a local job-search assistant. It collects postings from
public applicant-tracking boards or pasted text, extracts their requirements with
a local language model, ranks them against evidence from your own CV and
projects, finds people you know at each employer, tracks applications from a
mailbox export, and drafts application text in which every claim cites its
evidence. It runs on your computer, uses no cloud model, and never submits an
application for you.

## Try it

The package installs a `jhc` command. Run it without installing anything
permanently:

```sh
uvx --from job-hunt-copilot jhc demo
uvx --from job-hunt-copilot jhc serve --config jhc-demo/config.toml
```

Or install it as a tool, with uv, pipx or pip:

```sh
uv tool install job-hunt-copilot
pipx install job-hunt-copilot
python -m pip install job-hunt-copilot
```

`jhc demo` builds a workspace for a fictional candidate in `jhc-demo/`, with
30 synthetic postings, so you can try matching, referrals, tracking and the
local web workspace without a model or network access. `jhc serve` opens the
workspace at `http://127.0.0.1:8765`.

The assistant, drafting and field extraction need a local model served by
Ollama. Speech input is optional and uses local engines.

## Documentation

The project lives at
[github.com/MUmairAB/job-hunt-open-source-package](https://github.com/MUmairAB/job-hunt-open-source-package).
Start with the
[README](https://github.com/MUmairAB/job-hunt-open-source-package#readme), then
the [results](https://github.com/MUmairAB/job-hunt-open-source-package/blob/main/docs/results.md)
and [architecture](https://github.com/MUmairAB/job-hunt-open-source-package/blob/main/docs/architecture.md)
pages.

MIT licensed. Model weights, voices and imported datasets keep their own
licenses.
