#!/bin/bash
#SBATCH --job-name=jhc-quantize
#SBATCH --nodes=1
#SBATCH --cpus-per-task=8
#SBATCH --mem=64G
#SBATCH --time=01:00:00
# Usage: sbatch quantize.sbatch base|student  (a CPU allocation is enough)
# Submit with --account and --output for the allocation and project directory in use.
# Both students pass through the same conversion and Q4_K_M quantization, built
# from the pinned llama.cpp checkout (see README.md).
set -euo pipefail
ROOT=${JHC_M6_ROOT:?set JHC_M6_ROOT to the project directory}
KIND=${1:?pass base or student}
# The environment was built with these modules; opencv supplies numpy and packaging.
module load StdEnv/2023 python/3.12.4 arrow/24.0.0 opencv/4.14.0
source "$ROOT/env/train/bin/activate"
export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 DO_NOT_TRACK=1
export XDG_CACHE_HOME="$ROOT/cache" HF_HOME="$ROOT/cache/huggingface"
BASE="$ROOT/models/qwen3-4b-instruct-2507"
OUT="$ROOT/out/gguf-$KIND"
mkdir "$OUT"
case "$KIND" in
  base) SOURCE="$BASE" ;;
  student)
    SOURCE="$OUT/merged"
    python "$ROOT/code/merge_adapter.py" \
      --model "$BASE" \
      --adapter "$ROOT/out/student-v1/selected-adapter" \
      --output-dir "$SOURCE"
    ;;
  *) echo "unknown kind: $KIND" >&2; exit 2 ;;
esac
python "$ROOT/code/llama.cpp/convert_hf_to_gguf.py" "$SOURCE" \
  --outtype bf16 --outfile "$OUT/$KIND-bf16.gguf"
"$ROOT/code/llama.cpp/build-cpu/bin/llama-quantize" \
  "$OUT/$KIND-bf16.gguf" "$OUT/$KIND-q4_K_M.gguf" Q4_K_M "$SLURM_CPUS_PER_TASK"
sha256sum "$OUT/$KIND-q4_K_M.gguf"
