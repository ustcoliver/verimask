# Reproduce the archived paper results

Activate the [pinned Linux environment](linux.md), then run:

```bash
python scripts/reproduce.py --out results/paper
```

This command performs numerical and receipt checks, writes CSV/LaTeX table
fragments, renders readable PNG and PDF table images under `table-images/`, and
draws PDF, SVG and PNG figures. It does not generate new proofs, download VED,
run a blockchain client or require a GPU.

To also replay every archived Ethereum transaction (Table III verification
traces, Table IV protocol operations and Figure 9 normal sessions) on local
Foundry Anvil 1.8.5 and re-verify the 277 archived 2026-11-27 zkSync Era Sepolia batch receipts plus 4 cold-start deployment receipts:

```bash
python scripts/replay_gas.py --out results/gas-replay --render-tables
```

You can also render readable PNG/PDF images from any table CSV or reviewer
output directory using:

```bash
python experiments/render_tables.py --input results/gas-replay --out results/gas-replay-images
python experiments/render_tables.py --csv path/to/any-table.csv --out results/csv-image
```

Add `--sepolia-rpc https://sepolia.era.zksync.dev` for optional read-only
public RPC receipt checks (chain ID 300, no private key required).

The adopted data and existing experiment reports are the evidence for the paper
results. Repeating the full campaigns is not required to use this artifact.
The [Gas/performance suites](running.md) check the organized code and environment
with new bounded workloads; they do not replace the adopted measurements.

## Collect fresh Table IV samples

Run these commands from the VeriMask checkout in the
[pinned Linux environment](linux.md). Use new output directories. The commands
generate proofs, signatures, transactions and receipts inside this checkout.

### Ethereum on local Anvil

```bash
RUN=results/table-iv-fresh
python scripts/run_protocol.py --algorithm keccak256 --solc "$PWD/.tools/bin/solc" \
  --out "$RUN/accepted"
python scripts/measure_chain.py --accepted "$RUN/accepted" --algorithm keccak256 \
  --rounds 20 40 60 80 100 --repeats 3 --out "$RUN/normal"
python scripts/measure_table_iv.py ethereum --accepted "$RUN/accepted" \
  --normal "$RUN/normal" --out "$RUN/ethereum"
```

The driver measures the eight Table IV operations across three repeats of the
three-round normal, invalid CH proof, invalid RO proof, wrong data opening,
and last-round refused payment cases. It uses the Cancun deployment receipts
from the normal-session measurements and replays the normal settlement
transactions under Osaka for the Table IV four-transaction settlement total.
It also reports the seller's incremental cost for refusal at round 100 and
the corresponding Groth16 verification breakdowns.

### Native EraVM and public zkSync Era Sepolia

Install the native compiler pair with the `--eravm` option in
[Linux setup](linux.md). Compile using the verifier generated above.

```bash
python scripts/compile_eravm.py --out "$RUN/native" \
  --zksolc .tools/bin/zksolc --solc .tools/bin/solc-zksync \
  --payment-verifier "$RUN/accepted/keccak256/payment-suite/PaymentVerifier.sol"
```

To check native deployment, proof verification, dispute and settlement
transactions locally, put `anvil-zksync` 0.6.10 on PATH. The local preflight uses
its built-in test accounts and completes one three-round repeat.

```bash
python scripts/measure_table_iv.py native-local --preflight \
  --accepted "$RUN/accepted" --native-build "$RUN/native" \
  --out "$RUN/native-local"
```

For fresh public testnet measurements, set `VERIMASK_SEPOLIA_TEST_KEY` in the
environment to the private key of a funded, dedicated Era Sepolia test account.
Set `SEPOLIA_RPC` to a chain-300 HTTPS RPC endpoint and `FEE_LIMIT_WEI` to the
maximum transaction fees for the campaign in wei. The sender also funds two
temporary protocol participants.

```bash
python scripts/measure_table_iv.py sepolia --accepted "$RUN/accepted" \
  --normal "$RUN/normal" --native-build "$RUN/native" --rpc "$SEPOLIA_RPC" \
  --fee-limit-wei "$FEE_LIMIT_WEI" --out "$RUN/sepolia"
```

