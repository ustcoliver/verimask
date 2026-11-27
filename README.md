# VeriMask

Research artifact for **Customizable Data Trading via Blockchain: A Verifiable
Approach Based on zk-SNARKs**.

The repository includes CH/RO circuits, IMTs, SHA-256 and Keccak-256 payment
commitments, independent buyer verification, signed multi-round exchanges,
Solidity contracts, experiment drivers and adopted paper measurements.
Linux x86_64 is supported. Local examples and archived-data reproduction do not
require an author's server, wallet or pre-generated keys.

## Start here

1. Follow [Linux installation](docs/linux.md) and activate the pinned environment.
2. Rebuild all five paper figures, both Gas tables (including readable PNG/PDF
   table images) and the 100k-record statistics without running experiments:

   ```bash
   python scripts/reproduce.py --out results/paper
   ```

   To replay the archived Ethereum transactions on local Foundry Anvil 1.8.5 and
   verify the 277 archived 2026-11-27 zkSync Era Sepolia batch receipts plus 4 cold-start deployment receipts:

   ```bash
   python scripts/replay_gas.py --out results/gas-replay
   ```

3. Generate and independently verify a payment proof:

   ```bash
   go run ./cmd/proof-demo generate \
     --algorithm keccak256 --backend groth16 --out results/payment
   go run ./cmd/proof-demo verify \
     --bundle results/payment/public --trusted results/payment/trusted.json
   ```

4. Run and collect local Gas experiments:

   ```bash
   python scripts/run_experiments.py gas --out results/gas --plots
   ```

5. Run and collect performance experiments:

   ```bash
   python scripts/run_experiments.py performance --out results/performance --plots
   ```

   Add `--gpu-binary .tools/gpu-build/batch-prove-gpu` on a prepared GPU host.
   See [run, collect and plot](docs/running.md) for GPU allocation and custom data.

Output directories must be new. Use a native Linux filesystem for heavy runs.
Keep generated private state private.

## Documentation

- [Setup, VED download and environment checks](docs/setup.md)
- [Running experiments and CLI parameter reference](docs/run-experiments.md)
- [Plotting figures and rendering table images](docs/plotting-and-tables.md)
- [Paper data & interpretation guides](data/paper/README.md)
- [Linux tools and versions](docs/linux.md)
- [Run, collect and plot experiments](docs/running.md)
- [Proof generation, public exports and trust](docs/proofs.md)
- [Signed protocol and contracts](docs/contracts.md)
- [Archived figures, tables and statistics](docs/reproduction.md)
- [Fresh Table IV transaction measurements](docs/reproduction.md#collect-fresh-table-iv-samples)
- [Corrected zkMarket baseline and new measurements](docs/zkmarket.md)
- [New CPU/GPU measurements and custom data](docs/experiments.md)
- [Large record batches and parallel verification](docs/large-batches.md)
- [VED acquisition and monthly IMTs](docs/dataset.md)
- [Result formats and timing boundaries](docs/results.md)
- [Validation status and implementation boundaries](docs/validation.md)
- [Third-party sources and licenses](THIRD_PARTY_NOTICES.md)
- [Editable custom-data example](examples/README.md)

## Build and test

```bash
export GOTOOLCHAIN=go1.26.8 GOAMD64=v1 CGO_ENABLED=0
go build ./...
go vet ./...
go test -count=1 ./...
VERIMASK_TEST_BACKEND=r1cs go test -count=1 ./circuits ./payment
python -m unittest discover -s experiments/tests
python scripts/audit_repository.py
```

CPU examples, archived-data reproduction and fresh CUDA builds/proofs have Linux
validation. GPU acceptance includes concurrent workers and independent CPU
verification. Full performance campaigns and native EraVM execution remain
separate from these small checks. The validation guide states the tested scope.

## Layout

`circuits/` contains data relations, storage, proofs and signed protocol logic.
`payment/` contains full-width payment hashes, chains and circuits. `cmd/`
provides Go entry points. `contracts/` contains shared trading contracts, generic
verifiers and tests. `experiments/` prepares and measures data and draws figures.
`scripts/` provides setup, acceptance and receipt collection. `data/paper/` holds
bounded, checksum-pinned measurements. Generated results are ignored.

Payment commitments use `H(0x564d000c || token)` with a fixed 32-byte token and
two public 128-bit anchor limbs. Keccak-256 is the default. SHA-256 uses separate
keys and an explicit profile. Data relations retain Poseidon2.

## License and citation

Original project code is [MIT licensed](LICENSE). Dependencies retain their own
licenses. Cite this software using [CITATION.cff](CITATION.cff), and cite VED and
the external schemes when using their data or comparisons.
