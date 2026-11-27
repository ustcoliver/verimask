# Adopted Paper Data & Interpretation Guides

This directory contains the immutable, checksum-pinned measurements adopted in the paper. Every file's byte length and SHA-256 digest are verified by [`manifest.json`](manifest.json) and [`provenance.json`](provenance.json).

## Dataset Index

| Directory | Paper Target | Environment Class | Guide |
| --- | --- | --- | --- |
| [`ch/`](ch/) | CH proof generation & key sizes | Linux x86_64, 12 physical cores (CPU) | [ch/README.md](ch/README.md) |
| [`ro/`](ro/) | RO proof generation & key sizes | Linux x86_64, 12 physical cores (CPU) | [ro/README.md](ro/README.md) |
| [`records/`](records/) | VED record-count scaling (`64..1024`) | Linux x86_64, 48 cores / 96 threads + RTX 4090 | [records/README.md](records/README.md) |
| [`fields/`](fields/) | VED field-count scaling (`3..22` fields) | Linux x86_64, 48 cores / 96 threads + RTX 4090 | [fields/README.md](fields/README.md) |
| [`records-100k/`](records-100k/) | 100,000-record VED batch proving | Linux x86_64, 48 cores / 96 threads + RTX 4090 | [records-100k/README.md](records-100k/README.md) |
| [`gas/`](gas/) | Table III, Table IV & Anvil replay | Local EVM (Anvil 1.8.5) & zkSync Era Sepolia | [gas/README.md](gas/README.md) |
| [`settlement/`](settlement/) | Figure 9 normal-session Gas comparison | Local EVM (Anvil 1.8.5, Cancun/Osaka) | [settlement/README.md](settlement/README.md) |

## Quick Reproduction

1. **Rebuild all five figures, both Gas tables, PNG/PDF table images, and 100k statistics offline** (no GPU, VED download, or blockchain node required):

   ```bash
   python scripts/reproduce.py --out results/paper
   ```

2. **Replay every archived Ethereum transaction on local Anvil 1.8.5 and verify all 300 zkSync Era Sepolia receipts** (with readable PNG/PDF table images):

   ```bash
   python scripts/replay_gas.py --out results/gas-replay --render-tables
   ```

3. **Verify repository integrity and manifest checksums**:

   ```bash
   python scripts/audit_repository.py
   ```
