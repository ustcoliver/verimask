# On-Chain Verification & Protocol Gas Measurements

## 1. Paper Target & Purpose
- **Paper target**: Table III (`proof-verification.{csv,tex}`, `table-III-verification.{png,pdf}`) and Table IV (`onchain-operations.{csv,tex}`, `table-IV-operations.{png,pdf}`).
- **Purpose**: Measure on-chain verification Gas breakdown (pairing, scalar multiplication, storage, other) for Groth16 and PLONK, and compare all eight protocol operations across Ethereum (EVM) and zkSync Era Sepolia (Native EraVM).

## 2. Environment & Hardware
- **Ethereum EVM target**: Local Foundry Anvil `1.8.5`, Solidity `0.8.28` (`evm_version = "cancun"`, `optimizer_runs = 200`, `via_ir = true`). Contract deployments are measured on `Cancun`; protocol execution and verification traces are measured on `Osaka`.
- **zkSync EraVM target**: Live zkSync Era Sepolia testnet (`chain_id = 300`), compiled with `zksolc` `1.5.11` and ZKsync Solidity `0.8.28-1.0.2` (native EraVM bytecode).

## 3. Workload & Configuration
- **Table III**: 3 independent trials each for `groth16/ch1` (5 public inputs), `groth16/ro` (8 public inputs), `plonk/ch1` (5 public inputs), and `plonk/ro` (8 public inputs), selecting the median transaction per column.
- **Table IV**: 3-round protocol sessions (3 repeats) for normal and dispute paths, 18 payment settlements (three 3-round + fifteen 20..100-round sessions), and one-time deployment of all 6 contracts (`Groth16Verifier`, `PoseidonHasher`, `Verifier`, `RoundVerifier`, `SharedVC`, `DataContract`).
- **USD reference prices**: Median mainnet gas prices over `2026-07-01..2026-10-31` (`0.1868` Gwei Ethereum, `0.04525` Gwei zkSync, `2,672.60` USD/ETH).

## 4. Measurement Boundary
- **Included**: Full transaction `receipt.gasUsed` (intrinsic + calldata + execution + storage).
- **Normalization**: `Norm.` divides each operation's Gas by the adopted Groth16 RO verification median (`303,909` Gas on Ethereum, `475,873` Gas on zkSync).
- **Estimates**: USD columns are fixed-price estimates from the reference window above, not live mainnet payments.

## 5. Files & Schema
- `verification-samples.json` & `verification-columns.json`: 12 Table III proof verification traces and the 4 selected medians.
- `operations.json`, `operation-receipts.json`, `settlement-samples.json`, `settlement-transactions.json`: Table IV summaries and bounded receipts for both networks.
- `replay/`: Self-contained transaction archive (`ethereum-protocol.json`, `ethereum-verifier-deployments.json`, `plonk-verification.json`, `figure9-ours.json`, `ethereum-long-settlement.json`, `sepolia-receipts.json`) for byte-exact Anvil 1.8.5 replay and Sepolia receipt verification.
- Checksummed in `../manifest.json`.

## 6. Key Results & Takeaways
- **Table III medians (Osaka)**: Groth16 CH `274,988` (`Other = 63,988`), Groth16 RO `303,909` (`Other = 74,909`), PLONK CH `318,916`, PLONK RO `323,153` Gas (all with `0` storage Gas).
- **Table IV highlights**:
  - `Deploy contracts`: `8,527,285` Gas (`$4.2572`) on Ethereum vs. `19,155,335` Gas (`$2.3166`, cold-start `known_code_marker_before == 0`) on zkSync.
  - `Create session`: `298,590–315,678` Gas (`$0.1491–$0.1576`) on Ethereum vs. `172,528–184,179` Gas (`$0.0209–$0.0223`) on zkSync.
  - `Confirm session`: `38,443–38,455` Gas (`$0.0192`) on Ethereum vs. `88,592–96,802` Gas (`$0.0107–$0.0117`) on zkSync.
  - `Payment settlement`: `190,140–200,481` Gas (`$0.0949–$0.1001`) on Ethereum vs. `363,829–497,894` Gas (`$0.0440–$0.0602`) on zkSync.
  - **Takeaway**: Packing session state (`SharedVC.sol`), single-pass snapshot scanning (`DataContract.sol`), and domain-separated payment hashing keep normal settlement around ~0.63–0.66× of one RO proof on Ethereum, while zkSync EraVM reduces USD cost by ~2×–4× across all operations.

## 7. Reproduce & Rerun
- **Offline reference-price recomputation** (`data/paper/gas/prices/`):
  ```bash
  python scripts/summarize_prices.py
  ```
- **Offline tables & images**:
  ```bash
  python scripts/reproduce.py --out results/paper
  ```
- **Byte-exact Anvil 1.8.5 replay & offline Sepolia receipt verification**:
  ```bash
  python scripts/replay_gas.py --out results/gas-replay --render-tables
  ```
- **Optional live RPC check against zkSync Era Sepolia (Chain ID `300`)**:
  ```bash
  python scripts/replay_gas.py --out results/gas-replay-rpc --sepolia-rpc https://sepolia.era.zksync.dev
  ```
