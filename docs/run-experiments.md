# Running Experiments and CLI Parameter Reference

All commands run from the repository root after activating the pinned environment ([setup.md](setup.md)). Every runner writes to a **new** output directory (defaulting to a timestamped folder under `results/` if `--out` is omitted) and never overwrites `data/paper/`.

## Quickstart (Default Quick-Check Config, `repeats = 2`)

```bash
python scripts/run_experiments.py gas --plots
python scripts/run_experiments.py performance --plots
python experiments/benchmark.py
python experiments/batch.py
```

By default, `experiments/configs/check.json` and `experiments/batch.py` (`smoke` profile) use **`repeats = 2`** and small synthetic sizes so reviewers can verify end-to-end execution with sample statistics in a few minutes on a standard Linux CPU machine.

## Quick Check vs. Full Paper Profile

| Paper Figure / Table | Default Quick Check (`repeats = 2`) | Full Paper Profile |
| --- | --- | --- |
| CH / RO single-proof (`ch`, `ro`) | `benchmark.py` (~1–2 min, synthetic, CPU) | `benchmark.py --profile paper --threads 12` (60 samples/cfg, 12 cores) |
| VED record scaling (`records`) | `batch.py --kind records` (~1 min, sizes `1, 2`) | `batch.py --profile paper --kind records` (9 sizes × 10 repeats, 96 threads + RTX 4090) |
| VED field scaling (`fields`) | `batch.py --kind fields` (~1 min, fields `3, 6`) | `batch.py --profile paper --kind fields` (7 counts × 10 repeats, 96 threads + RTX 4090) |
| 100k-record VED (`records-100k`) | Small synthetic check (see [large-batches.md](large-batches.md)) | 100,000 records × 3 repeats (500k proofs/run, ≥70 GiB disk, RTX 4090) |
| Table III, Table IV & Figure 9 (`gas`, `settlement`) | `run_experiments.py gas --plots` (~3–5 min, local Anvil) | Exact archived replay: `scripts/replay_gas.py --render-tables` (~1 min) |

---

## 1. Unified Suite Runner (`scripts/run_experiments.py`)

Runs the full Gas or performance suite, checks environment tools, collects `measurements.csv`, and optionally renders plots.

```bash
python scripts/run_experiments.py gas --plots
python scripts/run_experiments.py performance --plots --gpu-binary .tools/gpu-build/batch-prove-gpu --cpus 0,1,2,3,4,5,6,7
```

| Flag | Default | Description |
| --- | --- | --- |
| `suite` (positional) | required | `gas` or `performance` |
| `--config` | `experiments/configs/check.json` | Suite grid and repeat config JSON (`repeats: 2` by default) |
| `--out` | `results/<suite>-<timestamp>` | New output directory under `results/` or outside the repo |
| `--cpus` | first 4 (CPU) or 8 (GPU) CPUs | Comma-separated logical CPU IDs for performance suite |
| `--workers` | `4` | Parallel CPU worker count |
| `--gpu-binary` | `None` | Path to `.tools/gpu-build/batch-prove-gpu` to enable GPU mode |
| `--gpu-workers` | `2` | Concurrent GPU RO workers |
| `--device` | `0` | Logical CUDA device index within `CUDA_VISIBLE_DEVICES` |
| `--selection` / `--all-input` | `None` | Prepared VED selection JSON and input directory |
| `--custom-input` | `None` | Custom datasets JSON (see [examples/README.md](../examples/README.md)) |
| `--include-baselines` | `False` | Also measure FairSwap/OptiSwap (requires `--legacy-solc`) |
| `--include-zkmarket` | `False` | Also measure adapted zkMarket (requires Rust 1.95.0 & solc 0.8.2) |
| `--plots` | `False` | Render figures into `<out>/figures`; otherwise write `plot-inputs.json` |
| `--skip-doctor` | `False` | Bypass `doctor.py` preflight failure (recorded in `run.json`) |
| `--dry-run` | `False` | Print planned commands without running or writing files |

---

## 2. Single-Proof CH & RO Benchmarks (`experiments/benchmark.py`)

Reproduces the CH and RO single-proof generation figures:

```bash
python experiments/benchmark.py --kind ch
python experiments/benchmark.py --kind ro --profile paper --threads 12 --out results/new-ro
```

| Flag | Default | Description |
| --- | --- | --- |
| `--out` | `results/benchmark-<timestamp>` | New output directory |
| `--kind` | `both` | `ch`, `ro`, or `both` |
| `--profile` | `smoke` | `smoke` (small fast run) or `paper` (3 blocks × 20 samples = 60/cfg) |
| `--threads` | `min(12, available_cpus)` | `GOMAXPROCS` value |
| `--skip-doctor` | `False` | Bypass `doctor.py` preflight check |

---

## 3. VED Record & Field Scaling (`experiments/batch.py`)

Reproduces the VED record-scaling (`--kind records`) and field-scaling (`--kind fields`) figures:

```bash
python experiments/batch.py --kind records
python experiments/batch.py --kind fields
```

| Flag | Default | Description |
| --- | --- | --- |
| `--out` | `results/batch-<kind>-<timestamp>` | New output directory |
| `--kind` | `records` | `records` (scale record count) or `fields` (scale field count) |
| `--profile` | `smoke` | `smoke` (`repeats=2`, tiny sizes) or `paper` (full grid, `repeats=10`, 96 CPUs + GPU) |
| `--sizes` | `[1, 2]` / `[3, 6]` (`smoke`) | Explicit list of record counts or field counts |
| `--records` | `2` (`smoke`) / `512` (`paper`) | Fixed record count when `--kind fields` |
| `--repeats` | `2` (`smoke`) / `10` (`paper`) | Number of repeats per `(size, mode)` (minimum `2`) |
| `--modes` | `["serial", "parallel"]` (`smoke`) | Subset of `serial`, `parallel`, `gpu` |
| `--cpus` | first 4 available CPUs | Ordered comma-separated logical CPU IDs |
| `--workers` | `2` (`smoke`) / `48` (`paper`) | Parallel CPU workers |
| `--gpu-binary` | `None` | Path to `batch-prove-gpu` for `gpu` mode |
| `--gpu-workers` | `1` (`smoke`) / `8` (`paper`) | Concurrent GPU RO workers |
| `--device` | `0` | Logical CUDA device index |
| `--selection` / `--all-input` | `None` | Prepared VED inputs (required for `--profile paper`) |
| `--custom-input` | `None` | Custom JSON input |
| `--timeout` | `1800` | Per-run timeout in seconds |
| `--skip-doctor` | `False` | Bypass `doctor.py` preflight check |

---

## 4. Archived Gas Replay & Local Gas Measurements

- **Byte-exact Anvil 1.8.5 replay (Table III, Table IV, Figure 9 & 277 batch + 4 cold-start Sepolia receipts)**:
  ```bash
  python scripts/replay_gas.py --out results/gas-replay --render-tables
  ```
  Flags: `--out` (required), `--data` (`data/paper`), `--anvil` (`anvil`), `--sepolia-rpc` (optional read-only RPC check), `--skip-anvil`, `--render-tables`.
- **Fresh local verification Gas (`scripts/measure_verification.py`)**:
  Flags: `--out` (required), `--solc` (`solc`), `--ch-index` (`1`, matching Table III 5-input CH).
- **Fresh local normal-session Gas (`scripts/measure_chain.py`)**:
  Flags: `--accepted` (required `run_protocol.py` output), `--out` (required), `--algorithm` (`keccak256`), `--rounds` (`[1, 3]`), `--repeats` (`2`).
