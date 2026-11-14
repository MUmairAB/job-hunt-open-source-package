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
