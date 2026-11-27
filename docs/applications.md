# Application preparation

`jhc apply` collects current saved drafts for a job into a Manual review packet.
It does not call a model, open a browser or change application history. Generate
and review drafts first; absent cover letters or CV bullets remain on the packet's
checklist. CV bullets are material for updating a CV, not a complete CV export.

```sh
uv run jhc apply 1 --config data/config.toml
uv run jhc apply 1 --config data/config.toml --output data/applications/job-1.json
```

Without `--output`, the private packet prints to standard output. The output
path must be new and inside the configured `data_dir`. New packet
files and directories have owner-only permissions on POSIX systems. Each document
preserves its evidence IDs or exact answer-bank references and question. Changed
sources or withdrawn approvals exclude old drafts. Review the original posting,
every answer and all attachments before applying yourself. Legal and attestation
answers require your exact approved answer-bank entry.

The command stays Manual even when configuration selects another application
mode. LinkedIn and Indeed destinations, including subdomains, are refused.

## Saved-form checks

The optional browser dependency supports isolated saved HTML, with imported
scripts removed and outbound requests blocked. It does not navigate to a live
ATS or submit a real application. Install the extra and a Playwright browser:

```sh
uv sync --locked --extra browser
uv run playwright install chromium
uv run jhc eval --applications --reports-dir data/apply-offline
uv run jhc eval --application-browser --reports-dir data/apply-browser
```

Browser installation is a separate download. An existing Chrome/Chromium binary
can be selected with `--browser-executable /path/to/browser` alongside
`--application-browser`. Neither evaluation loads applicant files or a language
model. The saved-form evaluation supplies a fictional identity, confirmed test
fact, synthetic approval flags and a generated text upload. Those flags represent
test conditions, not personal approval.

The browser run opens visible windows, fills the three basic synthetic forms and
stops before Submit. The other three forms require refusal for CAPTCHA, unknown
questions or a changed form. A hidden window, wrong field, missing upload,
unexpected write or infrastructure failure remains a failure. Reports preserve
all expected cases; failures produce a nonzero exit code.

The [evaluation protocol](../eval/apply.md) separates field accuracy, visible
Assisted behavior, policy refusals and durable ledger sequences. The synthetic
scores do not establish production compatibility. Three saved real pages were
refused during preflight, with zero browser launches or field-fill trials:
unsupported custom controls, missing control identities and no static form in
a page that requires JavaScript. Real-form compatibility and live Assisted/Auto
workflows remain pending.

## Application gates

The internal policy requires exact supported and configured ATS hosts, current
evidence and form fingerprints, known questions and exact approved legal answers.
Auto additionally requires a finite sufficient match score, remaining daily cap,
config opt-in, confirmation for the current session and an unset kill switch.
CAPTCHA, changed state or missing state refuses automation. Trusted snapshots
must be reconstructed from current local state; they are not client assertions
or model-generated permissions.

The ledger records intent before an action, binds audit artifacts and exact
answers, and checks the current cap and retry locks atomically. Imported evidence
of a prior application also blocks duplicates. An uncertain outcome requires
review across process restarts and day rollover. These components currently
support local contract checks; changing configuration alone does not enable a
live submission path.