This sends transactions to the public testnet. The mode and receipt provenance
are recorded with the outputs. `table-IV-batch-operations.csv` uses the
deployment receipts from the new batch. For `table-IV-operations.csv`, the
driver requires a first-publication receipt for the exact bytecode of each
contract. It selects a matching deployment from the current batch, the paper
archive, or an earlier complete Sepolia run supplied with
`--cold-start-from <directory>`. Missing bytecodes are listed in
`cold-start-deployments.json`. Fresh bytecode and the testnet's current state
can change the measured Gas. See
[deployment provenance and expected variance](#zksync-era-sepolia-deployment-provenance-and-expected-variance)
for the adopted values.

Each target records transaction inputs and receipts under `node/` and
operation samples in `samples.json`. The commands write fresh results to the
selected output directories. Run `replay_gas.py` above to verify the original
paper receipts and regenerate their tables.

## Run new proof-performance measurements

Run the following commands from the repository root in the
[pinned Linux environment](linux.md). Use new output directories and retain
every repeat. The order follows the proof experiments in the paper's Performance
Analysis section. The [bounded performance suite](running.md#performance-on-a-linux-gpu-machine)
can check the installation before the paper workloads.

### 1. Constraint-hash proof

Choose 12 allocated physical cores on one CPU socket, one logical CPU per core,
and set `PROOF_CPUS` to their comma-separated logical CPU IDs. The driver builds
`cmd/benchmark`, prepares the test caches and reports 60 measurements per
circuit/backend. Each result includes proving and verification times.

```bash
GOMEMLIMIT=16GiB taskset -c "$PROOF_CPUS" python experiments/benchmark.py \
  --kind ch --profile paper --threads 12 --out results/new-ch
```

Compare `results/new-ch/ch/summary.json` with `data/paper/ch/summary.json`
for the range, subset and string conditions on both backends. The archived
single-proof measurements each used three independent processes with 20 samples
and reused their frozen inputs. This driver prepares fresh test inputs and runs
three blocks of 20 samples for each configuration.

### 2. Root obfuscation proof

Use the same 12-core allocation and run the six tree depths on both backends.

```bash
GOMEMLIMIT=16GiB taskset -c "$PROOF_CPUS" python experiments/benchmark.py \
  --kind ro --profile paper --threads 12 --out results/new-ro
```

Compare `results/new-ro/ro/summary.json` with `data/paper/ro/summary.json`
for depths 10, 12, 14, 16, 18 and 20.

### 3. Batch proof generation by VED record count

Use the real VED `selection.json` and `all-input/` from
[VED data preparation](dataset.md). Set `VED_RUN` to their parent directory
and `PAPER_CPUS` to the ordered logical CPU IDs for the allocated 48 physical
cores and their SMT siblings. Set `GPU_UUID` to the allocated GPU. Use the
existing GPU build or build it once with `setup_gpu.py`.

```bash
export CUDA_VISIBLE_DEVICES="$GPU_UUID"
python scripts/setup_gpu.py --out .tools/gpu-build
export LD_LIBRARY_PATH="$PWD/.tools/gpu-build/install/lib:${LD_LIBRARY_PATH:-}"
export ICICLE_BACKEND_INSTALL_DIR="$PWD/.tools/gpu-build/install/lib/backend"
export ICICLE_MSM_MAX_WINDOW=12
python experiments/batch.py --profile paper --kind records \
  --selection "$VED_RUN/selection.json" --all-input "$VED_RUN/all-input" \
  --cpus "$PAPER_CPUS" --gpu-binary .tools/gpu-build/batch-prove-gpu \
  --out results/new-ved-records
```

Expect 270 measurements with ten repeats per size and mode. Check the
independent verification results and compare `results/new-ved-records/summary.json`
with `data/paper/records/scaling-summary.json`.

### 4. Proof generation with more VED fields

Use the same VED inputs, GPU build and CPU allocation as in step 3. The
`fields` profile fixes the batch at 512 records.

```bash
python experiments/batch.py --profile paper --kind fields \
  --selection "$VED_RUN/selection.json" --all-input "$VED_RUN/all-input" \
  --cpus "$PAPER_CPUS" --gpu-binary .tools/gpu-build/batch-prove-gpu \
  --out results/new-ved-fields
```

Expect 140 measurements with ten repeats per field count and mode. Check the
independent verification results and compare `results/new-ved-fields/summary.json`
with `data/paper/fields/field-summary.json`.

### 5. Batch proof generation on 100,000 VED records

Set `TOPOLOGY` to a topology JSON for the paper's 48-core, 96-thread budget and
`GPU_UUID` to the allocated GPU. The
[large batch guide](large-batches.md) describes the topology fields, the small
execution check and the storage requirements. `VED_RUN` points to the prepared
monthly VED trees. Make the same GPU visible to CUDA when running the driver.

```bash
export CUDA_VISIBLE_DEVICES="$GPU_UUID"
python experiments/select_ved_100k.py --run "$VED_RUN" \
  --out results/new-ved-selection.json --count 100000
python scripts/prepare_record_run.py --selection results/new-ved-selection.json \
  --topology "$TOPOLOGY" --out results/new-ved-100k \
  --gpu-binary .tools/gpu-build/record-prove-gpu --gpu-install .tools/gpu-build/install
python results/new-ved-100k/validate_deployment.py --root results/new-ved-100k
python results/new-ved-100k/driver/run_ved_100k.py --root results/new-ved-100k \
  --records 100000 --repeats 3 --modes gpu --single-gpu-label gpu1-shared-ro-1t \
  --gpu-uuid "$GPU_UUID"
python results/new-ved-100k/driver/report_ved_100k.py --root results/new-ved-100k
```

Check completion, independent verification and all six negative cases in each
of the three runs. Compare generation time, throughput, CPU utilization and
verification time with `data/paper/records-100k/summary.json`.

### Plot the new timing figures

From the plotting environment, draw the four timing figures from steps 1–4.

```bash
python experiments/plot.py --only ch ro records fields --auto-axes \
  --ch-summary results/new-ch/ch/summary.json \
  --ro-summary results/new-ro/ro/summary.json \
  --records-summary results/new-ved-records/summary.json \
  --fields-summary results/new-ved-fields/summary.json \
  --out results/new-proof-figures
```

## Archived inputs and outputs

| Output | Archived inputs | Aggregation |
| --- | --- | --- |
| CH generation | `ch/summary.json`, `ch/samples.csv` | 60 samples per configuration, mean and sample SD |
| RO generation | `ro/summary.json`, `ro/samples.csv` | 60 samples per configuration, mean and sample SD |
| VED record scaling | `records/scaling-summary.json` | Nine sizes, three modes, ten repeats |
| VED field scaling | `fields/field-summary.json` | Seven field counts, two modes, ten repeats, 512 records |
| VED 100k records | `records-100k/measurements.json`, `summary.json`, `provenance.json` | All three runs, mean and sample SD; recorded independent verification and six negative checks |
| Normal-session Gas | `settlement/plot-data-measured.json`, `settlement/zkmarket-receipts.json` and supporting measurements | Mean and measured range for all four schemes |
| Verification breakdown | `gas/verification-samples.json` | Median of three transactions per circuit/backend |
| On-chain operations | `gas/operation-receipts.json`, `gas/settlement-samples.json` | Observed minimum and maximum |

All paths in this table are relative to `data/paper/`. Its manifest pins file
lengths and SHA-256 digests. `provenance.json` records original input fingerprints,
the manuscript snapshot and transformations used to export bounded public data.
Archive identifiers are provenance labels, not required local paths.

CH/RO totals comprise 1,080 raw proving and verification timing pairs. The
accepted single-proof campaign is the frozen GOGC=100 campaign selected by the
original stability procedure; this reproduction uses every adopted sample.
It does not retune, select fastest repeats or reconstruct unavailable timings.
VED summaries retain each accepted measurement, including slower GPU cases.

The adopted 100,000-record experiment is also included. Each run generates
400,000 CH and 100,000 RO proofs using the shared single-GPU policy, 48 physical
cores and a 96-thread budget. Vehicle type and speed remain plaintext; coordinates
retain four decimal places. This is a separate workload from the scaling figures.
`tables/ved-100k-measurements.csv` exports every run. The accompanying
`ved-100k-summary.json` and `ved-100k-summary.txt` recompute the manuscript values:
2,008.97 +/- 0.46 seconds for generation, 49.78 records/s, 248.88 proofs/s,
91.44% mean CPU utilization and 38.44 seconds for independent verification.

The throughput divides the per-run record/proof count by mean generation time.
CPU utilization is calculated for each run against the 96-thread budget, then
averaged across all three runs. The sample SD uses the `n-1` denominator.
Generation includes shared-queue input decoding/claims and excludes loading,
setup, warmup, export, verification, signatures, communication and settlement.
Loading, export/transition, sampled peak RSS, CH/RO timing and scheduling counts
remain available in the individual-run data. The provenance retains original
input/plan/result/evidence fingerprints and the recorded acceptance results.
Offline checks recompute statistics and check those recorded outcomes; they
do not regenerate or cryptographically re-verify the 1.5 million proofs.

CPU utilization is `100 * process CPU seconds / (logical CPU budget * wall
seconds)`. It is normalized to the whole 96-thread paper budget. Sample SD uses
the `n-1` denominator. The proof-generation window excludes loading, setup,
warmup, serialization and verification. See [result formats](results.md).

The normal-session comparison excludes reusable infrastructure for our scheme
and includes dedicated contract deployment for each independent FairSwap and
OptiSwap exchange. zkMarket uses the adopted corrected-adaptation measurements:
each prefix is recomputed from the 600 archived GenerateTrade/AcceptTrade receipts.
Its deployment, registration, funding and redemption costs are separate.
The earlier literature estimate remains in `settlement/plot-data.json` for history.
See [the adaptation, provenance and new-run guide](zkmarket.md).
The external implementations do not provide CH/RO data validation.

Operation tables distinguish Ethereum EVM receipts and native EraVM receipts.
Verification normalization uses the adopted RO reference for each target. USD
columns use the fixed reference prices in `provenance.json` (2026-07-01 through
2026-10-31 median window): 0.1868 Gwei (Ethereum), 0.04525 Gwei (zkSync), and
USD 2,672.60 per ETH. The archived daily price inputs (`ethereum-daily-median.json`,
`zksync-daily-median.csv`, `coinbase-closes.json`, and `summary.json`) are stored under
`data/paper/gas/prices/`, and `python scripts/summarize_prices.py` recomputes and
verifies those reference prices offline. These columns are estimates, not recorded
mainnet payments or current prices.

`tables/validation.json` reports the integrity checks. `figures/plot-metadata.json`
records source hashes, input hashes, rendering versions and output hashes.
Each figure also has `figure-data.json`. Font rendering and PDF metadata may
vary across machines; numerical data are the reproducibility target.

To draw only one archived figure:

```bash
python experiments/plot.py --only ch --out results/ch-figure
```

For new measurements, supply the corresponding `--*-summary` option and
`--auto-axes`, as shown in [experiments](experiments.md). Do not edit paper inputs
to accommodate a new run.

## zkSync Era Sepolia Deployment Provenance and Expected Variance

Table IV reports the cold-start (`known_code_marker_before == 0`) deployment total
across all six contracts on zkSync Era Sepolia (Chain ID `300`), totaling
`19,155,335` Gas (`Norm. = 40.25`, `Est. USD = 2.3166`):

| Contract | Cold-Start Batch | `known_code_marker_before` | Gas | Transaction Hash | EraVM `bytecode_hash` |
| --- | --- | ---: | ---: | --- | --- |
| `Groth16Verifier` | `2026-11-24` | `0` | `1,212,008` | `0x1ab2a5bfdbb76aace990d6e5cf71a7f8cceb2ca6e4af9cacfd3b40a6cf7faf20` | `0x01000149dfc9235ad7f7a070bbaed2e91eeccd5e68d6caadb46af6359ec0c3c1` |
| `PoseidonHasher` | `2026-11-27 (prev)` | `0` | `1,617,082` | `0x48bc556d8b6d6e2eae07bbb267d440372690ef2a7a8483128856b94d8de2ad0b` | `0x01000193c9020b32247e986a45eb35b96ea36464a9b73e7450bf99e62795ddcb` |
| `Verifier` | `2026-11-27 (cur)` | `0` | `1,010,456` | `0x49854a4474f83f9f783dd0b5ebc3da5bebdd531ef28fb004fc8a5e0fd6a187ed` | `0x010000f5ced8baca6c067b0f74f48bbfa943eeac395a01a43313f73451d2964a` |
| `RoundVerifier` | `2026-11-27 (prev)` | `0` | `5,863,713` | `0x958ff4ab10a81d7c13818b648665b13b5e4aab3a76300fd726aa606aa40acd16` | `0x0100084db2e775550d7949fa0b6f6e4d6e419d705b2343d3cee39593f1c13e12` |
| `SharedVC` | `2026-11-27 (cur)` | `0` | `8,300,447` | `0xd3f5011ec51e8a692c5d0cc34d315a032e7f3c4e4db6a9654cad24d22e2b546f` | `0x01000d07573f17d0884d8516aa051058d535efac0228783fff87819d014390c3` |
| `DataContract` | `2026-11-24` | `0` | `1,151,629` | `0xd8ca311c334969641bd50d7842151b55148c0245b091eac211ce522d74afa303` | `0x01000151561aed2246c2944df17452e55dd601ed0ac9565f0492144bd7fd69aa` |

In the latest `2026-11-27` Chain `300` session batch, four unchanged contracts
compiled to identical EraVM bytecodes and hit `KnownCodesStorage`
(`known_code_marker_before == 1`): `Groth16Verifier`
(`0x039fa5a08bc6002587139a8dfa4a21ca98008919fd39e982630db1323a3a36f5`,
`108,684` Gas), `PoseidonHasher`
(`0xc8a8046a7733969ac2d85b6fd7b01c4aef7d7a851f426ff3cd8def9cc4bc06d8`,
`108,566` Gas), `RoundVerifier`
(`0x98574d79535beaf2ddf02e58a8c84b026b0f72f3f109cb956f48899e8d652d83`,
`158,282` Gas), and `DataContract`
(`0x85a7355ca3da4f79e0f058062ca6ee5bc09d14563aa798a6b72b12d34fee6737`,
`116,751` Gas). By default, `python scripts/replay_gas.py --out results/gas-replay`
runs purely offline and verifies `ContractDeployed` event `bytecode_hash`
parity across both the four `marker = 0` cold-start receipts and the
`2026-11-27` cached receipts. To check all archived Chain `300` receipts against a live RPC:

```bash
python scripts/replay_gas.py --out results/gas-replay-rpc --sepolia-rpc https://sepolia.era.zksync.dev
```

- **Expected Variance from `KnownCodesStorage` (`known_code_marker_before`)**:
  On a fresh chain (such as a successor testnet or mainnet first deployment),
  all six contracts have `known_code_marker_before == 0`, so total deployment
  Gas falls in the `~19.16M` range reported in Table IV. When redeploying
  identical bytecodes on the same chain, EraVM waives repeated bytecode pubdata
  publication (`marker == 1`), yielding lower observed deployment Gas
  (`9,803,186` Gas in the latest `2026-11-27` batch with four cached contracts,
  or as low as `2M–3M` Gas when all fixed contracts are already cached).
- **Local `anvil-zksync` vs. Live Testnet**: Local offline `anvil-zksync` uses
  fixed simulated L1/pubdata fee parameters, producing higher simulated
  deployment Gas (`~27.58M` Gas). It is used only for functional and
  bytecode-consistency preflight.
- **ZKsync Era Sepolia (Chain ID `300`) Deprecation Window**: Official
  announcements list `2026-11-30` as the earliest deprecation date for Chain
  `300`. After deprecation, default offline verification remains permanently
  functional using the archived receipts; new live runs should target the
  official successor testnet.
