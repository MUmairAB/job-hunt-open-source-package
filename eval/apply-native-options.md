# Native application option regression protocol

Version 1 fixes one original synthetic HTML form, a simulated Greenhouse
question response and a synthetic answer bank with expected selections. The
[reference file](../tests/fixtures/apply-native-options/reference.json) records
the input hashes and logical URL. This development fixture supplements the
[application form evaluation](apply.md). Its three controls have their own
regression checks. The original evaluation denominators and results remain
historical measurements. The references have no human review.

Greenhouse documents a question response that pairs a display label with a
numeric value. It describes native select or radio controls for a single choice
and checkboxes for multiple choices. This fixture exercises those documented
representations using newly written HTML and synthetic values. Lever's custom
application question schema uses option text for multiple-choice fields. The
requisition field schema documents option identifiers for a different use case.
No fixture relies on a Lever or Ashby hosted-form option contract. Sources
checked 27 November 2026. [Greenhouse Job Board questions](https://docs.greenhouse.io/job-board.html#questions-location-questions-compliance),
[Lever application questions](https://hire.lever.co/developer/documentation#retrieve-posting-application-questions).

The trusted source input is the simulated provider question response for the
exact saved form. Its mappings can be compared with the DOM after checking the
form URL and saved bytes. The browser's control order differs from the source
response order. Each complete label-to-token mapping must agree independently
of order. A hostname, HTML attribute or token shape alone cannot establish the
mapping. A pair such as `0` and `1` requires exact source evidence like any other
numeric pair. The test reference selections are read by the test assertions.

The approved answer is the displayed label. The application checks the exact
question and approval in the answer bank before writes. Tests observe both the
selected display label and raw browser value. The mapping fingerprint covers
all options and detects changes to an unselected option as well as the selected
one. Repeat inspection before filling and before any prevented local capture.
The fixture runs without application endpoints, imported scripts or real
applicant data. No capture transmits an application.

The refusal checks use synthetic variants of the fixture. Cover these cases.

- Missing source evidence, wrong URL or source bytes, and a different mapping
  from the documented question response.
- Duplicate labels, duplicate tokens, non-displayable labels, disabled
  choices and unproved numeric or UUID-shaped values.
- Explicit `Yes` and `No` tokens inverted relative to their display labels.
- A blank-valued legal disclosure and a withdrawn or nonmatching bank entry.
- A mapping edit during preflight or after fill and a selected display label
  that disagrees with the approved label even though the raw token agrees.

An initial refusal requires zero field writes and captures. A post-fill refusal
requires zero captures. Record each failed or unexecuted case. These checks
measure a local form contract. They do not establish production compatibility
with a hosted form, its account settings, custom controls or CAPTCHA.
