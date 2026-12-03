#!/bin/bash
# Convert the selected LoRA adapter to GGUF for Ollama's ADAPTER instruction.
# Usage: convert_adapter.sh ROOT  (llama.cpp checked out at ROOT/code/llama.cpp)
set -euo pipefail
ROOT=${1:?pass the cluster project directory}
# The environment was built with these modules; opencv supplies numpy and packaging.
module load StdEnv/2023 python/3.12.4 arrow/24.0.0 opencv/4.14.0
source "$ROOT/env/train/bin/activate"
python "$ROOT/code/llama.cpp/convert_lora_to_gguf.py" \
  --base "$ROOT/models/qwen3-4b-instruct-2507" \
  --outtype f16 \
  --outfile "$ROOT/out/student-v1/adapter-f16.gguf" \
  "$ROOT/out/student-v1/selected-adapter"
sha256sum "$ROOT/out/student-v1/adapter-f16.gguf"
