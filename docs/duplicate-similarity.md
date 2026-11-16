# Description similarity review proposals

The description scan is an optional local operation. It must be explicitly invoked; ordinary ingestion does not load an embedding model. A proposal never merges jobs or confirms a duplicate.

Configure the local Ollama backend, then select a bounded cohort:

```sh
jhc scan-duplicates --embedding-model nomic-embed-text:v1.5 --job-id 10 --job-id 22
jhc duplicates
jhc review-duplicate 10 22 --verdict distinct --reviewer-id owner
```

Use `--config` for a different local configuration file. `--job-id` can repeat; without it the scan selects all stored jobs, subject to `--max-jobs` (500 by default) and `--max-pairs` (10,000 by default). A run exceeding either budget fails rather than silently skipping jobs. The embedding model may also come from `[models] embedding_model`. The CLI prints aggregate scan counts and model provenance; it writes proposals only after the complete scan and a fresh source check.

Review verdicts are `duplicate` or `distinct`. They resolve a pending review item and record a pseudonymous reviewer and timestamp. Both job records, applications and source links remain intact; verdicts do not physically merge records. Retrying the same verdict preserves its original provenance. A contradictory second verdict is refused. Later scans retain resolved verdicts.

The initial protocol uses a fixed cosine threshold of 0.95. This threshold is **UNMEASURED**. It has not been selected or validated against the existing dedupe evaluation set. Fresh synthetic tests cover the software contract only: same-employer blocking, identity conflict vetoes, bounded jobs and pairs, numeric validation, one model revision, cache reuse and stale-source rejection. No accuracy claim follows from these tests.

A run selects all stored jobs or explicit job IDs. It refuses an oversized selection or pair set rather than returning an incomplete scan. Pair limits apply after employer blocking and before identity vetoes. Each selected job must have source provenance. Different known provider identities within the same provider, or different explicit employer requisitions, veto a proposal. Company matching follows the existing duplicate matcher. Missing identity evidence remains unknown.

Only exact descriptions are embedded, with the document prefix required by the supported model family. Descriptions are never shortened by this scan. Oversized inputs, truncated model output, invalid vectors, changing model metadata or changing source fingerprints fail the entire run. The separate local embedding cache may retain vectors from a failed run; no job, candidate or review record is written by the scan itself.

Every proposal records the ordered job IDs, both source/content fingerprints, cosine score and threshold, model name and digest, embedding context and method version. Fingerprints include current job facts and the latest linked snapshot for each source identity. Persistence must validate those fingerprints and identity vetoes again in its own transaction before writing proposals. Human review remains necessary; repeated boilerplate and descriptions of different vacancies may be highly similar.
