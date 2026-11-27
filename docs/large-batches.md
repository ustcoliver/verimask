# Large record batches

`cmd/record-prove` supports up to 100,000 distinct selected records, with four
CH proofs and one RO proof per record. A batch contains independent requests
of at most 1,024 records with fresh SID and tau values. Object indices restart
within each request. This measures proof generation, without payment proofs,
signatures, network exchange or on-chain settlement.

The adopted three-run 100k measurements are included under `data/paper/records-100k/`.
Run `python scripts/reproduce.py --out results/paper` to validate and export all
three samples and recompute the manuscript statistics without running experiments.
See [archived reproduction](reproduction.md) for the outputs and timing boundaries.

The variable-field experiment continues to use `cmd/batch-prove` and
[batch.py](../experiments/batch.py). The record driver adds a shared RO queue,
lazy GPU input loading, parallel export and VK-only verification. Negative
checks cover changed proofs, roots, rounds, openings, records and requests.

## Allocate CPUs explicitly

Use a native Linux filesystem and inspect `lscpu -e=CPU,NODE,SOCKET,CORE`.
Create `topology.json` with the physical cores, their SMT offset, NUMA nodes,
coordinator CPUs and independent verification worker count. For example, on a
host where cores 2 and 4 have siblings 3 and 5:

```json
{
  "cpu_nodes": {"0": [2, 4]},
  "smt_offset": 1,
  "logical_cpu_budget": 4,
  "coordinator_cpus": [0, 1],
  "verification_workers": 2,
  "max_records": 100000,
  "request_records": 1024
}
```

This is an example allocation, not the paper configuration. The driver checks
SMT siblings and NUMA placement against sysfs. It supports paired SMT layouts
with a constant sibling offset. Coordinator CPUs must be outside the worker
budget. Use at least one record per mixed CPU worker.

The default historical profile reserves 48 physical cores and 96 logical CPUs.
Use an explicit matching profile for comparisons with the archived results.
The storage guard requires 70 GiB free before each run, 60 GiB before export
and 50 GiB while active, plus inode reserves. These full-run safeguards also
apply to small functional checks through this runner.

## Fresh CPU example

Activate the [pinned Linux environment](linux.md), then run:

```bash
python scripts/prepare_record_run.py --out results/record-demo \
  --topology topology.json --records 2
python results/record-demo/validate_deployment.py --root results/record-demo
python results/record-demo/driver/run_ved_100k.py \
  --root results/record-demo --records 2 --repeats 1 --modes cpu
python results/record-demo/driver/report_ved_100k.py --root results/record-demo
```

Preparation builds both native tools, creates synthetic inputs, projects the
four requested objects, generates fresh test keys and exports public verifier
references. It freezes the drivers and hashes binaries, selection, topology,
prepared records and keys. Test Setup is not a production ceremony.

`--cpu-label cpu-96x1` selects one logical CPU per mixed worker;
`--cpu-label cpu-48x2` selects two. The names identify the historical policies;
the actual worker count follows the explicit CPU budget. The default `cpu`
uses the two-thread policy. A resumed campaign must keep the selected policy.

## Real VED inputs

After [preparing monthly VED IMTs](dataset.md), select a deterministic prefix:

```bash
python experiments/select_ved_100k.py --run /data/ved-run \
  --out results/ved-selection.json --count 100000
python scripts/prepare_record_run.py --selection results/ved-selection.json \
  --topology topology.json --out results/ved-100k --prepare-jobs 1
```

Selection checks record IDs and dataset/record positions for uniqueness. Optional
`--verify-prefix` checks an earlier selection. Dataset totals can be checked with
the `--expected-rows`, `--expected-eligible` and `--expected-months` options of
`select_ved_request.py`; they are not hardcoded for other dataset versions.

Preparation reads the selected monthly IMTs without rebuilding their roots. If
all-field inputs already exist for that exact parent selection, pass
`--all-input /data/all-input` to project them instead. Preparation and hashing
are outside generation timing. Large runs require substantial RAM and disk;
the two-record example does not establish a full-scale memory budget.

Run the frozen CPU driver with `--records 100000 --repeats 3 --modes cpu` only
after a bounded check on the allocated host. Existing output directories are
preserved. Use `--resume` only for the same frozen campaign; failed attempts
remain available for inspection.

## Optional GPU and shared RO scheduling

[setup_gpu.py](../scripts/setup_gpu.py) builds both `batch-prove-gpu` and
`record-prove-gpu` from the pinned dependencies and patches. Add these options
when preparing a fresh record run:

```bash
--gpu-binary .tools/gpu-build/record-prove-gpu \
--gpu-install .tools/gpu-build/install
```

Run `run_ved_100k.py --modes gpu` to use the shared single-GPU policy. Eight
GPU RO workers each require two NUMA-local CPU threads. Remaining CPU workers
generate CH proofs, then claim RO tasks from the same locked queue. Allocation
checks reject insufficient CPU capacity. UUIDs, claims and actual CPU/GPU RO
coverage are recorded. The driver selects an idle visible GPU and fixes it for
that run. It never falls back to CPU for GPU-designated workers.

`gpu1-local` is the static NUMA-local comparison; select it with
`--single-gpu-label gpu1-local` in a separate output directory. A shared policy
does not imply a speedup. Preserve the same input, CPU budget, GPU and NUMA
placement and compare repeated measurements in reverse order.

For a small static/shared comparison, prepare 32 records and use one repeat:

```bash
python results/record-demo/driver/run_ved_shared_ro.py \
  --root results/record-demo --records 32 --repeats 1 --gpu-uuid "$GPU_UUID"
```

The root must be prepared with GPU support and at least 32 records. Set
`"gpu_workers": 2` in the topology to use two GPU workers per card for a small
check; omitting this field preserves each paper policy's worker count. Reserve
at least two SMT pairs for those workers and additional pairs for CH. Every
measurement still uses the full verification and evidence checks. The summary
reports the actual CPU and GPU RO counts; a tiny run may finish before CPU
workers claim any RO work. This is not evidence of a performance improvement.

GPU allocation and administrator-level device isolation are managed outside
this repository. Pass the allocated UUID explicitly. The driver probes it before
each run and never stops foreign jobs. CPU/GPU comparison runs use the same
records, keys, allocation and UUID; repeated pairs reverse their order.

## Acceptance and retained evidence

Generation begins after loading and warmup at a common start barrier. All
workers finish generation before parallel verification/export. A separate
process loads only public verifier material and checks every proof, source,
request link, output and opening. Summaries separate these phases; overlapping
CH/RO intervals must not be added.

Each accepted run pins every proof's SHA-256, all logs, timings, CPU/memory
samples, verification results and negative checks. It retains one proof per CH
circuit, one RO proof and the negative proof, then reclaims the other generated
proof files. Inputs, keys, failed attempts and archived paper measurements are
preserved. Cleanup receipts support rechecking after an interruption.
Failed and incomplete campaigns return nonzero exit codes.

This port covers standalone CPU and single-GPU record batches. The internal
multi-host calibration/deployment and nightly launch tools are not public
reproduction entry points. The inherited optional `multi` mode requires an
explicit SSH peer and peer root and refuses new batches above 4,096 records.
It is not the calibrated two-host 100k workflow.

Timed/nightly startup, personal SSH deployment and general server management
are outside this artifact. Reduced record counts and repeats are sufficient for
bounded functional checks. Keep the independent verifier, negative checks,
timing boundaries and request-limit tests enabled. Existing adopted paper
results do not need to be regenerated to validate these scripts.
