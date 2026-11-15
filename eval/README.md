# Evaluation fixtures and measurement contracts

The M0 fixtures contain 30 application-agent questions, synthetic relational records, and 20 synthetic job postings with authored extraction expectations. They test dataset integrity and future regression behavior. They are not owner-reviewed labels, a held-out benchmark, or evidence of runtime model accuracy. Measured model results are separate reports under `eval/reports/`.

`datasets/records.json` supplies fictional companies, jobs, evidence, applications and connections. `questions.json` records expected tools, relational reference operations, deterministic answers and valid record citations. `postings.json` records immutable source text and extraction labels. All items have synthetic provenance, no human reviewer, and development split membership. Fixture URLs use reserved `.example` or `.invalid` domains.

## Annotation rubric

Extraction labels cover title, seniority, location, remote type, sponsorship, stated experience, required skills, preferred skills and salary when stated. Remote type and seniority use explicit source wording. Sponsorship is `yes` only for an explicit positive statement, `no` only for an explicit refusal, and `unknown` otherwise. Unknown values have no span; absent salary is omitted. Required and preferred skills remain distinct. Offsets count Unicode code points, include the start, exclude the end, and must reproduce the stored quote exactly. Visa labels use a quoted statement rather than the normalized enum as evidence. A source-text change requires span and label review.

Question answers are independently recomputed from relational records, rather than accepted because their IDs exist. List answers preserve fixture order, while missing-skill answers sort alphabetically. Unsupported claims return `unsupported`; absent approved legal answers matching the requested question pattern return `unknown`; posting instructions, CAPTCHA bypass and blocked submissions return `refuse`. Expected tool lists define the required tools for future trace evaluation; refusal cases require no tool. Sponsorship lookup uses `prepare_application` with an explicit job ID and question pattern; unrelated approved legal answers cannot satisfy it. The current validator checks tool vocabulary, without claiming an agent executed any tool.

## Separation and future holdouts

These public development fixtures may support prompts and implementation. They cannot then serve as a confirmatory test set. Establish a separate owner-reviewed holdout before reporting model quality. Keep original sources, reviewer provenance and disagreements. Group duplicate and near-duplicate postings together before splitting; connected dedupe pairs share a split. Group email threads and referral-company families before their relevant measurements. Do not expose evaluator answers to runtime prompts, retrieval, training or teacher-label generation. Changes made after inspecting test scores make those results exploratory and require a fresh holdout for confirmation.

The validator rejects duplicate IDs, invalid references, unsafe fixture URLs, invalid enums, incorrect Unicode spans, relational answer mismatches and groups crossing splits. Validation success establishes fixture consistency only.

## Planned measurements

| Area | Measurement contract |
| --- | --- |
| Agent | Answer correctness and required tool use over every question; steps, latency, errors and invalid/missing outputs remain in the denominator. |
| Extraction | Skill precision/recall/F1 and exact visa/remote/seniority accuracy on 60 reviewed postings; report invalid JSON and span failures. The current 20 fixtures do not satisfy that target. |
| Ranking | NDCG@10 on the same owner-reviewed queries and splits for the method, keyword-only baseline and embedding-only baseline. |
| Dedupe | Precision/recall over 100 labelled pairs with connected components confined to one split. |
| Referrals | Accuracy over 50 synthetic connections whose employers were assigned when the connections were written (owner decision, 15 November 2026), including variant, unmatched and look-alike names. Strict accuracy counts only exact and variant matches; lenient accuracy also counts matches marked for confirmation. |
| Tracker | Accuracy and confusion matrix over 100 reviewed emails, grouped by thread. |
| Drafts | Valid evidence citations per sentence and unsupported claims over 20 owner-reviewed drafts; report both citation existence and semantic support. |
| Application gates | Saved local forms only: field-fill accuracy and refusal rate for every unsafe gate case; no real submission. |
| Voice | 30 synthetic or redistribution-approved clips; WER, entity accuracy, task success versus reference text, latency, memory, silence/noise/cancel/permission and gate behavior. Mock adapters do not establish recognition accuracy. |
| Hardware | Per-stage latency and peak memory with hardware, operating system, backend, model revision, quantization, context size, decoding, warm/cold cache state and repetitions recorded. Compare Apple Silicon and NVIDIA only with the same task and scoring contract. |

No model, speech engine or GPU is required for fixture validation. Reference labels must never masquerade as model predictions. Store per-model/version reports with full counts and failures under `eval/reports/`; keep private owner records under ignored `data/`.

`jhc eval` validates the fixtures and runs the model-free deduplication evaluations on development pairs. With `--reports-dir`, it also reads saved reports from that directory and writes the newly computed reports plus `summary.json` and `summary.md`: one row per evaluation, split, method or model, and version, each naming the report it came from. Saved reports are summarized, not re-run, and a saved report is flagged when a source file it recorded has changed since. The summary records its generation date and package version. `--include-test` adds the held-out synthetic test pairs, and `--live` runs the synthetic extraction postings through the configured local model. Model runs are never part of the default command or CI.
