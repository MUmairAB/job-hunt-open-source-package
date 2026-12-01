# Lever Assisted fill on saved forms

Version 1 measures Assisted field filling on saved Lever application pages. It
covers one saved copy of a real hosted form and two original synthetic
fixtures. The protocol, answers and references were fixed on 1 December 2026,
before the fill plan or its session was implemented. The run fills a hardened
offline copy in a visible isolated browser, stops before Submit and hands any
CAPTCHA to the user. It makes no network request and has no submission
capability.

## Inputs

| ID | Input | Purpose |
| --- | --- | --- |
| `LEVER-ASSISTED-SYN-001` | [assisted-form.html](../tests/fixtures/lever-native/assisted-form.html) | Positive CI case with the structure observed in saved Lever copies |
| `LEVER-ASSISTED-SYN-REFUSE-001` | [wrapped-controls.html](../tests/fixtures/lever-native/wrapped-controls.html) | Plan refusal for unresolved structure |
| `LEVER-ASSISTED-REAL-001` | Private saved copy of an official Lever demo board application page | Real-copy field-fill measurement |

The synthetic fixtures use original text and fictional values. The positive
fixture reproduces the six inspector blockers of the real copy: controls without
IDs, an outer label around a radio group, select labels that differ from their
values, a checkbox group with an unnamed toggle and a hidden text input that
shares the group name, disclosure paragraphs outside fields, and hCaptcha
markers. [The dataset](datasets/apply-lever-assisted.json) holds the synthetic
answers and references and the private copy's hashes and counts.

The real copy was captured on 27 November 2026 from the `applyUrl` that Lever's
public Postings API published for its demo board. Its 745,585 bytes have
SHA-256 `4042f606b6123c633cb2d5fe4247dbd80fb4a7089106da5b5697fd84790408ad`.
The copy, its answer sheet and its reference stay in ignored `data/`. Public
reports contain only aggregate results and hashes.

## Fill plan

The plan starts from the [native inventory](apply-lever-native.md) of the
unchanged bytes and exact URL. A named group of visible controls forms one
logical question. Its label is the Lever question heading without the required
marker. The plan resolves only these inventory blockers:

- `missing_control_identity`: each visible answer control without an ID gets a
  deterministic local ID from its document position. A name stays the
  submitted identity. An unnamed control is never written and is checked as
  unchanged. An unnamed control with attestation text refuses the plan.
- `ambiguous_control_label` and `ambiguous_option_mapping`: a label that wraps
  more than one labelable control is a group wrapper, not an option label. Each
  choice uses its innermost wrapping label. When that label holds exactly one
  answer-text element, the element's text is the displayed option. Any
  remaining duplicate, empty or conflicting option label or value refuses.
- `mixed_group_validation_unresolved`: allowed only when every same-name
  control outside the choice kind is hidden. Hidden controls are never
  written and are checked as unchanged. A visible alternative refuses.
- `checkbox_group_validation_unverified`: recorded as unverified provider
  validation. The user reviews the filled form before Submit.
- `captcha_indicated`: the form snapshot reports a detected challenge.
  Assisted hands it to the user and Auto refuses.

Every other inventory blocker refuses the plan. So does an answer control
outside exactly one Lever question container, a disabled or read-only answer
control, or an unsupported control kind.

Text inside a question container, other than its heading and option labels,
becomes that question's context. Text between question containers becomes
context for the next question, so a disclosure stays bound to the exact text
that an approval covers. Text after the last question and text outside the form
stays unmapped. As in the existing policy, unmapped attestation text refuses
automation.

## Answers and approval

Each case has an answer sheet keyed by the submitted field name. A text answer
is an exact string. A choice answer uses displayed option labels. A blank answer
is an explicit decision to leave an optional field empty. The upload is the
same generated text file as the [application dataset](datasets/apply.json).

The harness binds each answer to the plan's exact question and context as a
synthetic approved answer-bank entry. These flags are test conditions, not
personal approval. The existing policy decides legal status from the exact
question and options. A legal question accepts only an entry marked legal and
approved. Each answer states whether its entry is marked legal. If the plan
binds a disclosure to a question that the sheet marks non-legal, the policy
refuses, which exposes a misattributed disclosure. The handler never reads the
references.

## Execution

1. Build the plan from the verified bytes and exact URL.
2. Open the plan's hardened copy in a fresh visible browser. Scripts and event
   handlers are removed, outbound requests are blocked and native form
   submission is disabled.
3. Check that the live page matches the planned controls, values and
   fingerprint.
4. Evaluate Assisted with the synthetic state. Fill only when the trusted
   decision is `assisted_ready`; pass the CAPTCHA handoff only when the
   decision lists it.
5. Recheck the policy immediately before the first write. Write each answer
   through its planned local ID. Verify each written control, every untouched
   control and the page fingerprint.
6. Evaluate Auto on the same snapshot without any browser effect.

## Scoring

