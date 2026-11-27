# VED Record-Count Batch Proving Measurements

## 1. Paper Target & Purpose
- **Paper target**: VED record-scaling figure (`ved-subset-scaling`).
- **Purpose**: Evaluate end-to-end batch proof generation time as the number of requested VED records scales from `64` to `1,024` across three execution modes: CPU sequential (`serial`), CPU parallel (`parallel`), and hybrid CPU + GPU (`gpu`).

## 2. Environment & Hardware
- **Host class**: Linux x86_64 server (Ubuntu 22.04) with **48 physical CPU cores / 96 logical CPUs** and **1× NVIDIA RTX 4090 GPU**.
- **Toolchain**: Go 1.26.8 (`GOAMD64=v1`, `CGO_ENABLED=0`), `gnark` 0.16.4 (Groth16, BN254), CUDA toolkit 13.3.33, NVIDIA driver 610.43.02, ICICLE 3.2.2 (`ICICLE_MSM_MAX_WINDOW=12`).

## 3. Workload & Configuration
- **Dataset**: Real VED records prepared as monthly IMTs (`4 CH + 1 RO` Groth16 proofs per record).
- **Grid**: 9 batch sizes (`64, 128, 256, 384, 512, 640, 768, 896, 1024` records) × 3 modes (`serial`, `parallel`, `gpu`) × **10 repeats** = **270 runs**.
- **Scheduling policies**:
  - `serial`: 1 sequential worker, `GOMAXPROCS=96`.
  - `parallel`: `16 CH × 2 + 32 RO × 2` at size 64; `48` mixed workers × 2 threads for all larger sizes.
  - `gpu`: 8 RO workers × 2 threads on CUDA + remaining CH workers × 1 thread on CPU.

## 4. Measurement Boundary
- **Included**: Wall-clock generation window from the synchronized post-warmup barrier to the last worker's completion and device sync (includes witness assignment and scheduling gaps).
- **Excluded**: Circuit compilation, setup, key loading, warmup, proof export, and independent verification (every run is verified separately afterward).

## 5. Files & Schema
- `scaling-summary.json`: Contains `settings` (policies and CPU/GPU budgets), `measurements` (all 270 individual runs), and `points` (aggregated `wall_values_seconds`, `wall_mean_seconds`, and `wall_sample_sd_seconds` per `(records, mode)`).
- Checksummed in `../manifest.json`.

## 6. Key Results & Takeaways
| Records | Proofs (4 CH + 1 RO) | CPU Sequential (s) | CPU Parallel (s) | CPU + GPU (s) |
| ---: | ---: | ---: | ---: | ---: |
| 64 | 320 | 16.17 ± 0.22 | 3.01 ± 0.43 | 1.87 ± 0.01 |
| 512 | 2,560 | 128.87 ± 1.20 | 16.95 ± 1.10 | 14.69 ± 0.01 |
| 1,024 | 5,120 | 256.28 ± 2.27 | 32.19 ± 1.05 | 29.37 ± 0.02 |

- **Takeaway 1 (Linear scaling)**: Generation time scales linearly with record count in all three modes (~25.0 ms/proof sequential, ~5.7 ms/proof hybrid GPU at 1,024 records).
- **Takeaway 2 (Parallelism & GPU stability)**: CPU parallel achieves ~7.6×–8.0× speedup over sequential; offloading RO proofs to the GPU further reduces wall time and cuts run-to-run variance to ±0.01–0.02 s.

## 7. Reproduce & Rerun
- **Offline figure from this data**:
  ```bash
  python experiments/plot.py --only records --out results/records-figure
  ```
- **Fresh campaign on a prepared GPU host**:
  ```bash
  python experiments/batch.py --profile paper --kind records \
    --selection "$VED_RUN/selection.json" --all-input "$VED_RUN/all-input" \
    --cpus "$PAPER_CPUS" --gpu-binary .tools/gpu-build/batch-prove-gpu \
    --out results/new-ved-records
  ```
