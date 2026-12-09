# Rust extension on actual Slurm CPU nodes — 2026-12-09

User-authorized verification of shared-path access, Python ABI and native-library
compatibility for the Rust sterics extension built from commit `91796cd`.

## Observed result

Job **569971** (`graft-rust-import-smoke`) ran through `sbatch` and `srun` on
**cpu1 and cpu2**, with one CPU and 512 MiB requested per node and a two-minute
wall-time limit. The allocation, batch script and two-node calculation step all
completed with exit code `0:0`; stderr is empty.

Both nodes loaded the same shared `.so` as the coordinator and matched its entire
runtime identity, including the compiled-library SHA256:

`c8685b3c12decc8a18940a113a004e7095a2f276e00b339de36ee8c8d3208808`

- Python: 3.15.2; ABI: `cpython-315-x86_64-linux-gnu`.
- Python executable: `/home1/conda/envs/graft/bin/python`.
- Native library: `/homes1/chchae/work/GRAFT/graft/src/graft/chemistry/combichem3d/_sterics_rs.cpython-315-x86_64-linux-gnu.so`.
- Both nodes: x86_64, glibc 2.34, no unresolved `ldd` dependencies.
- cpu1: AMD EPYC 9654; cpu2: AMD EPYC 9655.
- Native clash checks and energy/gradient calculations passed for four synthetic
  coordinate cases on each node, including coincident atoms and distant atoms.

The job sourced the existing EGFR CReM `generate-env.sh`, set the shared `src`
PYTHONPATH and used `srun --export=ALL`, matching production environment setup.
Rust fallback was rejected explicitly. No production database, submitted
production job, saved identity or scientific result was modified.

## Evidence

- `expected.json`: coordinator runtime identity captured before submission.
- `cpu1.json`, `cpu2.json`: node metadata, linker output and calculation results.
- `summary.json`, `accounting.txt`: consolidated result and Slurm completion evidence.
- `probe.py`: exact diagnostic Python source.
- `run.sbatch`, `submission-command.json`, `submission-response.json`, `job-id`:
  exact historical launch artifacts; their paths refer to the original isolated
  project under `tmp/slurm-rust-import-20261209`.
- `job-569971.out`, `job-569971.err`: raw job stdout/stderr.

This verifies import and sampled native execution on these two nodes with this
binary. It does not establish full production Generate completion, affinity
accuracy, performance, or compatibility with other nodes/Python environments.
