"""Replay the adopted 2026-11-27 Ethereum transactions on Anvil 1.8.5 and verify zkSync Sepolia receipts."""

import argparse
import csv
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import json
import os
from pathlib import Path
import re
import socket
from statistics import mean, median
import subprocess
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "experiments"))

from output_paths import output_directory

ROUNDS = (20, 40, 60, 80, 100)
PROOFS = {(1, "ch1"): 5, (4, "ro"): 8}
SETTLEMENT = ("record latest payment", "start close", "finish close", "withdraw owner")
NORMAL = ("create session", "confirm session", *SETTLEMENT)
LABELS = {
    "Create session": ("normal create",),
    "Confirm session": ("normal confirm",),
    "Dispute: invalid proof": ("invalidCH dispute", "invalidRO dispute"),
    "Dispute: incorrect opening": ("wrongOpening dispute",),
    "Dispute: payment refusal": ("refusedLast dispute",),
}
CONTRACT_DEPLOYER = "0x0000000000000000000000000000000000008006"
CONTRACT_DEPLOYED_TOPIC0 = "0x290afdae231a3fc0bbae8b1af63698b0a1d79b21ad17df0342dfb952fe74f8e5"
CONTRACTS = (
    "Groth16Verifier",
    "PoseidonHasher",
    "Verifier",
    "RoundVerifier",
    "SharedVC",
    "DataContract",
)


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def dump(path, value):
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")


def checked(condition, message):
    if not condition:
        raise ValueError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def quantity(value):
    return int(value, 16) if isinstance(value, str) else value


def write_csv(path, rows):
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def check_manifest(data_dir):
    manifest = load(data_dir / "manifest.json")["files"]
    for rel, spec in manifest.items():
        if not (rel.startswith("gas/") or rel in ("provenance.json", "settlement/plot-data-measured.json")):
            continue
        raw = (data_dir / rel).read_bytes()
        checked(
            len(raw) == spec["bytes"] and sha(raw) == spec["sha256"],
            f"Paper data digest differs: {rel}",
        )


def successful(row):
    r = row["receipt"]
    checked(quantity(r["status"]) == 1, f"Failed transaction: {row['label']}")
    return quantity(r["gasUsed"])


def timestamp(row):
    return quantity(row["receipt"]["blockTimestamp"])


def event_data(receipt):
    return [(e["address"].lower(), [t.lower() for t in e["topics"]], e["data"].lower()) for e in receipt.get("logs", [])]


def rpc_at(port):
    opener = build_opener(ProxyHandler({}))
    url = f"http://127.0.0.1:{port}"

    def rpc(method, *parameters):
        body = json.dumps(dict(jsonrpc="2.0", id=1, method=method, params=parameters))
        with opener.open(
            Request(url, body.encode(), {"Content-Type": "application/json"}),
            timeout=30,
        ) as response:
            result = json.load(response)
        if "error" in result:
            raise ValueError(f"{method}: {result['error']}")
        return result["result"]

    return rpc


def successful_frames(frame):
    checked(not frame.get("error"), "Verifier trace contains a failed call")
    yield frame
    for child in frame.get("calls", []):
        yield from successful_frames(child)


def verification_parts(rpc, receipt):
    tx_hash = receipt["transactionHash"]
    trace = rpc("debug_traceTransaction", tx_hash, {"tracer": "callTracer"})
    checked(quantity(trace["output"]) == 1, f"Verifier returned false: {tx_hash}")
    precompile_gas = {7: 0, 8: 0}
    for frame in successful_frames(trace):
        to = quantity(frame.get("to", "0x0"))
        if to in precompile_gas:
            precompile_gas[to] += quantity(frame["gasUsed"])
    steps = rpc(
        "debug_traceTransaction",
        tx_hash,
        {"disableStorage": True, "disableStack": True, "enableMemory": False},
    )
    checked(
        not any(step["op"] in ("SLOAD", "SSTORE") for step in steps["structLogs"]),
        f"Verifier used storage: {tx_hash}",
    )
    scalar_mul, pairing = precompile_gas[7], precompile_gas[8]
    return dict(
        pairing=pairing,
        scalar_mul=scalar_mul,
        storage=0,
        other=quantity(receipt["gasUsed"]) - pairing - scalar_mul,
    )


