# Local browser interface

The browser workspace shows saved jobs, evidence, application history, prepared drafts, a daily digest, and the local assistant. It supports Manual preparation: review sources and draft statements, then apply yourself. The interface has no submission, mode-change, legal-approval, or source-fetch control.

Run the local server with `jhc serve` and open the loopback address printed by the command. Keep the server on the same computer as the browser. The workspace reads the configured local database; importing sources, evidence, and mail remains available through the CLI. No cloud service, font, script, or browser speech-recognition service is required by the interface.

Each server instance creates a random session capability, included in the initial HTML and sent in an API header. API requests require that capability. Non-loopback Host headers and mismatched Origin headers are rejected. Responses disable caching, framing, and third-party resources. The capability guards against cross-site browser requests; it is not an account system or protection against other software already running as the same local user. The service is not designed for remote hosting.

When a browser labels its requests with Sec-Fetch headers, the page that carries the capability must be loaded by navigation, and API requests must come from that page. This keeps other browser extensions from fetching the capability, but an extension allowed to read every site can still read an open workspace tab.

The [Chrome extension](extension.md) uses separate routes under `/api/extension/` with its own paired token. The session capability does not open those routes, and the extension token opens no other route.

The Jobs view ranks saved roles by fit and can narrow them by a search over titles, employers and skills, and by filters: only roles that pass your settings, one employer, a work type (remote, hybrid or on-site) and a minimum fit. Filtering runs on the server, so it covers every saved role, not only the first page. Evidence appears by a readable label naming its source, such as "CV · Skills" or "GitHub · a repository name"; selecting a label shows the statements behind it, and the evidence ID stays available as secondary detail.

Imported job descriptions, evidence, citations, and assistant answers render as text. Original source links accept HTTP and HTTPS only, open through an explicit click, and send no referrer. Draft review shows sentence support status and citation snapshots. Read both the statement and its source before copying an answer into an application.

Answers preserve complete evidence text and its context. A changed source or approval during generation rejects the answer. Listen checks the saved source fingerprint again before and after synthesis. Historical drafts retain their original snapshots; changed sources display a warning and require preparing a new draft. The source check is conservative: any change to a tool-visible source table can require asking again, even if it concerns another record.

## Optional voice

Voice requires explicitly configured local speech engines. Configuration status does not establish that an engine is installed or working. Text input remains available when an engine is missing, microphone permission is denied, or speech processing fails.

1. Open Assistant and select **Record** to request microphone access.
2. Speak, then select **Stop recording**, or wait for the visible duration limit.
3. Review and edit the transcript in the question field.
4. Select **Send question** to send that text to the same assistant used for typed questions.
5. Select **Listen** beside an answered request to hear its checked text, when local synthesis is configured.

Recording is bounded to at most 60 seconds. The browser captures audio only, converts it to mono 16 kHz PCM WAV, and sends it to the local server after recording stops. Transcription never sends a question automatically. The microphone is disabled during speech preparation and playback. **Cancel voice** stops capture or playback, aborts the pending voice request, and clears the question field. Recording buffers and playback URLs are released after use; the interface does not write audio to browser storage. The server signals cancellation to the local speech adapter when the browser disconnects.

Speech uses an existing answer's run ID. The browser cannot send arbitrary text for synthesis. Voice cannot approve legal answers, confirm an application mode, or submit an application. Browser permission and speech-engine setup still require local validation; offline synthetic service tests alone do not measure recognition quality or actual microphone behavior.
