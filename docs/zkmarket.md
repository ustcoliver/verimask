# zkMarket transaction-cost baseline

The current paper comparison uses the delivery-binding-corrected adaptation,
measured on 2026-11-06. Its three independent runs each execute 100 purchases.
The default archived figure now uses those receipts. The earlier linear
literature estimate is retained in `data/paper/settlement/plot-data.json` as
history; it is not the default figure input.

## Reproduce the adopted curve

```bash
python scripts/reproduce.py --out results/paper
```

`tables.py` checks all 600 successful trade receipts and recomputes each
20/40/60/80/100-purchase prefix for every repeat. The 100-purchase mean is
272,682,357 Gas, rather than the earlier estimate of 337,566,500 Gas. Other
schemes' adopted values remain unchanged. The manifest pins the receipts,
current plot input and separate provenance record. No private fixture or
proving key is included in the archived data.

## Run fresh bounded checks

Use the pinned [Linux environment](linux.md), and install Rust 1.95.0:

```bash
rustup toolchain install 1.95.0 --profile minimal
python scripts/run_experiments.py gas --include-zkmarket --out results/gas-zkmarket
```

The suite's default configuration uses two repeats and small purchase counts.
It collects the new measured series alongside the selected normal-session
measurements. Add `--include-baselines --legacy-solc .tools/bin/solc-0.4.26`
for fresh FairSwap/OptiSwap measurements. Add `--plots` to draw the collected
series. Without these options, archived reproduction still needs no Rust or
blockchain node.

The standalone driver keeps the full paper defaults, three repeats with
20/40/60/80/100-purchase prefixes. Override these explicitly for a small check:

```bash
python scripts/zkmarket.py --out results/zkmarket-small --counts 1 3 --repeats 2
```

The driver downloads checksum-pinned author source into the new output project,
applies the exact recorded acceptance-key binding patch, compiles Rust with
`--locked`, and builds Solidity 0.8.2 with optimizer 200 and the Istanbul target.
Foundry obtains that compiler if necessary. A prepared compiler can be supplied
using `--solc /path/to/solc-0.8.2`; the suite exposes `--zkmarket-solc`.
Each repeat uses an independent local Anvil node with the Cancun hardfork.

Use `--author-source /path/to/pinned-checkout` to read an existing checkout
instead of downloading the circuit files. Each original file must match the
manifest before copying or patching. The suite exposes this as
`--zkmarket-author-source`. The historical MiMC7 Solidity source is downloaded
separately and checked against its pinned SHA-256. Author clones are never
modified. A different available Rust toolchain can be selected explicitly with
`--rust-toolchain`, or `--zkmarket-rust-toolchain` in the suite; its actual version
is recorded and does not replace the original paper environment.

For offline source preparation, also supply the original historical library
with `--mimc-source /path/to/MiMC7.sol`, or `--zkmarket-mimc-source` in the suite.
Its fingerprint must match the same pinned source. Rust dependencies and both
compilers must already be available in that offline environment; Cargo's normal
cache/offline settings are honored without weakening checksums or `--locked`.

## Relation, checks and measurement scope

The author circuit repository is `jason11489/zkMarket_code`, commit
`1a3ff8e5fb7c8d1248105ac260dc541f1d308354`. GenerateTrade is unchanged.
AcceptTrade adds the missing equality between the symmetric encryption key
and the x-coordinate of the point encrypted by ElGamal. The original author's
GenerateTrade circuit already enforces that link. Removing an unused macOS-only
import is the separate portability edit. Original and patched source hashes
are checked; this is an adapted implementation, not an unmodified reproduction.

The genuine acceptance path has 32 edges. GenerateTrade has 12,882 constraints
and 18 public inputs; corrected AcceptTrade has 24,575 constraints and ten
public inputs. Every purchase uses fresh randomness and proofs, actual evolving
order/payment trees and encrypted account state. The payload has 960 bytes.
Independent purchases repeatedly buy this pre-registered payload; they do not
represent distinct real-data records.

The driver checks the incorrect-delivery relation is unsatisfied. Each fresh
repeat then verifies all proofs, executes the transactions, reads actual delivery
events, decrypts the data and redeems every fee commitment. Altered request
inputs, altered acceptance inputs, both replays and an incorrect payment opening
must be rejected. Receipt status/Gas, account updates, roots, events and ETH
balances are checked. There is no storage injection or proof-verification bypass.

The comparison counts only GenerateTrade plus AcceptTrade. Deployment,
registration, funding and redemption receipts remain separate. Registration,
funding and redemption are reconstructed interfaces; this does not reproduce
the full Azeroth wallet or optimized MatPRG/CP registration. Proof-generation
CPU timings are not used to compare schemes.

Outputs retain commands, tool versions, original/patched source fingerprints,
source and executable hashes, binding rejection, every receipt, decryption
logs, per-purchase Gas, prefix totals and complete repeat statistics. Failures
leave `complete: false` and their logs. Generated fixture/client files contain
synthetic private test state and must stay private. No funded-network broadcast
is implemented.

Author Rust code is acquired separately. The historical MiMC7 library and the
adapted Solidity integration retain LGPL-3.0-or-later notices; license texts are
under `baselines/zkmarket/`. See [third-party notices](../THIRD_PARTY_NOTICES.md).
