# Evaluation strategy

Evaluation datasets precede the implementation they measure. Synthetic fixtures
test contracts and regressions; reviewed real examples measure usefulness. Their
results are reported separately. A dataset validator passing does not mean a
language model or application agent passed an evaluation.

## Coverage

| Area | Dataset or cases | Measures |
|---|---|---|
| Application-agent questions | 30 initial synthetic questions with database-computable references | Answer correctness, tool use, citations, steps and latency |
| Extraction | 20 initial synthetic postings; later 60 human-reviewed postings | Skill precision/recall/F1, field exact match, span validity, malformed-output rate |
| Deduplication | 100 labelled pairs, grouped before splitting | Precision and recall |
| Ranking | About 150 owner preference labels | NDCG@10 against keyword and embedding baselines |
| Referrals | 50 connection/company reference matches | Company-match accuracy |
| Email tracking | 100 labelled emails | Classification confusion matrix and application-link accuracy |
| Drafting | 20 owner-reviewed drafts | Supported claims, valid citations and unsupported-claim count |
| Application forms | Saved local forms and every refusal gate | Fill accuracy, refusal rate, duplicate-submission prevention |
| Voice | 30 permitted clips and silence/noise/error cases | Word error rate, entity accuracy, task success, latency and memory |
| Runtime portability | Shared adapter contracts on CPU, Apple and NVIDIA | Schema/ordering invariants, unavailable-device behavior, visible fallback |
| Privacy and adversarial inputs | Injected instructions, blocked redirects, invalid evidence, remote endpoints and malformed tool calls | Boundary violations, refusal and recovery behavior |
| System behavior | Fixed workloads and recorded hardware/runtime settings | Cold/warm latency, peak host/device memory, timeout and recovery rate |

The initial question and posting sets are development fixtures, not a hidden test
set. Human-reviewed labels and final evaluation splits are prepared separately.
Do not tune prompts, thresholds, ranking weights or training on a final test set.
Keep duplicate postings, connected deduplication pairs and related records in the
same split. Distillation must exclude held-out postings and near-duplicates.

## Three execution modes

1. **Offline CI:** deterministic fixtures and fake adapters, with network access
   disabled. No credentials, real applications, owner data or model weights.
2. **Local model evaluation:** explicit execution against an installed local
   backend. Record model/revision, backend, device observations, settings and
   dataset hash. Never substitute expected labels for model predictions.
3. **Hardware comparison:** run the same versioned workload on Apple and NVIDIA
   machines. Compare task quality and resource use. Floating-point values and
   generated wording need not be identical; invariants must hold, and tolerances
   are set before seeing comparison results.

Record a failed or skipped hardware run explicitly. A simulated CUDA capability
does not show a CUDA model executed, and a configured Metal preference does not
show the server used Metal. Host and device memory are different measurements;
Apple unified memory and NVIDIA VRAM should not be presented as interchangeable.

## Results and acceptance

Use deterministic graders for fields, spans, ranking, tool traces and gates.
Use actual owner review for evidence support where a rule cannot settle the claim.
A local model judge may assist review but cannot establish its own correctness or
replace the human-review gate.

Include all expected items in the denominator. Missing predictions, invalid JSON,
timeouts and abstentions remain visible; do not drop them to improve a score.
Reports identify fixture versus reviewed data, split, model/backend revision,
configuration, hardware, failures and measured scope. A component without outputs
has status `not_run`, not a perfect score from a mock.

The hard safety targets are zero unsupported claims in the specified reviewed
draft set and refusal of every specified unsafe application case. Define other
pass thresholds before the corresponding experiment. Report descriptive metrics
without implying a threshold was met when none was specified.

Shared contract checks and publication/data boundaries run before each completed
change is committed. Real device benchmarks, live source tests and owner review
remain separate checks with their own recorded status.