def replay_transactions(rpc, rows, stream, trace_verification):
    results = []
    block = 0
    for sender in sorted({row["transaction"]["from"] for row in rows}):
        rpc("anvil_setBalance", sender, hex(10**22))
    for row in rows:
        label, transaction, original = row["label"], row["transaction"], row["receipt"]
        target_block = quantity(original["blockNumber"])
        checked(target_block > block, f"Invalid block order at {label}")
        while block + 1 < target_block:
            rpc("evm_setNextBlockTimestamp", timestamp(row))
            rpc("evm_mine")
            block += 1
        rpc("evm_setNextBlockTimestamp", timestamp(row))
        tx_hash = rpc("eth_sendTransaction", transaction)
        for _ in range(100):
            receipt = rpc("eth_getTransactionReceipt", tx_hash)
            if receipt is not None:
                break
            time.sleep(0.05)
        else:
            raise RuntimeError(f"{label}: no mined receipt for {tx_hash}")
        for key in ("status", "gasUsed", "contractAddress", "blockNumber"):
            if row.get("reconstructed") and key == "gasUsed" and key not in original:
                continue
            got = receipt[key]
            exp = original[key]
            if isinstance(got, str) and isinstance(exp, str):
                checked(got.lower() == exp.lower(), f"{label}: {key} expected {exp}, got {got}")
            else:
                checked(got == exp, f"{label}: {key} expected {exp}, got {got}")
        checked(
            quantity(receipt["blockTimestamp"]) == timestamp(row),
            f"{label}: block timestamp differs",
        )
        if not row.get("reconstructed"):
            checked(event_data(receipt) == event_data(original), f"{label}: events differ")
        parts = {}
        if trace_verification and transaction.get("to"):
            parts = verification_parts(rpc, receipt)
        original_hash = None if row.get("reconstructed") else original["transactionHash"]
        result = dict(label=label, original_hash=original_hash, receipt=receipt, **parts)
        results.append(result)
        stream.write(json.dumps(result) + "\n")
        stream.flush()
        block = target_block
    return results


def replay_rows(
    anvil,
    out,
    name,
    rows,
    hardfork,
    chain_id=31337,
    gas_limit=30_000_000,
    *,
    trace_verification=False,
):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    command = [
        anvil,
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        "--timestamp",
        str(timestamp(rows[0]) - 1),
        "--chain-id",
        str(chain_id),
        "--gas-limit",
        str(gas_limit),
        "--hardfork",
        hardfork,
        "--auto-impersonate",
        "--silent",
    ]
    if trace_verification:
        command.append("--steps-tracing")
    with (out / f"{name}.log").open("w", encoding="utf-8") as log:
        log.write(json.dumps(command) + "\n")
        log.flush()
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        with subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT, creationflags=flags) as node:
            try:
                rpc = rpc_at(port)
                for _ in range(100):
                    if node.poll() is not None:
                        raise RuntimeError(f"Anvil exited early for {name} (code {node.returncode})")
                    try:
                        rpc("eth_blockNumber")
                        break
                    except (URLError, OSError):
                        time.sleep(0.05)
                else:
                    raise RuntimeError(f"Anvil did not listen for {name}")
                with (out / f"{name}-receipts.jsonl").open("w", encoding="utf-8") as stream:
                    return replay_transactions(rpc, rows, stream, trace_verification)
            finally:
                node.terminate()
                try:
                    node.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    node.kill()
                    node.wait()


def put_deployments_at(deployments, block_timestamp):
    return [dict(row, receipt=row["receipt"] | {"blockTimestamp": block_timestamp}) for row in deployments]


def figure_setup(deployments, registration_template, session, deploy_checks):
    create = session["transactions"][0]
    tx = create["transaction"]
    original = create["receipt"]
    calldata = bytes.fromhex(tx["data"][2:])
    words = [calldata[k : k + 32] for k in range(4, len(calldata), 32)]
    cutoff = int.from_bytes(words[7], "big")
    schema = words[21]
    roots_start = int.from_bytes(words[20], "big") // 32
    count = int.from_bytes(words[roots_start], "big")
    roots = words[roots_start + 1 : roots_start + 1 + count]
    dc = "0x" + words[2][-20:].hex()
    checked(count == len(roots) == 3 and cutoff == 9, "Unexpected Figure 9 root snapshot")
    checked(
        deployments[-1]["receipt"]["contractAddress"].lower() == dc,
        "Unexpected registry address",
    )
    for row, item in zip(deployments, deploy_checks, strict=True):
        checked(
            sha(bytes.fromhex(row["transaction"]["data"][2:])) == item["calldata_sha256"],
            f"Deployment calldata differs: {row['label']}",
        )
        checked(successful(row) == item["cancun_gas"], f"Deployment rules differ: {row['label']}")
    when = original["blockTimestamp"]
    prefix = put_deployments_at(deployments, when)
    for i, root in enumerate(roots):
        data = registration_template["data"][:10] + (i.to_bytes(32, "big") + schema + root).hex()
        prefix.append(
            dict(
                label=f"register root {i}",
                reconstructed=True,
                transaction=dict(registration_template, **{"from": tx["from"], "to": dc, "data": data}),
                receipt=dict(
                    status="0x1",
                    blockNumber=hex(7 + i),
                    blockTimestamp=when,
                    contractAddress=None,
                ),
            )
        )
    return prefix


