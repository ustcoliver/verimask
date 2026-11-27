# Normal-Session Gas Comparison Measurements

## 1. Paper Target & Purpose
- **Paper target**: Figure 9 (`normal-transaction-gas.{pdf,png,svg}`).
- **Purpose**: Compare total on-chain Gas per completed normal data-trading session across `N = 20, 40, 60, 80, 100` delivery rounds for `Our scheme`, `OptiSwap`, `FairSwap`, and `zkMarket`.

## 2. Environment & Hardware
- **Target**: Local Foundry Anvil `1.8.5`.
- **Compilers**: Solidity `0.8.28` (`Our scheme`), Solidity `0.8.2` with optimizer `200` and `Istanbul` target (`zkMarket` adapted contract), Solidity `0.4.26` (`FairSwap`, `OptiSwap`), and Rust `1.95.0` (`zkMarket` off-chain proofs).
- **Fork verification**: `Our scheme` sessions are verified on both `Cancun` and `Osaka` with identical `gasUsed`.

## 3. Workload & Configuration
- **Grid**: 5 round counts (`20, 40, 60, 80, 100`) × **3 independent repeats** per scheme.
- **Our scheme**: 6 transactions per completed session (`create session`, `confirm session`, `record latest payment`, `start close`, `finish close`, `withdraw owner`).
- **Baselines**: `FairSwap` and `OptiSwap` measured on-chain across `N` rounds; `zkMarket` measured from **600 archived `GenerateTrade`/`AcceptTrade` receipts** (3 repeats × 100 purchases × 2 calls, recomputed at each prefix `N`).

## 4. Measurement Boundary
- **Our scheme**: Excludes reusable one-time infrastructure deployment (`Deploy contracts` in Table IV).
- **FairSwap & OptiSwap**: Include dedicated per-exchange contract deployment.
- **zkMarket**: Includes per-purchase `GenerateTrade` and `AcceptTrade` transactions; excludes one-time deployment, registration, funding, and redemption. The earlier literature formula estimate (`3,375,665` Gas/round) is preserved separately in `plot-data.json` for reference.

## 5. Files & Schema
- `plot-data-measured.json`: Adopted Figure 9 series for all 4 schemes (`kind: "measured"`, `gas_values` for 3 repeats).
- `measurements.json`: Per-session breakdown (15 sessions, 6 operations summing to `total_gas`, `funds_verified: true`) for `Our scheme`.
- `zkmarket-receipts.json` & `zkmarket-provenance.json`: All 600 archived `zkMarket` trade receipts and source provenance.
- `baselines.csv` & `plot-data.json`: Supporting baseline metrics and historical estimate curve.
- Checksummed in `../manifest.json`.

## 6. Key Results & Takeaways
| Scheme | `N = 20` Mean Gas | `N = 100` Mean Gas | Gas Scaling with `N` |
| --- | ---: | ---: | --- |
| **Our scheme** | **546,046** | **554,590** | **6 fixed txs; +8,544 Gas (+107 Gas/round)** |
| OptiSwap | 13,545,444 | 67,727,216 | O(N) (~677k Gas/round) |
| FairSwap | 20,221,075 | 101,105,440 | O(N) (~1.01M Gas/round) |
| zkMarket (measured) | 55,215,402 | 272,682,357 | O(N) (~2.73M Gas/round) |

- **Takeaway**: Each normal session of `Our scheme` sends a fixed set of 6 on-chain transactions regardless of `N`. Because `PaymentHash.sol` hashes the final payment token chain over `N` rounds, measured mean Gas rises slightly from `546,046` at `N = 20` to `554,590` at `N = 100` (+8,544 Gas across 80 extra rounds), staying **122× cheaper than OptiSwap, 182× cheaper than FairSwap, and 492× cheaper than zkMarket** at `N = 100`.

## 7. Reproduce & Rerun
- **Offline Figure 9 from this data**:
  ```bash
  python experiments/plot.py --only settlement --out results/fig9
  ```
- **Anvil 1.8.5 replay of `Our scheme` (Cancun & Osaka)**:
  ```bash
  python scripts/replay_gas.py --out results/gas-replay
  ```
- **Fresh local measurement**:
  ```bash
  python scripts/run_experiments.py gas --out results/gas --plots --include-baselines --include-zkmarket
  ```
