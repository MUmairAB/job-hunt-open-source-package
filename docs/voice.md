# Optional local speech

Speech accepts English push-to-talk recordings and returns a draft transcript for review. The transcript cannot call tools or change permissions. Edit it and use Send to enter the normal text workflow. Legal approvals, application mode and submission confirmations stay in their explicit controls. Listen reads a previously checked answer; citations remain visible in text. Text input works when speech is unavailable.

Service and transcription adapter recording budgets are explicit and must agree: service limits may be lower, but cannot exceed adapter limits. The first release caps configurable budgets at 60 seconds and 2,000,000 bytes. Recording must be mono 16 kHz PCM16 WAV. Centered RMS below 16 PCM16 units rejects silence and constant DC; empty transcripts and known non-speech annotations are also rejected. These checks are not voice activity detection: other noise can still produce plausible text. Transient input and output files use private `data/voice/` and are removed after use, failure or cancellation. Speech adapters discard process diagnostics. No browser recognition, cloud fallback, wake word, continuous capture or voice cloning is provided. The microphone interface requests permission only after Record, pauses capture during playback, and exposes cancel and stop controls.

`VoiceService.transcribe(audio: bytes, *, cancel: Event | None = None)` returns the shared `TranscriptionResult`; it never dispatches the result. `VoiceService.synthesize(checked_text: str, *, cancel: Event | None = None)` returns `SpeechAudio` bytes. The HTTP layer must retrieve checked answer text from trusted stored results, rather than treating arbitrary client text as checked. Adapters also implement the shared runtime `Transcriber` and `Synthesizer` protocols. Per-operation cancellation is supported by the included adapters. Injected adapters are responsible for enforcing their own deadlines.

## Installed CPU baseline and setup

The following sources were checked on 16 November 2026. No binaries, model weights or generated speech clips are distributed in this package. Installation needs a network connection; recognition and synthesis must subsequently be verified with network access denied.