def replay_figure(anvil, out, eth_rows, figure_rows, cross_rows, figure_data):
    deployments = eth_rows[:6]
    template = eth_rows[6]
    checked(template["label"].endswith("root register"), "Unexpected registry caller")
    cross = {(row["rounds"], row["repeat"]): row for row in cross_rows}
    counts, data, settlement = {}, {}, []
    for session in figure_rows:
        key = session["rounds"], session["repeat"]
        name = f"figure9-n{key[0]}-r{key[1]}"
        row = cross[key]
        txs = session["transactions"]
        checked(tuple(t["label"] for t in txs) == NORMAL, f"{name}: unexpected normal path")
        prefix = figure_setup(deployments, template["transaction"], session, row["deploy_cancun"])
        gas = {}
        for fork in ("cancun", "osaka"):
            replayed = replay_rows(anvil, out, f"{name}-{fork}", prefix + txs, fork)
            gas[fork] = [successful(r) for r in replayed[-6:]]
        checked(gas["cancun"] == gas["osaka"], f"{name}: fork replay differs")
        for t, e, amount in zip(txs[2:], row["components"], gas["osaka"][2:], strict=True):
            checked(
                t["label"] == e["label"]
                and amount == e["gas"] == e["cancun_gas"]
                and sha(bytes.fromhex(t["transaction"]["data"][2:])) == e["calldata_sha256"],
                f"{name}: Table IV settlement sample differs",
            )
        data[key] = sum(gas["cancun"])
        counts[name] = 2 * len(txs)
        settlement.append(dict(rounds=key[0], repeat=key[1], gas=sum(gas["osaka"][2:])))
    checked(len(data) == 15, "Expected 15 Figure 9 sessions")
    for row in figure_data:
        if row["scheme"] == "Our scheme":
            checked(
                row["gas_values"] == [data[row["N"], i] for i in (1, 2, 3)],
                f"Figure 9 mismatch at {row['N']} rounds",
            )
    write_csv(
        out / "figure9-own-samples.csv",
        [dict(rounds=n, repeat=i, gas=x) for (n, i), x in sorted(data.items())],
    )
    return settlement, counts


def verify_sample(expected, replayed, kind, backend, count):
    keys = ("pairing", "scalar_mul", "storage", "other")
    total = successful(replayed)
    checked(
        total == expected["total"] and total == sum(replayed[k] for k in keys),
        "Verification breakdown does not sum to the receipt",
    )
    checked(all(replayed[k] == expected[k] for k in keys), "Verification trace differs")
    return dict(
        backend=backend,
        circuit=kind,
        repeat=expected["trial"] if "trial" in expected else expected["repeat"],
        public_inputs=count,
        total=total,
        **{k: replayed[k] for k in keys},
        adopted_hash=expected.get("original_transaction_hash") or expected["transaction_hash"],
        replay_hash=replayed["receipt"]["transactionHash"],
    )


