# Synthetic dedupe evaluation

`datasets/dedupe.json` version 1.0 contains 100 labelled pairs: 50 duplicates and 50 distinct vacancies. All 200 source snapshots are synthetic. Human review is `NOT_REVIEWED`; no reviewer is assigned. The dataset file contains no method outputs; measured results are separate reports.

A duplicate denotes the same vacancy, including tracking URL changes, title abbreviations, employer punctuation, location aliases and an aggregator copy. Separate employers, explicit location-specific vacancies, roles and requisitions remain distinct. A reused URL with conflicting employer, role and requisition is distinct. Shared descriptions alone do not establish identity. These explicit synthetic cases do not establish behavior for ambiguous real postings; unresolved real identities need review rather than invented labels.

The ten employer groups keep connected and near-duplicate records together. Groups DG-001–DG-006 are development (60 pairs); DG-007–DG-010 are test (40 pairs). Both splits are balanced. Groups, shared record IDs, canonical fixture URLs, exact descriptions and company-scoped requisitions cannot cross splits. Use development records for threshold decisions. Test references are evaluator-only and must not enter runtime method inputs. Once test outcomes influence tuning, report subsequent results as exploratory and create a new holdout for confirmatory claims.

`load_dedupe_dataset()` checks counts, provenance, IDs, source references, pair uniqueness, reserved HTTPS URLs and split boundaries. A method receives the referenced `DedupeRecord` snapshots and emits one exact boolean per pair ID. Labels, rationale and scenario are evaluator-only. `evaluate_dedupe()` accepts an optional split and rejects unknown or out-of-split IDs. Missing predictions and non-boolean values are counted separately as errors; integers, strings and null are invalid. Total equals TP + FP + TN + FN + missing + invalid.

Precision is TP / (TP + FP + errors), recall is TP / (TP + FN + errors), and F1 is their harmonic mean. Zero denominators produce zero. This conservative error-inclusive policy prevents failed items from disappearing; with complete valid predictions the metrics reduce to ordinary binary precision and recall. Report the confusion counts and errors alongside the metrics. Oracle-label scoring verifies the evaluator only and is not evidence of dedupe quality.

## Measured methods

`exact-canonical-url-v1` merges only matching canonical URLs. On the 60 development pairs it found 12 of 30 duplicates with no false merges ([report](reports/dedupe-development.json)).

`identity-matching-v2` (`jobcopilot.ingest.matching`) confirms a duplicate from a matching canonical URL, or from a matching employer requisition ID when the employer names are identical, provided the employer, provider identity and requisition do not conflict. A requisition match between employer-name variants without a matching URL is only a review candidate, because affiliated entities may reuse short requisition IDs. Matching title and location, or high description similarity, only proposes a review candidate. Employer names compare without punctuation, Latin accents or trailing legal-form words such as Inc. or Ltd. That rule was added after development error analysis showed six missed `Inc.` variants. The primary policy counts only confirmed duplicates; a secondary policy also counts review candidates. An ablation repeats both without requisition IDs.

On development pairs, the primary policy confirmed 30 of 30 duplicates with no false merges. Without requisition IDs it confirmed 18 of 30; counting review candidates then reached 30 of 30 with 6 false candidates ([report](reports/dedupe-matching-development.json)). These results are tuned on development data. Every synthetic record has a requisition ID, which real postings often lack, and no embeddings were used.

The frozen method then ran once on the 40 test pairs. The primary policy confirmed 20 of 20 duplicates with no false merges; without requisition IDs it confirmed 12 of 20, and counting review candidates reached 20 of 20 with 4 false candidates ([report](reports/dedupe-matching-test.json)). Test pairs follow the same synthetic scenario templates as development pairs, so this held-out result shows consistency with those templates rather than real-world duplicate quality. Labels remain unreviewed by a human.

Version 1 confirmed every requisition match across employer-name variants. A code review after the first test run identified possible false merges. Version 2 narrows that rule; the review, not test scores, prompted the change. Both splits were rerun, and the reported counts did not change.

Regenerate a report with `python -m jobcopilot.evaluation.matching_runner --split development`. Run the test split only with a frozen method, and treat any later change prompted by test results as exploratory.

## Runtime ingestion route

`ingestion-identity-v1` applies `identity-matching-v2` inside `ingest_postings`, the code that stores fetched and pasted postings. A posting joins an existing job when its provider identity is already stored, when it shares the job's canonical URL, or when exactly one of the same employer's jobs is a confirmed identity match. A shared canonical URL with a conflicting employer, provider identity or requisition refuses the batch, because each canonical URL can belong to only one job. Title-and-location matches and ambiguous confirmed matches create a separate job and a `duplicate_candidates` row for review; they are never merged automatically. `jhc duplicates` lists the queue read-only. No description similarity or embedding stage is implemented.

Only Greenhouse supplies employer requisition codes, and two postings from the same source with different provider IDs are always kept apart. Between current sources, a requisition code therefore cannot confirm a duplicate on its own. The rule is not safe to enable as written: in the stored Greenhouse payloads, 255 codes are each shared by two to five postings on the same board, usually the same title in different locations and sometimes different titles ([sources](../docs/sources.md)). With a second requisition-bearing source, the rule would merge such location-specific or different vacancies, which this dataset labels distinct. No synthetic scenario covers one code shared by different vacancies, so the standalone matcher's perfect scores rest on that premise. Before a second requisition source is enabled, a requisition-only match must become a review candidate unless the title and location also match, and a new dataset version should add that scenario.

The replay protocol was committed before any measurement. Each pair is stored in a fresh in-memory database: the left record as a Greenhouse posting carrying its requisition, then the right record as a Lever posting, which has no requisition field. A pair counts as a confirmed duplicate when both postings join one job and as a candidate when the review queue links them. A refused batch is an invalid prediction and stays in the denominator.

| Split | Policy | TP | FP | FN | TN | Refused | Precision | Recall | F1 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Development (60) | Confirmed only | 18 | 0 | 12 | 24 | 6 | 0.75 | 0.50 | 0.60 |
| Development (60) | Confirmed or candidate | 30 | 6 | 0 | 18 | 6 | 0.71 | 0.83 | 0.77 |
| Test (40) | Confirmed only | 12 | 0 | 8 | 16 | 4 | 0.75 | 0.50 | 0.60 |
| Test (40) | Confirmed or candidate | 20 | 4 | 0 | 12 | 4 | 0.71 | 0.83 | 0.77 |

Precision and recall include refused batches as errors. Same-URL pairs with legal-form, title or location variations are confirmed. Cross-source copies on another URL become review candidates. So do tracking-URL copies, because canonicalization keeps the `ref` parameter, which some career sites use as a job identifier. Pairs with different requisitions also become candidates, because the Lever side carries no requisition to veto them. Reused URLs with a conflicting employer are refused. No pair was merged in error. The test pairs had already been used for the standalone matcher above; this route was committed before its first test run and was not changed afterwards. The runtime scores are lower than the standalone ones because current sources supply requisitions on one side only ([development](reports/dedupe-ingestion-development.json), [test](reports/dedupe-ingestion-test.json)).

Replaying the 3,574 postings stored on 14 November 2026 (UTC) through this route, offline, produced 3,574 jobs from 51 employers with no merges, no review candidates and no refusals in 5.2 seconds on an Apple M3 Pro. Each employer's postings came from a single board, so this shows that the route made no unexpected merges on current data; it does not measure accuracy. Resolving a queued candidate into a merge is not implemented.

Regenerate a runtime report with `python -m jobcopilot.evaluation.ingestion_dedupe --split development`.

