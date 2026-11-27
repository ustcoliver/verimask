"""Measure fresh generic verifier receipts and precompile decomposition on Osaka."""

import argparse
import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
from eth_abi import encode
from evm import Node
from build_generic_plonk_verifier import parameterize

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "experiments"))

from output_paths import output_directory


def frames(frame):
    yield frame
    for child in frame.get("calls", []):
        yield from frames(child)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--solc", default="solc")
    p.add_argument("--ch-index", type=int, default=1)
    a = p.parse_args()
    out = output_directory(a.out)
    out.mkdir(parents=True, exist_ok=False)
    root = Path(__file__).resolve().parents[1]
    env = os.environ | {
        "GOTOOLCHAIN": "go1.26.8",
        "GOAMD64": "v1",
        "CGO_ENABLED": "0",
        "GOMAXPROCS": "12",
    }

    def run(argv, label, cwd=root):
        with (out / (label + ".log")).open("wb") as log:
            subprocess.run(
                list(map(str, argv)),
                cwd=cwd,
                env=env,
                stdout=log,
                stderr=subprocess.STDOUT,
                check=True,
            )

    exe = out / "verification-fixture"
    run(["go", "build", "-o", exe, "./cmd/verification-fixture"], "build")
    run([exe, "--out", out / "fixtures", "--ch-index", str(a.ch_index)], "fixtures")
    project = out / "evm"
    (project / "src").mkdir(parents=True)
    for name in ["Groth16Verifier", "PlonkVerifier"]:
        shutil.copyfile(
            root / "contracts/src" / (name + ".sol"), project / "src" / (name + ".sol")
        )
    (project / "foundry.toml").write_text(
        '[profile.default]\nsrc="src"\nout="out"\nevm_version="cancun"\noptimizer=true\noptimizer_runs=200\nvia_ir=true\n'
    )
    run(["forge", "build", "--use", a.solc, "--offline"], "contracts", project)
    cases = json.loads((out / "fixtures/cases.json").read_text())
    for case in cases:
        if case["backend"] == "plonk":
            source, key = parameterize(
                (
                    out / "fixtures" / ("plonk-" + case["circuit"]) / "Verifier.sol"
                ).read_text()
            )
            if source != (root / "contracts/src/PlonkVerifier.sol").read_text():
                raise ValueError("Generated generic verifier differs")
            case["key"] = list(map(int, key["values"]))
    node = Node(out, project, hardfork="osaka")
    ok = False
    rows = []
    try:
        node.start()
        locations = {
            name: node.deploy(name) for name in ["Groth16Verifier", "PlonkVerifier"]
        }
        for case in cases:
            name = (
                "Groth16Verifier" if case["backend"] == "groth16" else "PlonkVerifier"
            )
            location = locations[name]
            selector = node.selector(name, "verify")

            def call(inputs=None, proof=None, key=None):
                return (
                    "0x"
                    + (
                        selector
                        + encode(
                            ["uint256[]", "bytes", "uint256[]"],
                            [
                                key or case["key"],
                                bytes.fromhex((proof or case["proof"])[2:]),
                                inputs or case["inputs"],
                            ],
                        )
                    ).hex()
                )

            data = call()
            node.check(
                "valid " + case["backend"] + case["circuit"],
                int(
                    node.rpc("eth_call", [{"to": location, "data": data}, "latest"]), 16
                ),
                1,
            )
            for label, changed in [
                ("inputs", call(inputs=[case["inputs"][0] + 1, *case["inputs"][1:]])),
                (
                    "proof",
                    call(
                        proof=case["proof"][:-2] + f"{int(case['proof'][-2:],16)^1:02x}"
                    ),
                ),
            ]:
                try:
                    accepted = int(
                        node.rpc(
                            "eth_call", [{"to": location, "data": changed}, "latest"]
                        ),
                        16,
                    )
                except RuntimeError as error:
                    if "revert" not in str(error).lower():
                        raise
                    accepted = 0
                node.check("rejected altered " + label, accepted, 0)
            for repeat in range(1, 4):
                receipt = node.transaction(
                    f"{case['backend']}-{case['circuit']}-{repeat}",
                    node.accounts[0],
                    location,
                    data,
                )
                tx = receipt["transactionHash"]
                trace = node.rpc(
                    "debug_traceTransaction", [tx, {"tracer": "callTracer"}]
                )
                fs = list(frames(trace))
                steps = node.rpc(
                    "debug_traceTransaction",
                    [
                        tx,
                        {
                            "disableMemory": True,
                            "disableStorage": True,
                            "disableStack": True,
                        },
                    ],
                )
                if int(trace["output"], 16) != 1 or any(f.get("error") for f in fs):
                    raise ValueError("Invalid verifier trace")
                if any(s["op"] in ["SLOAD", "SSTORE"] for s in steps["structLogs"]):
                    raise ValueError("Unexpected verifier storage")
                cost = lambda address: sum(
                    int(f["gasUsed"], 16)
                    for f in fs
                    if int(f.get("to", "0x0"), 16) == address
                )
                total = int(receipt["gasUsed"], 16)
                rows.append(
                    {
                        "backend": case["backend"],
                        "circuit": case["circuit"],
                        "repeat": repeat,
                        "public_inputs": len(case["inputs"]),
                        "total": total,
                        "pairing": cost(8),
                        "scalar_mul": cost(7),
                        "storage": 0,
                        "other": total - cost(8) - cost(7),
                        "transaction_hash": tx,
                        "calldata_sha256": hashlib.sha256(
                            bytes.fromhex(data[2:])
                        ).hexdigest(),
                    }
                )
                with gzip.open(out / (tx + ".trace.json.gz"), "wt") as stream:
                    json.dump(trace, stream)
        ok = True
    finally:
        (out / "results.json").write_text(
            json.dumps(
                {
                    "complete": ok,
                    "target": "local Osaka EVM",
                    "rows": rows,
                    "scope": "Fresh smoke CH/RO configuration; not the archived paper configuration",
                },
                indent=2,
            )
            + "\n"
        )
        node.save(ok)
        node.stop()
    print(out)


if __name__ == "__main__":
    main()
