# macOS browser direct-IP diagnostic

Version 1 tests a browser-child launch boundary on macOS. The diagnostic
uses a fresh visible Chromium process and a synthetic blank page. Its
controlled receivers accept only loopback test traffic. The Python broker
and its test receivers remain outside the browser child's restrictions.
Hosted application seal coverage remains unmeasured.

Apple documents the installed `sandbox-exec -f profile command arguments`
interface and marks it deprecated. The local `sandbox(7)` manual describes
inheritance by child processes and the limits of restricting already-open
descriptors. Playwright 1.65.2 uses the configured executable, a fresh
Chromium profile and inherited debugging pipes for a regular local launch.
The relevant local references are `sandbox-exec(1)`, `sandbox(7)`,
`BrowserType.launch`, and the installed Playwright Chromium launch and
process launcher source.

## Prototype scope

The diagnostic owns a private temporary directory, a static Seatbelt
profile and an executable launcher. The launcher uses argument vectors
and `os.execv` through the installed sandbox tool. It passes Playwright's
arguments verbatim and preserves its debugging pipes. It starts a verified
local Python interpreter in isolated mode using a private path that has no
whitespace. The launcher passes no owner configuration, credentials or
broker socket descriptors to the browser. Browser startup retains
Playwright defaults and enables Chromium's own sandbox. A launch error
ends the diagnostic. An unsupported platform, absent tool or unavailable
browser extra also leaves the diagnostic unavailable.

The profile denies IP access. Any Unix-socket allowance must be limited to
the verified startup and automation requirements. A requirement for
additional IPC keeps that configuration unavailable until separately
reviewed and tested. System DNS, Mach, Unix relays and other operating
system services remain unmeasured.

The actor owns the browser, a new context and its page. It installs
request and WebSocket denial, disables service workers and downloads,
and prevents unapproved pages and navigation. Its opaque diagnostic proof
is bound to the identity and liveness of the owned launch. Foreign,
serialized or closed-session proofs fail. A diagnostic observation records
its precise coverage. The hosted bootstrap seal callback requires its own
independent verification.
Exit, startup error and disconnect paths revoke the diagnostic proof and
release owned browser and temporary resources.

## Acceptance cases

| Case | Expected observation |
| --- | --- |
| Local launch | The child wrapper invokes the fixed sandbox tool and local Chromium with the original argument boundaries. A new context uses the expected guards. |
| Unavailable platform or launch failure | Fail with a bounded code before issuing a proof. Clean up resources already acquired. |
| Proof lifetime | Only the live owning actor can read its launch observation. Foreign or fabricated objects and disconnected or closed launches cannot authorize it. |
| Parent and child direct IP | The unsandboxed parent connects to and receives test traffic on its live IPv4 and IPv6 TCP and UDP loopback receivers. A child using the exact launcher and profile gets permission refusals and the receivers observe zero child traffic. Unsupported address families remain unmeasured. |
| Chromium child | A visible Chromium launch through that wrapper completes a debugging-pipe round trip in a fresh profile. A separate synthetic-only canary observes kernel denial of a loopback fetch with the application request route omitted for that canary. The diagnostic's regular context retains route denial. |
| Descriptor and IPC scope | Debugging pipes survive launch. No inherited broker IP descriptors are usable. The tested local IPC allowance and all unmeasured relay channels appear in the report. |

Default CI uses fake launch and browser objects, with no browser process
or socket activity. The optional actual-browser run is a local diagnostic
performed with synthetic loopback receivers. Mark a coverage item measured
only when its independent observation succeeds. Record tool and platform
versions, profile hash and scoped outcomes without paths or private
process data. Hosted forms, real submissions and non-macOS operating
system enforcement remain unmeasured.
