# Security policy

Job-Hunt Copilot runs on the user's own computer and handles private material:
CVs, mailbox exports, connection lists and written answers to application
questions. Security problems are taken seriously even though there is no hosted
service.

## Supported versions

Fixes go into the latest release on PyPI and the `main` branch. Older releases
are not patched.

## Reporting a vulnerability

Report it privately through the repository's **Security** tab, using **Report a
vulnerability**. Only the maintainers can read these reports. Please do not
open a public issue, pull request or discussion about it until a fix is
released.

Include what you found, how to reproduce it with the demo workspace or other
synthetic data, and what an attacker could do with it. Do not send real
personal data, credentials or databases.

The maintainers aim to acknowledge a report within a week. Once the problem is
confirmed, a fix and a release follow as soon as practical, and the reporter is
credited with the fix unless they ask otherwise.

## What is in scope

Reports are most useful in these areas:

- the local web server's boundaries: loopback-only binding, the per-run session
  capability, Host, Origin and Sec-Fetch checks;
- the Chrome extension's pairing code, origin-bound token and page capture;
- ways for a posting, email or web page to inject instructions into a model
  prompt or to get unsupported claims into a draft;
- the application gates: anything that could submit an application, answer a
  legal question without an approved answer, or touch a CAPTCHA;
- source fetching: redirects, DNS and transport limits, or any request to
  LinkedIn or Indeed;
- private data reaching logs, error messages, reports or the network.

Software already running as the same user on the same computer can read the
local database directly, so attacks that require that access are out of scope.
