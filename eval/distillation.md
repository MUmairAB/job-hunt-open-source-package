# Extraction distillation

Version 1 asks whether LoRA fine-tuning a small local model on teacher labels
improves posting extraction, and what it costs to run on the Mac. It was fixed on
1 December 2026, before any teacher output, training run or student score
existed.

## Evaluation items

The comparison uses the 60 owner-labelled postings from the
[extraction evaluation](../docs/local-models.md): 24 development and 36 test
items in a company-grouped split approved on 14 November 2026. Owner labels stay
on the Mac. Only the public posting text may leave it, for teacher inference.

The test split was scored once before, for the frozen Qwen2.5 14B method (skill
F1 0.383). This protocol fixes a new method before any of its test outputs
exist. Its test scores are confirmatory for this method only.

## Training pool

The pool comes from 3,574 collected public postings by 51 employers. The
[pool builder](../src/jobcopilot/evaluation/distillation.py) reads only text,
company and split from the owner packet, never its labels. It removes, in this
order:

| Rule | Removed |
| --- | ---: |
| An evaluation posting | 60 |
| Any posting by a test-split company, compared by company match key | 1,838 |
| A description under 200 or over 100,000 characters | 1 |
| The same normalized text as an evaluation posting | 1 |
| The same company and normalized title as an evaluation posting | 2 |
| Five-word-shingle Jaccard similarity of at least 0.5 with an evaluation posting | 27 |

The 1,645 remaining postings come from 31 employers. A hash of each job ID puts
82 in a validation subset for training loss and 1,563 in training. The plan
proposed about 2,000 postings; excluding every test company leaves fewer.
Development companies stay in the pool apart from their evaluation items and
near-duplicates. Development scores are therefore in-company and serve only as
checks. Test companies share no posting with training.

## Models

| Role | Model | Runtime |
| --- | --- | --- |
| Teacher | Qwen3-235B-A22B-Instruct-2507-FP8, Apache-2.0 | vLLM 0.25.0, one node with four H100 80 GB GPUs, tensor parallel 4 |
| Student | Qwen3-4B-Instruct-2507, Apache-2.0 | Training on one H100; inference through local Ollama 0.40.16 |
| Base | `qwen3:4b-instruct-2507-q4_K_M`, the installed Ollama tag | Local Ollama 0.40.16 |

Before any teacher output existed, the runtime changed from vLLM 0.32.0 to
0.25.0 because the cluster's package index lacks a 0.32.0 dependency. Engine
start-up then failed with illegal memory accesses in GPU communication kernels,
so the teacher runs with NCCL all-reduce and without the FlashInfer kernel that
fuses all-reduce with RMSNorm. These serving settings were also fixed before
any teacher output existed. Model
revisions are pinned: teacher `e156cb4efae43fbee1a1ab073f946a1377e6b969`,
student `cdbee75f17c01a7cc42f958dc650907174af0554`. The base tag digest is
recorded when first used. If the
teacher cannot be served, Qwen3-32B in non-thinking mode replaces it under the
same settings. That decision is made before any teacher output is scored.

## Teacher labels

Each prompt is the exact local extraction prompt, version `unique-quotes-v7`.
A test checks that it equals the text that local extraction sends. The teacher
uses chat formatting, temperature 0, constrained decoding with the generation
schema, at most 2,048 output tokens and a 16,384-token context. The constraint
allows no whitespace outside JSON strings, so output cannot loop on whitespace.
The first run that loaded the engine reached its time limit with no output
saved. Outputs are therefore written in chunks of 256 prompts, and a stopped job
resumes after the last saved chunk. These settings were fixed before any
teacher output existed.

Every teacher output passes the same local validation as live extraction:
quotes resolve uniquely to spans and the result matches the schema. Invalid
outputs are excluded from training and counted. The training target is the
validated extraction in the generation-schema form, with each value and its
quote.

