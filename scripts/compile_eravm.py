"""Compile a separate native EraVM target with the accepted paired compilers."""

import argparse
import hashlib
import json
from pathlib import Path
import subprocess

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "experiments"))

from output_paths import output_directory


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--payment-verifier", type=Path, required=True)
    p.add_argument(
        "--zksolc", type=Path, required=True, help="zksolc 1.5.11 executable"
    )
    p.add_argument(
        "--solc", type=Path, required=True, help="ZKsync solc 0.8.28-1.0.2 executable"
    )
    a = p.parse_args()
    a.out = output_directory(a.out)
    a.out.mkdir(parents=True, exist_ok=False)
    versions = {
        name: subprocess.check_output([str(path.resolve()), "--version"], text=True)
        for name, path in [("zksolc", a.zksolc), ("solc", a.solc)]
    }
    if "1.5.11" not in versions["zksolc"] or "0.8.28-1.0.2" not in versions["solc"]:
        raise ValueError("Compiler versions differ from pinned EraVM pair")
    if (
        hashlib.sha256(a.solc.read_bytes()).hexdigest()
        != "2b611f666099ed075eda6c7053e4901d0a70c63658a973fba7659a524f5ffe4d"
    ):
        raise ValueError("Paired solc digest differs")
    root = Path(__file__).resolve().parents[1]
    sources = {
        p.name: {"content": p.read_text()}
        for p in (root / "contracts/src").glob("*.sol")
    }
    sources["PaymentVerifier.sol"] = {"content": a.payment_verifier.read_text()}
    text = sources["Groth16Verifier.sol"]["content"]
    evm_pairing_budget = "uint256 constant PAIRING_GAS = 181000;"
    native_pairing_budget = 1_500_000
    if text.count(evm_pairing_budget) != 1:
        raise ValueError("Unexpected EVM verifier; audit the native budget adaptation")
    sources["Groth16Verifier.sol"]["content"] = text.replace(
        evm_pairing_budget, f"uint256 constant PAIRING_GAS = {native_pairing_budget};"
    )
    compiler_input = {
        "language": "Solidity",
        "sources": sources,
        "settings": {
            "optimizer": {"enabled": True, "runs": 200, "mode": "3"},
            "viaIR": True,
            "evmVersion": "cancun",
            "codegen": "yul",
            "outputSelection": {"*": {"*": ["abi", "irOptimized"]}},
        },
    }
    path = a.out / "compiler-input.json"
    path.write_text(json.dumps(compiler_input, indent=2) + "\n")
    command = [
        str(a.zksolc.resolve()),
        "--solc",
        str(a.solc.resolve()),
        "--standard-json",
        str(path),
    ]
    result = subprocess.run(command, capture_output=True, text=True)
    (a.out / "compiler-stderr.log").write_text(result.stderr)
    (a.out / "compiler-output.json").write_text(result.stdout)
    data = json.loads(result.stdout)
    if result.returncode or any(
        e.get("severity") == "error" for e in data.get("errors", [])
    ):
        raise RuntimeError("EraVM compilation failed; see compiler output")
    (a.out / "metadata.json").write_text(
        json.dumps(
            {
                "complete": True,
                "target": "native EraVM",
                "versions": versions,
                "compiler_sha256": {
                    n: hashlib.sha256(p.read_bytes()).hexdigest()
                    for n, p in [("zksolc", a.zksolc), ("solc", a.solc)]
                },
                "input_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "pairing_forwarded_gas": native_pairing_budget,
                "validation": "Compilation only. No native-node proof execution or testnet transaction is implied.",
            },
            indent=2,
        )
        + "\n"
    )
    print(a.out)


if __name__ == "__main__":
    main()
