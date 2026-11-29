# Saved application integration check

Version 1 checks the saved browser, current workspace state and isolated
application ledger together. It uses the original synthetic Greenhouse form
`FORM-GH-001` and the fictional identity, typed answers, evidence and upload
from [the application dataset](datasets/apply.json). The reference cases are
synthetic development contracts without human review. These cases supplement
the [application evaluation](apply.md) and the
[controller](datasets/apply-controller.json) and
[state reader](datasets/apply-state.json) contracts.

From a source checkout with an installed Chromium-based browser, sync the browser
extra and run:

```sh
uv sync --locked --extra browser
uv run --no-sync python scripts/check_saved_application_integration.py
```

Use `--browser-executable` to select an installed Chrome or Chromium binary.
The check uses a visible browser and a fresh temporary workspace. It validates
the imported package and migration origins, fixed dataset and HTML hashes before
opening a page. An installed copy from another location is refused. The source posting is
synthetic and its URL identifies the fixture in local policy. The browser
loads saved HTML with imported scripts removed and outbound requests blocked.
The typed local answer-bank approvals represent synthetic test conditions.
An applicant's attestation requires their own separately approved answer.

| Case ID | Expected observation |
| --- | --- |
| `assisted` | All controls match the reference, including the selected checkbox label and exact upload bytes. The visible form stays open with zero captures. |
| `auto_with_repeat` | The same form is filled exactly. The isolated ledger records one prevented local capture and a receipt bound to the upload SHA-256. A fresh browser repeating the same job and target produces zero captures and requires review. |
| `kill_before_capture` | The kill switch changes after filling and before capture. The controller refuses the attempt and the browser records zero captures. |
| `withdraw_before_fill` | The synthetic legal approval is withdrawn between preparation and the first field write. The controller refuses the attempt, leaves the form values unchanged and records zero captures. |

Every case requires zero page requests, frame navigations and page errors.
Write counts observe attempted `fill`, `select`, `check` and `upload` calls at
the saved-browser port. Withdrawal and repeat refusal require zero such calls;
the final field values are checked separately.
All source workspace tables and rows must stay unchanged in the first
three cases. The last case allows only the deliberately withdrawn legal
approval to change. Both boundary checks verify that the test change took
effect. The run cleans up all browsers and temporary files.

The command writes one JSON report to standard output. It records contract
and tool versions, source and fixture SHA-256 values and all four outcomes.
Failures remain in the results even when a browser cannot start. The exit code
is nonzero if any case fails. Reports contain case observations and fixed
failure codes without exact answers, evidence, local paths or exception text.
The check measures local integration on one synthetic form. Hosted form
compatibility, real submissions and field-fill accuracy on held-out forms
remain outside its scope.