def verification(anvil, out, data_dir, eth_rows, eth_replay):
    archived_samples = load(data_dir / "gas/verification-samples.json")
    adopted_cols = load(data_dir / "gas/verification-columns.json")
    by_original = {row["original_hash"]: row for row in eth_replay}
    input_rows = {row["receipt"]["transactionHash"]: row for row in eth_rows}
    samples = []
    for expected in archived_samples:
        if expected["backend"] != "groth16":
            continue
        kind = expected["circuit"]
        original = expected["original_transaction_hash"]
        tx = input_rows[original]["transaction"]
        calldata = bytes.fromhex(tx["data"][2:])
        offset = 4 + int.from_bytes(calldata[68:100], "big")
        count = int.from_bytes(calldata[offset : offset + 32], "big")
        checked(
            count == expected["public_inputs"] and sha(calldata) == expected["calldata_sha256"],
            "Wrong Groth16 proof input",
        )
        samples.append(verify_sample(expected, by_original[original], kind, "groth16", count))

    deployments = load(data_dir / "gas/replay/ethereum-verifier-deployments.json")["receipts"]
    plonk_archived = load(data_dir / "gas/replay/plonk-verification.json")
    for rep in (1, 2, 3):
        group = [x for x in plonk_archived if x["repeat"] == rep]
        checked(len(group) == 2, "Expected two PLONK cases per repeat")
        rows = sorted([x["tx_row"] for x in group], key=lambda r: quantity(r["receipt"]["blockNumber"]))
        replayed = replay_rows(
            anvil,
            out,
            f"plonk-r{rep}",
            put_deployments_at(deployments, rows[0]["receipt"]["blockTimestamp"]) + rows,
            "osaka",
            trace_verification=True,
        )
        for expected, result in zip(group, replayed[-2:], strict=True):
            data = bytes.fromhex(expected["tx_row"]["transaction"]["data"][2:])
            offset = 4 + int.from_bytes(data[68:100], "big")
            count = int.from_bytes(data[offset : offset + 32], "big")
            checked(
                count == expected["public_inputs"] and sha(data) == expected["calldata_sha256"],
                "Wrong PLONK proof input",
            )
            kind = "ch1" if expected["circuit"] == "ch" else expected["circuit"]
            samples.append(verify_sample(expected, result, kind, "plonk", count))

    columns = []
    for idx, (backend, kind) in enumerate(
        (("groth16", "ch1"), ("groth16", "ro"), ("plonk", "ch1"), ("plonk", "ro"))
    ):
        group = sorted(
            (r for r in samples if (r["backend"], r["circuit"]) == (backend, kind)),
            key=lambda r: r["total"],
        )
        checked(len(group) == 3, "Expected three proof samples per column")
        winner = group[1]
        checked(
            all(
                winner[k] == adopted_cols[idx][k]
                for k in ("pairing", "scalar_mul", "storage", "other", "total", "public_inputs")
            ),
            "Table III median mismatch",
        )
        columns.append(winner)
    write_csv(out / "verification-samples.csv", samples)
    write_csv(out / "table-III-verification.csv", columns)
    return columns


def sample_totals(rows, long_settlement, cold_start=None):
    by_label = {r["label"]: r for r in rows if not r["label"].endswith("root register")}
    deploy_by_label = dict(by_label)
    if cold_start:
        for item in cold_start:
            deploy_by_label[item["label"]] = item
    gas = lambda label: successful(by_label[label])
    deploy_gas = lambda label: successful(deploy_by_label[label])
    groups = {
        name: [gas(f"n3-r{i}/{suffix}") for i in (1, 2, 3) for suffix in suffixes]
        for name, suffixes in LABELS.items()
    }
    groups["Verify one proof"] = [gas(f"n3-r{i} verify proof {j}") for i in (1, 2, 3) for j in range(6)]
    groups["Deploy contracts"] = [sum(deploy_gas("deploy " + contract) for contract in CONTRACTS)]
    groups["Payment settlement"] = [
        sum(
            gas(f"n3-r{i}/normal {label}")
            for label in ("record payment", "start close", "finish close", "withdraw owner")
        )
        for i in (1, 2, 3)
    ] + [r["gas"] for r in long_settlement]
    checked(len(groups["Payment settlement"]) == 18, "Expected 18 settlement measurements")
    return groups, int(median(gas(f"n3-r{i} verify proof 4") for i in (1, 2, 3)))


