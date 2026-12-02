#!/bin/bash
#SBATCH --job-name=jhc-teacher
#SBATCH --nodes=1
#SBATCH --gres=gpu:h100:4
#SBATCH --cpus-per-task=32
#SBATCH --mem=0
#SBATCH --time=03:00:00
# Submit with --account and --output for the allocation and project directory in use.
set -euo pipefail
ROOT=${JHC_M6_ROOT:?set JHC_M6_ROOT to the project directory}
module load StdEnv/2023 python/3.12.4 arrow/24.0.0 opencv/4.14.0 cuda/12.9
source "$ROOT/env/vllm/bin/activate"
# Compute nodes read local model files only and send no usage statistics.
export HF_HUB_OFFLINE=1 VLLM_NO_USAGE_STATS=1 DO_NOT_TRACK=1
# Greedy decoding needs no FlashInfer sampling kernel; keep every cache in the project.
export VLLM_USE_FLASHINFER_SAMPLER=0 XDG_CACHE_HOME="$ROOT/cache" VLLM_CACHE_ROOT="$ROOT/cache/vllm"
export FLASHINFER_WORKSPACE_BASE="$ROOT/cache" TRITON_CACHE_DIR="$ROOT/cache/triton"
python "$ROOT/code/teacher_vllm.py" \
  --model "$ROOT/models/qwen3-235b-a22b-instruct-2507-fp8" \
  --revision e156cb4efae43fbee1a1ab073f946a1377e6b969 \
  --schema "$ROOT/data/schema.json" \
  --inputs "$ROOT/data/train.jsonl" "$ROOT/data/validation.jsonl" "$ROOT/data/evaluation.jsonl" \
  --output-dir "$ROOT/out/teacher-v1" \
  --nccl-all-reduce \
  --no-allreduce-fusion \
  ${JHC_TEACHER_LIMIT:+--limit "$JHC_TEACHER_LIMIT"}
