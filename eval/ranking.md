# Persona ranking evaluation

This protocol measures how well the matcher ranks real job postings for the fictional candidate Avery Synthetic, against a keyword-only and an embedding-only baseline. It was fixed on 15 November 2026, before any ranking label was read. Results are added below only after each run.

## Labels

The reference labels for 150 public postings are **machine-proposed**, following [the persona brief](../demo/persona/brief.md), version 1 (sha256 prefix `3d583bc1f1a8`). The brief was written before labelling and before the matcher. The postings come from the 3,574 stored postings of 51 employers, chosen without any model score: 60% with machine-learning or AI titles and 40% with other titles, with employers taking turns. The packet ID is `persona-ranking-sha256:a4d1c405…`. Posting text belongs to the employers, so the packet and the labels stay private; only aggregate results are published.

The labels are proposed from the brief without access to matcher code, extracted fields, scores or split membership. They have no human review (`NOT_REVIEWED`). Scores measure agreement with this synthetic-persona reference, not human preferences or accuracy on a real candidate. The importer also supports human-reviewed labels and records their provenance separately; machine proposals never acquire human-review status through import.

## Split

The split was generated before any label existed. Whole employers, in sha256 order of the seed `persona-ranking-split-v1` and their group ID, go to development until it holds at least half the postings. Development has 75 postings from 25 employers (44 with AI titles); test has 75 postings from 26 employers (46 with AI titles). No employer appears in both. The private split file has sha256 prefix `615c6ffdb392`.

For a human-reviewed reference, each split requires at least 5 interested postings; otherwise the split is regenerated with seed suffixes `-2`, `-3` and so on before a method runs. The machine-proposed reference has only 7 interested postings among 150, so that minimum is impossible. Before any method selection or scoring, the machine-reference protocol was amended to require at least 1 positive in each split and preserve the original label-blind split. Positive counts and bootstrap resamples without positives must be reported. This sparse agreement benchmark is distinct from the original human-reviewed protocol, and its NDCG@10 and model selection can depend on a few judgments.

## Methods

Every method ranks the same postings of one split.

| Method | Ranking |
| --- | --- |
| Keyword-only baseline | TF-IDF cosine similarity between the profile text and each posting's title and description. The profile text is the target roles followed by every confirmed evidence item. Inverse document frequency comes from the 150 packet postings. |
| Embedding-only baseline | Cosine similarity between the embedded profile text and each embedded posting. |
| Matcher | Hard filters from [the persona's target settings](../demo/persona/target.toml), then a weighted mean of evidence-backed requirement coverage, profile similarity and title-to-target-role similarity. Postings that fail a filter rank after all others. |
| Filters only (ablation) | Postings that pass the hard filters first, each group in job ID order. |
| Keyword or embedding with filters (ablations) | The baseline order within postings that pass the filters, then within those that fail. |

The target settings were written from the brief before labels were read. Because the brief is also the labelling guide, the filters apply the same stated preferences the labeller applied. The evaluation therefore measures how well the pipeline reads those preferences, requirements and evidence from real postings. It does not measure discovery of unstated preferences.

## Development selection

Development data selects the embedding model and the component weights:

- Embedding models: `nomic-embed-text:v1.5` and `qwen3-embedding:0.6b`, both Apache-2.0 according to their upstream model cards, checked 15 November 2026.
- Weights for coverage, profile and role: each 1, 0.5 or 0, excluding all three zero, giving 26 combinations per model.
- Fixed settings: nice-to-have skills count half as much as must-haves; evidence for a curated related skill earns half credit; hard filters are always on.
- Selection: the highest development NDCG@10, then the highest average precision, then the order above (models as listed, weights from 1, 1, 1 downwards).
- The baselines use the selected embedding model.

Error analysis on development postings may change the method. Each change is committed and the development run repeated.

## Test

The frozen method goes into `eval/ranking-method.json`, written by `python -m jobcopilot.evaluation.ranking freeze` from the development report, and is committed before the test split is scored. It records the embedding model and digest, weights, fixed nice-to-have and related-skill settings, extractor version, annotation provenance, and hashes of the target settings, split, ranking code, configuration defaults and skill list. A label-blind fingerprint also pins the packet contents and stored posting, extraction, skill and evidence inputs for all packet items. Every method validates title, location, company and description against the same snapshot; one embedding-model digest applies across every batch. Changed inputs or unavailable models fail before a test attempt is consumed. A marker created immediately before scoring refuses a second attempt. Any change prompted by test results makes later test results exploratory.

## Metrics

The primary metric is NDCG@10 with binary gains (interested is 1) and a log2 discount; ties keep job ID order. Average precision and precision@10 are secondary. Uncertainty comes from 2,000 bootstrap resamples of employers. Each resample gives 95% percentile intervals and paired differences between the matcher and each baseline, with the share of resamples in which the matcher scores higher.

## Inputs and leakage controls

- The matcher and baselines read stored postings, the frozen extraction (Qwen2.5 14B, prompt `unique-quotes-v7`), the persona's evidence, the target settings and the embeddings. They never read labels, reasons or the split.
- The persona's evidence is imported from `demo/persona/`, checked against its 35-item reference list and confirmed in a temporary copy of storage. The stored database is opened read-only.
- Extraction ran on all 150 postings before labelling finished: 146 succeeded and 4 hit the 180-second limit. Failed postings fall back to keyword-scanned requirements and the board's location. Every posting stays in every ranking.
- Regenerate a run with `python -m jobcopilot.evaluation.ranking develop …` or `test …`; both refuse to overwrite an existing report.

## Results

The method was frozen in `ranking-method.json` before the test run. Development selected `nomic-embed-text:v1.5` and equal coverage/profile/role weights from the declared grid. Development has 75 postings and only **one** interested label; its NDCG@10 of 1.00 reflects selection on that single judgment. Of 2,000 development bootstrap samples, 753 contained no interested posting and were skipped.

The frozen method was scored once on 75 postings from 26 employers, including **6 interested labels**. All labels remain machine-proposed and unreviewed. These reports describe the recorded implementation fingerprint; later skill-review handling changes are flagged in the summary and have not been rescored on this used test split.

| Method | Test NDCG@10 | Average precision | Precision@10 |
| --- | --- | --- | --- |
| Frozen matcher | 0.6717 | 0.5549 | 0.40 |
| Keyword-only baseline | 0.5548 | 0.4320 | 0.30 |
| Embedding-only baseline | 0.5059 | 0.3612 | 0.30 |
| Filters only | 0.3552 | 0.2714 | 0.30 |
| Keywords with filters | 0.7247 | 0.6176 | 0.40 |
| Embeddings with filters | 0.5500 | 0.5092 | 0.30 |

The keyword-with-filters ablation scored higher than the frozen matcher. The matcher's paired 95% bootstrap intervals versus both unfiltered baselines include zero: [-0.4807, 0.5548] against keywords and [-0.2372, 0.6096] against embeddings. Ten of 2,000 test resamples had no interested posting. These sparse, single-persona results do not establish superiority, human-preference accuracy or performance on another candidate. Latency, peak memory and observed embedding device were not measured in this comparison.

The [development report](reports/ranking-persona-development.json) and [test report](reports/ranking-persona-test.json) contain input, code and model fingerprints, selection details, ablations and uncertainty estimates. The test split is now used; further tuning needs a fresh holdout for a new confirmatory claim.
