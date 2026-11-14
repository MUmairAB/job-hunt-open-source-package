# Job sources

Checked **13 November 2026** against the official references below. This is a documentation review, not a live adapter test. No source adapters are implemented by this document. Public API documentation establishes an interface; it does not grant blanket rights to republish employer content, retain it indefinitely, or use it for training. Synthetic fixtures remain the default for tests and demos.

## Company job boards

| Source | Documented read interface | Authentication and limits | Use and attribution boundaries |
| --- | --- | --- | --- |
| Greenhouse | `GET https://boards-api.greenhouse.io/v1/boards/{board_token}/jobs?content=true` returns JSON with published jobs and content. | GET requests require no authentication. No numeric GET quota was verified; Greenhouse warns that requests can be rate-limited for security and traffic. Application submission is a separate authenticated endpoint. | Documentation describes building a company's careers pages. No general third-party redistribution licence or mandatory attribution wording was verified. Preserve employer identity and the original posting link; review employer terms before publishing content. |
| Lever | `GET https://api.lever.co/v0/postings/{site}?mode=json`; EU boards use `api.eu.lever.co`. Supports `skip` and `limit`. | Public reads use no key in the documented interface. No numeric GET quota was verified. The documented two-per-second limit concerns application POSTs, not job retrieval. | Official documentation explicitly says published postings are public and may be scraped by third parties. This does not establish a content licence. Preserve `hostedUrl`, employer identity and notices. No mandatory attribution format was verified. |
| Ashby | `GET https://api.ashbyhq.com/posting-api/job-board/{name}`; optional `includeCompensation=true`. JSON contains descriptions, locations and posting/application links. | The public example requires no key. No numeric public posting API quota was verified; do not transfer authenticated API limits to this endpoint. | Documentation describes an organization's own careers page. Respect `isListed=false`: these entries should only be available by direct link and must not enter discovery results. No blanket redistribution licence or attribution format was verified. |

References: [Greenhouse Job Board API](https://docs.greenhouse.io/job-board), [Greenhouse API-key and rate-limit note](https://support.greenhouse.io/hc/en-us/articles/13446638483355-Create-a-job-board-API-key-for-an-integration), [Lever's official Postings API repository](https://github.com/lever/postings-api), and [Ashby Job Postings API](https://developers.ashbyhq.com/docs/public-job-posting-api). These read interfaces do not authorize application submissions.

## Job Bank: automated access deferred

Official search results expose an RSS Job Feed label, and Canada.ca describes RSS job alerts. A working feed URL, current XML schema, authentication requirements, rate budget and feed-specific reuse licence were **not verified**. The [Job Bank jobseeker terms](https://www.jobbank.gc.ca/termsofuse-seeker.xhtml?wbdisable=true) prohibit automated access, including scripts, automated queries and AI. An explicit permitted-feed exception must be established before implementation. Do not infer that the Open Government Licence covers third-party employer postings.

Keep this source disabled for network fetching. Accept manually pasted posting text with its original URL. Do not replace the uncertain RSS feed with search-page scraping or logged-in access. References: [official search page with RSS label](https://www.jobbank.gc.ca/jobsearch/jobsearch?fsrc=16) and [Canada.ca job-search guidance mentioning RSS alerts](https://www.canada.ca/en/services/benefits/ei/suitable-employment.html). The search page could not be retrieved directly during this review; its indexed RSS label is not endpoint validation.

## Adzuna: credentials and account limits required

The [overview](https://developer.adzuna.com/overview) and [search documentation](https://developer.adzuna.com/docs/search) describe `GET https://api.adzuna.com/v1/api/jobs/{country}/search/{page}` with `app_id` and `app_key`. Canada uses the country-specific API. Descriptions are snippets; preserve their provenance and returned redirect links.

The [current API terms](https://developer.adzuna.com/docs/terms_of_service) allow personal job search. Free access is for evaluation; limits are shown in the account and may change. A fixed 250/day allowance is not established by the current terms. Organizational use has a restricted 14-day trial; subsequent use and revenue/lead-generating products require a licence. Displayed adverts require a linked Adzuna label at least 116 × 23 pixels; salary estimates have separate Jobsworth attribution requirements. Published research must acknowledge Adzuna. Termination requires removing acquired data from website pages. The terms require queries through Adzuna and prohibit contacting third-party content providers. Automated resolution to an employer's full text needs clarification before use. The API terms also incorporate [general terms](https://www.adzuna.co.uk/terms-and-conditions.html).

No usable credentials or account quota were verified in this review. Keep the adapter disabled until local credentials and account limits are configured; keep paste-text fallback available. Do not log credential-bearing query strings.

## Jooble: country key and terms review required

The [Canadian API portal](https://ca.jooble.org/api/about) offers registration for a country-specific key. The [official connection guide](https://help.jooble.org/en/support/solutions/articles/60000922689-how-to-connect-to-the-jooble-rest-api) requires matching regional keys and endpoints. The [REST documentation](https://help.jooble.org/en/support/solutions/articles/60001448238-rest-api-documentation), updated 11 November 2026, specifies JSON search requests using `POST https://{regional-host}/api/{key}` with keywords and location. Results contain IDs, snippets, source names and links. It states a free limit of **100 requests/day per country key**, resetting at midnight UTC, with HTTP 429 for exhausted limits. Do not rely on older lifetime-limit descriptions.

This is a read-only search POST, distinct from Jooble's employer/ATS APIs. The portal describes displaying search results on a website; the connection guide requires compliance with API Terms of Use. Full API-specific storage, redistribution and attribution conditions were not verified. Preserve source names and returned links, and resolve those conditions before activation. No usable Canadian key was verified. Keep fetching disabled until a key and its terms are available; retain pasted text. Redact the entire credential-bearing request path from logs and errors.

## Aggregator resolution

Resolution maps an aggregator result to the employer's own ATS posting. No aggregator source is active, so the resolution rate is not measurable: in the [14 November 2026 collection](../eval/reports/source-coverage.json), all 3,574 stored postings came directly from employer ATS boards (2,336 Greenhouse, 1,040 Ashby and 198 Lever) and none needed resolution. Report a rate only after an aggregator is activated under resolved terms, using resolved results divided by all aggregator results, with unresolved and refused results kept in the denominator.

## Proposed adapter boundary

Adapters should return a common typed `RawPosting` with source, stable source ID, original posting URL, fetch time in UTC, raw JSON-compatible payload and content hash. Board/company identity and snippet-versus-full-text status must remain traceable. Missing fields remain unknown rather than inferred. A separate fetch result should distinguish successful empty results from disabled sources, missing credentials, permission failures, exhausted budgets and transient failures.

Transport policy should enforce per-host budgets, response caching where permitted, bounded timeouts and response sizes, capped retries with backoff, and `Retry-After`. Unpublished/unlisted records must not become discovery results. A failed or incomplete fetch must not imply that all previously seen jobs closed. Only complete board reads count toward the configured missed-fetch threshold for closing a job. Application submissions remain outside this read contract.

Pasted text requires no network access. Pasted URLs need a separate safe fetch policy: only supported HTTP(S) destinations, no embedded credentials, no private/loopback/link-local addresses, DNS validation, and validation before every redirect. Block LinkedIn and Indeed hostnames and their subdomains throughout the redirect chain; require pasted text for those links. Treat every imported payload as untrusted data. Keep real payloads and keys local; fixtures must be synthetic or explicitly approved for redistribution.