Field-fill accuracy is the number of exactly correct logical questions divided
by all reference questions. A text field compares its exact value. A select
or radio question compares the submitted token, and a select also compares the
displayed option. A checkbox question compares the set of submitted tokens. An
upload compares filename and bytes. A blank answer is correct only if the field
stays empty. Unfilled, partially filled, refused and failed questions remain in
the denominator. The complete-form check requires every question to pass.

| Case | Questions | Non-blank | Blank |
| --- | ---: | ---: | ---: |
| `LEVER-ASSISTED-SYN-001` | 13 | 11 | 2 |
| `LEVER-ASSISTED-REAL-001` | 20 | 14 | 6 |

Each positive case also requires all of these:

- Assisted decision `assisted_ready` with checklist exactly `captcha`
- a visible browser and zero submission attempts
- unchanged untouched controls and challenge markers
- zero outbound page requests
- Auto refused for `captcha`

`LEVER-ASSISTED-SYN-REFUSE-001` passes only if plan construction refuses with
exactly `mixed_group_validation_unresolved` and `unresolved_group_context`,
before any browser opens.

## Version 1.1 amendment

Version 1.1, dated 1 December 2026, follows the first complete run and changes
only how page requests are measured. That run counted every browser request
event. The synthetic fixture produced none. The saved real copy produced 23:
font and logo loads referenced by its inline styles and markup. A diagnostic
rerun recorded each one failing with a content security policy block before
reaching the network; none finished. Version 1 therefore did not meet its
criterion of zero outbound page requests as written, and that outcome is kept
in the report.

Version 1.1 records attempted, policy-blocked, route-aborted and finished
requests separately. A positive case requires zero finished requests and
every attempted request blocked by the content security policy or the route.
Answers, references, field scoring and every other criterion are unchanged.

## Version 1.2 amendment

Version 1.2, dated 1 December 2026, follows an independent review of the first
implementation. The review found structures that version 1 meant to refuse but
the code accepted, and text that could escape the legal-answer gate. Version
1.2 makes these rules explicit. It changes no answer or reference. The pre-review
run gave the same field results as the run recorded below.

The plan now applies these rules in addition to version 1:

- A choice needs exactly one label inside its question container, counting
  explicit `for` labels and labels that wrap that choice alone. An explicit
  label for any planned or unnamed control outside its container refuses. An
  empty choice value refuses.
- An unnamed control must sit inside a planned question's container, whose
  approval then covers its text. Attestation text in its labels or container
  refuses the plan.
- A hidden control is declared by its type, a `hidden` attribute, an inline
  `display:none` or `visibility:hidden` style, or a template. It must stay
  unrendered in the live page. An inert or assistive-hidden control refuses.
- A visible challenge response control refuses. So does a control ID with
  whitespace or control characters, because the browser addresses controls by
  exact ID.

Text mapping now leaves out only script and style text and editable control
values. Heading descriptions, required markers, text attributes such as `alt`
and `title`, button captions, and assistive-hidden or statically hidden text
are bound to a question or stay unmapped. Text generated by CSS cannot be read
from static markup and remains unmapped.

Execution step 3 now derives each question's label, options and tokens again
from the browser's own tree and requires them to equal the plan. Answer
controls must render and hidden controls must not. The page fingerprint is
recorded at that point. Context text comes from the static parse and is not
compared.

Every select reference row must state the expected displayed option. All
version 1 select rows already did, so no score changes.

## Recorded execution

The [1 December 2026 report](reports/apply-lever-assisted-v1.json) used a
visible Chrome 158.0.8127.37 with Python Playwright 1.65.2 on macOS, under
version 1.2.

| Case | Result |
| --- | --- |
| `LEVER-ASSISTED-SYN-001` | 13/13 questions, 11/11 non-blank; 0 page requests |
| `LEVER-ASSISTED-SYN-REFUSE-001` | Refused with exactly the two expected reasons, before any browser |
| `LEVER-ASSISTED-REAL-001` | 20/20 questions, 14/14 non-blank; 23 page requests, all blocked by the content security policy, 0 finished |

Both positive cases ended `assisted_ready` with checklist `captcha`, zero
submission attempts, unchanged untouched controls, zero navigations and page
errors, and Auto refused for `captcha`. The first run, before version 1.1, did
not meet the version 1 request criterion, as described above. Observed values
and screenshots stay private.

## Reporting and limits

The public report records protocol and dataset hashes, source hashes, browser
and Playwright versions, per-case outcomes and failures. Private records keep
the real copy's observed values and screenshots. Version 1 changes require a
new protocol version that retains earlier outcomes.

These measurements cover one real Lever form and original fixtures. They do not
establish compatibility with other Lever accounts, Greenhouse or Ashby forms,
provider JavaScript validation, live hosted pages or real submission. Answers
are scripted, so the run measures handler accuracy rather than answer quality.
References are machine-proposed and not human-reviewed.
