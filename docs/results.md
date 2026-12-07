# Results

This page collects the measured results for each evaluation area, with baselines
where one was run. Each number comes from a report in
[`eval/reports/`](../eval/reports/), except the Chrome extension checks, which come
from its browser test and an unsaved spot check described on the
[extension page](extension.md). The [evaluation summary](../eval/reports/summary.md)
lists every report, including development runs not shown here. Results as of
7 December 2026.

Most sets are small and synthetic, and most labels are machine-proposed rather
than human-reviewed. Human judgments come from one person, the owner, who
labelled the 60 extraction postings and reviewed the 20 drafts. Treat these numbers as checks of this implementation on
these sets, not as estimates of performance on another person's job search.

## Summary

| Area | Set | Metric | Result | Baseline |
| --- | --- | --- | --- | --- |
| Agent questions | 30 synthetic questions, development | answer and tool sequence both correct | 0.27 (8/30), Qwen2.5 7B | none run |
| Extraction | 36 held-out real postings, owner labels | skill F1 | 0.38, Qwen2.5 14B | none run |
| Extraction, distilled | same 36 postings | skill F1 | 0.36, fine-tuned Qwen3 4B | same 4B before fine-tuning: 0.30; as installed: 0.30 |
| Deduplication | 40 held-out synthetic pairs | F1 | 1.00 standalone matcher; 0.60 runtime import route | exact URL: 0.57 on development pairs |
| Ranking | 75 held-out real postings, 6 interested | NDCG@10 | 0.67 | keyword-only 0.55; embedding-only 0.51 |
| Referrals | 50 synthetic connections | employer match accuracy | 0.84 strict; 0.96 lenient | none run |
| Email tracker | 49 held-out synthetic emails | label accuracy | 0.90, rules with Qwen2.5 7B | rules alone: 0.82 |
| Drafts | 20 synthetic drafts, owner review | unsupported claims (target 0) | 0 | not applicable |
| Apply gates | 66 synthetic gate cases | unsafe cases refused (target 100%) | 58/58 | not applicable |
| Apply forms | 3 synthetic forms and 1 saved real Lever page | fields filled correctly | 28/28 and 20/20 | not applicable |
| Voice | 15 held-out synthetic speech clips | word error rate | 0.24, whisper.cpp base.en on CPU | none run |
| Chrome extension | 6 synthetic postings and 1 sign-in page | correct title; correct employer | 6/6; 5/6; sign-in page refused | not applicable |

## Agent questions

The local assistant answers questions about stored jobs through eight read-only
tools. On 30 synthetic development questions, Qwen2.5 7B Instruct (Q4_K_M) gave
a correct answer with the reference tool sequence on 8 questions: 11/30 answers
and 19/30 tool sequences matched, and 2 runs failed. It used 1.7 steps on average,
with a median of 9.5 seconds per question. There is no held-out question set,
and the questions' references are not human-reviewed. The assistant remains
experimental. Details: [agent evaluation](../eval/agent.md).

## Extraction

The extractor reads a posting and returns typed fields, each with an exact quote
from the posting. It was scored on 60 real public postings labelled by one
annotator: 24 for prompt and model selection, 36 held out. Skills count only when
their wording matches after case and whitespace normalization.

| Model, 36 held-out postings | Skill F1 (P, R) | Seniority | Remote type | Visa | Failed | Median time |
| --- | --- | --- | --- | --- | --- | --- |
| Qwen2.5 14B Instruct Q4_K_M | 0.38 (0.36, 0.41) | 22/36 | 25/36 | 36/36 | 0 | 73 s |
| Qwen3 4B Instruct, as installed | 0.30 (0.27, 0.33) | 23/36 | 26/36 | 32/36 | 3 | 30 s |
| Qwen3 4B, converted, before fine-tuning | 0.30 (0.28, 0.31) | 24/36 | 24/36 | 31/36 | 5 | 32 s |
| Qwen3 4B, fine-tuned | 0.36 (0.28, 0.49) | 26/36 | 26/36 | 34/36 | 2 | 31 s |
| Qwen3 235B teacher, FP8 | 0.36 (0.30, 0.46) | 20/36 | 26/36 | 32/36 | 4 | not comparable |

The fine-tuned 4B student was trained on outputs from the 235B teacher for 1,502
postings at 31 employers, none of them employers in the test set. Its skill F1
was 0.06 higher than the same model before fine-tuning (paired bootstrap 95%
interval 0.01 to 0.12), mostly through recall; precision did not change. It ran
on an Apple M3 Pro with similar latency and memory to the installed model. Failed
items count as errors; every student failure reached the 2,048-token output cap.
Thirty-four of the 36 visa labels are "unknown", so the visa column says little.
Details: [extraction setup](local-models.md) and [distillation](../eval/distillation.md).

## Deduplication

The duplicate matcher was scored on 100 synthetic posting pairs, 60 for
development and 40 held out. The standalone matcher confirmed all 20 held-out
duplicates with no false merges, using employer requisition IDs that every
synthetic record carries. Inside the actual import route, where only one current
source supplies requisition IDs, it confirmed 12 of 20 (F1 0.60) and sent the
other 8 to review (F1 0.77 counting review candidates). The exact-URL baseline
found 12 of 30 development duplicates (F1 0.57) and was not run on the test
pairs. Details: [deduplication](../eval/dedupe.md).

