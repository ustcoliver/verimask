"""Build and validate fresh synthetic multi-round protocols on local Linux."""

from pathlib import Path
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time

from eth_abi import encode
from eth_utils import keccak

from evm import run_node

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "experiments"))

from output_paths import output_directory


def save(path, value):
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--out",
        type=Path,
        required=True,
        help="New output on a native Linux filesystem",
    )
    parser.add_argument(
        "--algorithm", choices=["sha256", "keccak256", "both"], default="both"
    )
    parser.add_argument(
        "--solc", default="solc", help="Native Solidity 0.8.28 compiler"
    )
    parser.add_argument(
        "--skip-node", action="store_true", help="Run off-chain and Foundry checks only"
    )
    args = parser.parse_args()
    if sys.platform != "linux":
        raise SystemExit("This runner supports Linux only.")
    repo = Path(__file__).resolve().parents[1]
    out = output_directory(args.out)
    out.mkdir(parents=True, exist_ok=False)
    (out / "logs").mkdir()
    (out / "bin").mkdir()
    env = dict(
        os.environ,
        GOTOOLCHAIN="go1.26.8",
        GOMAXPROCS="12",
        GOAMD64="v1",
        CGO_ENABLED="0",
    )
    records = []
    report = {
        "complete": False,
        "scope": "Synthetic local functional checks, not formal benchmark data",
        "algorithms": {},
    }

    def run(label, command, cwd=repo, extra=None):
        print(label, flush=True)
        command = [str(x) for x in command]
        start = time.monotonic()
        p = subprocess.run(
            command,
            cwd=cwd,
            env=dict(env, **(extra or {})),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=900,
        )
        (out / "logs" / (label + ".log")).write_text(p.stdout, encoding="utf-8")
        records.append(
            {
                "label": label,
                "command": command,
                "cwd": str(cwd),
                "exit_code": p.returncode,
                "elapsed_seconds": time.monotonic() - start,
            }
        )
        save(out / "commands.json", records)
        if p.returncode:
            raise RuntimeError(label + "\n" + p.stdout[-6000:])
        return p.stdout

    inputs = list((repo / "circuits").glob("*.go")) + list(
        (repo / "payment").glob("*.go")
    )
    inputs += list((repo / "cmd").rglob("*.go")) + list(
        (repo / "contracts/src").glob("*.sol")
    )
    inputs += list((repo / "contracts/test").glob("*.sol")) + [
        repo / "go.mod",
        repo / "go.sum",
    ]
    inputs += [Path(__file__), Path(__file__).with_name("evm.py")]
    before = {
        p.relative_to(repo).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in inputs
    }
    save(out / "source-hashes.json", before)
    try:
        for name, command in [
            ("go", ["go", "version"]),
            ("forge", ["forge", "--version"]),
            ("anvil", ["anvil", "--version"]),
            ("solc", [args.solc, "--version"]),
        ]:
            report[name] = run(name + "-version", command).strip()
        exe = out / "bin/protocol-fixture"
        buyer = out / "bin/round-verify"
        run("build-protocol", ["go", "build", "-o", exe, "./cmd/protocol-fixture"])
        run("build-buyer", ["go", "build", "-o", buyer, "./cmd/round-verify"])
        for algorithm in (
            ["sha256", "keccak256"] if args.algorithm == "both" else [args.algorithm]
        ):
            work = out / algorithm
            work.mkdir()
            suite = work / "payment-suite"
            run(
                algorithm + "-payment-keys",
                [exe, "keys", "--algorithm", algorithm, "--out", suite],
            )
            info = json.loads((suite / "info.json").read_text())
            project = work / "evm"
            project.mkdir()
            for name in ["src", "test", "lib"]:
                shutil.copytree(repo / "contracts" / name, project / name)
            shutil.copyfile(repo / "contracts/foundry.toml", project / "foundry.toml")
            shutil.copyfile(
                suite / "PaymentVerifier.sol", project / "src/PaymentVerifier.sol"
            )
            run(
                algorithm + "-contracts",
                ["forge", "build", "--offline", "--use", args.solc],
                project,
            )
            artifact = json.loads(
                (project / "out/PaymentVerifier.sol/Verifier.json").read_text()
            )
            runtime = artifact["deployedBytecode"]["object"].removeprefix("0x")
            binding = [
                0x3000,
                int.from_bytes(keccak(bytes.fromhex(runtime)), "big"),
                int(info["vk_sha256"], 16),
            ]
            config = work / "payment-config.json"
            save(config, {"algorithm": algorithm, "suite": str(suite), "key": binding})
            fixture_dir = work / "run"
            run(
                algorithm + "-prepare",
                [
                    exe,
                    "generate",
                    "--algorithm",
                    algorithm,
                    "--payment-config",
                    config,
                    "--out",
                    fixture_dir,
                ],
            )
            fixture = fixture_dir / "fixture.json"
            data = json.loads(fixture.read_text())
            assert data["complete"] and len(data["sessions"]) == 2
            for session in range(2):
                d = fixture_dir / "buyer" / ("session%d" % session)
                for number in range(1, 4):
                    trusted = d / "trusted" / ("request%d.json" % number)
                    shutil.copyfile(
                        fixture_dir
                        / "seller"
                        / ("session%d" % session)
                        / ("round%d" % number)
                        / "buyer-request.json",
                        trusted,
                    )
                    command = [
                        buyer,
                        "--history",
                        d / "history.json",
                        "--trusted",
                        trusted,
                        "--proposal",
                        d / ("round%d" % number),
                    ]
                    run("%s-buyer-%d-%d-proof" % (algorithm, session, number), command)
                    result = run(
                        "%s-buyer-%d-%d-data" % (algorithm, session, number),
                        command + ["--delivery", d / ("delivered%d.json" % number)],
                    )
                    assert json.loads(result.strip().splitlines()[-1])[
                        "delivery_checked"
                    ]
                assert not any(
                    p.name in {"witness.bin", "pk.bin", "ccs.bin"} for p in d.rglob("*")
                )
            data["payment_runtime"] = "0x" + runtime
            fixtures = project / "fixtures"
            fixtures.mkdir()
            save(fixtures / "fixture.json", data)
            run(
                algorithm + "-forge-tests",
                ["forge", "test", "--use", args.solc, "--offline", "-vv"],
                project,
                {"VERIMASK_FIXTURE": str(fixtures / "fixture.json")},
            )
            result = {
                "rounds": 3,
                "sessions": 2,
                "proofs_per_round": 6,
                "new_data_setup_calls": data["new_setup_calls"],
                "foundry_pass": True,
            }
            if not args.skip_node:
                result["node"] = run_node(
                    work,
                    project,
                    exe,
                    fixture_dir / "keys",
                    fixture,
                    info,
                    algorithm,
                    lambda label, command: run(algorithm + "-" + label, command),
                )
            report["algorithms"][algorithm] = result
            save(out / "report.json", report)
        after = {
            p.relative_to(repo).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in inputs
        }
        if before != after:
            raise RuntimeError("Source files changed during acceptance")
        report["complete"] = True
    finally:
        save(out / "report.json", report)
    print(json.dumps(report), flush=True)


if __name__ == "__main__":
    main()
