# Environment Setup, Dataset Download, and Preflight Checks

This guide walks through setting up the pinned Linux x86_64 environment, optionally building CUDA GPU acceleration and downloading the VED dataset, and running the `scripts/doctor.py` preflight check.

## 1. Base System Packages (Linux x86_64)

Install Python 3.13 with `venv`, Git, `curl`, C/C++ build tools, `cmake`, `patch`, `pkg-config`, GNU `time`, `util-linux`, and `p7zip-full` (`7z` on `PATH` for VED extraction).

Install Go 1.26.8 (or any recent Go toolchain with toolchain-download support) and download Go modules:

```bash
export PATH="/usr/local/go/bin:$PATH"
export GOTOOLCHAIN=go1.26.8 GOAMD64=v1 CGO_ENABLED=0
go version
go mod download
```

## 2. Pinned Python, Foundry, and Solidity Tools

From the repository root:

```bash
python3.13 scripts/setup_linux.py --prefix .tools
export PATH="$PWD/.tools/bin:$PWD/.tools/venv/bin:$PATH"
export GOTOOLCHAIN=go1.26.8 GOAMD64=v1 CGO_ENABLED=0
```

`setup_linux.py` installs SHA-256-verified Foundry `1.8.5` (`forge`, `cast`, `anvil`), Solidity `0.8.28`, and an isolated `.tools/venv` matching `environment/requirements.lock` (`matplotlib 3.11.2`, `numpy 2.5.4`, `pillow 12.3.0`, `eth-account 0.13.7`, `eth-abi 6.0.0`, `eth-utils 6.0.0`).

Optional compiler flags for `setup_linux.py`:
- `--legacy-solc`: also install `solc-0.4.26` for FairSwap/OptiSwap baseline runs.
- `--eravm`: also install `zksolc 1.5.11` and `solc-zksync 0.8.28-1.0.2` for native EraVM compilation.

## 3. Optional CUDA GPU Setup (for GPU Batch Proving)

On a Linux machine with an NVIDIA GPU and CUDA toolkit (validated with RTX 4090, CUDA 13.3.33, driver 610.43.02, GCC 11.4.0, CMake 3.22.1):

```bash
python scripts/setup_gpu.py --out .tools/gpu-build
export LD_LIBRARY_PATH="$PWD/.tools/gpu-build/install/lib:${LD_LIBRARY_PATH:-}"
export ICICLE_BACKEND_INSTALL_DIR="$PWD/.tools/gpu-build/install/lib/backend"
export ICICLE_MSM_MAX_WINDOW=12
```

This downloads checksum-verified `gnark` `0.16.4` and ICICLE `3.2.2`, applies the pinned patches in `environment/gpu/`, and builds `batch-prove-gpu` and `record-prove-gpu`.

## 4. Download, Extract, and Prepare the VED Dataset (Optional)

Offline figure/table reproduction (`scripts/reproduce.py`) and synthetic smoke checks do **not** require downloading VED. To prepare the full 13-month VED dataset (`22,436,808` records, `3,389` vehicle-month partitions) in a writable directory `/data/ved`:

```bash
python experiments/prepare_ved.py fetch --out /data/ved/source
python experiments/audit_ved.py --dataset /data/ved/source --out /data/ved/audit
python experiments/ved.py --dataset /data/ved/source --out /data/ved/run \
  --jobs 1 --threads 4 --records 1024
```

`prepare_ved.py fetch` verifies immutable Git blobs, checks SHA-256 digests, validates archive member paths, and extracts the raw CSV/XLSX archives using `7z`. See [dataset.md](dataset.md) for full resource notes.

## 5. Mandatory Environment Preflight (`scripts/doctor.py`)

Before running experiments, verify the active environment:

```bash
python scripts/doctor.py --suite gas
python scripts/doctor.py --suite performance
python scripts/doctor.py --suite plots
python scripts/doctor.py --suite dataset
python scripts/doctor.py --suite all
```

Experiment entry points (`run_experiments.py`, `benchmark.py`, `batch.py`) automatically run `doctor.py` checks before executing and abort with a clear diagnostic if required tools are missing. For experienced users testing on a slightly different minor Python version, pass `--skip-doctor` (this bypass is recorded in the run metadata).
