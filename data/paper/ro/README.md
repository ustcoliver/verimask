# Root-Obfuscation (RO) Single-Proof Measurements

## 1. Paper Target & Purpose
- **Paper target**: RO proof-generation figure (`ro-proof-generation`) and `tables/proof-key-preparation.csv`.
- **Purpose**: Measure circuit size, proving time, verification time, and key sizes for the Root-Obfuscation (RO) circuit across six IMT tree depths (`10, 12, 14, 16, 18, 20`) under Groth16 and PLONK.

## 2. Environment & Hardware
- **Host class**: Linux x86_64 server (Ubuntu 22.04), using **12 allocated physical CPU cores** on a single NUMA socket (one logical CPU per core via `taskset`).
- **Toolchain**: Go 1.26.8 (`GOAMD64=v1`, `CGO_ENABLED=0`), `gnark` 0.16.4 (BN254).
- **Execution mode**: CPU-only single-proof benchmark (`GOMAXPROCS=12`, `GOMEMLIMIT=16GiB`, `GOGC=100`).

## 3. Workload & Configuration
- **Circuits**: Joint RO circuit with **4 joint objects** and **3 candidate roots** across depths `10, 12, 14, 16, 18, 20`, evaluated on both `groth16` (R1CS) and `plonk` (SCS).
- **Sampling protocol**: Each `(backend, depth)` configuration uses **3 independent processes × 20 measured samples = 60 samples** (`n = 60`), with 3 unmeasured warmups per block and frozen cached inputs/keys.
- **Total raw rows**: 12 configurations × 60 samples = **720 rows** in `samples.csv`.

## 4. Measurement Boundary
- **Included**: Only the backend `Prove` call wall-clock time (`prove_ns`) and `Verify` call time (`verify_ns`).
- **Excluded**: Circuit compilation (`compile_ms`), trusted/universal setup (`setup_ms`), disk key loading, witness generation, and proof serialization.

## 5. Files & Schema
- `samples.csv`: Raw per-sample records (`id`, `block`, `sample`, `prove_ns`, `verify_ns`, GC counters).
- `summary.json`: Aggregated statistics per `(backend, depth)` (`constraints`, `compile_ms`, `setup_ms`, `pk_bytes`, `vk_bytes`, `ccs_bytes`, plus `prove` and `verify` summary statistics and `prove_blocks`).
- All file byte lengths and SHA-256 digests are pinned in `../manifest.json`.

## 6. Key Results & Takeaways
| Configuration | Constraints | Prove Mean ± SD (ms) | Verify Mean (ms) |
| --- | ---: | ---: | ---: |
| `groth16_new_ro10` | 7,012 | 45.56 ± 1.10 | 0.90 |
| `groth16_new_ro12` | 7,762 | 50.69 ± 1.31 | 0.89 |
| `groth16_new_ro14` | 8,512 | 63.72 ± 1.92 | 0.89 |
| `groth16_new_ro16` | 9,262 | 57.97 ± 2.06 | 0.91 |
| `groth16_new_ro18` | 10,012 | 60.33 ± 1.91 | 0.91 |
| `groth16_new_ro20` | 10,762 | 62.47 ± 1.89 | 0.90 |
| `plonk_new_ro10` | 11,359 | 160.07 ± 3.12 | 1.68 |
| `plonk_new_ro12` | 12,573 | 161.94 ± 2.38 | 1.69 |
| `plonk_new_ro14` | 13,787 | 164.29 ± 3.08 | 1.73 |
| `plonk_new_ro16` | 15,001 | 167.63 ± 3.21 | 1.72 |
| `plonk_new_ro18` | 16,215 | 169.18 ± 2.92 | 1.70 |
| `plonk_new_ro20` | 17,429 | 299.91 ± 3.88 | 1.76 |

- **Takeaway 1 (Sub-linear wall-time growth with depth)**: Constraint counts grow linearly with tree depth (+375 R1CS constraints per 2 levels), while verification time stays nearly constant (~0.90 ms for Groth16, ~1.70 ms for PLONK).
- **Takeaway 2 (FFT/domain step at depth 20 for PLONK)**: PLONK proving jumps from 169.18 ms (depth 18, 16,215 constraints) to 299.91 ms (depth 20, 17,429 constraints) when the constraint count crosses the next power-of-two NTT domain boundary ($2^{14} = 16,384$).

## 7. Reproduce & Rerun
- **Offline figure from this data**:
  ```bash
  python experiments/plot.py --only ro --out results/ro-figure
  ```
- **Fresh measurement on Linux**:
  ```bash
  GOMEMLIMIT=16GiB taskset -c "$PROOF_CPUS" python experiments/benchmark.py \
    --kind ro --profile paper --threads 12 --out results/new-ro
  ```
