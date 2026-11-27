# Linux installation

The validated CPU environment is Linux x86_64, Debian 13, Python 3.13.5 and
Go 1.26.8. WSL2 works; use its native filesystem for large key and dataset files.
The paper GPU environment uses Ubuntu 22.04, GCC 11.4.0, CUDA toolkit 13.3.33
and NVIDIA driver 610.43.02. A driver capability label is not a toolkit version.
The GPU setup and batch drivers also pass with Python 3.10.12 and CMake 3.22.1
on that host; plotting uses the pinned Python 3.13.5 environment.

## Base tools

Install Python 3.13 with venv, Git, curl, C/C++ build tools, CMake, patch,
pkg-config, GNU time, util-linux and 7-Zip using your distribution's package
manager. `7z` must be on PATH for VED extraction. CPU builds do not need CUDA.

Install Go from [the official distribution](https://go.dev/dl/). An existing Go
installation with toolchain-download support can obtain the pinned toolchain:

```bash
export PATH="/usr/local/go/bin:$PATH"
export GOTOOLCHAIN=go1.26.8 GOAMD64=v1 CGO_ENABLED=0
go version
go mod download
```

`go version` must report 1.26.8. Automation may skip shell startup files; set
PATH explicitly in the job.

## Isolated Python and chain tools

From the repository root:

```bash
python3.13 scripts/setup_linux.py --prefix .tools
export PATH="$PWD/.tools/bin:$PWD/.tools/venv/bin:$PATH"
export GOTOOLCHAIN=go1.26.8 GOAMD64=v1 CGO_ENABLED=0
python scripts/doctor.py
```

Use `doctor.py --suite gas`, `--suite performance` or `--suite plots` to check
only that workflow. A CPU-only performance check requires Go and the Python
standard library, while Gas needs Foundry and the ABI/account packages. GPU
suite execution also checks the selected prover and ICICLE runtime libraries.

The installer verifies committed SHA-256 digests for Foundry 1.8.5 and native
solc 0.8.28, creates a venv and installs every dependency at the version in
`environment/requirements.lock`. It does not edit global settings. Add
`--legacy-solc` for the separate `solc-0.4.26` baseline compiler. Retain a failed
`.part` download for diagnosis and retry using a fresh prefix.

The important Python versions are matplotlib 3.11.2, NumPy 2.5.4, Pillow 12.3.0
and eth-account 0.13.7. The lock also fixes ABI, hashing and font dependencies.
Times New Roman is optional; DejaVu Serif is the Linux fallback. Fonts do not
change the numerical figure data.

## Network and optional targets

HTTPS downloads honor `HTTP_PROXY` and `HTTPS_PROXY`. Set a suitable `GOPROXY`
for your session if needed, while retaining checksum database verification.
The public commands require no particular proxy, SSH alias or account identity.

GPU setup is described in [experiments](experiments.md). The native EraVM pair
is zksolc 1.5.11 and ZKsync solc 0.8.28-1.0.2; ordinary solc 0.8.28 cannot
substitute for the latter. See [contracts](contracts.md) and
`environment/versions.json`.

Add `--eravm` to `setup_linux.py` to install checksum-pinned `zksolc` and
`solc-zksync` alongside the ordinary EVM compiler. The setup does not overwrite
`solc` with its ZKsync fork.
