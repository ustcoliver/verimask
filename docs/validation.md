# Validation status

## Protocol-boundary regression on 2026-11-06

The revised artifact passes Linux Go build/vet and the full Go test suite, plus
the R1CS relation checks. A real-proof regression generates valid CH proofs for
different delivery slots while replaying one RO proof; the round verifier
rejects that repeated source. Distinct records with identical output values
remain accepted. Buyer history rejects cross-round repeats and changed session
configuration. Payment requests must use the sender's own previous anchor.

Both SHA-256 and Keccak-256 pass 50 Foundry tests and local Anvil acceptance
with 37 receipts and 84 state/accounting checks per algorithm. Independent buyer
processes check persistent history before confirmation. A five-round fixture
also passes with the larger synthetic record tree. Eleven Python tests cover
archived data validation and output guards, including symlink aliases and the
standalone Solidity-export helper. Suite command plans and paper plot inputs
validate successfully. GitHub Actions now includes the pinned Solidity checks;
remote CI execution is not claimed here.

These are functional regressions. The new contract checks and larger synthetic
fixtures do not replace the original paper workloads. Archived Gas receipts and
performance samples keep their original provenance and are not presented as new
measurements of the revised checker. No full paper/GPU campaign is repeated.

## Earlier experiment acceptance

CPU/local-chain validation is dated 2026-10-30. GPU acceptance is completed on
2026-10-31. CPU tests use native Go 1.26.8 under Debian 13/WSL2, Foundry 1.8.5,
solc 0.8.28 and the pinned Python environment.

Fresh execution covers:

- SCS/R1CS data and payment relations, positive and negative cases.
- Actual Groth16/PLONK proofs, private serialization, public-only verification,
  wrong keys/inputs/profiles and canonical encoding checks.
- SHA-256/Keccak-256 payment proofs and exported fixed Solidity verifiers.
- Signed multi-round proposals/delivery, independent buyer processes, Foundry
  regressions, actual Anvil transactions and reconciled credits/balances.
- Cached single-proof CPU benchmarks, synthetic/custom input preparation,
  serial/parallel CH/RO batches and new-data plots.
- Archived numerical/receipt validation and all five figures/two Gas tables.
- Checksum-verified GPU dependencies, exact patches, fresh CUDA library/prover
  builds and GPU-tag static checks.
- Separate native EraVM compilation with its paired compilers.
- Fresh generic Groth16/PLONK verification receipts and trace decomposition,
  plus historical FairSwap/OptiSwap normal exchanges and dispute diagnostics.

GPU validation uses an RTX 4090, CUDA toolkit 13.3.33, NVIDIA driver 610.43.02,
GCC 11.4.0, CMake 3.22.1 and Go 1.26.8 on Ubuntu 22.04. The standard-library
GPU drivers also run with Python 3.10.12. Two concurrent GPU workers participate
in 20 fresh runs over small synthetic inputs: 12 record-scaling runs and eight
field-scaling runs. The field tests include depth 32 and 22 requested fields,
using a single fresh candidate root rather than the full VED monthly root set.

All 824 measured CH/RO proofs pass independent native verification and the
source/output/request negative checks. Of these, 40 RO proofs use CUDA; warmup
proofs are excluded from that count. Device IDs -1 and 99 are rejected in under
one second. Device-count checks prevent invalid IDs from reaching the backend.
The build explicitly selects its host compiler because upstream otherwise
switches to an installed Clang. No historical private runtime, keys or dataset
cache is used. These checks establish execution correctness, not paper-scale
throughput or a general GPU speedup.

## Archived results and new execution checks

The adopted paper samples, receipts and existing experiment reports establish
the paper's experimental results. Reproducing their figures and tables does
not require repeating VED acquisition, 3,389 dataset builds, full ten-repeat
96-thread campaigns or funded network transactions.

After code organization, the final execution check runs the Gas suite on local
Linux/WSL and the performance suite on a Linux GPU host. Each suite checks its
environment, executes its configured groups once and collects separate new
results. Full workload profiles remain available for new complete experiments.
Native EraVM compilation and archived native receipt reproduction are separate
from fresh native/public-network execution; the local suite does not imply it.

Local setup is for research testing. No production ceremony, network transport,
wallet management or deployment-security audit is provided.

## Record-batch checks, 2026-11-15

A standalone source export passes build/vet, record-plan/queue tests and all 96
Python tests on the Linux CUDA host with Go 1.26.8 and Python 3.10.12. The full
Go module tests also pass in the earlier Linux check; Go source is unchanged.
The current record GPU executable is freshly compiled against the pinned
patched dependencies and existing audited CUDA libraries. The libraries are
reused read-only; this check does not rebuild the CUDA runtime.

