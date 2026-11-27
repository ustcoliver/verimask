"""Measure the author trade circuits with the documented acceptance-key binding fix.

Every successful purchase uses a linked order, current encrypted account, on-chain
Merkle roots, a genuine acceptance proof, and an actual key-delivery event.
No Anvil storage injection or verification bypass is used.
"""

import argparse
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
import urllib.request
from functools import lru_cache

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "experiments"))
from output_paths import output_directory


def word(value):
    return int(value).to_bytes(32, "big")


def encode(args):
    head, tail = (b"", b"")
    for value in args:
        if isinstance(value, list):
            head += word(len(args) * 32 + len(tail))
            tail += word(len(value)) + b"".join((word(x) for x in value))
        else:
            head += word(value)
    return head + tail


@lru_cache(maxsize=None)
def sig(text):
    return bytes.fromhex(
        subprocess.check_output(["cast", "sig", text], text=True).strip()[2:]
    )


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--fixture", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--project", type=Path, required=True)
    p.add_argument("--client", type=Path, required=True)
    a = p.parse_args()
    out = output_directory(a.out)
    f = json.loads(a.fixture.read_text())
    out.mkdir(parents=True, exist_ok=False)
    if not f.get("accept_delivery_binding_fix") or f.get("original_trade_circuits"):
        raise ValueError("Only the delivery-binding-corrected fixture is accepted")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    local_rpc = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def rpc(method, params=[]):
        req = urllib.request.Request(
            url,
            json.dumps(
                dict(jsonrpc="2.0", id=1, method=method, params=params)
            ).encode(),
            {"Content-Type": "application/json"},
        )
        with local_rpc.open(req, timeout=120) as r:
            j = json.load(r)
        if "error" in j:
            raise RuntimeError(json.dumps(j["error"]))
        return j["result"]

    command = [
        "anvil",
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        "--chain-id",
        "31337",
        "--hardfork",
        "cancun",
        "--gas-limit",
        "30000000",
        "--silent",
    ]
    log = (out / "anvil.log").open("w", encoding="utf8")
    proc = subprocess.Popen(
        command,
        stdout=log,
        stderr=subprocess.STDOUT,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    receipts = []
    events = []
    costs = []
    receipt_file = (out / "transactions.jsonl").open("w", encoding="utf8")
    try:
        for _ in range(100):
            try:
                accounts = rpc("eth_accounts")
                break
            except Exception:
                time.sleep(0.1)
        else:
            raise RuntimeError("node readiness")
        seller, buyer = accounts[:2]

        def tx(label, to, data, sender=buyer, value=0, expected=1):
            req = {
                "from": sender,
                "data": "0x" + data.hex(),
                "gas": hex(29000000),
                "value": hex(value),
            }
            if to:
                req["to"] = to
            row = dict(label=label, request=req)
            if expected == 0:
                try:
                    row["eth_call"] = rpc("eth_call", [req, "latest"])
                except Exception as e:
                    row["error"] = str(e)
            txhash = rpc("eth_sendTransaction", [req])
            for _ in range(200):
                r = rpc("eth_getTransactionReceipt", [txhash])
                if r is not None:
                    break
                time.sleep(0.05)
            if r is None:
                raise RuntimeError("receipt timeout")
            row.update(
                receipt=r, status=int(r["status"], 16), gas_used=int(r["gasUsed"], 16)
            )
            receipts.append(row)
            receipt_file.write(json.dumps(row) + "\n")
            receipt_file.flush()
            if row["status"] != expected:
                raise RuntimeError(
                    f"{label}: status {row['status']}, expected {expected}; tx={txhash}"
                )
            return row

        def call(name, args=[]):
            value = rpc(
                "eth_call",
                [
                    {"to": market, "data": "0x" + (sig(name) + encode(args)).hex()},
                    "latest",
                ],
            )
            return [int(value[i : i + 64], 16) for i in range(2, len(value), 64)]

        artifact = json.loads(
            (a.project / "out/AdaptedMarket.sol/AdaptedMarket.json").read_text()
        )
        code = bytes.fromhex(artifact["bytecode"]["object"].removeprefix("0x"))
        ctor = encode(
            [
                f["vk_generate"],
                f["vk_accept"],
                f["vk_register"],
                f["vk_deposit"],
                int(seller, 16),
                f["seller_id"],
            ]
        )
        r = tx("deploy", None, code + ctor, seller)
        market = r["receipt"]["contractAddress"]
        if not call("roots()") == [int(f["initial_root"])] * 2:
            raise ValueError(
                "Check failed: call('roots()') == [int(f['initial_root'])] * 2"
            )
        tx(
            "register-data",
            market,
            sig("registerData(uint256[],uint256[])")
            + encode([f["register"]["proof"], f["register"]["inputs"]]),
            seller,
        )
        if not call("registered(uint256)", [f["register"]["inputs"][0]]) == [1]:
            raise ValueError(
                "Check failed: call('registered(uint256)', [f['register']['inputs'][0]]) == [1]"
            )
        tx(
            "fund-account",
            market,
            sig("fund(uint256[],uint256[])")
            + encode([f["deposit"]["proof"], f["deposit"]["inputs"]]),
            buyer,
            f["initial_balance"],
        )
        if not call("roots()") == [int(f["initial_root"]), int(f["funded_note_root"])]:
            raise ValueError(
                "Check failed: call('roots()') == [int(f['initial_root']), int(f['funded_note_root'])]"
            )
        delivered_topic = (
            subprocess.check_output(
                ["cast", "keccak", "Delivered(uint256[10])"], text=True
            )
            .strip()
            .lower()
        )
        order_topic = (
            subprocess.check_output(
                ["cast", "keccak", "Order(uint256,uint256,uint256[9])"], text=True
            )
            .strip()
            .lower()
        )
        for row in f["rounds"]:
            i = row["index"]
            g = row["generate"]
            acc = row["accept"]
            gd = sig("generateTrade(uint256[],uint256[])") + encode(
                [g["proof"], g["inputs"]]
            )
            ad = sig("acceptTrade(uint256[],uint256[])") + encode(
                [acc["proof"], acc["inputs"]]
            )
            if i == 0:
                wrong = g["inputs"].copy()
                wrong[0] = str(int(wrong[0]) + 1)
                tx(
                    "reject-wrong-generate",
                    market,
                    sig("generateTrade(uint256[],uint256[])")
                    + encode([g["proof"], wrong]),
                    expected=0,
                )
            gr = tx(f"generate-{i}", market, gd)
            if not call("roots()")[0] == int(row["root"]):
                raise ValueError("Check failed: call('roots()')[0] == int(row['root'])")
            if not [
                call("balances(address,uint256)", [int(buyer, 16), j])[0]
                for j in range(4)
            ] == list(map(int, g["inputs"][10:14])):
                raise ValueError(
                    "Check failed: [call('balances(address,uint256)', [int(buyer, 16), j])[0] for j in range(4)] == list(map(int, g['inputs'][10:14]))"
                )
            order_logs = [
                x
                for x in gr["receipt"]["logs"]
                if x["topics"][0].lower() == order_topic
            ]
            if not len(order_logs) == 1:
                raise ValueError("Check failed: len(order_logs) == 1")
            vals = [
                int(order_logs[0]["data"][j : j + 64], 16)
                for j in range(2, len(order_logs[0]["data"]), 64)
            ]
            if not vals == [int(g["inputs"][0]), i] + list(
                map(int, g["inputs"][1:6] + g["inputs"][14:18])
            ):
                raise ValueError(
                    "Check failed: vals == [int(g['inputs'][0]), i] + list(map(int, g['inputs'][1:6] + g['inputs'][14:18]))"
                )
            if i == 0:
                wrong = acc["inputs"].copy()
                wrong[-1] = str(int(wrong[-1]) + 1)
                tx(
                    "reject-wrong-accept",
                    market,
                    sig("acceptTrade(uint256[],uint256[])")
                    + encode([acc["proof"], wrong]),
                    seller,
                    expected=0,
                )
            ar = tx(f"accept-{i}", market, ad, seller)
            if not call("roots()") == [int(row["root"]), int(row["note_root"])]:
                raise ValueError(
                    "Check failed: call('roots()') == [int(row['root']), int(row['note_root'])]"
                )
            if not call("nullifiers(uint256)", [acc["inputs"][1]]) == [1]:
                raise ValueError(
                    "Check failed: call('nullifiers(uint256)', [acc['inputs'][1]]) == [1]"
                )
            if not call("noteExists(uint256)", [acc["inputs"][2]]) == [1]:
                raise ValueError(
                    "Check failed: call('noteExists(uint256)', [acc['inputs'][2]]) == [1]"
                )
            logs = [
                x
                for x in ar["receipt"]["logs"]
                if x["topics"][0].lower() == delivered_topic
            ]
            if not len(logs) == 1:
                raise ValueError("Check failed: len(logs) == 1")
            emitted = [
                str(int(logs[0]["data"][j : j + 64], 16))
                for j in range(2, len(logs[0]["data"]), 64)
            ]
            if not emitted == acc["inputs"]:
                raise ValueError("Check failed: emitted == acc['inputs']")
            events.append(dict(index=i, inputs=emitted))
            costs.append(
                dict(
                    index=i,
                    generate=gr["gas_used"],
                    accept=ar["gas_used"],
                    total=gr["gas_used"] + ar["gas_used"],
                )
            )
            if i == 0:
                tx("reject-replayed-generate", market, gd, expected=0)
                tx("reject-replayed-accept", market, ad, seller, expected=0)
            print(f"PURCHASE {i + 1}: {costs[-1]['total']} gas", flush=True)
        if (
            not int(rpc("eth_getBalance", [market, "latest"]), 16)
            == f["initial_balance"]
        ):
            raise ValueError(
                "Check failed: int(rpc('eth_getBalance', [market, 'latest']), 16) == f['initial_balance']"
            )
        for row in f["rounds"]:
            c = row["claim"]
            note = row["accept"]["inputs"][2]
            if row["index"] == 0:
                tx(
                    "reject-wrong-opening",
                    market,
                    sig("redeem(uint256,uint256,uint256)")
                    + encode([note, int(c["opening"]) + 1, c["fee"]]),
                    seller,
                    expected=0,
                )
            before = int(rpc("eth_getBalance", [seller, "latest"]), 16)
            r = tx(
                f"redeem-{row['index']}",
                market,
                sig("redeem(uint256,uint256,uint256)")
                + encode([note, c["opening"], c["fee"]]),
                seller,
            )
            after = int(rpc("eth_getBalance", [seller, "latest"]), 16)
            if not after == before + int(c["fee"]) - r["gas_used"] * int(
                r["receipt"]["effectiveGasPrice"], 16
            ):
                raise ValueError(
                    "Check failed: after == before + int(c['fee']) - r['gas_used'] * int(r['receipt']['effectiveGasPrice'], 16)"
                )
        if not int(rpc("eth_getBalance", [market, "latest"]), 16) == 5:
            raise ValueError(
                "Check failed: int(rpc('eth_getBalance', [market, 'latest']), 16) == 5"
            )
        (out / "deliveries.json").write_text(
            json.dumps(events, indent=2), encoding="utf8"
        )
        executable = a.client
        result = subprocess.run(
            [
                str(executable),
                "verify-deliveries",
                str(a.fixture.parent / "client.json"),
                str(out / "deliveries.json"),
            ],
            capture_output=True,
            text=True,
        )
        (out / "decrypt.log").write_text(result.stdout + result.stderr, encoding="utf8")
        if not result.returncode == 0:
            raise ValueError("Check failed: result.returncode == 0")
        summaries = [
            dict(
                count=n,
                generate=sum((x["generate"] for x in costs[:n])),
                accept=sum((x["accept"] for x in costs[:n])),
                total=sum((x["total"] for x in costs[:n])),
            )
            for n in sorted(set([1, len(costs), 20, 40, 60, 80, 100]))
            if n <= len(costs)
        ]
        (out / "results.json").write_text(
            json.dumps(
                dict(
                    complete=True,
                    protocol="adapted author trade circuits; reconstructed initialization and redemption",
                    accept_delivery_binding_fix=f.get(
                        "accept_delivery_binding_fix", False
                    ),
                    registration_mode=f["registration"],
                    deposit_mode=f["deposit"],
                    measured_operations=["generateTrade", "acceptTrade"],
                    separately_recorded_operations=[
                        "deployment",
                        "data registration",
                        "funding",
                        "redemption",
                    ],
                    count=len(costs),
                    normal_purchase_costs=costs,
                    prefix_totals=summaries,
                    initialization=[
                        dict(label=x["label"], gas=x["gas_used"]) for x in receipts[:3]
                    ],
                    all_data_decrypted=True,
                    all_fees_redeemed=True,
                    storage_injection=False,
                    verification_bypass=False,
                ),
                indent=2,
            ),
            encoding="utf8",
        )
        (out / "node-info.json").write_text(
            json.dumps(rpc("anvil_nodeInfo"), indent=2), encoding="utf8"
        )
    finally:
        proc.terminate()
        proc.wait(timeout=10)
        log.close()
        receipt_file.close()


if __name__ == "__main__":
    main()
