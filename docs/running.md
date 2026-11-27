# Run, collect and plot experiments

The entry point is `scripts/run_experiments.py`. It checks the selected
environment, runs the maintained drivers, checks their completion reports and
writes a combined measurement index. All commands run from the repository root.
Output goes to a new `results/` directory or a new directory outside the source.
All Python artifact writers resolve output paths before writing and reject
`data/paper/`, its descendants and symlink aliases. Linux experiment runners
report an explicit platform error before accessing Linux-only CPU interfaces.

## Gas on a local Linux machine

Activate the [pinned environment](linux.md), then run:

```bash
python scripts/doctor.py --suite gas
python scripts/run_experiments.py gas --out results/gas --plots
```

This includes both payment algorithms, signed protocol/Foundry acceptance,
generic Groth16/PLONK verification costs (defaulting `--ch-index 1` in
`cmd/verification-fixture` to match the 5-input CH circuit in Table III) and
complete normal-session receipts. Receipts, trace decompositions and settlement
checks stay in their component directories. The combined plot shows the two
payment algorithms explicitly. The suite uses local synthetic accounts and does
not broadcast public-network transactions. Archived native EraVM and Ethereum
paper results are reproduced by [the offline and Anvil replay workflows](reproduction.md).

To include the separately acquired FairSwap/OptiSwap templates:

```bash
python scripts/run_experiments.py gas --out results/gas-with-baselines --plots \
  --include-baselines --legacy-solc .tools/bin/solc-0.4.26
```

Install the historical compiler with `setup_linux.py --legacy-solc` first.
Baseline sources are pinned and stored only in the ignored results directory.
Normal transactions are measured; wrong-root diagnostics preserve the original
contracts' observed failure rather than claiming a successful dispute baseline.

Add `--include-zkmarket` to acquire and measure the corrected zkMarket adaptation.
This optional component needs Rust 1.95.0 and Solidity 0.8.2. It uses the suite's
normal-round grid and repeat count, checks real delivery and redemption, and
adds a measured zkMarket series to the collected plot inputs. The standalone
driver retains the full 20--100-purchase paper profile. See [zkMarket](zkmarket.md)
for its exact source patch, excluded initialization costs and compiler options.

## Performance on a Linux GPU machine

Prepare the optional [CUDA build](experiments.md#optional-gpu) once, then select
the allocated physical GPU and host CPUs:

```bash
export CUDA_VISIBLE_DEVICES=1
python scripts/run_experiments.py performance \
  --gpu-binary .tools/gpu-build/batch-prove-gpu \
  --cpus 0,1,2,3,4,5,6,7 --out results/performance
```

Use CPU IDs available on that host; arrange SMT siblings and NUMA placement as
needed. GPU IDs are logical indices after `CUDA_VISIBLE_DEVICES` is applied.
The runner infers the ICICLE library/backend directories from the standard
build layout and checks dynamic library resolution before measuring.

The suite includes single-proof CH/RO measurements on Groth16/PLONK, record
scaling and field scaling. CPU serial/parallel modes and CUDA RO proving use
the same batch plan within each repeat. Independent native verification and
request/output negative cases must pass. Without `--gpu-binary`, it runs the
CPU modes. A CPU-only performance run does not require Foundry or CUDA.

The standard-library runner supports Python 3.10+ on the GPU host. Plotting is
optional so the GPU host does not need the plotting environment. To render on
that host with the pinned Python 3.13 environment, add `--plots`. Alternatively,
copy the collected summaries and `plot-inputs.json` to the plotting machine,
retaining their directory layout, and run:

```bash
python experiments/plot.py --config results/performance/plot-inputs.json \
  --auto-axes --out results/performance-figures
```

The plot configuration references only summary files, not private witnesses,
keys or cached trees. Source preparation and optional GPU compilation are
outside the measured proof-generation window.

## Workloads and custom data

`experiments/configs/check.json` selects the bounded execution-check workloads.
It uses two repeats to retain sample statistics; one invocation runs each
configured group once. This is the final packaging/environment check, not a
repetition of the full paper campaigns.

Copy and edit this configuration to change size grids or repeat counts. Supply
`--config` to use it. Use `--custom-input` for the documented JSON layout, or
`--selection` with `--all-input` for a previously prepared dataset. These options
do not require rebuilding accepted input data. A complete editable example is
in [examples](../examples/README.md).

The original full paper settings and individual drivers remain documented in
[experiments](experiments.md). Those long-running profiles are for new complete
measurements. Existing adopted samples, receipts and reports provide the paper
results and can be plotted offline without rerunning the experiments.

Use `--dry-run` to print the exact command plan without checking tools, writing
files or running experiments:

```bash
python scripts/run_experiments.py performance --out results/planned --dry-run
```

## Collected output

- `run.json`: configuration, exact commands, source hashes, completion and failures.
- `environment.json`: tool, library, platform and device checks for this suite.
- `measurements.csv`: collected measured values, units, sample counts and sources.
- `plot-inputs.json`: portable configuration for plotting these new measurements.
- `logs/`: one log per component command.
- Component directories: all original raw measurements, receipts and verification reports.

Keep component private state private. Failed commands leave `complete: false`
and their logs. New measurements never overwrite `data/paper/`.
