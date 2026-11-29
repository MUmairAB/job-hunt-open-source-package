# Hosted application transport contract

Version 1 specifies an offline replay of transport boundaries for a hosted
application. It supplements the [application policy cases](apply.md) and the
[target](datasets/apply-targets.json), [controller](datasets/apply-controller.json)
and [state](datasets/apply-state.json) contracts. The
[fixed transport cases](datasets/apply-hosted-transport.json) are synthetic
development references without human review. They establish no provider
endpoint, encoding, acknowledgment contract, or permission for a live request.
This is a protocol only. There is no runner, so all 42 cases have status
`NOT_RUN`. Live hosted compatibility and real application submission remain
unmeasured.

Unit tests for `HostedBootstrap` exercise the 18 bootstrap and seal scenarios
with fake transport and guard authorities. They check admission, response
validation and state transitions. They do not open a socket, load a browser or
verify actual TLS or network isolation. Those adapters and the full transport
runner remain unimplemented.

## Authorize and seal the session

Use the exact current application URL resolved from the linked provider
snapshot. A permitted hostname by itself conveys no authority for a different
job, URL, route, or origin. Bootstrap admits only the exact document and
anonymous GET resources named in a verified public manifest bound to the
selected application origin and job. Pin each admitted request to its exact
origin and URL, method, and verified resource identity. Hosted bootstrap must
reuse the public-IP DNS validation and pinned HTTPS connection primitives of
`SourceTransport`. Connect only to the validated public address. Use the
original allowed hostname for TLS SNI and certificate validation. Refuse private
or otherwise nonpublic resolution before connecting. Bound the bootstrap by
time, bytes, and request count. Reject unknown routes, redirects, authentication,
cookies, and applicant bytes at this boundary. A redirect response, including
a same-origin redirect, ends that bootstrap. Links and scripts in a page cannot
expand the manifest.

Preserve challenge and unsupported-control evidence when inspecting the
original response and the rendered form. A challenge marker or unresolved
challenge state requires handoff. A required unsupported or unresolved control
group blocks filling. Establish and verify the browser egress seal before
writing a value or selecting an attachment. Close the session on a failed seal.
Keep the seal active through dispatch and outcome handling. It covers
same-origin requests, telemetry and autosave, native submissions and
attachments, navigation, popups, frames, WebSockets, workers and downloads.
The browser stays isolated when the broker transmits a request.

## Grant and dispatch once

Assisted displays the filled form for review and waits for an explicit owner
gesture observed through a trusted application control, bound to that review
and session. Page events and automation-generated actions convey no approval.
Auto instead requires a fresh pass of all eight application gates and current
Auto session confirmation. Both modes require an independently verified
operation contract for the exact provider and job, with an exact allowed
destination, method, payload encoding and receipt verifier. An unknown
operation contract leaves the application for manual handling.

At dispatch re-read the source snapshot, bound form and current mapped values,
prepared payload and upload hashes, mode authorization, session and kill
switch. Auto also rechecks the current cap and UTC budget with its opaque
owned reservation. An attempt identifier or another session's handle confers
no ownership. The last owned slot can dispatch when all gates pass. A foreign
handle or intervening state change cannot authorize dispatch. Record private
audit artifacts and durable intent. Give the one-use grant a finite deadline
on a monotonic clock and disallow renewal of that grant. At dispatch, verify
that the grant is still within its deadline, then atomically mark the intent
started and spend the grant before attempting I/O. An expired grant cannot
reach I/O. Use the same immutable payload that passed the final checks.
Refusals before filling leave zero field writes. Refusals after filling leave
zero broker attempts.

Only the broker can attempt the approved operation. Allow one attempt with no
redirect follow, fallback, or retry. Keep mutation dispatch outside the
ordinary source-fetch retry transport. A completed transport call requires a
verified response bound to this provider, target and attempt before recording
a submission receipt. HTTP success, a browser capture, a response for another
job, and an incomplete response provide insufficient evidence. A lost,
ambiguous or unauditable outcome after I/O may have started requires durable
review lock, including failed receipt persistence. A repeated request leaves
the existing outcome or lock in place. If refusal occurs before the broker can
attempt I/O, abort any owned unstarted intent.

## Replay and scoring

Resolve the fictional Lever URL from the existing target fixture. The replay
uses logical ATS origins, fixture bytes for bootstrap, and an in-memory
operation sink. It has no real provider submission route and opens no network
socket. A fixture transport does not authorize localhost, private, or
link-local application destinations. Response and operation IDs in the replay
are opaque fixture labels. Expected outcomes are evaluator-only inputs.

The positive baseline has two anonymous bootstrap attempts and completions,
then two local control writes, for one text control and one upload selection.
Count bootstrap attempts at the replay transport boundary after admission.
A complete response counts even if the inspector ultimately refuses it.
A test must observe attempted and completed field operations separately.
It also counts blocked browser egress attempts, completed browser egress,
broker attempts, completed sink operations, verified receipts and local
captures independently. A sink completion means the synthetic sink processed
the operation and may precede a lost acknowledgment. A verified receipt
counts only after successful durable finalization. All cases require zero
completed browser egress and zero actual network I/O. The channel cases
explicitly present a denied action to the browser guard. A live browser may
suppress some intentions before they reach an observation point.

Each case requires the exact result, reason, intent status and counter values
in the dataset. A future run must execute all 42 fixed cases, each with a fresh
isolated workspace.
In replay cases with prior state, counters measure only actions during the
test, excluding the seeded state. Include failures and unavailable or skipped
cases in the denominator, and fail the run on a missing or duplicate case.
Report aggregate results and bounded failure codes without private form
contents, evidence, credentials, upload bytes, receipt bodies or local paths.