The teacher also processes the 60 evaluation postings, by text only, for the
teacher row. Those outputs are stored apart. Before training, a check confirms
that no training example shares a job ID or text hash with an evaluation item.

## Student training

TRL supervised fine-tuning with a PEFT LoRA adapter on
`Qwen/Qwen3-4B-Instruct-2507`, with these fixed settings:

- the model's chat template with the prompt as the user message and the target
  as the assistant message; loss on assistant tokens only
- rank 16, alpha 32, dropout 0.05, on all linear projections
- learning rate 1e-4 with cosine decay and 3% warmup, two epochs, effective
  batch 16, bf16, seed 20261201
- examples longer than 12,288 tokens are excluded and counted

A checkpoint is saved after each epoch. The checkpoint with the lower loss on
the 82-posting validation subset is selected. Owner data plays no part in that
choice, and no hyperparameter is tuned on it.

The selected adapter is merged into the base weights (in float32, saved in
bf16). The merged model is converted to GGUF and quantized to Q4_K_M with
llama.cpp at commit `171527522610996f5f0acf12334e185156ca8f44`, then imported
into Ollama with the base tag's chat template and parameters. The unmodified
base weights pass through the same conversion and quantization. The two
students therefore differ only in the merged LoRA weights.

### Amendment, 5 December 2026

Version 1 applied the adapter to the installed base tag with an Ollama
`ADAPTER` line, so that both rows would share identical quantized weights. The
pinned Ollama 0.40.16 refuses this with "LoRA adapters are no longer
supported". A throwaway adapter from a pipeline check showed this before
training finished and before any fine-tuned output existed. The merged
deployment above replaces it. A base row converted the same way joins the
evaluation, and the installed tag stays as a reference row.

### Conversion checks

These checks ran before any student produced a test output.

- Before quantization, the merged student differs from the converted base in
  exactly the 252 projection matrices that carry the adapter, seven in each of
  36 layers. Embeddings and norms are identical, and the two Q4_K_M files use
  the same quantization type for every tensor.
- The converted base and the installed tag have the same number of tensors of
  each quantization type, but 16 tensors differ in whether they use Q4_K or
  Q6_K. The newer converter also adds tokenizer and sampling metadata. On the
  24 development prompts, both models count the same number of prompt tokens.
- Ollama renders the installed tag with the chat template stored in its GGUF
  file, and the imported models with the template copied from the tag's
  Modelfile. For the evaluation request, one user turn with thinking disabled,
  both templates and the training template give the same form:
  `<|im_start|>user`, the prompt, `<|im_end|>`, then `<|im_start|>assistant`.

The extraction report leaves out the model digest when an item fails before
any generation is verified. Each run therefore also records the digest from the
local model inventory before and after the run, and scoring refuses a run whose
model changed.

## Evaluation

Students run with the existing owner-extraction settings: one attempt, 2,048
output tokens, 180 seconds per item, temperature 0, seed 0, and the project
Ollama daemon with a 12,288-token context and one loaded model. Teacher outputs
are validated and scored by the same local code.

1. Score the converted base and fine-tuned students on the development split
   as a check. The installed tag was already checked there. Only a documented
   pipeline defect may change the method afterwards.
2. Commit the frozen method and record it.
3. Score the installed base, converted base, fine-tuned student and teacher
   once on the test split.

The primary metric is strict skill F1 with failed items counted as all missed.
Secondary results are the existing alias-based skill variants, exact seniority,
remote type and visa sponsorship counts, and failed items. Per-item counts are
kept privately. A paired bootstrap with 2,000 item resamples gives a 95%
interval for the test F1 difference between the fine-tuned student and the
converted base. This is the primary comparison. A second interval compares the
fine-tuned student with the installed tag.

On the Mac (Apple M3 Pro, 18 GB), the report adds per-item latency (median and
maximum) and the peak resident memory of the Ollama runner, sampled during
each student run. Teacher throughput on Fir is reported separately and is not
comparable to Mac latency.

