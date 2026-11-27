# New measurements and custom data

Run from the repository root in the pinned environment. All output directories
must be new. The smoke settings test execution and result handling; they do not
estimate paper performance on a different machine.

Use [the suite entry point](running.md) for a complete run with environment
checks and collected outputs. The commands below expose individual experiments
and the full paper profiles.

## Single-proof CPU experiments

```bash
python experiments/benchmark.py --profile smoke --out results/proofs
python experiments/plot.py --only ch ro \
  --ch-summary results/proofs/ch/summary.json \
  --ro-summary results/proofs/ro/summary.json \
  --auto-axes --out results/proof-figures
```

`--profile paper` uses three blocks, twenty measured samples and three unmeasured
warmups per block and circuit. CH covers range, subset and string conditions on
both backends. RO covers maximum depths 10, 12, 14, 16, 18 and 20, with four
joint objects and three candidate roots. `--kind ch` or `--kind ro` runs one group.
`--threads 12` fixes GOMAXPROCS; use `taskset` for an explicit CPU affinity.

Preparation compiles circuits and generates test keys and eight witnesses per
configuration. The measurement process reads pinned caches, times only Prove,
verifies each result and rejects an altered public vector. It reports setup/key
sizes separately. Source hashes, GC counters, every sample and commands remain
in the output. New setup is local test material, not a production ceremony.

## Batch CPU experiments

For the maintained large-record driver, shared RO queue, resource collection and
acceptance with proof retention, see [large record batches](large-batches.md).

```bash
python experiments/batch.py --out results/records
python experiments/batch.py --kind fields --sizes 3 6 --records 2 \
  --out results/fields
python experiments/plot.py --only records fields \
  --records-summary results/records/summary.json \
  --fields-summary results/fields/summary.json \
  --auto-axes --out results/batch-figures
```

The default builds a small synthetic IMT and compares serial and parallel CPU
generation with two repeats. Each record has fresh CH openings and one joint RO
proof. A separate verifier process loads only verification keys for cryptographic
acceptance, then checks request links, source values, outputs and openings. It
also rejects an invalid proof, wrong roots, wrong round and wrong opening.

Use `--cpus 0,1,2,3 --workers 2` to allocate available logical CPUs explicitly.
Workers split that budget; parallel workers have disjoint affinity sets. Every
worker loads and warms its circuit before a shared generation gate. Proofs are
held until every worker finishes generation, then verified and exported.

The paper record sizes are `64 128 256 384 512 640 768 896 1024`; the field counts
are `3 6 9 12 16 20 22`, with 512 fixed records. Both campaigns use ten repeats,
48 physical cores / 96 threads, and the configurations described below. Full
runs generate hundreds of thousands of proofs; provision RAM and disk before
starting. The adopted paper measurements are already included. These full
profiles are available when new complete measurements are needed.

`--profile paper` selects these full grids, ten repeats and the original worker
policies. It requires the full VED `--selection`/`--all-input`, a GPU binary and
an explicit list of 96 logical CPUs covering 48 physical cores. For example,
after allocating a suitable host and defining its ordered `PAPER_CPUS` list:

```bash
python experiments/batch.py --profile paper --kind records \
  --selection /data/ved-run/selection.json --all-input /data/ved-run/all-input \
  --cpus "$PAPER_CPUS" --gpu-binary .tools/gpu-build/batch-prove-gpu \
  --out results/paper-record-measurements
```

Use `--kind fields` for the fixed-512-record field grid. CPU IDs are a local
allocation, not a portable hardware assumption. Preserve sibling-pair ordering
and NUMA placement when comparing with the original host.

## Custom input

For your own values, use the JSON layout emitted at `results/records/input/input.json`:

```bash
python experiments/batch.py --custom-input my-data.json --sizes 1 2 \
  --out results/my-records
```

The input is `{ "schema": <Schema>, "datasets": [<Dataset>, ...] }`, matching
the exported Go types. Numeric values are exact signed fixed-point integers.
`Value.Bytes` uses JSON base64. The current batch adapter expects 22 numeric
fields, with latitude, longitude and speed at zero-based positions 4, 5 and 6,
and vehicle type as the first byte-string attribute (`EV` or `PHEV`). Speed uses
scale `10^14`; coordinates use `10^10`. Speed is constrained to 20..80 km/h;
coordinate outputs use quantum `10^6`, retaining four decimal places with floor
rounding, including negative longitude. Additional fields use observed numeric
bounds with identity output. Field order starts `6,4,5`, then the remaining
positions in ascending order.

Map another dataset explicitly to this adapter, or use the general `circuits`
API to define another Schema and request. The batch CLI does not infer units,
missing values, column meanings or arbitrary request policies. Each custom
ingestion builds fresh salted roots; these are not the full VED paper roots.

For real VED, first follow [dataset preparation](dataset.md), then supply
`--selection <run>/selection.json --all-input <run>/all-input` instead of custom
ingestion. Every experiment writes its own projected selection and keys.

## Optional GPU

```bash
python scripts/setup_gpu.py --out .tools/gpu --prepare-only
```

This downloads checksum-verified gnark 0.16.4 and ICICLE wrapper/runtime 3.2.2,
copies them locally and applies exact patches. The gnark patch waits for device
cleanup and destroys an NTT stream. The runtime patch serializes allocation/free
tracking to avoid address-reuse races. Each changed file has before/after hashes
in `environment/gpu/patches.json`. No absolute module replacement is committed.

On a CUDA machine, use a fresh directory and omit `--prepare-only`. The command
builds BN254 ICICLE libraries and a separate `batch-prove-gpu` executable. It
records compiler, toolkit, driver and build logs. For actual GPU measurement:

```bash
export LD_LIBRARY_PATH="$PWD/.tools/gpu-build/install/lib:${LD_LIBRARY_PATH:-}"
export ICICLE_BACKEND_INSTALL_DIR="$PWD/.tools/gpu-build/install/lib/backend"
export ICICLE_MSM_MAX_WINDOW=12
python experiments/batch.py --modes serial parallel gpu \
  --gpu-binary .tools/gpu-build/batch-prove-gpu --gpu-workers 1 \
  --cpus 0,1,2,3,4,5 --out results/gpu-smoke
```

Build `.tools/gpu-build` first using `setup_gpu.py --out .tools/gpu-build`.
GPU mode handles RO on CUDA and CH on CPU. Missing CUDA devices fail explicitly.
The CPU binary cannot silently serve as a GPU prover. The paper uses eight RO
workers with two threads each, remaining CH workers with one thread each, and
MSM window 12. CPU paper workers use 48 mixed workers with two threads each,
except record size 64, which uses 16 CH and 32 RO workers with two threads each.
Reproduce this resource policy explicitly rather than assuming a machine has
the paper's CPU topology. Small fresh GPU runs, concurrent workers and independent
native verification pass; the full paper campaigns are separate long-running runs.

The build defaults to `cc` and `c++`, honors `CC`/`CXX`, and accepts explicit
`--cc`/`--cxx`. It disables upstream's automatic compiler switch so the selected
host compiler is used consistently. GCC 11.4.0 and CMake 3.22.1 are validated.
The standard-library setup/batch drivers also run on Python 3.10.12; plotting
uses the pinned Python 3.13.5 environment.

Set `CUDA_VISIBLE_DEVICES` to select allocated hardware. For example, physical
GPU 1 becomes logical device 0 with `CUDA_VISIBLE_DEVICES=1`. `--device` uses the
logical index within that visible set. Negative and out-of-range indices fail
explicitly instead of entering the prover.
