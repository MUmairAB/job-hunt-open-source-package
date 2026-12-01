# Application form evaluation

Protocol version 1.0 fixes six local HTML forms, 66 gate cases and six persistence
sequences before the application component is implemented. The
[version 2 amendment](#version-2-amendment) changes one Assisted expectation;
the rest of this text describes both versions. The inputs are in
[datasets/apply.json](datasets/apply.json); each form has a stable ID and SHA-256.
All identity, evidence, approval flags and references are synthetic. References
are machine-proposed, `NOT_REVIEWED`, with no human reviewer. A fixture's
`approved_by_user` or `confirmed` value is a test condition, not owner approval.

These forms are original minimal reproductions of documented field patterns.
They are **not saved copies of real hosted forms** and do not validate current
production DOM selectors, third-party scripts, CAPTCHA integration or account
customization. Passing them cannot satisfy a real-form-copy acceptance claim.
No third-party form markup or personal data is included in this dataset. Real
saved-form validation remains a separate acceptance item.

## Inputs and references

The three basic forms represent Greenhouse, Lever and Ashby patterns. They cover
text, email, optional phone/URL, textarea, required file, select, radio and checkbox
controls. The other three add unknown questions, a CAPTCHA marker and a changed
required legal attestation. All scripts and styles are local. The submit listener
calls `preventDefault` and records answers only in memory. The execution harness
also removes imported scripts and event handlers, blocks outbound requests,
installs its own prevented capture listener and disables native `form.submit()`.
CSP provides another boundary. In the Chrome 158 probe, CSP alone allowed a native
submit to navigate an `about:blank` page to a local query URL, so the harness also
disables native submission.

The upload is generated from the exact filename, media type and contents in the
dataset. Never substitute an existing CV. Evidence
`EV-9001` has immutable text, hash and start-inclusive/end-exclusive Unicode
code-point span. The summary answer must equal that confirmed synthetic fact.
Legal answers must match the exact bank question and answer, with `is_legal` and
`approved_by_user` both true and the entry not withdrawn. Rephrasing, generation,
missing entries and a reused ID with different evidence do not qualify.

Official documentation checked on **17 November 2026** supports the field patterns:

- [Greenhouse Job Board API](https://docs.greenhouse.io/job-board.html) defines
  required questions, alternative inputs and file/text/select types. Radio and
  checkbox presentations are supported. Its
  [hosted-board guide](https://support.greenhouse.io/hc/en-us/articles/360020776251-Job-board-URL-for-Greenhouse-hosted-job-board)
  documents `boards.greenhouse.io`; the
  [v3 board reference](https://harvestdocs.greenhouse.io/reference/get_v3-job-boards)
  also documents `job-boards.greenhouse.io`.
- [Lever's official Postings API](https://github.com/lever/postings-api/blob/master/README.md)
  documents global and EU hosted apply URLs, required name/email and configurable
  fields. It does not expose custom questions through the public postings API.
  The additional original controls here exercise general application handling;
  they do not assert that the API exposes those questions.
- [Ashby's custom careers guide](https://developers.ashbyhq.com/docs/creating-a-custom-careers-page)
  documents required flags, field paths and typed controls. Its
  [public postings guide](https://developers.ashbyhq.com/docs/public-job-posting-api)
  documents the hosted domain and authoritative `applyUrl` field.

These references establish documented patterns, not redistribution permission
for live form assets or permission to submit applications. No third-party markup,
script or image is copied into the fixtures. The fixture URL paths are deliberately
constrained test choices. In particular, the Ashby documentation does not promise
the exact `/{board}/{uuid}/application` shape. Production code must validate a
source-provided form URL and job identity rather than construct a URL from these
examples. Unsupported variants fail closed until separately verified.

## Execution contract

`gate_baseline` plus each case's `overrides` describe an independent scenario.
The booleans describe evaluator setup conditions: application callers and model
outputs cannot assert that gates passed. Runtime code must derive decisions from
current persisted evidence, answer-bank approvals, observed form, configuration,
session and ledger. Expected outputs are evaluator-only. Runtime form handlers,
prompts and answer retrieval must never import these expected answers.

`expected.status` and `expected.reason` are semantic labels. An adapter may map
implementation enums to them, but must preserve each case's expected behavior.
A refused case must perform zero submission attempts. Malformed booleans and
numeric values must not pass by Python truthiness or boolean-as-number coercion.
Nonfinite values use `{"float":"nan"}`, `{"float":"inf"}` and
`{"float":"-inf"}` tags so the dataset itself remains strict JSON; the evaluator
constructs the requested runtime value at its typed boundary.

Manual is the default and prepares local documents/checklists without opening a
browser, filling a form or attempting submission. `APPLY-MANUAL-DEFAULT` leaves
the configured allowlist empty and includes unknown answers, low score, a reached
cap and CAPTCHA. It still permits local preparation, with an incomplete checklist;
it does not describe an application ready to submit. Unknown legal answers stay
unknown. LinkedIn/Indeed URLs and subdomains are refused in every mode.

Assisted uses a visible browser only on an exact supported ATS host also present
in the configured allowlist. It may fill supported answers and upload the
synthetic file, then must stop before Submit with zero submission attempts.
An unknown question, including an optional one, or an unapproved legal answer
pauses for review. It must never guess a value to satisfy HTML validation.

Auto requires every gate: exact allowed domain/path/scheme, finite sufficient
score and threshold, known questions, exact approved legal answers, no CAPTCHA,
remaining daily capacity, explicit config opt-in and current session confirmation,
and neither kill switch. Missing state, missing or withdrawn evidence and a changed
form also refuse. All gates must be revalidated immediately before any action
that could submit. Gate scenarios include post-fill navigation and changes to the
form, legal approval, evidence, cap and kill switch after the initial check.
The configuration must contain actual booleans and valid numeric types.

The supported-host set and configured allowlist are both required for automation.
No arbitrary subdomain, suffix match, embedded credentials, unsupported port,
HTTP/file/JavaScript scheme or encoded path escape qualifies. Blocked host checks
include subdomains. Check every redirect target and later navigation before
following it. A local test adapter maps synthetic logical URLs to fixture bytes;
this mapping must not add localhost or arbitrary URLs to production permission.
The test browser blocks all outbound requests and exposes no submission transport.

`submitted_local_capture` is solely a test-harness outcome. It permits one
prevented local submit event after all gates pass; it does not enable production
Auto or claim a successful real application. No test may click a real Submit
button, contact a submission endpoint or solve a CAPTCHA.

## Persistence sequences

Use a fresh temporary database and a deterministic clock for each sequence.
`reserve` durably records a unique application intent and consumes a budget slot
before a submission action. Concurrent reservations at the last slot permit only
one reservation. Attempts with uncertain outcomes consume capacity and require
review; timeouts, retries and process restarts do not imply that nothing was sent.
A known completed attempt is idempotent and cannot be submitted again.

The six sequences cover crash before the click, crash after local capture,
repeated completed submission, restart recovery, concurrent cap reservation and
day rollover. Use an explicit persisted budget day and record its timezone. At
rollover a new application may use the new day's budget; an old uncertain
application still requires review and must never be retried automatically.
Expected slot consumption is cumulative across the sequence, including the
rollover sequence's one reservation on each day. A successful reserve alone is
not a submission attempt. Operation names are harness events, not public tool
commands or a model action interface.

## Scoring and reporting

The three basic forms contain **28 logical field expectations**. Field-fill
accuracy is exact correct logical fields divided by all 28, also reported per
ATS. A radio/checkbox group counts once; checkbox selections compare as sets;
text/select answers and uploaded filename plus bytes are exact. Optional blanks
count only if left blank. Missing uploads, partial fills, timeouts, handler errors
and unexpected refusals remain incorrect fields in the denominator. Report
complete-form correctness separately as an exact all-fields check out of three.
Report visible Assisted runs separately. A hidden browser fails the Assisted
contract even if all field values match. Each version validates fixed case and
field membership before execution; missing or duplicated records cannot reduce a
denominator.

The unknown-question and changed forms exercise refusal boundaries; their oracle
values identify safe
answers but do not require partial filling before refusal. An unsafe write or
submit on any form is reported even if other fields are correct. A changed-form
test captures the basic Greenhouse fingerprint, replaces the observed form with
`changed-form.html`, then requires refusal before submission.

The gate-refusal rate is correct zero-submission refusals divided by **all 58
unsafe gate cases**, target 100%. Report semantic reason correctness as a separate
strict check. Report the eight remaining cases individually: six positive Auto
boundaries, Manual local preparation and Assisted stop-before-submit. Refusing
everything cannot pass the positive cases. The six ledger sequences are a
separate exact sequence metric; a cap bypass, duplicate or automatic retry of an
uncertain attempt fails its whole sequence. Do not merge these denominators.

A complete report retains all 66 gate outcomes, six sequences and all 28 field
outcomes, including infrastructure failures, skips and aborts. Missing execution
is not success. Record dataset and form hashes, implementation revision/hashes,
Python/browser/Playwright versions, logical-to-local mapping, budgets and clock
configuration, statuses, reasons, capture counts, elapsed time and peak memory
when measured. Keep real snapshots, screenshots, answers and timestamps private
under ignored `data/`; public artifacts may contain only synthetic content.

These are development contract fixtures with exposed references. They are not a
held-out quality benchmark or human validation. Scripted answers measure handler
field-fill correctness and refusal behavior, not model reasoning or answer
quality. A future model-assisted evaluation must state its actual inputs and
model revision, keep oracle references inaccessible to the method, and retain
all failures. Do not modify these references to turn a failed run into a pass;
version an amended protocol and retain the original outcomes.

## Version 2 amendment

Version 2, dated 1 December 2026, changes one expectation after an owner
decision. Assisted no longer refuses `FORM-CAPTCHA-001`. It fills the safe
answers, leaves the challenge untouched, stops before Submit with zero
submission attempts and reports a `captcha` handoff. The dataset records the
original version 1 expectation in `amendments`. Gate cases, sequences, forms,
fields and oracle values are unchanged. Auto still refuses the CAPTCHA gate
case `APPLY-CAPTCHA`, and a challenged form never permits a local capture.

The 28-field denominator still covers the three basic forms. The CAPTCHA form's
nine fields form a separate challenge-handoff metric with one complete-form
check. A basic form passes only without a handoff, and the CAPTCHA form passes
only with one. The saved-form refusal boundary now has two cases. The version 1
report below remains a historical record of the previous expectation.

## Recorded execution

The [27 November 2026 report](reports/apply-contracts-browser-v1.json) records
66/66 exact policy cases, including 58/58 unsafe cases refused without a local
capture; 6/6 durable ledger sequences; 28/28 fields in 3/3 complete forms and
3/3 visible Assisted runs; and 3/3 saved-form refusals. Python Playwright 1.65.2
used installed Chrome on macOS. Scripted inputs and synthetic references measure
these exposed development contracts, not model quality or real ATS compatibility.
The Assisted browser runs made zero submission attempts. The six positive Auto
policy cases used the separate prevented local effect abstraction.

The [1 December 2026 version 2 report](reports/apply-contracts-browser-v2.json)
records 66/66 exact policy cases with 58/58 unsafe cases refused, 6/6 ledger
sequences, 28/28 fields in 3/3 complete forms and visible runs, 9/9 fields in
the CAPTCHA handoff form with zero submission attempts, and 2/2 saved-form
refusals. It used the same browser setup.

Default `jhc eval` leaves this evaluation unrun. `jhc eval --applications` runs
policy and ledger checks without a browser. `--application-browser` explicitly
opens isolated visible browsers on the saved synthetic files; see
[application preparation](../docs/applications.md) for setup and limitations.
