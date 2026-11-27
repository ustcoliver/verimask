# 100,000-Record VED Batch Proving Measurements

## 1. Paper Target & Purpose
- **Paper target**: 100,000-record scalability statistics (`tables/ved-100k-summary.{json,txt}`, `tables/ved-100k-measurements.csv`, and `table-images/ved-100k-summary.{png,pdf}`).
- **Purpose**: Demonstrate sustained, independently verified Groth16 batch proving at `100,000` real VED records (`500,000` proofs per run) under a single-GPU shared-RO queue policy.

## 2. Environment & Hardware
- **Host class**: Linux x86_64 server (Ubuntu 22.04) with **48 physical CPU cores / 96 logical CPUs** and **1× NVIDIA RTX 4090 GPU**.
- **Toolchain**: Go 1.26.8 (`GOAMD64=v1`, `CGO_ENABLED=0`), `gnark` 0.16.4 (Groth16, BN254), CUDA toolkit 13.3.33, NVIDIA driver 610.43.02, ICICLE 3.2.2.

## 3. Workload & Configuration
- **Dataset**: `100,000` unique VED records split into requests of at most `1,024` records (`4 CH + 1 RO` per record = `400,000 CH + 100,000 RO = 500,000` Groth16 proofs per run).
- **Repeats**: **3 full runs** (`1,500,000` measured proofs total).
- **Scheduling**: `gpu1-shared-ro-1t` shared-queue policy where GPU and CPU workers pull RO tasks concurrently alongside CPU CH workers across the 96-thread budget.

## 4. Measurement Boundary
- **Included in generation**: Shared-queue input decoding/claims, witness assignment, and proving across all 500,000 proofs.
- **Reported separately**: Data/key loading (`14.24 s` mean), export/transition (`300.04 s` mean), sampled peak RSS (`28.61 GiB` mean), and independent VK-only verification (`38.44 s` mean).
- **Excluded**: Setup, warmup, signatures, network communication, and on-chain settlement.

## 5. Files & Schema
- `measurements.json`: Per-run timings, CPU seconds, CPU utilization, throughput, sampled peak RSS, and independent verification/negative-check outcomes for all 3 runs.
- `summary.json`: Aggregated mean, sample SD (`n - 1`), min, max, and throughput across the 3 runs.
- `provenance.json`: Original selection, batch plan, result, and evidence SHA-256 fingerprints.
- Checksummed in `../manifest.json`.

## 6. Key Results & Takeaways
| Metric | Mean ± Sample SD (3 runs) |
| --- | ---: |
| Generation wall time | 2,008.97 ± 0.46 s (~33.5 min) |
| Record throughput | 49.78 records/s |
| Proof throughput | 248.88 proofs/s |
| CPU utilization (96-thread budget) | 91.44 ± 0.02 % |
| Independent verification time | 38.44 ± 1.49 s |
| Sampled peak RSS | 28.61 ± 0.03 GiB |

- **Takeaway 1 (Sustained throughput & CPU utilization)**: The shared-RO queue eliminates straggler imbalance between GPU and CPU workers, sustaining 91.44% CPU utilization and 248.88 proofs/s with <0.03% run-to-run variance.
- **Takeaway 2 (Fast independent verification)**: All 500,000 proofs per run plus 6 negative checks pass independent VK-only verification in ~38.44 s (~52× faster than generation).

## 7. Reproduce & Rerun
- **Offline summary & table image from this data**:
  ```bash
  python scripts/reproduce.py --out results/paper
  ```
- **Fresh 100k campaign on a prepared GPU host** (requires ≥70 GiB free space; see `docs/large-batches.md`):
  ```bash
  python results/new-ved-100k/driver/run_ved_100k.py --root results/new-ved-100k \
    --records 100000 --repeats 3 --modes gpu --single-gpu-label gpu1-shared-ro-1t \
    --gpu-uuid "$GPU_UUID"
  ```
