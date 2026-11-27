# VED Field-Count Batch Proving Measurements

## 1. Paper Target & Purpose
- **Paper target**: VED field-scaling figure (`ved-field-scaling`).
- **Purpose**: Evaluate how batch proof-generation wall time and CPU utilization scale as the number of requested VED fields increases from `3` to `22` (fixing the batch size at `512` records) under CPU parallel (`parallel`) and hybrid CPU + GPU (`gpu`) modes.

## 2. Environment & Hardware
- **Host class**: Linux x86_64 server (Ubuntu 22.04) with **48 physical CPU cores / 96 logical CPUs** and **1× NVIDIA RTX 4090 GPU**.
- **Toolchain**: Go 1.26.8 (`GOAMD64=v1`, `CGO_ENABLED=0`), `gnark` 0.16.4 (Groth16, BN254), CUDA toolkit 13.3.33, NVIDIA driver 610.43.02, ICICLE 3.2.2 (`ICICLE_MSM_MAX_WINDOW=12`).

## 3. Workload & Configuration
- **Dataset**: Fixed `512` real VED records per run; field counts `3, 6, 9, 12, 16, 20, 22` × 2 modes (`parallel`, `gpu`) × **10 repeats** = **140 runs**.
- **Field policy**: The first three fields keep their original predicates (speed range, latitude/longitude quantization); each additional field adds a `Range + Identity` constraint over the same frozen records.
- **Scheduling policies**: `mixed48x2` (48 workers × 2 threads) for `parallel`; `8 RO × 2` on CUDA + remaining CH workers × 1 thread on CPU for `gpu`.

## 4. Measurement Boundary
- **Included**: Synchronized post-warmup batch generation wall-clock time (`generation_wall_seconds`) and normalized process CPU utilization across the 96-thread budget.
- **Excluded**: Circuit compilation, setup, key loading, warmup, proof export, and independent verification.

## 5. Files & Schema
- `field-summary.json`: Contains `settings` (field grid, `field_order_zero_based`, policies), `measurements` (all 140 runs), and `points` (aggregated `ro_constraints`, `ro_ntt_domain`, wall-time mean/sample SD, CPU utilization mean/sample SD, and CH/RO completion times).
- Checksummed in `../manifest.json`.

## 6. Key Results & Takeaways
| Fields | RO Constraints | RO NTT Domain | CPU Parallel (s) | CPU + GPU (s) | GPU CPU Util. (%) |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | 22,423 | 32,768 | 16.85 ± 1.51 | 14.70 ± 0.02 | 49.00 |
| 6 | 24,688 | 32,768 | 21.77 ± 1.45 | 14.77 ± 0.02 | 69.60 |
| 9 | 26,953 | 32,768 | 25.94 ± 1.12 | 16.98 ± 0.05 | 88.36 |
| 12 | 28,474 | 32,768 | 30.73 ± 1.32 | 20.26 ± 0.02 | 89.03 |
| 16 | 31,122 | 32,768 | 36.86 ± 1.08 | 26.39 ± 0.02 | 87.91 |
| 20 | 34,514 | 65,536 | 46.12 ± 1.82 | 32.70 ± 0.03 | 86.88 |
| 22 | 36,024 | 65,536 | 51.41 ± 4.87 | 35.91 ± 0.07 | 86.32 |

- **Takeaway 1 (GPU advantage widens with field count)**: Hybrid CPU + GPU cuts generation time by ~30% at 22 fields (35.91 s vs. 51.41 s) with ~70× lower run-to-run SD (±0.07 s vs. ±4.87 s).
- **Takeaway 2 (RO NTT domain step at 20 fields)**: RO constraints cross $2^{15} = 32,768$ between 16 and 20 fields (31,122 → 34,514), doubling `ro_ntt_domain` to 65,536 and causing the expected step in RO proving time.

## 7. Reproduce & Rerun
- **Offline figure from this data**:
  ```bash
  python experiments/plot.py --only fields --out results/fields-figure
  ```
- **Fresh campaign on a prepared GPU host**:
  ```bash
  python experiments/batch.py --profile paper --kind fields \
    --selection "$VED_RUN/selection.json" --all-input "$VED_RUN/all-input" \
    --cpus "$PAPER_CPUS" --gpu-binary .tools/gpu-build/batch-prove-gpu \
    --out results/new-ved-fields
  ```