- **Fresh local Gas suite**:
  ```bash
  python scripts/run_experiments.py gas --out results/gas --plots
  ```

## 8. Public On-Chain Deployment Transaction Hashes & Bytecode Hashes
Table IV reports the cold-start (`known_code_marker_before == 0`) deployment cost across all six contracts on zkSync Era Sepolia (Chain ID `300`), totaling `19,155,335` Gas (`Norm. = 40.25`, `Est. USD = 2.3166`):

| Contract | Cold-Start Batch | `known_code_marker_before` | Gas | Transaction Hash | EraVM `bytecode_hash` |
| --- | --- | ---: | ---: | --- | --- |
| `Groth16Verifier` | `2026-11-24` | `0` | `1,212,008` | `0x1ab2a5bfdbb76aace990d6e5cf71a7f8cceb2ca6e4af9cacfd3b40a6cf7faf20` | `0x01000149dfc9235ad7f7a070bbaed2e91eeccd5e68d6caadb46af6359ec0c3c1` |
| `PoseidonHasher` | `2026-11-27 (prev)` | `0` | `1,617,082` | `0x48bc556d8b6d6e2eae07bbb267d440372690ef2a7a8483128856b94d8de2ad0b` | `0x01000193c9020b32247e986a45eb35b96ea36464a9b73e7450bf99e62795ddcb` |
| `Verifier` | `2026-11-27 (cur)` | `0` | `1,010,456` | `0x49854a4474f83f9f783dd0b5ebc3da5bebdd531ef28fb004fc8a5e0fd6a187ed` | `0x010000f5ced8baca6c067b0f74f48bbfa943eeac395a01a43313f73451d2964a` |
| `RoundVerifier` | `2026-11-27 (prev)` | `0` | `5,863,713` | `0x958ff4ab10a81d7c13818b648665b13b5e4aab3a76300fd726aa606aa40acd16` | `0x0100084db2e775550d7949fa0b6f6e4d6e419d705b2343d3cee39593f1c13e12` |
| `SharedVC` | `2026-11-27 (cur)` | `0` | `8,300,447` | `0xd3f5011ec51e8a692c5d0cc34d315a032e7f3c4e4db6a9654cad24d22e2b546f` | `0x01000d07573f17d0884d8516aa051058d535efac0228783fff87819d014390c3` |
| `DataContract` | `2026-11-24` | `0` | `1,151,629` | `0xd8ca311c334969641bd50d7842151b55148c0245b091eac211ce522d74afa303` | `0x01000151561aed2246c2944df17452e55dd601ed0ac9565f0492144bd7fd69aa` |

In the latest `2026-11-27` Chain `300` session batch, four unchanged contracts compiled to identical EraVM bytecode hashes and therefore hit `KnownCodesStorage` (`known_code_marker_before == 1`): `Groth16Verifier` (`0x039fa5a08bc6002587139a8dfa4a21ca98008919fd39e982630db1323a3a36f5`, `108,684` Gas), `PoseidonHasher` (`0xc8a8046a7733969ac2d85b6fd7b01c4aef7d7a851f426ff3cd8def9cc4bc06d8`, `108,566` Gas), `RoundVerifier` (`0x98574d79535beaf2ddf02e58a8c84b026b0f72f3f109cb956f48899e8d652d83`, `158,282` Gas), and `DataContract` (`0x85a7355ca3da4f79e0f058062ca6ee5bc09d14563aa798a6b72b12d34fee6737`, `116,751` Gas). By default, `scripts/replay_gas.py` runs purely offline and verifies `ContractDeployed` event `bytecode_hash` parity across both the four `marker = 0` cold-start receipts and the `2026-11-27` cached receipts.

## 9. Expected Variance, Local `anvil-zksync`, and Deprecation Window
- **Expected Variance from EraVM `KnownCodesStorage` (`known_code_marker_before`)**: On a fresh chain (such as a successor testnet or mainnet first deployment), all six contracts have `known_code_marker_before == 0`, so total deployment Gas falls in the `~19.16M` range reported in Table IV. When redeploying identical bytecodes on the same chain, EraVM waives repeated bytecode pubdata publication (`marker == 1`), yielding lower observed deployment Gas (`9,803,186` Gas in the latest `2026-11-27` batch with four cached contracts, or as low as `2M–3M` Gas when all fixed contracts are already cached).
- **Local `anvil-zksync` vs. Live Testnet**: Local offline `anvil-zksync` uses fixed simulated L1/pubdata fee parameters, producing higher simulated deployment Gas (`~27.58M` Gas). It is used only for functional and bytecode-consistency preflight.
- **ZKsync Era Sepolia (Chain ID `300`) Deprecation Window**: Official announcements list `2026-11-30` as the earliest deprecation date for Chain `300`. After deprecation, default offline verification in `scripts/replay_gas.py` and `scripts/reproduce.py` remains permanently functional using the archived receipts; new live runs should target the official successor testnet.