The measured [whisper.cpp release](https://github.com/ggml-org/whisper.cpp/releases/tag/v1.9.5) is v1.9.5, commit `d1be6fde11ac6e0407606b4e42fe72d34add8037`. The [source license](https://github.com/ggml-org/whisper.cpp/blob/v1.9.5/LICENSE) is MIT. The [converted model card](https://huggingface.co/ggerganov/whisper.cpp/blob/5359861c739e955e79d9a303bcbc70fb988958b1/README.md) identifies MIT and lists `base.en` at about 142 MiB with SHA-1 `137c40403d78fd54d454da0f9bd998f78703390c`. [OpenAI Whisper](https://github.com/openai/whisper#license) states that its code and model weights use MIT. Preserve their notices when redistributing artifacts. The measured model revision is `5359861c739e955e79d9a303bcbc70fb988958b1`; its 147,964,211-byte `ggml-base.en.bin` has SHA-256 `a03779c86df3323075f5e796cb2ce5029f00ec8869eee3fdfb897afe36c6d002`.

Example CPU build, using a private runtime directory and a C++ toolchain:

```sh
mkdir -p data/runtime
uv venv data/runtime/build-tools
uv pip install --python data/runtime/build-tools/bin/python 'cmake==4.4.5'
git clone --branch v1.9.5 --depth 1 https://github.com/ggml-org/whisper.cpp data/runtime/whisper.cpp
data/runtime/build-tools/bin/cmake -S data/runtime/whisper.cpp -B data/runtime/whisper.cpp/build -DCMAKE_BUILD_TYPE=Release -DGGML_METAL=OFF -DGGML_CUDA=OFF -DWHISPER_COREML=OFF
data/runtime/build-tools/bin/cmake --build data/runtime/whisper.cpp/build --config Release --target whisper-cli -j 2
curl --fail --location https://huggingface.co/ggerganov/whisper.cpp/resolve/5359861c739e955e79d9a303bcbc70fb988958b1/ggml-base.en.bin --output data/runtime/ggml-base.en.bin
shasum -a 256 data/runtime/ggml-base.en.bin
```

Compare the checksum with the value above before use. This build was exercised on macOS arm64; Linux and Windows installation and speech execution remain unmeasured. Use platform equivalents for executable paths on Windows. `WhisperCppTranscriber` requires absolute executable and model paths after configuration resolution. It uses the [documented CLI flags](https://github.com/ggml-org/whisper.cpp/blob/v1.9.5/examples/cli/cli.cpp) `-m MODEL -f WAV -l en -ng -otxt -of OUTPUT`, checks the output file independently of exit status, and bounds its size. The CPU baseline disables GPU with `-ng`; a CPU-only build additionally excludes accelerator backends. Explicit CUDA/Metal/MPS requests fail. Automatic CPU selection requires explicit fallback permission and returns its reason. Construction records selected CPU with observed device unset. Only successful transcription returns observed CPU. The measured build and runtime diagnostics establish CPU execution only.

Optional synthesis uses a separately installed [eSpeak NG](https://github.com/espeak-ng/espeak-ng) executable, whose code is GPL version 3 or later. The [CLI manual](https://github.com/espeak-ng/espeak-ng/blob/1.52.0/src/espeak-ng.1.ronn) documents `--stdin`, `-v` and `-w`; the adapter sends text through standard input and writes WAV without playback. Only built-in English voice names are accepted; MBROLA voices and downloadable neural voices are excluded. Follow the upstream [build instructions](https://github.com/espeak-ng/espeak-ng/blob/1.52.0/docs/building.md) with a private installation prefix. The aggregate report records the measured engine revision, installed voice-data hash and offline checks. Keep generated audio private until output redistribution rights are verified. System speech and other local engines can replace this adapter through the same protocol.

The measured [1.52.0 release](https://github.com/espeak-ng/espeak-ng/releases/tag/1.52.0), commit `4870adfa25b1a32b4361592f1be8a40337c58d6c`, used this private installation:

```sh
git clone --branch 1.52.0 --depth 1 https://github.com/espeak-ng/espeak-ng data/runtime/espeak-ng
data/runtime/build-tools/bin/cmake -S data/runtime/espeak-ng -B data/runtime/espeak-ng/build -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX="$(pwd)/data/runtime/espeak-install" -DUSE_MBROLA=OFF -DUSE_LIBPCAUDIO=OFF -DBUILD_TESTING=OFF
data/runtime/build-tools/bin/cmake --build data/runtime/espeak-ng/build --config Release -j 1
data/runtime/build-tools/bin/cmake --install data/runtime/espeak-ng/build --config Release
```

The [dependency configuration](https://github.com/espeak-ng/espeak-ng/blob/1.52.0/cmake/deps.cmake) downloads Sonic commit `fbf75c3d6d846bad3bb3d456cbc5d07d9fd8c104` when an installed Sonic library is absent. Disabling its synthesis feature does not skip that configuration-time download. The retained [Sonic license](https://github.com/waywardgeek/sonic/blob/fbf75c3d6d846bad3bb3d456cbc5d07d9fd8c104/LICENSE) is Apache-2.0; preserve applicable notices alongside the [eSpeak NG license](https://github.com/espeak-ng/espeak-ng/blob/1.52.0/COPYING). No global installation is needed. Built-in en-us was exercised offline. Generated-output redistribution rights remain unresolved, so generated audio stays private.

In `data/config.toml`, enable the installed CPU path explicitly. These relative paths resolve from that configuration file's directory:

```toml
[voice]
enabled = true
language = "en"
device = "cpu"
transcription_executable = "runtime/whisper.cpp/build/bin/whisper-cli"
transcription_model_path = "runtime/ggml-base.en.bin"
synthesis_executable = "runtime/espeak-install/bin/espeak-ng"
output_voice = "en-us"
spoken_replies = true
max_recording_seconds = 60
processing_timeout_seconds = 120
retain_audio = false
```

Omit synthesis settings and leave `spoken_replies = false` to use transcription with text replies.

## Evaluation contract

`eval/datasets/voice.json` fixes 30 synthetic commands before adapter evaluation. Labels are **NOT_REVIEWED**. Development and test split by command family; additional recordings and paraphrases remain with their original family. Recognizers receive audio only, never evaluator reference text or company/skill labels. Development results may select a model; hold test results out of selection. A synthetic TTS-to-STT pilot measures the chosen synthetic voice, rather than human microphone accuracy.

`score_transcripts` reports corpus WER and exact normalized company/skill term recall, including failed and missing items in the denominator. Case and punctuation are normalized; insertion errors can produce WER above one. Task parity requires running reference and reviewed-transcript requests through the same frozen text application state and comparing tool outcomes and unchanged permissions. Transcript scores alone leave parity unset. Report cold/warm wall latency, failures and peak memory separately, identifying operating system, units, child-process inclusion, model revision and simultaneous language-model load. No recognition, task-parity, latency or memory measurement is claimed by the mocked tests.

The installed CPU baseline measured all 30 synthetic commands as 15 development and 15 held-out items. On the held-out items, WER was 21/89 (23.6%) with 0/15 processing failures; key-term recall was only 3/8 (37.5%). Median transcription wall time was 0.423 seconds and isolated Whisper-child peak RSS was 287.08 MiB. A raw-transcript dispatch comparison matched 23/30 pairs, mostly because both requests were refused; it does not establish task success. A separate resident-request/speech probe sampled process RSS, without establishing a total memory bound. Playwright checked the browser workflow with synthetic audio, including denied permission, edited Send and playback/cancel. Human microphone accuracy and physical speaker quality remain unmeasured. See the [evaluation protocol and scoped results](../eval/voice.md) for preprocessing differences, resource scope and boundary checks.
