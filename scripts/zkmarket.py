"""Measure the paper's corrected zkMarket adaptation on independent local nodes."""

import argparse
import csv
import hashlib
import json
import os
import platform
from pathlib import Path
import statistics
import subprocess
import sys

from zkmarket_sources import prepare, TEMPLATE

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "experiments"))
from output_paths import output_directory

ROOT = Path(__file__).resolve().parents[1]


def write(path, value):
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def audit_case(fixture, folder, counts, repeat):
    f = json.loads(Path(fixture).read_text())
    folder = Path(folder)
    result = json.loads((folder / "results.json").read_text())
    receipts = [
        json.loads(line)
        for line in (folder / "transactions.jsonl").read_text().splitlines()
    ]
    index = {r["label"]: r for r in receipts}
    n = f["count"]
    require(
        result.get("complete") and result["count"] == n and len(f["rounds"]) == n,
        "Incomplete linked purchases",
    )
    require(len(receipts) == len(index) == 3 * n + 8, "Missing or duplicate receipt")
    require(
        len({r["receipt"]["transactionHash"] for r in receipts}) == len(receipts),
        "Repeated transaction",
    )
    require(
        f["accept_delivery_binding_fix"]
        and not f["original_trade_circuits"]
        and result["accept_delivery_binding_fix"]
        and f["actual_tree_depth"] == 32
        and f["payload_bytes"] == 960,
        "Wrong adaptation or workload",
    )
    require(
        result["all_data_decrypted"]
        and result["all_fees_redeemed"]
        and not result["storage_injection"]
        and not result["verification_bypass"],
        "Incomplete delivery/accounting acceptance",
    )
    require(
        f"ONCHAIN_DELIVERIES_VERIFIED {n}" in (folder / "decrypt.log").read_text(),
        "Actual event decryption is missing",
    )
    rejected = {r["label"] for r in receipts if r["status"] == 0}
    require(
        rejected
        == {
            "reject-wrong-generate",
            "reject-wrong-accept",
            "reject-replayed-generate",
            "reject-replayed-accept",
            "reject-wrong-opening",
        },
        "Negative checks differ",
    )
    for receipt in receipts:
        raw = receipt["receipt"]
        require(
            int(raw["status"], 16) == receipt["status"]
            and int(raw["gasUsed"], 16) == receipt["gas_used"],
            "Receipt fields differ",
        )
    costs = []
    for i, row in enumerate(f["rounds"]):
        require(
            row["index"] == i
            and row["generate"]["constraints"] == 12882
            and row["accept"]["constraints"] == 24575
            and len(row["generate"]["inputs"]) == 18
            and len(row["accept"]["inputs"]) == 10,
            "Circuit configuration differs",
        )
        g, a = index[f"generate-{i}"], index[f"accept-{i}"]
        require(g["status"] == a["status"] == 1, "Failed trade")
        cost = result["normal_purchase_costs"][i]
        require(
            cost["generate"] == g["gas_used"]
            and cost["accept"] == a["gas_used"]
            and cost["total"] == g["gas_used"] + a["gas_used"],
            "Purchase sum differs",
        )
        costs.append(
            dict(
                repeat=repeat,
                purchase=i + 1,
                generate=g["gas_used"],
                accept=a["gas_used"],
                total=cost["total"],
            )
        )
    prefixes = []
    for count in counts:
        prefixes.append(
            dict(
                repeat=repeat,
                count=count,
                generate=sum(r["generate"] for r in costs[:count]),
                accept=sum(r["accept"] for r in costs[:count]),
                total=sum(r["total"] for r in costs[:count]),
            )
        )
    return prefixes, costs


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--counts", type=int, nargs="+", default=[20, 40, 60, 80, 100])
    p.add_argument("--repeats", type=int, default=3)
    p.add_argument("--threads", type=int, default=4)
    p.add_argument("--seed", type=int, default=2026110600)
    p.add_argument("--rust-toolchain", default="1.95.0")
    p.add_argument("--solc", default="0.8.2", help="Compiler path or Foundry version")
    p.add_argument(
        "--author-source",
        type=Path,
        help="Optional local checkout; every file is checksum-checked",
    )
    p.add_argument(
        "--mimc-source",
        type=Path,
        help="Optional checksum-checked historical MiMC7.sol",
    )
    args = p.parse_args()
    if (
        args.counts != sorted(set(args.counts))
        or not args.counts
        or not 1 <= min(args.counts) <= max(args.counts) <= 100
    ):
        p.error("Use sorted, distinct counts in 1..100")
    if (
        args.repeats < 2
        or args.threads < 1
        or args.seed < 0
        or args.seed + args.repeats >= 2**64
    ):
        p.error("Use at least two repeats, positive threads and uint64 seeds")
    out = output_directory(args.out)
    out.mkdir(parents=True, exist_ok=False)
    (out / "logs").mkdir()
    state = dict(
        complete=False,
        measurement_kind="adapted and delivery-binding-corrected implementation",
        counts=args.counts,
        repeats=args.repeats,
        rayon_threads=args.threads,
        platform=platform.platform(),
        python=sys.version,
        rust_toolchain=args.rust_toolchain,
        solidity_compiler=args.solc,
        commands=[],
        source_sha256={},
        timing_scope="Gas only; proof CPU timings are not compared",
    )
    sources = [
        *TEMPLATE.rglob("*"),
        Path(__file__),
        ROOT / "scripts/zkmarket_chain.py",
        ROOT / "scripts/zkmarket_sources.py",
        ROOT / "experiments/output_paths.py",
    ]
    state["source_sha256"] = {
        s.relative_to(ROOT).as_posix(): hashlib.sha256(s.read_bytes()).hexdigest()
        for s in sources
        if s.is_file()
    }
    report = out / "summary.json"
    write(report, state)
    env = os.environ | {
        "RAYON_NUM_THREADS": str(args.threads),
        "CARGO_TARGET_DIR": str(out / "project/target"),
    }

    def run(argv, label, cwd=ROOT):
        print(label, flush=True)
        with (out / "logs" / (label + ".log")).open("wb") as log:
            result = subprocess.run(
                list(map(str, argv)),
                cwd=cwd,
                env=env,
                stdout=log,
                stderr=subprocess.STDOUT,
            )
        state["commands"].append(
            dict(argv=list(map(str, argv)), returncode=result.returncode)
        )
        write(report, state)
        if result.returncode:
            raise RuntimeError(
                "Command failed; see " + str(out / "logs" / (label + ".log"))
            )

    try:
        project = out / "project"
        state["upstream"] = prepare(project, args.author_source, args.mimc_source)
        cargo = ["cargo", "+" + args.rust_toolchain]
        for name, argv in [
            ("rustc", ["rustc", "+" + args.rust_toolchain, "--version"]),
            ("cargo", [*cargo, "--version"]),
            ("forge", ["forge", "--version"]),
            ("anvil", ["anvil", "--version"]),
            ("cast", ["cast", "--version"]),
        ]:
            state.setdefault("tools", {})[name] = subprocess.check_output(
                argv, text=True
            ).strip()
        run(
            [*cargo, "build", "--release", "--locked", "--bins", "--examples"],
            "rust-build",
            project,
        )
        run(
            ["forge", "build", "--root", project / "evm", "--use", args.solc],
            "solidity-build",
        )
        artifact = json.loads(
            (project / "evm/out/AdaptedMarket.sol/AdaptedMarket.json").read_text()
        )
        metadata = artifact["metadata"]
        require(
            metadata["compiler"]["version"].startswith("0.8.2+")
            and metadata["settings"]["evmVersion"] == "istanbul"
            and metadata["settings"]["optimizer"] == {"enabled": True, "runs": 200},
            "Compiler settings differ from the adopted zkMarket target",
        )
        state["compilation"] = metadata
        binary = (
            project
            / "target/release"
            / (
                "zkmarket-adapted-fixed-fixtures.exe"
                if os.name == "nt"
                else "zkmarket-adapted-fixed-fixtures"
            )
        )
        example = (
            project
            / "target/release/examples"
            / (
                "check_delivery_binding.exe"
                if os.name == "nt"
                else "check_delivery_binding"
            )
        )
        require(binary.is_file() and example.is_file(), "Private build outputs missing")
        state["binary_sha256"] = hashlib.sha256(binary.read_bytes()).hexdigest()
        binding = out / "binding-check.json"
        run([example, binding, "33"], "delivery-binding")
        check = json.loads(binding.read_text())
        require(
            not check["wrong_delivery_r1cs_satisfied"]
            and not check["wrong_delivery_proof_verified"]
            and not check["decrypts_to_registered_key"]
            and check["actual_tree_depth"] == 32,
            "Wrong-delivery relation was accepted",
        )
        measurements, purchases = [], []
        for repeat in range(1, args.repeats + 1):
            fixture = out / f"r{repeat}-fixture"
            run(
                [binary, fixture, str(max(args.counts)), str(args.seed + repeat)],
                f"r{repeat}-prove",
            )
            chain = out / f"r{repeat}-chain"
            run(
                [
                    sys.executable,
                    ROOT / "scripts/zkmarket_chain.py",
                    "--fixture",
                    fixture / "fixture.json",
                    "--out",
                    chain,
                    "--project",
                    project / "evm",
                    "--client",
                    binary,
                ],
                f"r{repeat}-chain",
            )
            rows, costs = audit_case(
                fixture / "fixture.json", chain, args.counts, repeat
            )
            measurements.extend(rows)
            purchases.extend(costs)
        points = []
        plot = []
        for n in args.counts:
            values = [row["total"] for row in measurements if row["count"] == n]
            points.append(
                dict(
                    count=n,
                    mean=statistics.mean(values),
                    sample_sd=statistics.stdev(values),
                    min=min(values),
                    max=max(values),
                )
            )
            plot.append(
                dict(scheme="zkMarket", N=n, kind="measured", gas_values=values)
            )
        write(out / "plot-data.json", plot)
        for name, rows in [
            ("prefix-measurements.csv", measurements),
            ("purchase-measurements.csv", purchases),
        ]:
            with (out / name).open("w", newline="", encoding="utf-8") as stream:
                writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
                writer.writeheader()
                writer.writerows(rows)
        require(
            all(
                hashlib.sha256((ROOT / name).read_bytes()).hexdigest() == sha
                for name, sha in state["source_sha256"].items()
            ),
            "Source changed during execution",
        )
        state.update(
            complete=True,
            results=measurements,
            points=points,
            binding_check=check,
            measured_operations=["generateTrade", "acceptTrade"],
            excluded_operations=[
                "deployment",
                "data registration",
                "funding",
                "redemption",
            ],
            trade_proofs=2 * max(args.counts) * args.repeats,
            expected_reverts=5 * args.repeats,
            all_events_decrypted=True,
            all_fees_redeemed=True,
        )
        state["evidence_sha256"] = {
            p.relative_to(out).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in out.rglob("*")
            if p.is_file()
            and (
                p.parent.name.endswith("-chain")
                or p.name in ("binding-check.json", "plot-data.json")
            )
        }
    except Exception as error:
        state["error"] = str(error)
        raise
    finally:
        write(report, state)
    print(out)


if __name__ == "__main__":
    main()