def rebuild_ops(ethereum, zk, prices, expected_rows):
    expected = {(r["network"], r["operation"]): r for r in expected_rows}
    order = [r["operation"] for r in expected_rows if r["network"] == "ethereum"]
    result = []
    for name in order:
        row = dict(operation=name)
        for network, (totals, reference) in (("ethereum", ethereum), ("zksync", zk)):
            rate = Decimal(prices[network + "_gwei"]) * Decimal(prices["usd_per_eth"]) * Decimal("1e-9")
            values = totals[name]
            lo, hi = min(values), max(values)
            norm = [
                str((Decimal(x) / Decimal(reference)).quantize(Decimal(".01"), rounding=ROUND_HALF_UP))
                for x in (lo, hi)
            ]
            usd = [
                str((Decimal(x) * rate).quantize(Decimal(".0001"), rounding=ROUND_HALF_UP))
                for x in (lo, hi)
            ]
            norm_str = norm[0] if norm[0] == norm[1] else f"{norm[0]}--{norm[1]}"
            usd_str = usd[0] if usd[0] == usd[1] else f"{usd[0]}--{usd[1]}"
            spec = expected[(network, name)]
            checked(
                len(values) == spec["samples"]
                and lo == spec["min_gas"]
                and hi == spec["max_gas"]
                and norm_str == spec["normalized"]
                and usd_str == spec["estimated_usd"],
                f"{network} {name}: Table IV differs",
            )
            row.update(
                {
                    f"{network}_samples": len(values),
                    f"{network}_min_gas": lo,
                    f"{network}_max_gas": hi,
                    f"{network}_norm": norm_str,
                    f"{network}_usd": usd_str,
                }
            )
        result.append(row)
    return result


def deployed_bytecode_hash(receipt):
    for entry in receipt.get("logs", []):
        topics = [t.lower() for t in entry.get("topics", [])]
        if (
            entry.get("address", "").lower() == CONTRACT_DEPLOYER
            and len(topics) >= 3
            and topics[0] == CONTRACT_DEPLOYED_TOPIC0
        ):
            return topics[2]
    return None


