# Source HTTPS transport

`SourceTransport.get(url)` retrieves an unauthenticated HTTPS GET and returns a frozen `SourceResponse` containing `body` bytes, `final_url` and `status`. It does not parse postings or authorize a source's use. Source permissions and limitations are recorded in [Job sources](sources.md). Credential-based APIs and application submission are outside this transport.

The default exact host allowlist contains `boards-api.greenhouse.io`, `api.lever.co`, `api.eu.lever.co` and `api.ashbyhq.com`. An explicit policy can narrow or replace it with exact hostnames. LinkedIn and Indeed, including their subdomains, remain blocked. URLs must use HTTPS on port 443, contain no user information, fragment, raw whitespace, control characters or backslashes, and use percent encoding for non-ASCII characters. Recognized credential query parameters are refused. There is no API for custom headers, authentication, cookies, request bodies or HTTP methods. Callers must never put secrets in paths or other query parameters.

Each network attempt resolves its host once and rejects the destination if **any** returned address is unsafe. Private, loopback, link-local, unspecified, multicast, reserved and other non-global addresses are refused; IPv4-mapped IPv6 addresses are checked against their embedded IPv4 address too. The connection uses a validated numeric address directly. TLS certificate verification, SNI and the HTTP Host header use the original hostname. The connection implementation does not use environment proxy settings or perform a second hostname lookup. All redirects are handled explicitly and pass the same URL, allowlist and DNS checks before another connection.

`TransportPolicy` defaults to a 15-second DNS timeout and a separate 15-second connection/exchange deadline, a 5,000,000-byte body limit, three redirects, two retries, one second between attempts to the same host, and 100 attempted exchanges per transport instance. These are local safeguards, not published provider quotas. A body is read with a limit of one byte beyond the configured maximum to detect overflow. Compressed responses are refused. TLS failures and boundary violations fail immediately; transient I/O failures and HTTP 429/500/502/503/504 have capped retries. `Retry-After` supports integer seconds and HTTP dates. A delay above the local wait budget causes failure instead of an early retry. The per-host cooldown remains in force across later calls on the same transport, including when the last retry fails. Per-host spacing, redirects and retries share the instance's request budget.

Caching is disabled by default. When explicitly configured for a source that permits it, a bounded in-memory cache stores successful responses by validated request URL until their TTL expires. Cache hits do not consume network requests. Responses containing `Cache-Control: no-cache`, `no-store`, `private`, or `Set-Cookie` are not cached. Duplicate Cache-Control headers are rejected conservatively. A provider max-age can shorten the local TTL; Age and Date reduce its remaining freshness. Expires without max-age disables caching rather than guessing freshness. There is no persistent cache, cookie jar, authorization header or credential configuration. Transport errors use fixed messages and omit request paths, query strings and response payloads.

The transport is intended for sequential use. Create one instance for a bounded collection run; reusing it preserves budgets and host spacing. Its resolver, connection factory, monotonic clock, sleeper and wall clock are injectable for offline tests. The resolver contract is `(hostname, timeout_seconds) -> sequence of numeric IP strings`; the connection factory receives `(original_hostname, validated_numeric_ip, timeout_seconds)`. Injected components are trusted program code and must preserve these boundaries. The production resolver uses a bounded wait around a daemon DNS worker because the platform `getaddrinfo` interface lacks a timeout. A timed-out DNS operation may finish later, but cannot initiate a connection.

Offline tests cover refusals, mixed DNS answers, redirects, retries, budgets, caching and the real connection's numeric-address/TLS-hostname contract using fake sockets. They do not establish successful live integration, real certificate interoperability, provider availability or posting coverage.

The implementation follows Python's [HTTP client interface](https://docs.python.org/3.12/library/http.client.html), [verified TLS context and `server_hostname` behavior](https://docs.python.org/3.12/library/ssl.html), and [IP-address classification](https://docs.python.org/3.12/library/ipaddress.html). Documentation checked 13 November 2026.

## Read integration check

On 13 November 2026, the CLI fetched, parsed and stored 9 Wave HQ postings through Lever, 122 Cohere postings through Ashby and 219 Affirm postings through Greenhouse. The 350 jobs span three companies and include all board roles and locations. This checks one real board per adapter; it does not establish target-market eligibility, extraction quality or the milestone's 50-company coverage. Only aggregate counts and implementation hashes appear in the [result record](../eval/reports/source-smoke.json); source text remains local.

Repeat a read-only check explicitly, after verifying a board's access conditions:

```sh
uv run python scripts/check_sources.py --live --source lever --board your-board-token --company "Example Company"
```

Without `--live`, the script exits before constructing a transport. It prints counts without storing or displaying posting content. The ordinary CI suite does not run live checks.
