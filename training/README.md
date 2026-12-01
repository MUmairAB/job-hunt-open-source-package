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

Set `JHC_M6_ROOT` to the cluster project directory and pass your allocation
with `sbatch --account`. The job scripts disable model hub access and usage
statistics on compute nodes.
