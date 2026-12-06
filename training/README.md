# Distillation training

These scripts implement the [extraction distillation protocol](../eval/distillation.md).
They run on a GPU cluster with model files downloaded at the pinned revisions;
nothing here runs in the default test suite. Training inputs are public posting
text and machine labels. Owner labels never leave the workstation.

1. On the workstation, write the private prompts with
   `scripts/m6_export_inputs.py`.
2. On the cluster, label them with `teacher_vllm.py` (see `teacher.sbatch`).
3. On the workstation, validate the teacher outputs and write training examples
   with `scripts/m6_build_sft.py`.
4. On the cluster, fine-tune the LoRA adapter with `train_lora.py` (see
   `train.sbatch`).
5. On the cluster, build the quantizer once from the pinned llama.cpp checkout:

   ```bash
   cmake -B build-cpu -DGGML_CUDA=OFF -DGGML_NATIVE=OFF -DLLAMA_CURL=OFF \
     -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_EXAMPLES=OFF -DLLAMA_BUILD_SERVER=OFF
   cmake --build build-cpu --target llama-quantize
   ```

6. On the cluster, run `quantize.sbatch base` and `quantize.sbatch student`.
   The student run first merges the adapter into the base weights with
   `merge_adapter.py`. Both runs convert to bf16 GGUF and quantize to Q4_K_M
   with the same tools.
7. On the workstation, import each Q4_K_M file with the base tag's template and
   parameters: take the output of
   `ollama show --modelfile qwen3:4b-instruct-2507-q4_K_M` and replace its
   `FROM` line with the file path.

Ollama 0.40.16 refuses an `ADAPTER` line ("LoRA adapters are no longer
supported"), which is why the students use merged weights. `convert_adapter.sh`
still converts the adapter alone to GGUF for llama.cpp runtimes that accept one.

Set `JHC_M6_ROOT` to the cluster project directory and pass your allocation
with `sbatch --account`. The job scripts disable model hub access and usage
statistics on compute nodes.