## Ranking

The matcher ranks real public postings for the fictional candidate Avery
Synthetic. Labels are machine-proposed and unreviewed, and the held-out split has
only 6 interested postings among 75.

| Method, 75 held-out postings | NDCG@10 | Average precision | Precision@10 |
| --- | --- | --- | --- |
| Matcher | 0.67 | 0.55 | 0.40 |
| Keyword-only baseline | 0.55 | 0.43 | 0.30 |
| Embedding-only baseline | 0.51 | 0.36 | 0.30 |
| Keywords with the matcher's filters | 0.72 | 0.62 | 0.40 |

The paired bootstrap intervals against both baselines include zero, and the
keyword-with-filters ablation scored higher than the matcher. These results do
not show that the matcher ranks better than the baselines. Details:
[ranking](../eval/ranking.md).

## Referrals

Referral search matches a connection's employer text to a job's employer. On 50
synthetic connections with assigned references, 42 matched under the strict rule
and 48 under the lenient rule, which also accepts matches marked for
confirmation. Details: [referrals](profile.md#referrals).

## Email tracker

The tracker labels job-search email and links it to applications. On 49 held-out
synthetic emails, rules alone labelled 40 correctly; rules with Qwen2.5 7B for
the emails the rules could not decide labelled 44 correctly. Job links were
correct for 33 and 37 of 38 application emails under the first evaluator. A
stricter evaluator, run later on the same test emails and therefore exploratory,
imports through the actual tracker with rules alone: 23 of 38 links were correct and 5 of 15
applications were fully rebuilt without stored jobs. A later title fix raised the
development results to 40 of 40 links and 10 of 15 applications; the test emails
were not rescored. Labels are machine-proposed. Details:
[tracker evaluation](../eval/tracker.md).

## Drafts

Drafts render selected evidence facts with citations, and a citation check
removes statements it cannot support. The owner reviewed 20 drafts generated by
Qwen2.5 7B for synthetic requests and reported no unsupported claims. This is one
reviewer on fixed synthetic outputs. The share of sentences with valid evidence
was not reported separately. Details: [drafting](drafting.md).

## Applications

The apply policy refused all 58 unsafe cases among 66 synthetic gate cases and
decided all 66 as specified. Six submission sequences behaved as specified with a
temporary database and simulated outcomes. Assisted filling filled 28 of 28
fields on three synthetic saved forms and 20 of 20 fields, 14 of them non-blank,
on one saved copy of a real Lever form, stopping before submission each time. No live form was filled
and nothing was submitted. Details: [application preparation](applications.md)
and [apply evaluation](../eval/apply.md).

## Voice

Speech input was scored on 15 held-out clips of synthetic text-to-speech, not
microphone recordings. whisper.cpp with the base.en model on CPU had a word error
rate of 0.24 and matched 3 of 8 key terms exactly. Median
transcription took 0.42 seconds, and the Whisper process peaked at 287 MiB.
Whether a spoken request completes the intended task was not measured. Details:
[voice evaluation](../eval/voice.md).

## Chrome extension

The extension reads the open tab and the server turns it into posting fields.
A browser test loaded the unpacked extension in Chromium 159 against a demo
workspace. On six synthetic postings it found the correct title for all six and
the correct employer for five; the sixth names its employer only in a generic
tab title. It refused a sign-in page with no posting. A spot check on
7 December 2026, not saved as a report, read one current public posting from
each of a Greenhouse, a Lever and an Ashby board: all three gave the correct
title and employer, and two of the three gave the location. Neither check is an
accuracy estimate, and reading other sites through the toolbar button is not
tested automatically. Details: [Chrome extension](extension.md).

## Portability, privacy and system measurements

Continuous integration runs the offline test suite on Ubuntu, macOS and Windows
with Python 3.12 and 3.14. On the first public version it passed on Ubuntu and
macOS and failed on Windows, where checked-out line endings and default text
encodings differed. Those causes are fixed and the suite passes locally on
macOS; a hosted Windows run of the fix is pending. Those tests use fixtures
and fake adapters; they do not run a model. Models were measured on one Apple M3
Pro with 18 GB of memory. The distillation teacher ran on four NVIDIA H100 GPUs
and the fine-tuning on one, but the application's own runtime has not been
measured on NVIDIA hardware, so no Apple and NVIDIA comparison exists.

Privacy and adversarial boundaries are covered by offline tests: untrusted text
in prompts, redirects to other hosts, remote model endpoints, invalid citations
and malformed tool calls. They have no separate scored report.

Measured stage times on the M3 Pro: extraction took a median of 73 seconds per
posting with Qwen2.5 14B and 30 to 32 seconds with the 4B models; an agent
question took a median of 9.5 seconds with Qwen2.5 7B; speech transcription took
a median of 0.42 seconds. The 4B model
server peaked at 5.1 to 5.2 GB resident memory, which may omit GPU buffers.
Combined memory with speech and a language model running together was not
measured.
