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

Low key-term recall matters for company and skill searches: a fluent transcript can still change the requested entity or action. Review and correct the transcript before Send. Successful transcription means a bounded transcript was produced; it does not mean the request was understood or the application task succeeded. Task success versus the reference request remains unmeasured, as does full recording-to-answer latency.

## Runtime and resource scope

The run used whisper.cpp v1.9.5 (`d1be6fde11ac6e0407606b4e42fe72d34add8037`) and the base.en model revision `5359861c739e955e79d9a303bcbc70fb988958b1`. eSpeak NG 1.52.0 used commit `4870adfa25b1a32b4361592f1be8a40337c58d6c`. The machine was an Apple M3 Pro with 18 GiB RAM and 11 logical CPUs, running macOS 26.6.2 arm64. Metal, CUDA and CoreML were disabled at build time, and recognition passed `-ng`. Runtime diagnostics reported CPU model memory, no GPU and the BLAS backend. Requested, selected and observed device were CPU on all 15 successful test items. No accelerator performance is inferred.

| Measurement | Held-out result | Included |
| --- | ---: | --- |
| Median transcription wall time | 0.422659 s | Service WAV validation, staging, Whisper initialization/model load/inference, output read and cleanup |
| Maximum transcription wall time | 0.560493 s | Same scope |
| Peak Whisper-child RSS | 301,023,232 bytes (287.08 MiB) | Whisper child only, via Darwin `RUSAGE_CHILDREN` in a fresh Python worker per item |
| Median synthetic pipeline wall time | 0.593944 s | TTS, ffmpeg conversion and isolated transcription subprocess |

Each transcription started a new child and loaded its model, with warm filesystem caches. The first held-out observation was 0.445998 seconds; it is not a controlled cold-boot measurement. Concurrent system activity was uncontrolled. Memory excludes the Python parent, eSpeak, ffmpeg, the local language-model server and total system use. Simultaneous speech/LLM peak memory remains unmeasured. The synthetic pipeline excludes microphone capture, UI, application-agent work and playback.

## Actual offline and boundary checks

Installed synthesis, recognition and diagnostic processes ran with network access denied by the operating-system sandbox; an outbound socket attempt failed before opening the held-out references. Actual synthesis produced a 103,410-byte WAV in 0.058759 seconds. This verifies local WAV generation, not audible playback or human intelligibility.

Separate synthetic cases verified silence and constant DC rejection before recognition, deterministic noise rejection after recognition, malformed WAV and missing-model errors, actual recognition timeout, cancellation before recognition/synthesis, and cancellation during each installed engine's execution. Runtime temporary audio and sidecars were empty after every checked operation. Evaluation clips were retained privately; no audio or individual transcripts accompany this report. These speech-only checks never dispatched requests or changed application permissions. Browser microphone permission, human recordings, speaker playback and full application gate behavior require separate evidence.

The [aggregate JSON report](reports/voice-cpu-test-v1.json) records public source/dataset hashes, model and executable provenance, metrics and measurement limits. Installation and primary license references are in [the speech guide](../docs/voice.md). Engine source and license notices are retained locally. Generated audio redistribution rights remain unresolved, and the audio stays private.
