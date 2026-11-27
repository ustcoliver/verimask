# Constraint-Hash (CH) Single-Proof Measurements

## 1. Paper Target & Purpose
- **Paper target**: CH proof-generation figure (`ch-proof-generation`) and `tables/proof-key-preparation.csv`.
- **Purpose**: Measure circuit size (constraint count), proving time, verification time, and key sizes for the three Constraint-Hash (CH) data-validation predicates (`range`, `subset`, `substr`) under Groth16 and PLONK.

## 2. Environment & Hardware
- **Host class**: Linux x86_64 server (Ubuntu 22.04), using **12 allocated physical CPU cores** on a single NUMA socket (one logical CPU per core via `taskset`).
- **Toolchain**: Go 1.26.8 (`GOAMD64=v1`, `CGO_ENABLED=0`), `gnark` 0.16.4 (BN254).
- **Execution mode**: CPU-only single-proof benchmark (`GOMAXPROCS=12`, `GOMEMLIMIT=16GiB`, `GOGC=100`).

## 3. Workload & Configuration
- **Circuits**: Three CH predicates—numeric range (`new_range`), set membership (`new_subset`), and substring matching (`new_substr`)—evaluated on both `groth16` (R1CS) and `plonk` (SCS).
- **Sampling protocol**: Each `(backend, circuit)` configuration uses **3 independent processes × 20 measured samples = 60 samples** (`n = 60`), with 3 unmeasured warmups per block and frozen cached inputs/keys.
- **Total raw rows**: 6 configurations × 60 samples = **360 rows** in `samples.csv`.

## 4. Measurement Boundary
- **Included**: Only the backend `Prove` call wall-clock time (`prove_ns`) and `Verify` call time (`verify_ns`).
- **Excluded**: Circuit compilation (`compile_ms`), trusted/universal setup (`setup_ms`), disk key loading, witness generation, and proof serialization. Setup and key sizes (`pk_bytes`, `vk_bytes`, `ccs_bytes`) are reported separately.

## 5. Files & Schema
- `samples.csv`: Raw per-sample records (`id`, `block`, `sample`, `prove_ns`, `verify_ns`, GC counters).
- `summary.json`: Aggregated statistics per configuration (`constraints`, `compile_ms`, `setup_ms`, `pk_bytes`, `vk_bytes`, `ccs_bytes`, plus `mean_ms`, `median_ms`, `p95_ms`, `min_ms`, `max_ms`, `stdev_ms` for `prove` and `verify`, and per-block breakdowns `prove_blocks`).
- All file byte lengths and SHA-256 digests are pinned in `../manifest.json`.

## 6. Key Results & Takeaways
| Configuration | Constraints | Prove Mean ± SD (ms) | Verify Mean (ms) |
| --- | ---: | ---: | ---: |
| `groth16_new_range` | 2,501 | 16.39 ± 0.84 | 0.83 |
| `groth16_new_subset` | 2,047 | 13.17 ± 0.48 | 0.86 |
| `groth16_new_substr` | 2,119 | 16.57 ± 0.88 | 0.84 |
| `plonk_new_range` | 4,464 | 102.38 ± 1.81 | 1.55 |
| `plonk_new_subset` | 3,570 | 57.05 ± 1.27 | 1.50 |
| `plonk_new_substr` | 3,649 | 57.17 ± 1.11 | 1.53 |

- **Takeaway 1 (Groth16 vs. PLONK)**: Groth16 is ~3.4×–6.2× faster to prove (13.17–16.57 ms vs. 57.05–102.38 ms) and ~1.8× faster to verify off-chain (~0.83–0.86 ms vs. ~1.50–1.55 ms), making it the default backend for high-throughput CH batch proving.
- **Takeaway 2 (Stability)**: Sample SD across 60 runs is ~3–5% of the mean for Groth16 and ~2% for PLONK under isolated 12-core pinning and `GOGC=100`.

## 7. Reproduce & Rerun
- **Offline figure from this data**:
  ```bash
  python experiments/plot.py --only ch --out results/ch-figure
  ```
- **Fresh measurement on Linux**:
  ```bash
  GOMEMLIMIT=16GiB taskset -c "$PROOF_CPUS" python experiments/benchmark.py \
    --kind ch --profile paper --threads 12 --out results/new-ch
  ```
