"""Measure complete normal-session receipts using fresh proofs on local Anvil."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
from eth_utils import keccak
from eth_abi import encode
from evm import Node, raw, uint, address, fixed, dynamic_bytes

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "experiments"))

from output_paths import output_directory


def save(p, x):
    p.write_text(json.dumps(x, indent=2) + "\n")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--accepted",
        type=Path,
        required=True,
        help="Passed scripts/run_protocol.py output",
    )
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--algorithm", choices=["sha256", "keccak256"], default="keccak256")
    p.add_argument("--rounds", type=int, nargs="+", default=[1, 3])
    p.add_argument("--repeats", type=int, default=2, help="Use one repeat for a smoke measurement")
    a = p.parse_args()
    if min(a.rounds) < 1 or max(a.rounds) > 1024 or a.repeats < 1:
        p.error("Use 1..1024 rounds and at least one repeat")
    accepted = a.accepted.resolve()
    report = json.loads((accepted / "report.json").read_text())
    if not report["complete"] or a.algorithm not in report["algorithms"]:
        raise ValueError("Acceptance incomplete")
    source_hashes = hashlib.sha256((accepted / "source-hashes.json").read_bytes()).hexdigest()
    base = accepted / a.algorithm
    payment_verifier_hash = hashlib.sha256(
        (base / "payment-suite/PaymentVerifier.sol").read_bytes()
    ).hexdigest()
    project = base / "evm"
    exe = accepted / "bin/protocol-fixture"
    a.out = output_directory(a.out)
    a.out.mkdir(parents=True, exist_ok=False)
    info = json.loads((base / "payment-suite/info.json").read_text())
    env = os.environ | {"GOTOOLCHAIN": "go1.26.8", "GOMAXPROCS": "12", "GOGC": "100"}
    rows = []
    complete = False
    try:
        for n in a.rounds:
            for repeat in range(1, a.repeats + 1):
                folder = a.out / f"n{n}-r{repeat}"
                folder.mkdir()
                node = Node(folder, project)
                ok = False
                try:
                    node.start()
                    original = json.loads((base / "run/fixture.json").read_text())
                    owner, buyer = original["owner"], original["buyer"]
                    for who in [owner, buyer]:
                        node.rpc("anvil_setBalance", [who, hex(10**21)])
                        node.rpc("anvil_impersonateAccount", [who])
                    generic = node.deploy("Groth16Verifier")
                    hasher = node.deploy(
                        "SHA256Hasher" if a.algorithm == "sha256" else "PoseidonHasher"
                    )
                    pc = node.deploy("Verifier")
                    key = [
                        int(pc, 16),
                        int.from_bytes(
                            keccak(raw(node.rpc("eth_getCode", [pc, "latest"]))), "big"
                        ),
                        int(info["vk_sha256"], 16),
                    ]
                    checker = node.deploy(
                        "RoundVerifier",
                        address(generic),
                        address(hasher),
                        address(pc),
                        fixed(info["circuit_id"]),
                        (keccak(encode(["uint256[]"], [key])), False),
                    )
                    vc = node.deploy("SharedVC", address(checker))
                    dc = node.deploy("DataContract", address(owner))
                    config = folder / "payment-config.json"
                    save(
                        config,
                        {"algorithm": a.algorithm, "suite": info["suite"], "key": key},
                    )
                    latest = node.rpc("eth_getBlockByNumber", ["latest", False])
                    cutoff = int(latest["number"], 16) + 3
                    argv = [
                        str(exe),
                        "generate",
                        "--algorithm",
                        a.algorithm,
                        "--payment-config",
                        str(config),
                        # The default acceptance fixture has two record slots per
                        # dataset. Larger distinct-record sessions need a deeper
                        # RO circuit and fresh suites; setup is outside receipts.
                        *(["-cache", str(base / "run/keys")] if n <= 4 else []),
                        "-out",
                        str(folder / "run"),
                        "-keys-from",
                        str(base / "run/fixture.json"),
                        "-vc",
                        vc,
                        "-dc",
                        dc,
                        "-base-time",
                        str(int(latest["timestamp"], 16) + 3600),
                        "-cutoff",
                        str(cutoff),
                        "-rounds",
                        str(n),
                        "-sessions",
                        "1",
                    ]
                    with (folder / "prepare.log").open("wb") as log:
                        subprocess.run(
                            argv,
                            env=env,
                            stdout=log,
                            stderr=subprocess.STDOUT,
                            check=True,
                            timeout=7200,
                        )
                    f = json.loads((folder / "run/fixture.json").read_text())
                    s = f["sessions"][0]
                    create_args = node.check_session_request(f, s, checker)
                    for i, root in enumerate(f["roots"]):
                        node.transaction(
                            "register root",
                            owner,
                            dc,
                            node.calldata(
                                "DataContract", "register", uint(i), uint(1), uint(root)
                            ),
                        )
                    node.rpc("evm_mine")
                    # The normal workload submits only the latest released token.
                    # All N deliveries/proofs are nevertheless generated and checked.
                    begin = len(node.receipts)
                    balances = {
                        who: int(node.rpc("eth_getBalance", [who, "latest"]), 16)
                        for who in [owner, buyer]
                    }
                    opening = node.send(
                        "create session",
                        owner,
                        vc,
                        "create",
                        *create_args,
                        value=200,
                    )
                    node.check_opened_session(vc, checker, f, s, opening)
                    node.send(
                        "confirm session",
                        buyer,
                        vc,
                        "confirm",
                        uint(s["sid"]),
                        fixed(s["theta"]),
                        value=100 * n,
                    )
                    last = s["rounds"][-1]
                    node.send(
                        "record latest payment",
                        owner,
                        vc,
                        "recordPayment",
                        uint(s["sid"]),
                        uint(n),
                        uint(last["token"]),
                        dynamic_bytes(last["paymentSig"]),
                    )
                    node.close(vc, s["sid"], owner, buyer)
                    node.check(
                        "settled paid rounds", node.state(vc, s["sid"])[:2], [4, n]
                    )
                    node.check(
                        "settlement credits",
                        node.funds(vc, owner, buyer),
                        [200 + 100 * n, 200 + 100 * n, 0],
                    )
                    node.send("withdraw owner", owner, vc, "withdraw")
                    node.check(
                        "zero final balance", node.funds(vc, owner, buyer), [0, 0, 0]
                    )
                    txs = node.receipts[begin:]
                    if len(txs) != 6:
                        raise ValueError("Expected six normal-session transactions")
                    for who, expected in [(owner, 100 * n), (buyer, -100 * n)]:
                        fees = sum(
                            int(t["receipt"]["gasUsed"], 16)
                            * int(t["receipt"]["effectiveGasPrice"], 16)
                            for t in txs
                            if t["transaction"]["from"] == who
                        )
                        node.check(
                            "role net transfer " + who,
                            int(node.rpc("eth_getBalance", [who, "latest"]), 16)
                            - balances[who]
                            + fees,
                            expected,
                        )
                    row = {
                        "scheme": "Our scheme",
                        "N": n,
                        "repeat": repeat,
                        "algorithm": a.algorithm,
                        "funds_verified": True,
                        "independently_verified_rounds": n,
                        "kind": "measured",
                        "create_calldata_bytes": len(raw(txs[0]["transaction"]["data"])),
                        "total_gas": sum(int(t["receipt"]["gasUsed"], 16) for t in txs),
                        "infrastructure_gas": sum(
                            int(t["receipt"]["gasUsed"], 16)
                            for t in node.receipts[:begin]
                        ),
                        "operations": [
                            {
                                "label": t["label"],
                                "gas": int(t["receipt"]["gasUsed"], 16),
                                "hash": t["receipt"]["transactionHash"],
                            }
                            for t in txs
                        ],
                    }
                    save(folder / "measurement.json", row)
                    rows.append(row)
                    ok = True
                    print(n, repeat, row["total_gas"], flush=True)
                finally:
                    node.save(ok)
                    node.stop()
        save(
            a.out / "plot-data.json",
            [
                {
                    "scheme": "Our scheme",
                    "N": n,
                    "kind": "measured",
                    "gas_values": [r["total_gas"] for r in rows if r["N"] == n],
                }
                for n in a.rounds
            ],
        )
        complete = True
    finally:
        save(
            a.out / "results.json",
            {
                "complete": complete,
                "kind": "local-EVM-receipts",
                "accepted_source_sha256": source_hashes,
                "payment_verifier_source_sha256": payment_verifier_hash,
                "rows": rows,
            },
        )


if __name__ == "__main__":
    main()
