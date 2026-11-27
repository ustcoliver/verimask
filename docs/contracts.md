# Signed protocol and contracts

```bash
python scripts/run_protocol.py --out results/protocol
```

The runner builds Go tools from source, creates fresh CH/RO/payment keys and
generates two sessions with three rounds for each payment algorithm. A round
contains four CH proofs, one joint RO proof and one payment proof. Separate buyer
processes use authenticated test request configurations and public-only exports.
They verify proposals, signatures, request links, delivery values and openings.

Within a round, the checker rejects repeated first-field session digests, so a
seller cannot count the same endorsed record twice by regenerating CH proofs
for different delivery slots. Cross-round uniqueness is checked by buyer-owned
history before confirmation; see [the proof guide](proofs.md#record-identity-and-buyer-session-state).
The contract does not store an off-chain delivery history. Recovery still
requires the buyer's signature on the proposal. Synthetic fixtures now use a
different endorsed record in each round, including when returned values match.

Foundry then exercises the complete shared contracts using generated fixtures.
The regression suite includes proof/key/input tampering, authentication, replay,
deadlines, early stopping, wrong openings, invalid CH/RO,
refused payment, anti-front-running and order-independent dispute transitions,
payment progress and insufficient verification Gas. Its
low-Gas checks ensure an underfunded verification call does not become a
seller-invalid verdict.

Finally, actual local Anvil transactions cover four sessions per algorithm:
normal completion, early stopping, authenticated wrong delivery and refused
last-round payment. Every receipt succeeds. Contract bindings, paid rounds,
isolated credits, withdrawals, persistent nonces and final balances are checked.
The current workload produces 37 receipts and 156 checks per algorithm.

The algorithm is fixed by its payment suite and verifier. The payment key
contains verifier address, runtime code hash and verification-key file hash.
Membership binds that key to the session's authenticated root. Generic Groth16
verification handles plain data keys; payment circuits use a dedicated exported
verifier. SHA-256 and Keccak-256 cannot be selected by relabeling one proof.

The low-level `protocol-fixture keys` command writes `info.json` describing a
payment suite; that file is not an input to `generate --payment-config`.
`run_protocol.py` first compiles the exported payment verifier, then writes
`payment-config.json` with `algorithm`, `suite` and `key`. The three integers in
`key` are the verifier address, Keccak-256 of its deployed runtime bytecode, and
the SHA-256 digest of `vk.bin` interpreted as an integer. The runner uses a
synthetic address and installs that runtime in the local tests. For another
deployment, authenticate the actual address and runtime before constructing
the binding. Use the runner for the supported end-to-end fixture workflow.
The unused `--start-round` suffix option is removed: generated sessions start
at round one and advance both payment roles together.
Sessions beyond four rounds increase the synthetic record-tree depth as needed.
The normal-receipt driver prepares fresh suites for those sessions instead of
loading the smaller acceptance fixture's incompatible RO key. Key preparation
is outside receipt measurements. Archived paper receipts retain their original
workloads and are not relabeled as measurements of this revised checker.

The Solidity helper retains the name `PoseidonHasher` because it implements
Poseidon2 data operations. Its payment operation uses Keccak-256; `SHA256Hasher`
overrides only the payment operation. Data and payment hash choices are separate.

## New receipt measurements

For fresh Groth16/PLONK CH/RO generic verification measurements:

```bash
python scripts/measure_verification.py --out results/verification-gas
```

This generates fresh test keys/proofs, rebuilds the generic verifier from the
PLONK exports, rejects altered proofs/public inputs, sends three transactions
per case and decomposes their traced precompile costs. It also checks absence
of storage operations. The smoke relation parameters differ from the archived
paper configurations and are identified in the result. Execution uses Osaka
explicitly, matching the rule set of the adopted verification breakdown.

Use a completed acceptance directory:

```bash
python scripts/measure_chain.py --accepted results/protocol \
  --rounds 1 3 --repeats 2 --out results/normal-gas
python experiments/plot.py --only settlement \
  --settlement-data results/normal-gas/plot-data.json \
  --auto-axes --out results/normal-gas-figure
```

This generates and checks all deliveries, then measures a normal session that
submits only its latest released payment token. It counts create, confirm,
record-payment, start-close, finish-close and withdrawal receipts. Reusable
deployment/root registration is recorded separately. Role transfers are
reconciled net of transaction fees. For the paper workload use
`--rounds 20 40 60 80 100 --repeats 3`; expect a substantial proof campaign.

Request commitment version 2 binds the header and partition separately. The
session opening takes the parameters, ordered roots, schema, and proposed
session tag. It checks the root snapshot and stores the commitment to the
session parameters and proposed tag.

The seller validates the complete request, including the partition, before
opening and delivering. Before confirming, the buyer independently validates
the complete request, checks the mined opening against the agreed inputs, and
recomputes the session tag and commitment. The local acceptance and Gas
drivers enforce these checks with read-only calls. Disputes supply the complete
request and the original parameters. The contract checks their commitments,
shape, and snapshot binding, and recomputes the session tag when verifying
proofs. Clients using the earlier opening or dispute ABI must use the new
entry points.


## External baselines

Obtain the authors' repositories separately at these exact revisions:

| Scheme | Repository | Revision |
| --- | --- | --- |
| FairSwap | https://github.com/lEthDev/FairSwap | `07f5664de64e232a0e1a8c0a84eefc223b45ae8b` |
| OptiSwap | https://github.com/CryBtoS/OptiSwap | `070ed2cd0aa34391d7e2e3f0b5b2e7cf0bf4431a` |

No redistribution grant was identified for their templates; they are not
vendored. The driver pins their source hashes and only substitutes declared
`XXX` parameters. Use the historical compiler installed with `--legacy-solc`:

```bash
python scripts/fetch_baselines.py --out /data/author-baselines
```

The downloader verifies all three source-file hashes at the pinned revisions.
Use the resulting `FairSwap` and `OptiSwap` directories below.

```bash
python scripts/baselines.py --phase preflight --rounds 1,3 --repeats 1 \
  --fairswap /path/to/FairSwap --optiswap /path/to/OptiSwap \
  --solc .tools/bin/solc-0.4.26 \
  --payload-fixture results/protocol/keccak256/run/fixture.json \
  --out results/baseline-preflight
```

Formal runs require `--phase formal --preflight <preflight>/summary.json` and
three repeats. Normal exchanges decrypt actual payloads and check commitments,
receipts and balances. Wrong-root diagnostics preserve the original contracts'
observed dispute failure; a diagnostic is not a successful common dispute
baseline. The corrected zkMarket adaptation has a separate
[driver and provenance guide](zkmarket.md); its adopted measured curve is the
default archived comparison. Add `--include-zkmarket` to the Gas suite to collect
new local measurements, or run `scripts/zkmarket.py` separately.

## Native EraVM

Native EraVM is a distinct compilation and execution target. To compile:

```bash
python scripts/compile_eravm.py --out results/eravm \
  --payment-verifier results/protocol/keccak256/payment-suite/PaymentVerifier.sol \
  --zksolc /path/to/zksolc-1.5.11 \
  --solc /path/to/solc-linux-amd64-0.8.28-1.0.2
```

With `setup_linux.py --eravm`, use `.tools/bin/zksolc` and `.tools/bin/solc-zksync`.

The paired compiler digest is pinned. The command records all inputs, uses Yul
and LLVM optimizer mode 3, and adapts the generic pairing budget to 1,500,000.
It emits compiler artifacts without broadcasting transactions. EVM bytecode
interpreter execution must not be reported as native EraVM execution.

Archived native receipts reproduce the paper table offline. Fresh native-node
or funded testnet execution needs separate network configuration and acceptance;
no signing key or automatic funded broadcast is included in these examples.

## Implementation boundaries

The example uses synthetic local identities and local test setup. The filesystem
models off-chain delivery; no production network transport or credential store
is implemented. Buyers must authenticate their expected requests and verification
keys independently. This research artifact is not a deployment audit.