def verify_sepolia_receipts(rows, cold_start=None, rpc_url=None):
    cold_start = cold_start or []
    all_rows = list(rows) + list(cold_start)
    ids = set()
    by_hash = {}
    for t in all_rows:
        receipt = t["receipt"]
        h = receipt["transactionHash"]
        checked(h == t["transaction_hash"] and h not in ids, "Duplicate or mismatched Sepolia receipt")
        ids.add(h)
        by_hash[h] = t
        checked(
            successful(t) * quantity(receipt["effectiveGasPrice"]) == int(t["fee_wei"]) == quantity(t["explorer_fee"]),
            f"Sepolia fee mismatch: {h}",
        )
    checked(len(rows) == 277 and len(cold_start) == 4, "Expected 277 Sepolia receipts and 4 cold-start deployments")
    for item in cold_start:
        expected_hash = item["bytecode_hash"].lower()
        cold_hash = deployed_bytecode_hash(item["receipt"])
        checked(cold_hash == expected_hash, f"Cold-start bytecode hash mismatch: {item['label']}")
        cached_row = by_hash[item["cached_batch_tx_hash"]]
        cached_hash = deployed_bytecode_hash(cached_row["receipt"])
        checked(cached_hash == expected_hash, f"Cached deployment bytecode hash mismatch: {item['label']}")
    if rpc_url:

        def call(method, *params):
            body = json.dumps(dict(jsonrpc="2.0", id=1, method=method, params=params)).encode()
            request = Request(rpc_url, body, {"Content-Type": "application/json"})
            for attempt in (1, 2, 3):
                try:
                    with urlopen(request, timeout=30) as response:
                        result = json.load(response)
                    checked("result" in result, f"{method}: {result.get('error')}")
                    return result["result"]
                except (HTTPError, URLError, TimeoutError):
                    if attempt == 3:
                        raise
                    time.sleep(attempt)

        checked(quantity(call("eth_chainId")) == 300, "Expected zkSync Era Sepolia")
        for i, row in enumerate(all_rows, 1):
            adopted = row["receipt"]
            h = adopted["transactionHash"]
            live = call("eth_getTransactionReceipt", h)
            checked(live is not None, f"No Sepolia receipt for {h}")
            for field in ("transactionHash", "blockHash"):
                checked(live[field].lower() == adopted[field].lower(), f"Sepolia {h}: {field} differs")
            for field in ("status", "gasUsed", "effectiveGasPrice"):
                checked(quantity(live[field]) == quantity(adopted[field]), f"Sepolia {h}: {field} differs")
            if i % 50 == 0:
                print(f"Checked {i} Sepolia receipts against RPC", flush=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True, help="New output directory")
    parser.add_argument(
        "--data",
        type=Path,
        default=Path(__file__).resolve().parents[1] / "data/paper",
    )
    parser.add_argument("--anvil", default="anvil", help="Path to Foundry Anvil 1.8.5")
    parser.add_argument("--sepolia-rpc", help="Optional read-only zkSync Era Sepolia RPC URL")
    parser.add_argument(
        "--skip-anvil",
        action="store_true",
        help="Run manifest and archived zkSync Sepolia receipt checks without Anvil",
    )
    parser.add_argument(
        "--render-tables",
        action="store_true",
        help="Render PNG and PDF images for the replayed Gas tables",
    )
    args = parser.parse_args(argv)
    data_dir = args.data.resolve()
    out = output_directory(args.out)
    out.mkdir(parents=True, exist_ok=False)

    check_manifest(data_dir)
    sepolia_doc = load(data_dir / "gas/replay/sepolia-receipts.json")
    zk_rows = sepolia_doc["receipts"]
    cold_start = sepolia_doc.get("cold_start_deployments", [])
    verify_sepolia_receipts(zk_rows, cold_start, args.sepolia_rpc)

    zk_long = []
    for n in ROUNDS:
        for i in (1, 2, 3):
            prefix = f"n{n}-r{i}/normal "
            by_label = {r["label"]: r for r in zk_rows if r["label"].startswith(prefix)}
            total = sum(
                successful(by_label[prefix + label])
                for label in ("record payment", "start close", "finish close", "withdraw owner")
            )
            zk_long.append(dict(rounds=n, repeat=i, gas=total))
    zk = sample_totals(zk_rows, zk_long, cold_start=cold_start)

    if args.skip_anvil:
        dump(
            out / "summary.json",
            dict(
                complete=True,
                anvil=None,
                sepolia_archived=len(zk_rows),
                sepolia_cold_start_deployments=len(cold_start),
                sepolia_rpc_checked=bool(args.sepolia_rpc),
                zksync_reference_ro_gas=zk[1],
                zksync_deploy_contracts_gas=zk[0]["Deploy contracts"][0],
            ),
        )
        print(out)
        return

    version = subprocess.check_output([args.anvil, "--version"], text=True).splitlines()[0]
    checked(version.startswith("anvil Version: 1.8.5"), f"Expected Anvil 1.8.5, found {version}")

    eth_archive = load(data_dir / "gas/replay/ethereum-protocol.json")
    checked(eth_archive["complete"], "Ethereum receipt archive is incomplete")
    eth_rows = eth_archive["receipts"]
    traced = [eth_rows[0], *[x for x in eth_rows if re.fullmatch(r"n3-r[1-3] verify proof [0-4]", x["label"])]]
    eth_replay = replay_rows(args.anvil, out, "ethereum-protocol", eth_rows, "osaka")
    generic = replay_rows(args.anvil, out, "groth16-verification", traced, "osaka", trace_verification=True)
    columns = verification(args.anvil, out, data_dir, eth_rows, generic)

    figure_data = load(data_dir / "settlement/plot-data-measured.json")
    cross = load(data_dir / "gas/replay/ethereum-long-settlement.json")
    checked(cross["complete"], "Missing Osaka settlement comparison")
    long_settlement, counts = replay_figure(
        args.anvil,
        out,
        eth_rows,
        load(data_dir / "gas/replay/figure9-ours.json"),
        cross["rows"],
        figure_data,
    )
    eth = sample_totals(eth_replay, long_settlement)
    checked(eth[1] == columns[1]["total"], "Table III Ethereum RO median differs from Table IV")

    prices = load(data_dir / "provenance.json")["reference_prices"]
    expected_ops = load(data_dir / "gas/operations.json")
    write_csv(out / "table-IV-operations.csv", rebuild_ops(eth, zk, prices, expected_ops))

    if args.render_tables:
        subprocess.run(
            [
                sys.executable,
                str(Path(__file__).resolve().parents[1] / "experiments/render_tables.py"),
                "--input",
                str(out),
                "--out",
                str(out / "table-images"),
            ],
            check=True,
        )

    dump(
        out / "summary.json",
        dict(
            complete=True,
            anvil=version,
            ethereum_protocol=len(eth_replay),
            figure9_normal_transactions=sum(counts.values()),
            sepolia_archived=len(zk_rows),
            sepolia_cold_start_deployments=len(cold_start),
            sepolia_rpc_checked=bool(args.sepolia_rpc),
            reference_ro_gas=dict(ethereum=eth[1], zksync=zk[1]),
            zksync_deploy_contracts_gas=zk[0]["Deploy contracts"][0],
        ),
    )
    print(out)


if __name__ == "__main__":
    main()