CPU, static GPU and shared RO runs each use 32 fresh synthetic records and one
repeat. Each run generates 128 CH and 32 RO proofs, all independently verified
with VK-only material and five applicable negative checks. Acceptance,
retention/cleanup, CPU resume and deployment hash rechecking pass. The shared
run assigns all 32 RO proofs to GPU workers at this small size; it does not
establish a CPU contribution or a performance gain. A separate two-record
check exercises the CPU RO-claim path and independently verifies its ten
proofs. Across these checks, all 490 measured proofs pass verification.

The source bytes and existing runtime libraries are unchanged after testing.
These bounded checks validate execution and branches, not paper-scale
performance. The 1,024/1,025/100,000-record request boundaries remain covered by
Go tests without running another full performance campaign. Adopted paper
measurements are preserved. General GPU isolation and timed server launch
utilities are outside this artifact.

The shared/static comparison keeps its experiment defaults of 4,096 records and
two repeats. The bounded server check explicitly overrides these with
`--records 32 --repeats 1`; paper profiles and the 100k campaign defaults remain
unchanged.

## Corrected zkMarket baseline, 2026-11-16

The default archived comparison uses the adopted corrected-adaptation series.
All 600 trade receipts are checked, and every 20--100-purchase prefix is
recomputed from all three repeats. The previous estimate and the other adopted
measurements are preserved. Offline reproduction completes all five figures
and both Gas tables. All 103 Python tests pass.

The Gas suite also passes with the optional zkMarket component enabled, using
an explicit one-purchase/two-repeat check configuration. It builds the pinned
patched author circuits with Rust 1.95.0 and Solidity 0.8.2, verifies the exact
compiler settings, rejects the wrong-delivery relation, and completes two
independent local exchanges. All four trade proofs and four initialization
proofs verify; actual delivery events decrypt, all fees redeem, and ten
altered-input/replay/opening transactions are rejected. The new measured series
is included in the suite's 16 collected measurement rows.

The final bounded check uses checksum-verified local source/dependency caches.
The original source downloader separately fetches and verifies all 75 pinned
files; failed network attempts remain separate from successful acceptance.
The author library emits existing Rust lint warnings, and the fixture adapter
has an unused-import warning. There are no build or execution errors in the
accepted run. No full 100-purchase campaign is repeated, and these fresh check
timings/Gas do not replace the adopted paper values.

## Adopted 100k-record results, 2026-11-16

All three adopted shared-RO runs are included with individual generation,
loading, export/transition, verification, CPU/memory and scheduling measurements.
The bounded provenance export retains original selection, plan, result and
evidence hashes plus recorded acceptance and source-uniqueness audit outcomes.
Existing archived inputs, including the corrected zkMarket series, are unchanged.

Offline reproduction completes the five existing figures, both Gas tables and
the new 100k per-run CSV, summary JSON and text report. It reproduces 2,008.97
+/- 0.46 seconds for generation, 49.78 records/s, 248.88 proofs/s, 91.44% CPU
utilization and 38.44 seconds for independent verification. All 110 Python tests,
source/data audit and formatting checks pass. Corruption tests reject missing or
duplicate repeats, failed verification/negative checks, changed means/CPU time,
incorrect request/shared-queue coverage and inconsistent plan/timing boundaries.
This is numerical and recorded-acceptance validation; no new campaign, proof
generation, cryptographic proof verification or remote evidence rehash is run.

## Merged on-chain implementation and Gas tables, 2026-11-27

The merged Gas-optimized implementation (`DataContract.sol`, `SharedVC.sol`,
`RoundVerifier.sol`, `Groth16Verifier.sol`, `Poseidon2.sol`, `PaymentHash.sol`
and updated Go circuits/fixture helpers) passes Linux Go build/vet, the full
Go test suite, R1CS relation checks and all 57 Foundry tests (55 in
`Protocol.t.sol` including anti-front-running/order-independence dispute tests,
and 2 in `GasOptimizations.t.sol`).

Archived Gas inputs under `data/paper/gas/`, `data/paper/settlement/` and
`data/paper/provenance.json` are updated to the 2026-11-27 merged Ethereum
(Cancun deployment / Osaka execution), native zkSync Era Sepolia (with
`known_code_marker_before == 0` cold-start deployments for unchanged
`Groth16Verifier`, `DataContract`, `PoseidonHasher`, and `RoundVerifier`),
8-row Table IV, Figure 9 (`Our scheme` normal-session totals) and
2026-07-01..2026-10-31 reference price inputs (`data/paper/gas/prices/` and
`scripts/summarize_prices.py`). Offline reproduction completes all five figures,
both Gas tables and 100k-record statistics, and all 118 Python tests and
repository audits pass. Self-contained Anvil 1.8.5 replay (`scripts/replay_gas.py`)
re-executes 149 Ethereum protocol transactions, Table III Groth16/PLONK
verification traces and 180 Figure 9 normal-session transactions across Cancun
and Osaka, and verifies 277 archived 2026-11-27 zkSync Era Sepolia batch
receipts plus 4 cold-start deployment receipts (with `ContractDeployed`
`bytecode_hash` parity) against `data/paper/gas/`.
