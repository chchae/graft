#!/bin/bash
set -euo pipefail
source /homes1/chchae/work/GRAFT/graft/examples/egfr-crem/generate-env.sh
export PYTHONPATH=/homes1/chchae/work/GRAFT/graft/src
exec srun --exact --exclusive --nodes=2 --ntasks=2 --ntasks-per-node=1 --cpus-per-task=1 --hint=nomultithread --cpu-bind=cores --kill-on-bad-exit=1 --export=ALL /home1/conda/envs/graft/bin/python -u /homes1/chchae/work/GRAFT/graft/tmp/slurm-rust-import-20261209/probe.py