## Results, 6 December 2026

The method was frozen in commit `b1da89a`, and each model then ran once on the
36 test postings. The [aggregate report](reports/distillation-v1.json) holds
every count below; per-item scores stay private.

**Labels and training.** The teacher labelled 1,705 postings in 6,457 seconds of
generation, writing 1.35 million output tokens. Of the 1,563 training outputs,
48 reached the 2,048-token limit and 13 failed validation, which left 1,502
training examples. The validation subset kept 76 of 82, losing 6 outputs to the
token limit. No example exceeded 12,288 tokens. Training took 2,008 seconds on
one H100. Validation loss was 0.0217 after the first epoch and 0.0197 after the
second, so the second-epoch adapter was selected.

**Separation.** A check of the two files that trained the student found no
evaluation posting in them, and no posting from any of the 20 test companies,
compared by company record and by normalized name. No training posting shares
normalized text, or company and title, with an evaluation posting. Each
training prompt equals the extraction prompt rebuilt from its stored posting
text. The highest five-word-shingle Jaccard similarity between a training
posting and a test posting is 0.012. With development postings it is 0.498,
just under the 0.5 exclusion threshold, as development companies stay in the
pool.

**Test split, 36 postings, 20 companies.** Failed items count as all missed.
Latency and memory were measured on the Mac.

| Model | Skill F1 (precision, recall) | Alias F1 | Seniority | Remote | Visa | Failed | Median / max seconds | Peak memory |
| --- | --- | --- | ---: | ---: | ---: | ---: | --- | --- |
| Installed tag | 0.30 (0.27, 0.33) | 0.31 | 23 | 26 | 32 | 3 | 30 / 63 | 5.1 GB |
| Converted base | 0.30 (0.28, 0.31) | 0.31 | 24 | 24 | 31 | 5 | 32 / 64 | 5.1 GB |
| Fine-tuned student | 0.36 (0.28, 0.49) | 0.38 | 26 | 26 | 34 | 2 | 31 / 61 | 5.2 GB |
| Teacher, 235B | 0.36 (0.30, 0.46) | 0.37 | 20 | 26 | 32 | 4 | not comparable | not comparable |

Alias F1 matches common aliases and experience phrasing while keeping required
and preferred skills apart. The categorical columns count exact matches out of
36. Peak memory is the sampled resident memory of the Ollama model server;
memory held in Metal buffers may not appear in it.

Fine-tuning raised strict skill F1 over the converted base by 0.062, with a 95%
paired bootstrap interval of 0.008 to 0.121. Against the installed tag the
difference was 0.063 (0.006 to 0.128). Both intervals exclude zero, but their
lower ends are close to it. The gain came from recall, which rose from 0.31 to
0.49 as the student found 149 labelled skills instead of 95. Precision stayed at
0.28 because it also proposed more skills the owner did not label (374 instead
of 239). The student's strict F1 was within 0.004 of the teacher's. No interval
was computed for that comparison, so the two cannot be ranked. Converting the
base changed test F1 by less than 0.001. The three students, which share
architecture and quantization, had similar latency and memory.

Every failed student item reached the 2,048-token output limit, and so did all
four teacher failures. The scorer first omitted the alias scores; they were
added after the test run without changing any primary result.

For context, the frozen Qwen2.5 14B method scored strict F1 0.38 on the same 36
postings, with a median of 73 seconds per posting. That run used its own
protocol, so it is not a paired comparison.

**Development split, 24 postings.** Strict skill F1 was 0.46 for the installed
tag, 0.41 for the converted base, 0.55 for the fine-tuned student and 0.46 for
the teacher. Development companies also appear in training, so these scores are
checks rather than evidence of generalization.

## Limits

One seed, one teacher and one annotator's labels. The 36-item test split is
small, so intervals are wide. Teacher labels are machine output, not human
gold. Training postings and model weights stay private; no model is published.
