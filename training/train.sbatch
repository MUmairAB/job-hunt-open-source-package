#!/bin/bash
#SBATCH --job-name=jhc-student
#SBATCH --nodes=1
#SBATCH --gres=gpu:h100:1
#SBATCH --cpus-per-task=8
#SBATCH --mem=96G
#SBATCH --time=06:00:00
# Submit with --account and --output for the allocation and project directory in use.
set -euo pipefail
ROOT=${JHC_M6_ROOT:?set JHC_M6_ROOT to the project directory}
# The environment was built with these modules; opencv supplies numpy and packaging.
module load StdEnv/2023 python/3.12.4 arrow/24.0.0 opencv/4.14.0
source "$ROOT/env/train/bin/activate"
export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 HF_DATASETS_OFFLINE=1 DO_NOT_TRACK=1
export XDG_CACHE_HOME="$ROOT/cache" HF_HOME="$ROOT/cache/huggingface" TRITON_CACHE_DIR="$ROOT/cache/triton"
python "$ROOT/code/train_lora.py" \
  --model "$ROOT/models/qwen3-4b-instruct-2507" \
  --revision cdbee75f17c01a7cc42f958dc650907174af0554 \
  --train "$ROOT/data/sft-train.jsonl" \
  --validation "$ROOT/data/sft-validation.jsonl" \
  --output-dir "$ROOT/out/student-v1"
