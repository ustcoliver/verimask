# Results and measurement boundaries

Each command writes a new directory. Failed outputs remain available for
diagnosis and are never accepted as completed measurements. A `complete: true`
field is written only after the command's checks finish.

| Command | Important outputs |
| --- | --- |
| `run_experiments.py` | Suite/environment report, combined `measurements.csv`, portable plotting configuration and all component outputs |
| `benchmark.py` | Metadata/source hashes, setup metadata, raw `result.json`, per-group `summary.json` |
| `batch.py` | Input/selection, projected private leaves, keys, worker specifications/logs, independent verification, `summary.json` |
| `run_protocol.py` | Commands/logs, source hashes, private state, public buyer exports, fixture, Foundry results, Anvil transactions, `report.json` |
| `measure_chain.py` | Every receipt/check, role balances, operation Gas, `results.json`, `plot-data.json` |
| `plot.py` | PDF/PNG/SVG, `figure-data.json`, input/source/output hashes, renderer versions |

## Proof timing

Single-proof timing starts immediately before the backend Prove call and ends
when it returns. Compilation, setup, key loading, witness creation, serialization
and verification are excluded. Every measured proof is verified afterward.
Each summary reports mean and sample SD from every sample. Raw rows retain
configuration, block, round, witness index, order and GC counters. Separate
metadata reports constraints, key sizes, compile time and setup time.

Batch timing starts at a common scheduled gate after worker loading and verified
warmup. It ends after the last worker completes generation and device sync.
It includes assignment and witness creation and scheduling gaps within that
window. Export and acceptance occur afterward. Summed per-proof Prove times are
not batch wall time. Process CPU seconds exclude loading/warmup/export and are
normalized against the whole assigned logical-CPU budget.

The paper and custom batch summaries share `settings`, `measurements` and
`points`. Settings identify record/field counts, modes, repeats and CPU budget.
Every `(size, mode, repeat)` must occur once. Plot validation recomputes means,
sample SD and CPU normalization and checks completeness. CPU-only measurements
list only their measured modes. They cannot stand in for a GPU campaign.

## Private and public materials

Private state includes salted datasets, authentication paths, full witnesses,
payment tokens before release, proving keys and generated test signing keys.
Keep it outside publication. Public buyer exports contain only proofs, public
inputs, signed delivery materials and verifier references. Generated local
keys/accounts are test fixtures and must never be reused as real credentials.

An input checksum detects changed bytes; it does not authenticate a request or
prove a result. Cryptographic verification, authenticated expected parameters,
source/output checks and receipt/balance checks remain separate acceptance steps.

## Gas and estimates

Local measurements use receipt `gasUsed`, including all counted transaction
overhead. Reusable infrastructure is identified separately. Normal comparisons
include dedicated third-party deployments at each exchange. Native EraVM, EVM
and interpreter results are different targets. Frozen currency conversions and
literature formulas remain explicitly labeled estimates.
