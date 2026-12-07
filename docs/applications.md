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

The local web workspace provides the same packet. Open a saved role and choose
**Prepare Manual packet** to review current documents, their evidence or saved
answer references, missing drafts and the checklist. Preparing the packet reads
local records. It does not generate a draft or open an application site.

## Your written answers

The answer bank stores your exact question and answer. Write the answer in a
UTF-8 file inside `data_dir`, then save it locally. Use the exact question text,
including any context shown with the form question. Update storage after a
package upgrade with `jhc init` before using the answer controls.

```sh
uv run jhc init --config data/config.toml
uv run jhc answers save 'EXACT QUESTION' --answer-file data/answer.txt --legal --config data/config.toml
uv run jhc answers show 'EXACT QUESTION' --include-answer --config data/config.toml
uv run jhc answers approve 'EXACT QUESTION' --fingerprint CONTENT_FINGERPRINT --config data/config.toml
```

Review the displayed text, answer type and legal classification before copying
its fingerprint into the approval command. The fingerprint identifies that exact
content. The CLI omits answer text and the fingerprint from default output;
`show --include-answer` deliberately reveals both in your terminal. Saving new
or changed content does not approve it. Legal and attestation answers require
your written answer, legal classification and explicit approval.

For a checkbox group, put the exact option labels in a JSON array in the answer
file and add `--choices` when saving. Without that flag, the file is literal
text, including whitespace. Text that looks like a JSON array does not grant
approval for checkbox selections. Changing the question, answer, classification
or answer type clears approval. Ambiguous array entries from older storage need
a typed re-save and fresh approval.

```sh
uv run jhc answers list --config data/config.toml
uv run jhc answers withdraw 'EXACT QUESTION' --config data/config.toml
```

Withdrawal keeps the written entry and removes its approval. Old drafts and
prepared answers are checked against current source and approval state before
reuse. The assistant and voice tools cannot edit or approve bank entries.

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
stops before Submit. It also fills the synthetic CAPTCHA form, leaves the
challenge untouched and reports it for the user to complete. The remaining two
forms require refusal for unknown questions or a changed form. A hidden window,
wrong field, missing upload, unexpected write or infrastructure failure remains
a failure. Reports preserve all expected cases; failures produce a nonzero exit
code.

To check the browser, current SQLite state and isolated application ledger
together, run the [saved application integration check](../eval/apply-integration.md):

```sh
uv run --no-sync python scripts/check_saved_application_integration.py --browser-executable /path/to/browser
```

It creates and removes a fresh fictional workspace, reports all four fixed cases
as JSON and exits nonzero if any check fails. It reads no personal configuration
or applicant files. The checks cover Assisted filling, one prevented local Auto
capture with duplicate refusal, a changed kill switch and withdrawn approval.

The [evaluation protocol](../eval/apply.md) separates field accuracy, visible
Assisted behavior, policy refusals and durable ledger sequences. The synthetic
scores do not establish production compatibility. The generic saved-form
inspector refused three saved real pages during preflight: unsupported custom
controls, missing control identities and no static form in a page that
requires JavaScript. The Lever page is now filled through the native plan
described below. Greenhouse and Ashby pages remain unsupported, and live
Assisted/Auto workflows remain pending.

## Native Lever inventory

`inspect_lever_native_controls` reads an unchanged saved Lever page and records
native fields, wrapping labels, declared option values and question context.
The caller supplies the exact application URL and capture SHA-256. Controls
without IDs can be inventoried through their source name, type and occurrence.
Controls with known static hidden declarations are counted without copying their
values. Visibility from external styles or JavaScript remains unverified.

The [inspection contract](../eval/apply-lever-native.md) keeps ambiguous groups,
unproved validation rules and CAPTCHA indications as separate blockers. Static
markup cannot establish that a challenge is clear or that a form is ready to
submit. This inventory performs no field writes and supplies no application
permission; the browser's existing refusal checks remain in place.

## Lever Assisted fill

`plan_lever_fill` turns that inventory into a fill plan for one saved Lever
page. It gives controls without IDs deterministic local IDs, requires exactly
one label for each choice and keeps declared option values as the submitted
tokens. Disclosure paragraphs, including assistive-hidden text and required
markers, are bound to the exact question text, so legal approvals cover the
text on the page. Unnamed and hidden controls are never written and are checked
as unchanged; hidden controls must also stay unrendered. Any structure outside
the [protocol](../eval/apply-lever-assisted.md)'s fixed rules refuses the plan.

`LeverAssistedSession` opens the hardened copy in an isolated visible page and
derives each question again from the browser's own tree before writing. It
writes only through planned IDs, verifies every written value and the displayed
text of selected options, then stops before Submit. It has no
capture or submission path. A detected CAPTCHA is handed to the user; Auto
refuses it.

```sh
uv run --no-sync python scripts/check_lever_assisted.py \
  --browser-executable /path/to/browser --private-dir data/lever-assisted
```

The script runs the synthetic fixtures. With `--real-copy`, it also runs a
private saved copy, and stops if that copy or its private answers and reference
are missing or do not match the dataset hashes. The
[recorded run](../eval/reports/apply-lever-assisted-v1.json) filled 20 of 20
questions (14 non-blank) on a saved copy of an official Lever demo board page
and 13 of 13 (11 non-blank) on the synthetic fixture, with zero submission
attempts. Answers were scripted for a fictional persona and the references are
machine-proposed, not human-reviewed, so the run measures handler accuracy, not
answer quality. Scripts are removed from the copy, so provider validation and
dynamic labels, such as the attached-file name, are not exercised. One real
Lever form does not establish compatibility with other Lever accounts or other
providers.

## Application gates

The internal policy requires exact supported and configured ATS hosts, current
evidence and form fingerprints, known questions and exact approved legal answers.
Assisted and Auto both stop while the kill switch is set. Auto additionally
requires a finite sufficient match score, remaining daily cap, config opt-in and
confirmation for the current session.
CAPTCHA, changed state or missing state refuses Auto. Trusted snapshots
must be reconstructed from current local state; they are not client assertions
or model-generated permissions.

Assisted fills a form with a detected CAPTCHA only through an explicit challenge
handoff. It never writes, removes or solves the challenge and stops before
Submit. The policy decision and the saved-form outcome report `captcha` for the
user to complete; no live Assisted command displays it yet. An unknown
challenge state still refuses, and embedded frames are accepted only from known
challenge providers. The saved browser refuses a local capture whenever a
challenge is detected, so a handed-off form cannot reach the Auto effect.

The ledger records intent before an action, binds audit artifacts and exact
answers, and checks the current cap and retry locks atomically. Imported evidence
of a prior application also blocks duplicates. An uncertain outcome requires
review across process restarts and day rollover. These components currently
support local contract checks; changing configuration alone does not enable a
live submission path.

The hosted bootstrap component has unit-tested admission and seal state checks
for exact public resources, anonymous requests, current job targets and bounded
permits. Its transport and browser-guard authorities are interfaces. Actual
network loading, browser isolation and one-use submission dispatch still need
verified adapters; these unit checks do not enable live application modes.
