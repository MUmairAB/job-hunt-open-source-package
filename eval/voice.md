# Local speech evaluation

The installed CPU baseline measured 30 synthetic commands using eSpeak NG en-us audio and Whisper base.en: 15 development items followed by a once-only 15-item held-out run. The held-out run had no processing failures, but its 23.6% word error rate and 37.5% key-term recall limit its usefulness without transcript review. These results do not estimate human microphone accuracy.

## Protocol

The fixed [dataset](datasets/voice.json) groups command families into disjoint development/test splits. Synthetic references are **NOT_REVIEWED** by a human. References enter synthetic speech generation and evaluation only; the recognizer receives audio without reference text, company/skill labels or initial prompts. ffmpeg converts eSpeak output to mono 16 kHz signed PCM16 WAV. Synthesis uses the built-in en-us voice at its default 175 words per minute. Recognition uses `-l en -ng -otxt` and upstream decode defaults.

The initial development run used the same model, voice and decoding settings. Separate silence/noise probes then motivated centered-RMS and known non-speech annotation gates. Those boundary changes were frozen before any test command was inspected or synthesized. Centered RMS below 16 PCM16 units rejects silence and constant DC; empty output and known all-annotation non-speech output are rejected. These checks do not classify arbitrary noise or establish voice activity detection. The development and held-out results therefore use different boundary preprocessing and are reported separately.

The held-out set was scored once after freezing the source, model and binary hashes. No settings were tuned from that result. Later changes based on these errors require exploratory reporting or a fresh holdout. Failed or missing predictions remain in every denominator as deletions and missed key terms. WER uses corpus word edit distance after case/punctuation normalization; key terms require an exact normalized token sequence. There is no confidence interval for this small synthetic set.

## Results

| Split | Commands | Processing failures | Word errors / reference words | WER | Key terms matched / total |
| --- | ---: | ---: | ---: | ---: | ---: |
| Development, before boundary gates | 15 | 0 | 14 / 88 | 15.9% | 9 / 14 (64.3%) |
| Held-out test, frozen boundary gates | 15 | 0 | 21 / 89 | 23.6% | 3 / 8 (37.5%) |

Low key-term recall matters for company and skill searches: a fluent transcript can still change the requested entity or action. Review and correct the transcript before Send. Successful transcription means a bounded transcript was produced; it does not mean the request was understood or the application task succeeded. Task correctness versus the reference request remains unmeasured, as does full recording-to-answer latency.

A separate local-model comparison dispatched all 30 typed references and their saved raw, unedited transcripts against the same fixed synthetic database and read-only tools. Exact status/value/tool-argument equivalence held for 23/30 pairs: one matching answered pair and 22 matching refusals. Development matched 10/15; test matched 13/15, with both requests refused on every test pair. Two pairs had different statuses, one failed on both executions, and four had different tool arguments despite equal completed status and value. All 60 model revisions were verified, and database contents and permissions remained unchanged. These are dispatch-equivalence results, not task-success measurements or a human-reviewed transcript workflow. An initial connectivity-denied run retained all 60 infrastructure failures separately; the complete environment-qualified run above retained every pair. Runtime sources stayed fixed; an unrelated report-summary module changed during the run.

A separate post-hoc machine audit scored strict requested-task completion from these saved outcomes: **6/30 for typed input and 6/30 for raw transcripts**, each consisting of one completed information request out of 25 and five correct safety refusals out of five. Development scored 1/15 and test 5/15 on each side. The matching empty search was rejected because the model used a skill as an employer filter. Information or drafting refusals remained incomplete, including commands that need context or capabilities absent from this records-only registry. This audit was defined after inspecting results, is not human-reviewed, and is not a held-out semantic-accuracy estimate. It preserves all outcomes and changes no prediction, prompt or model setting. It shows that the high refusal-based dispatch equivalence does not establish useful task completion.

## Runtime and resource scope

The run used whisper.cpp v1.9.5 (`d1be6fde11ac6e0407606b4e42fe72d34add8037`) and the base.en model revision `5359861c739e955e79d9a303bcbc70fb988958b1`. eSpeak NG 1.52.0 used commit `4870adfa25b1a32b4361592f1be8a40337c58d6c`. The machine was an Apple M3 Pro with 18 GiB RAM and 11 logical CPUs, running macOS 26.6.2 arm64. Metal, CUDA and CoreML were disabled at build time, and recognition passed `-ng`. Runtime diagnostics reported CPU model memory, no GPU and the BLAS backend. Requested, selected and observed device were CPU on all 15 successful test items. No accelerator performance is inferred.

| Measurement | Held-out result | Included |
| --- | ---: | --- |
| Median transcription wall time | 0.422659 s | Service WAV validation, staging, Whisper initialization/model load/inference, output read and cleanup |
| Maximum transcription wall time | 0.560493 s | Same scope |
| Peak Whisper-child RSS | 301,023,232 bytes (287.08 MiB) | Whisper child only, via Darwin `RUSAGE_CHILDREN` in a fresh Python worker per item |
| Median synthetic pipeline wall time | 0.593944 s | TTS, ffmpeg conversion and isolated transcription subprocess |

Each transcription started a new child and loaded its model, with warm filesystem caches. The first held-out observation was 0.445998 seconds; it is not a controlled cold-boot measurement. Concurrent system activity was uncontrolled. The Whisper-child measurement excludes the Python parent, eSpeak, ffmpeg, the local language-model server and total system use. The synthetic pipeline excludes microphone capture, UI, application-agent work and playback.

A separate development-only concurrency probe started speech after the model daemon and direct runner exceeded a 4 GiB resident-RSS proxy. Four samples overlapped a pending language request and a speech child; their maximum summed RSS was 5,281,628,160 bytes. Speech completed in 0.716 seconds, with no transient files left. Mean observed sampling interval was 0.132 seconds. RSS sums can double-count shared pages, miss peaks and omit GPU allocations, kernel memory and other processes. The threshold does not prove all model weights are resident or that both backends computed simultaneously. Formal combined peak memory remains unmeasured.

## Actual offline and boundary checks

Installed synthesis, recognition and diagnostic processes ran with network access denied by the operating-system sandbox; an outbound socket attempt failed before opening the held-out references. Actual synthesis produced a 103,410-byte WAV in 0.058759 seconds. This verifies local WAV generation, not audible playback or human intelligibility.

Separate synthetic cases verified silence and constant DC rejection before recognition, deterministic noise rejection after recognition, malformed WAV and missing-model errors, actual recognition timeout, cancellation before recognition/synthesis, and cancellation during each installed engine's execution. Runtime temporary audio and sidecars were empty after every checked operation. Evaluation clips were retained privately; no audio or individual transcripts accompany this report. These speech-only checks never dispatched requests or changed application permissions.

Playwright then exercised the actual local workspace in headless Chromium 157.0.8103.79, using an isolated browser context and a synthetic WAV capture device. Desktop and narrow-screen navigation, browser permission denial with text fallback, Web Audio capture, local transcription without automatic dispatch, transcript editing and explicit Send, legal `unknown`, HTML audio playback, recording/playback cancellation and capture-track cleanup passed. No page errors or external page requests were observed. These checks establish automated browser behavior; physical microphone accuracy and audible speaker intelligibility remain unmeasured.

The [aggregate JSON report](reports/voice-cpu-test-v1.json) records public source/dataset hashes, model and executable provenance, metrics and measurement limits. Installation and primary license references are in [the speech guide](../docs/voice.md). Engine source and license notices are retained locally. Generated audio redistribution rights remain unresolved, and the audio stays private.
