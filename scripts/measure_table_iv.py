"""Collect fresh Table IV samples from a VeriMask checkout on Linux."""

import argparse
import hashlib
import os
from pathlib import Path
import shutil
from statistics import median
import subprocess
import sys
import time
from contextlib import ExitStack
from decimal import Decimal, ROUND_HALF_UP
from urllib.parse import urlsplit

from eth_abi import decode, encode
from eth_account import Account
from eth_utils import keccak

from chain_common import load, save
from eravm import CHAIN_ID, LOCAL_MNEMONIC, EraVMNode
from evm import Node, abi_type, address, dynamic_bytes, fixed, raw, static_struct, struct, uint
from replay_gas import CONTRACTS, LABELS, ROUNDS, check_manifest, checked, deployed_bytecode_hash, replay_rows, verification_parts, write_csv

ROOT = Path(__file__).resolve().parents[1]
PAPER = ROOT / "data/paper"
sys.path.insert(0, str(ROOT / "experiments"))

from output_paths import output_directory  # noqa: E402

NODE_FIELD = 21888242871839275222246405745257275088548364400416034343698204186575808495617
CASE_NAMES = ("normal", "invalidCH", "invalidRO", "wrongOpening", "refusedLast")


def refusal_increment(normal, out, receipts):
    rows = []
    owner_actions = {"create session", "record latest payment", "start close", "withdraw owner"}
    for repeat in (1, 2, 3):
        batch = load(normal / f"n100-r{repeat}" / "transactions.json")
        selected = [r for r in batch["receipts"] if r["label"] in owner_actions]
        prefix = f"n100-r{repeat}-refusal/refusedLast "
        refused = [r for r in receipts if r["label"].startswith(prefix)
                   and r["label"][len(prefix):] in {"create", "dispute", "withdraw owner"}]
        checked(batch["complete"] and len(selected) == 4 and len(refused) == 3,
                "Missing 100-round owner transaction")
        normal_gas = sum(int(r["receipt"]["gasUsed"], 16) for r in selected)
        refusal_gas = sum(int(r["receipt"]["gasUsed"], 16) for r in refused)
        rows.append(dict(repeat=repeat, normal_owner_gas=normal_gas, refusal_owner_gas=refusal_gas,
                         extra_owner_gas=refusal_gas-normal_gas))
    write_csv(out / "refusal100-owner-increment.csv", rows)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify_inputs(args, rounds, repeats):
    protocol = args.accepted
    report = load(protocol / "report.json")
    checked(report["complete"] and "keccak256" in report["algorithms"],
            "Run and pass scripts/run_protocol.py with keccak256 first")
    hashes = load(protocol / "source-hashes.json")
    for name, expected in hashes.items():
        checked(digest(ROOT / name) == expected, f"Changed protocol source: {name}")
    for binary in ("protocol-fixture", "round-verify"):
        checked((protocol / "bin" / binary).is_file(), f"Missing accepted tool: {binary}")
    if rounds:
        normal = load(args.normal / "results.json")
        checked(normal["complete"], "Normal-session measurements are incomplete")
        checked(normal.get("accepted_source_sha256") == digest(protocol / "source-hashes.json"),
                "Normal sessions must come from the same accepted source")
        verifier = protocol / "keccak256/payment-suite/PaymentVerifier.sol"
        checked(normal.get("payment_verifier_source_sha256") == digest(verifier),
                "Normal sessions must use the same generated payment verifier")
        expected = {(n, i) for n in rounds for i in range(1, repeats + 1)}
        actual = {(r["N"], r["repeat"]) for r in normal["rows"]
                  if r["algorithm"] == "keccak256" and r["funds_verified"]
                  and r["independently_verified_rounds"] == r["N"]}
        checked(len(normal["rows"]) == len(expected) and actual == expected,
                "Normal-session measurements do not match the selected Table IV workload")
        for n, repeat in expected:
            label = f"n{n}-r{repeat}"
            batch = load(args.normal / label / "transactions.json")
            checked(batch["complete"], f"Incomplete normal-session artifact: {label}")
            checked((args.normal / label / "run/fixture.json").is_file(), f"Missing fixture: {label}")
    if args.target != "ethereum":
        compiler_input = args.native_build / "compiler-input.json"
        metadata = load(args.native_build / "metadata.json")
        checked(metadata["complete"] and digest(compiler_input) == metadata["input_sha256"],
                "Native compiler input does not match its metadata")
        sources = load(compiler_input)["sources"]
        paths = {p.name: p for p in (ROOT / "contracts/src").glob("*.sol")}
        paths["PaymentVerifier.sol"] = protocol / "keccak256/payment-suite/PaymentVerifier.sol"
        checked(sources.keys() == paths.keys(), "Unexpected native compiler source list")
        for name, path in paths.items():
            content = path.read_text(encoding="utf-8")
            if name == "Groth16Verifier.sol":
                content = content.replace("uint256 constant PAIRING_GAS = 181000;",
                                          "uint256 constant PAIRING_GAS = 1500000;")
            checked(sources[name]["content"] == content, f"Changed native compiler source: {name}")
    return hashes


def run(argv, log):
    with log.open("w") as output:
        env = os.environ.copy()
        env.pop("VERIMASK_SEPOLIA_TEST_KEY", None)
        subprocess.run(list(map(str, argv)), stdout=output, stderr=subprocess.STDOUT,
                       check=True, timeout=1500, env=env)


def clock(node):
    return int(node.rpc("eth_getBlockByNumber", ["latest", False])["timestamp"], 16)


def after(node, deadline, target):
    now = clock(node)
    if now > deadline:
        return
    if target == "ethereum":
        node.rpc("evm_setNextBlockTimestamp", [deadline + 1])
        node.rpc("evm_mine")
    elif target == "native-local":
        node.rpc("evm_increaseTime", [deadline + 1 - now])
        node.rpc("evm_mine")
    else:
        end = time.monotonic() + max(deadline + 1 - now + 90, 300)
        while clock(node) <= deadline:
            if time.monotonic() >= end:
                raise RuntimeError("Sepolia deadline did not advance")
            time.sleep(2.5)


def native_node(args, out, stack):
    owner, buyer = Account.create(), Account.create()
    local = args.target == "native-local"
    if local:
        Account.enable_unaudited_hdwallet_features()
        wallet = Account.from_mnemonic(LOCAL_MNEMONIC)
    else:
        wallet = args.wallet
    node = EraVMNode(out / "node", args.native_build / "compiler-output.json", wallet, owner, buyer,
                     10**17 if local else args.fee_limit_wei, None if local else args.rpc)
    if local:
        stack.callback(node.stop)
        node.start_local(args.anvil_zksync)
    node.check("native chain ID", int(node.rpc("eth_chainId"), 16), CHAIN_ID)
    before = {a.address: int(node.rpc("eth_getBalance", [a.address, "latest"]), 16)
              for a in (wallet, owner, buyer)}
    save(out / "balances-before.json", before)
    for a in (owner, buyer):
        if local:
            node.rpc("anvil_setBalance", [a.address, hex(10**20)])
        else:
            node.transaction("fund synthetic participant", wallet.address, a.address, value=10**16)
    fixture = dict(owner=owner.address, buyer=buyer.address,
                   ownerKey=int.from_bytes(owner.key, "big"), buyerKey=int.from_bytes(buyer.key, "big"))
    return node, fixture, wallet.address, CHAIN_ID


def verify_buyer(buyer, directory, case_count, n):
    for index in range(case_count):
        recipient = directory / "buyer" / f"session{index}"
        for number in range(1, n + 1):
            trusted = directory / "seller" / f"session{index}" / f"round{number}" / "buyer-request.json"
            copy = recipient / "trusted" / f"request{number}.json"
            shutil.copyfile(trusted, copy)
            argv = [buyer, "--history", recipient / "history.json", "--trusted", copy,
                    "--proposal", recipient / f"round{number}"]
            delivered = recipient / f"delivered{number}.json"
            if delivered.exists():
                argv += ["--delivery", delivered]
            run(argv, directory / f"buyer-{index}-{number}.log")


def collect(args):
    target = args.target
    out = args.out
    repeats = 1 if args.preflight else 3
    rounds = ((5,) if args.normal else ()) if args.preflight else ROUNDS
    contract_hashes = verify_inputs(args, rounds, repeats)
    protocol = args.accepted
    base = protocol / "keccak256"
    os.environ["GOMAXPROCS"] = "6"
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    save(out / "source-hashes.json", contract_hashes)
    metadata = dict(target=target, repeats=repeats, normal_rounds=rounds,
                    scope="preflight" if args.preflight else "fresh",
                    measurement_script_sha256=digest(Path(__file__)),
                    payment_verifier_source_sha256=digest(base / "payment-suite/PaymentVerifier.sol"),
                    tool_versions={"anvil": args.anvil_version})
    if args.normal:
        metadata["normal_measurements_sha256"] = digest(args.normal / "results.json")
    if args.native_build:
        metadata["native_compilation"] = load(args.native_build / "metadata.json")
        metadata["native_output_sha256"] = digest(args.native_build / "compiler-output.json")
        metadata["native_driver_sha256"] = digest(Path(__file__).with_name("eravm.py"))
    if args.native_node_version:
        metadata["tool_versions"]["anvil-zksync"] = args.native_node_version
    save(out / "run-metadata.json", metadata)
    (out / "node").mkdir()
    with ExitStack() as stack:
        if target == "ethereum":
            node = Node(out / "node", base / "evm", hardfork="osaka")
            stack.callback(node.stop)
            node.start()
            fixture_keys = base / "run/fixture.json"
            initial = load(fixture_keys)
            owner, buyer = initial["owner"], initial["buyer"]
            sender, chain = node.accounts[0], 31337
            for who in (owner, buyer):
                node.rpc("anvil_setBalance", [who, hex(10**20)])
                node.rpc("anvil_impersonateAccount", [who])
        else:
            node, initial, sender, chain = native_node(args, out, stack)
            owner, buyer = initial["owner"], initial["buyer"]
            fixture_keys = out / "synthetic-roles.json"
            save(fixture_keys, initial)
            fixture_keys.chmod(0o600)

        for name in CONTRACTS:
            node.artifact(name)

        results = []
        proof_breakdowns = []
        complete = False
        try:
            generic = node.deploy("Groth16Verifier")
            hasher = node.deploy("PoseidonHasher")
            verifier = node.deploy("Verifier")
            info = load(base / "payment-suite/info.json")
            key = [int(verifier, 16), int.from_bytes(keccak(raw(node.rpc("eth_getCode", [verifier, "latest"]))), "big"),
                   int(info["vk_sha256"], 16)]
            checker = node.deploy("RoundVerifier", address(generic), address(hasher), address(verifier),
                                  fixed(info["circuit_id"]), (keccak(encode(["uint256[]"], [key])), False))
            vc = node.deploy("SharedVC", address(checker))
            dc = node.deploy("DataContract", address(owner))
            config = out / "payment-config.json"
            save(config, {"algorithm": "keccak256", "suite": info["suite"], "key": key})
            cache = out / "keys"
            shutil.copytree(base / "run/keys", cache)

            def prepare(label, n, cases):
                directory = out / label
                seed = os.urandom(32).hex()
                nonce = node.words(node.call("SharedVC", vc, "nonces", address(owner)))[0]
                setup_cache = cache if n == 3 else args.normal / label.removesuffix("-refusal") / "run/keys"
                generate = [protocol / "bin/protocol-fixture", "generate", "--algorithm", "keccak256",
                            "--payment-config", config, "-cache", setup_cache, "-vc", vc, "-dc", dc,
                            "-keys-from", fixture_keys, "-chain-id", chain, "-nonce-start", nonce,
                            "-rounds", n, "-batch-seed", seed]
                if target == "ethereum":
                    cutoff = int(node.rpc("eth_blockNumber"), 16) + 3
                else:
                    pilot = out / (label + "-roots")
                    run(generate + ["-out", pilot, "-sessions", 1, "-delivery-rounds", 1], out / (label + "-root-prep.log"))
                    for i, root in enumerate(load(pilot / "fixture.json")["roots"]):
                        node.transaction(
                            label + " root register", owner, dc, node.calldata("DataContract", "register", uint(i), uint(1), uint(root)))
                    cutoff = int(node.rpc("eth_blockNumber"), 16)
                    if target == "native-local":
                        node.rpc("evm_mine")
                    else:
                        node.transaction(label + " finalize cutoff", sender, sender)
                base_time = clock(node) + (180 if target == "sepolia" or n == 100 else 90)
                run(generate + ["-out", directory, "-sessions", len(cases), "-session-cases", ",".join(cases),
                                "-cutoff", cutoff, "-base-time", base_time,
                                "-confirm-window", 100],
                    out / (label + "-prepare.log"))
                fixture = load(directory / "fixture.json")
                checked(fixture["complete"], f"Incomplete fixture: {label}")
                if target == "ethereum":
                    for i, root in enumerate(fixture["roots"]):
                        node.transaction(label + " root register", owner, dc, node.calldata("DataContract", "register", uint(i), uint(1), uint(root)))
                    node.check(label + " exact cutoff", int(node.rpc("eth_blockNumber"), 16), cutoff)
                    node.rpc("evm_mine")
                snapshot = node.words(node.call("DataContract", dc, "schemaSnapshot", uint(cutoff), uint(1)))[2:]
                node.check(label + " exact snapshot", snapshot, fixture["roots"])
                if n == 3:
                    verify_buyer(protocol / "bin/round-verify", directory, len(cases), n)
                return fixture

            def proof_samples(label, fixture):
                entry = next(x for x in node.abis["RoundVerifier"] if x.get("name") == "checkProofs")
                row = fixture["sessions"][0]["rounds"][0]
                (evidence,) = decode([abi_type(entry["inputs"][1])], raw(row["evidence"]))
                proofs = [*evidence[0], *evidence[1], evidence[2]]
                checked(len(proofs) == 6, "Expected six proof configurations")
                for i, p in enumerate(proofs):
                    proof = dynamic_bytes("0x" + p[4].hex())
                    if i < 5:
                        name, where, method = "Groth16Verifier", generic, "verify"
                        values = [(encode(["uint256[]"], [p[1]])[32:], True), proof,
                                  (encode(["uint256[]"], [p[5]])[32:], True)]
                        node.check(label + f" proof {i} valid", node.words(node.call(name, where, method, *values)), [1])
                    else:
                        name, where, method = "Verifier", verifier, "verifyProof"
                        values = [proof, (encode(["uint256[2]"], [p[5]]), False)]
                        node.check(label + " PC proof valid", node.call(name, where, method, *values).hex(), "")
                    receipt = node.transaction(label + f" verify proof {i}", sender, where, node.calldata(name, method, *values))
                    if i < 5 and target == "ethereum":
                        trace = node.rpc("debug_traceTransaction", [receipt["transactionHash"], {"tracer": "callTracer"}])
                        node.check(label + f" proof {i} mined output", int(trace["output"], 16), 1)
                        save(out / f"{label}-verifier-{i}-trace.json", trace)
                        if i in (1, 4):
                            parts = verification_parts(lambda method, *params: node.rpc(method, list(params)), receipt)
                            circuit, public = ("ch", 5) if i == 1 else ("ro", 8)
                            node.check(label + f" {circuit} public inputs", len(p[5]), public)
                            proof_breakdowns.append(dict(backend="groth16", circuit=circuit,
                                repeat=int(label.rsplit("r",1)[1]), public_inputs=public,
                                total=int(receipt["gasUsed"],16), **parts,
                                transaction_hash=receipt["transactionHash"]))

            def group(n, repeat, cases, proof_measure=False):
                nonlocal dc
                label = f"n{n}-r{repeat}" + ("-refusal" if cases == ("refusedLast",) else "")
                if repeat > 1 or n != 3:
                    if target == "ethereum":
                        dc = node.deploy("DataContract", address(owner))
                        node.receipts[-1]["label"] = label + " deploy DataContract"
                    else:
                        dc = node.deploy_as(label + " deploy DataContract", "DataContract", address(owner))
                fixture = prepare(label, n, cases)
                if proof_measure:
                    proof_samples(label, fixture)
                active = []
                for case, session in zip(cases, fixture["sessions"]):
                    tag = f"{label}/{case}"
                    sid = session["sid"]
                    args = node.check_session_request(fixture, session, checker)
                    receipt = node.send(tag + " create", owner, vc, "create", *args, value=200)
                    node.check_opened_session(vc, checker, fixture, session, receipt)
                    node.send(tag + " confirm", buyer, vc, "confirm", uint(sid), fixed(session["theta"]), value=n*100)
                    node.check(tag + " active", node.state(vc, sid)[:2], [2, 0])
                    active.append((case, session, tag))
                settled = []
                for case, s, tag in active:
                    sid, row = s["sid"], s["rounds"][-1]
                    request, params = struct(fixture["request"]), static_struct(s["params"])
                    proposal, evid = static_struct(row["message"]), struct(row["evidence"])
                    data = struct(row["data"])
                    sig = {k: dynamic_bytes(row[k]) for k in ("proposalSig", "confirmSig", "pcSig", "previousSig", "paymentSig")}
                    auth = [sig["proposalSig"], sig["confirmSig"], sig["pcSig"], sig["previousSig"], params]
                    paid, punished = n, False
                    if case == "normal":
                        node.send(tag + " record payment", owner, vc, "recordPayment", uint(sid), uint(n), uint(row["token"]), sig["paymentSig"])
                        node.send(tag + " start close", owner, vc, "startClose", uint(sid))
                    elif case in ("invalidCH", "invalidRO"):
                        variant = row["variants"][case]
                        node.send(tag + " dispute", buyer, vc, "invalidProof", request, static_struct(variant["message"]),
                                  struct(variant["evidence"]), dynamic_bytes(variant["proposalSig"]), sig["pcSig"], sig["previousSig"], params)
                        paid, punished = n - 1, True
                    elif case == "wrongOpening":
                        variant = row["variants"][case]
                        node.send(tag + " dispute", buyer, vc, "wrongData", request, proposal, evid, struct(variant["data"]),
                                  sig["proposalSig"], sig["confirmSig"], dynamic_bytes(variant["deliverySig"]),
                                  sig["pcSig"], sig["previousSig"], params)
                        paid, punished = n - 1, True
                    elif case == "refusedLast":
                        checked(row["paymentSig"] == "0x", "Refusal fixture includes a payment signature")
                        node.send(tag + " dispute", owner, vc, "refusedPayment", request, proposal, evid, data, *auth)
                    else:
                        raise ValueError(f"Unknown case {case}")
                    node.check(tag + " closing and paid rounds", node.state(vc, sid)[:2], [3, paid])
                    node.check(tag + " no premature credits", node.funds(vc, owner, buyer)[1:], [0, 0])
                    settled.append((sid, paid, punished, tag))
                for sid, paid, punished, tag in settled:
                    after(node, node.state(vc, sid)[2], target)
                    node.send(tag + " finish close", buyer, vc, "finishClose", uint(sid))
                    amounts = [paid*100 + (0 if punished else 200), (n-paid)*100 + (200 if punished else 0)]
                    node.check(tag + " closed and paid rounds", node.state(vc, sid)[:2], [4, paid])
                    node.check(tag + " allocated credits", node.funds(vc, owner, buyer)[1:], amounts)
                    for who, amount in zip((owner, buyer), amounts):
                        if amount:
                            node.send(tag + " withdraw " + ("owner" if who == owner else "buyer"), who, vc, "withdraw")
                    node.check(tag + " credits withdrawn", node.funds(vc, owner, buyer)[1:], [0, 0])
                    receipts = [x["receipt"] for x in node.receipts if x["label"].startswith(tag + " ")]
                    results.append(dict(label=tag, paid=paid, punished=punished,
                                        transactions=[x["transactionHash"] for x in receipts]))
                node.check(label + " all balances zero", node.funds(vc, owner, buyer), [0, 0, 0])
                save(out / "sessions.json", results)
                node.save(False)
                print(target, label, "passed", len(cases), "sessions", flush=True)

            def native_normal_settlements():
                params_type = abi_type(next(x for x in node.abis["SharedVC"] if x.get("name") == "create")["inputs"][0])
                evidence_type = abi_type(next(x for x in node.abis["RoundVerifier"] if x.get("name") == "checkProofs")["inputs"][1])

                def root_for(pairs):
                    leaves = [keccak(encode(["bytes32", "bytes32"],
                              [cid, keccak(encode(["uint256[]"], [words]))]))
                              for cid, words in sorted(pairs.items())]
                    leaves += [bytes(32)] * ((1 << (len(leaves)-1).bit_length()) - len(leaves))
                    while len(leaves) > 1:
                        leaves = [keccak(leaves[i] + leaves[i+1]) for i in range(0, len(leaves), 2)]
                    return leaves[0]

                pending = []
                inputs = {}
                for n in rounds:
                    for repeat in range(1, repeats + 1):
                        label = f"n{n}-r{repeat}"
                        tag = label + "/normal"
                        prior = args.normal / label
                        path = prior / "run/fixture.json"
                        f = load(path)
                        inputs[label] = digest(path)
                        observed = load(prior / "measurement.json")
                        checked(f["complete"] and observed["funds_verified"]
                                and observed["independently_verified_rounds"] == n, f"Incomplete fixture: {label}")
                        original = f["sessions"][0]
                        for i, root in enumerate(f["roots"]):
                            node.transaction(tag + " register root", owner, dc, node.calldata("DataContract", "register", uint(i), uint(1), uint(root)))
                        cutoff = int(node.rpc("eth_blockNumber"), 16)
                        if target == "sepolia":
                            node.transaction(tag + " finalize cutoff", sender, sender)
                        else:
                            node.rpc("evm_mine")

                        values = list(decode([params_type], raw(original["params"]))[0])
                        evidence = decode([evidence_type], raw(original["rounds"][0]["evidence"]))[0]
                        key_by_id = {p[0]: p[1] for p in [*evidence[0], *evidence[1], evidence[2]]}
                        node.check(tag + " source verification-key tree", root_for(key_by_id).hex(), f["vkRoot"][2:])
                        node.check(tag + " payment circuit ID", "0x" + evidence[2][0].hex(), ("0x" + info["circuit_id"].removeprefix("0x")))
                        key_by_id[evidence[2][0]] = key
                        values[0:3] = [owner, buyer, dc]
                        values[4:6] = [keccak(encode(["address", "uint256", "uint256[]"], [dc, cutoff, f["roots"]])), root_for(key_by_id)]
                        values[7:9] = [cutoff, node.words(node.call("SharedVC", vc, "nonces", address(owner)))[0]]
                        now = clock(node)
                        values[16:18] = [now+900, now+1800]
                        checked(values[9] == n, f"Fixture round count differs: {label}")
                        token = original["rounds"][-1]["token"]
                        anchor = token
                        for _ in range(n):
                            anchor = int.from_bytes(keccak(bytes.fromhex("564d000c") + anchor.to_bytes(32, "big")), "big")
                        node.check(tag + " existing payment anchor", values[13], anchor)
                        params_bytes = encode([params_type], [values])
                        params = static_struct("0x" + params_bytes.hex())
                        sid = int.from_bytes(keccak(encode(["uint256", "address", params_type], [chain, vc, values])), "big") % NODE_FIELD
                        tau = node.words(node.call("SharedVC", vc, "tauFor", uint(sid), params))[0]
                        theta = keccak(encode([params_type, "uint256"], [values, tau]))
                        ss = dict(params="0x" + params_bytes.hex(), sid=sid, tau=tau, theta="0x"+theta.hex())
                        f["vkRoot"] = "0x" + values[5].hex()
                        create_args = node.check_session_request(f, ss, checker)
                        receipt = node.send(tag + " create", owner, vc, "create", *create_args, value=200)
                        node.check_opened_session(vc, checker, f, ss, receipt)
                        node.send(tag + " confirm", buyer, vc, "confirm", uint(sid), (theta, False), value=n*100)
                        payment_digest = node.call("SharedVC", vc, "digest", uint(sid), uint(n), uint(4),
                                           (keccak(encode(["uint256"], [token])), False))
                        signature = Account._sign_hash(payment_digest, node.signers[buyer.lower()].key).signature
                        node.send(tag + " record payment", owner, vc, "recordPayment",
                                  uint(sid), uint(n), uint(token), dynamic_bytes("0x" + signature.hex()))
                        node.check(tag + " payment recorded", node.state(vc, sid)[:2], [2, n])
                        node.send(tag + " start close", owner, vc, "startClose", uint(sid))
                        pending.append((tag, sid, n, node.state(vc, sid)[2]))
                        print(target, tag, "payment recorded", flush=True)
                save(out / "settlement-source-hashes.json", inputs)
                for tag, sid, n, close_at in pending:
                    after(node, close_at, target)
                    node.send(tag + " finish close", buyer, vc, "finishClose", uint(sid))
                    node.check(tag + " fully settled", node.state(vc, sid)[:2], [4, n])
                    node.check(tag + " owner payout", node.funds(vc, owner, buyer)[1:], [n*100+200, 0])
                    node.send(tag + " withdraw owner", owner, vc, "withdraw")
                    node.check(tag + " withdrawn", node.funds(vc, owner, buyer)[1:], [0, 0])
                    receipts = [x["receipt"] for x in node.receipts if x["label"].startswith(tag + " ")]
                    results.append(dict(label=tag, paid=n, punished=False,
                                        transactions=[x["transactionHash"] for x in receipts]))
                    save(out / "sessions.json", results)
                node.check("all long-session funds withdrawn", node.funds(vc, owner, buyer), [0, 0, 0])

            for repeat in range(1, repeats + 1):
                group(3, repeat, CASE_NAMES, proof_measure=True)
            long_samples = []
            if rounds and target != "ethereum":
                native_normal_settlements()
            elif rounds:
                for repeat in range(1, repeats + 1):
                    group(rounds[-1], repeat, ("refusedLast",))
                for n in rounds:
                    for repeat in range(1, repeats + 1):
                        tag = f"n{n}-r{repeat}"
                        archived = load(args.normal / tag / "transactions.json")
                        checked(archived["complete"], f"Incomplete Figure 9 input {tag}")
                        replayed = replay_rows("anvil", out, f"{tag}-osaka", archived["receipts"], "osaka")
                        long_samples.append(dict(rounds=n, repeat=repeat, components=[
                            dict(label=r["label"], gas=int(r["receipt"]["gasUsed"],16),
                                 tx=r["receipt"]["transactionHash"]) for r in replayed[-4:]]))

            def entries(prefix):
                return [{"gas": int(x["receipt"]["gasUsed"], 16), "tx": x["receipt"]["transactionHash"], "label": x["label"]}
                        for x in node.receipts if x["label"] == prefix]
            def entry(label):
                (r,) = entries(label)
                return r
            groups = {
                "Deploy contracts": [entry("deploy " + name) for name in CONTRACTS],
                "Verify proof": [entry(f"n3-r{i} verify proof {j}") for i in range(1, repeats+1) for j in range(6)],
            }
            for name, suffixes in LABELS.items():
                groups[name] = [entry(f"n3-r{i}/{suffix}") for i in range(1, repeats+1) for suffix in suffixes]
            groups["Payment settlement"] = [
                {"rounds": n, "repeat": i, "components": [entry(f"n{n}-r{i}/normal {s}") for s in
                 ("record payment", "start close", "finish close", "withdraw owner")]}
                for n in ((3, *rounds) if target != "ethereum" else (3,)) for i in range(1, repeats+1)]
            result = dict(complete=True, samples=groups, reference_RO_gas=int(median(entry(f"n3-r{i} verify proof 4")["gas"]
                          for i in range(1, repeats+1))), sessions=len(results)+len(long_samples),
                          receipts=len(node.receipts), scope="preflight" if args.preflight else "fresh",
                          deployment_rules=("cancun" if rounds else "osaka") if target == "ethereum" else "native EraVM")
            if target == "ethereum":
                if rounds:
                    deployment_rows = load(args.normal / f"n{rounds[0]}-r1/transactions.json")["receipts"]
                    names = [r["label"] for r in deployment_rows[:6]]
                    checked(names == ["deploy " + name for name in CONTRACTS], "Wrong Cancun deployment order")
                    groups["Deploy contracts"] = [dict(label=r["label"], gas=int(r["receipt"]["gasUsed"],16),
                                                        tx=r["receipt"]["transactionHash"]) for r in deployment_rows[:6]]
                    groups["Payment settlement"].extend(long_samples)
            if target == "sepolia":
                reserve = 270_000 * int(node.rpc("eth_gasPrice"), 16)
                for who in (owner, buyer):
                    balance = int(node.rpc("eth_getBalance", [who, "latest"]), 16)
                    if balance > reserve:
                        node.transaction("return excess test ETH", who, sender, value=balance-reserve)
            if target == "sepolia":
                summarize(out / "table-IV-batch-operations.csv", result, "zksync")
                candidates = cold_start_deployments(out, node, args.cold_start_from)
                result["cold_start_complete"] = candidates is not None
                if candidates is not None:
                    result["samples"] = result["samples"] | {"Deploy contracts": candidates}
            if target != "sepolia" or candidates is not None:
                summarize(out / "table-IV-operations.csv", result,
                          "ethereum" if target == "ethereum" else "zksync")
            if not args.preflight and target == "ethereum":
                refusal_increment(args.normal, out, node.receipts)
            if proof_breakdowns:
                write_csv(out/"groth16-breakdown-samples.csv", proof_breakdowns)
                columns = [sorted((r for r in proof_breakdowns if r["circuit"] == k),
                                  key=lambda r:r["total"])[repeats//2] for k in ("ch","ro")]
                checked(columns[1]["total"] == result["reference_RO_gas"], "Table III and IV RO medians differ")
                write_csv(out/"groth16-breakdown-medians.csv", columns)
            save(out / "samples.json", result)
            complete = True
        finally:
            node.save(complete)


def summarize(path, result, network):
    prices = load(PAPER / "provenance.json")["reference_prices"]
    factor = Decimal(prices[network + "_gwei"]) * Decimal(prices["usd_per_eth"]) * Decimal("1e-9")
    divisor = result["reference_RO_gas"]
    rows = []
    for name, sample in result["samples"].items():
        if name == "Deploy contracts":
            totals = [sum(x["gas"] for x in sample)]
        elif name == "Payment settlement":
            totals = [sum(c["gas"] for c in x["components"]) for x in sample]
        else:
            totals = [x["gas"] for x in sample]
        row = dict(operation=name, samples=len(totals))
        for bound, value in (("min", min(totals)), ("max", max(totals))):
            row[bound + "_gas"] = value
            row[bound + "_norm"] = (Decimal(value) / divisor).quantize(Decimal(".01"), rounding=ROUND_HALF_UP)
            row[bound + "_est_usd"] = (Decimal(value) * factor).quantize(Decimal(".0001"), rounding=ROUND_HALF_UP)
        rows.append(row)
    write_csv(path, rows)


def cold_start_deployments(out, node, prior_runs):
    """Use first-publication receipts for the same EraVM bytecode on chain 300."""
    archive = load(PAPER / "gas/replay/sepolia-receipts.json")
    original = {r["receipt"]["transactionHash"].lower(): r for r in archive["receipts"]}
    metadata = load(ROOT / "environment/eravm-cold-start.json")
    checked(metadata["chain_id"] == CHAIN_ID, "Cold-start metadata uses a different chain")
    historical = [(r, r, "paper archive") for r in archive["cold_start_deployments"]]
    historical.extend((d, original[d["transaction_hash"].lower()], "paper archive")
                      for d in metadata["deployments"])
    live = {r["receipt"]["transactionHash"].lower(): r for r in node.receipts}
    for directory in prior_runs:
        run = load(directory / "node/transactions.json")
        checked(run["complete"] and run["chain_id"] == CHAIN_ID
                and run["environment"] == "zkSync Era Sepolia native EraVM",
                f"Cold-start input must be a completed Sepolia run: {directory}")
        receipts = {r["receipt"]["transactionHash"].lower(): r for r in run["receipts"]}
        historical.extend((d, receipts[d["transaction_hash"].lower()], str(directory))
                          for d in load(directory / "deployments.json")
                          if d["known_code_marker_before"] == 0)

    by_hash = {}
    for deployment, row, source in historical:
        receipt = row["receipt"]
        bytecode = deployment["bytecode_hash"].lower()
        checked(deployment["known_code_marker_before"] == 0
                and receipt["transactionHash"].lower() == deployment["transaction_hash"].lower()
                and deployed_bytecode_hash(receipt) == bytecode,
                "Cold-start deployment receipt does not match its bytecode or transaction")
        by_hash.setdefault(bytecode, (row, source))

    selected, missing = [], []
    for label in ("deploy " + name for name in CONTRACTS):
        (deployment,) = [d for d in node.deployments if d["label"] == label]
        tx = deployment["transaction_hash"].lower()
        bytecode = deployment["bytecode_hash"].lower()
        checked(deployed_bytecode_hash(live[tx]["receipt"]) == bytecode,
                f"Fresh deployment bytecode differs: {label}")
        if deployment["known_code_marker_before"] == 0:
            row, source = live[tx], "current batch"
        elif bytecode in by_hash:
            row, source = by_hash[bytecode]
        else:
            missing.append(dict(label=label, bytecode_hash=bytecode))
            continue
        receipt = row["receipt"]
        checked(int(receipt["status"], 16) == 1, f"Cold-start deployment failed: {label}")
        selected.append(dict(label=label, tx=receipt["transactionHash"],
                             gas=int(receipt["gasUsed"], 16), bytecode_hash=bytecode, source=source))
    save(out / "cold-start-deployments.json",
         dict(complete=not missing, deployments=selected, missing=missing))
    if missing:
        print("Batch CSV is available. A comparable cold-start Table IV requires the missing bytecodes listed in cold-start-deployments.json.")
        return None
    return selected


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", choices=("ethereum", "native-local", "sepolia"))
    parser.add_argument("--accepted", type=Path, required=True, help="Passing run_protocol.py output")
    parser.add_argument("--normal", type=Path, help="measure_chain.py output for the same workload")
    parser.add_argument("--native-build", type=Path, help="compile_eravm.py output for keccak256")
    parser.add_argument("--out", type=Path, required=True, help="New directory for receipts and CSV")
    parser.add_argument("--preflight", action="store_true",
                        help="One repeat at three rounds; with --normal also exercise five-round settlement")
    parser.add_argument("--anvil-zksync", default="anvil-zksync")
    parser.add_argument("--rpc", help="Explicit chain-300 testnet RPC URL for Sepolia sampling")
    parser.add_argument("--fee-limit-wei", type=int, help="Campaign fee ceiling for Sepolia")
    parser.add_argument("--cold-start-from", type=Path, action="append", default=[],
                        help="A previous completed Sepolia output directory with first-publication receipts")
    args = parser.parse_args()
    if sys.platform != "linux":
        parser.error("Use Linux or WSL")
    if not args.preflight and not args.normal:
        parser.error("The paper workload requires --normal (20, 40, 60, 80, and 100; three repeats)")
    if args.target != "ethereum" and not args.native_build:
        parser.error("Native targets require --native-build")
    if args.target == "sepolia":
        url = urlsplit(args.rpc or "")
        if url.scheme != "https" or not url.hostname:
            parser.error("Sepolia requires an explicit HTTPS --rpc")
        private_key = os.environ.pop("VERIMASK_SEPOLIA_TEST_KEY", "")
        if not private_key or not args.fee_limit_wei or args.fee_limit_wei < 1:
            parser.error("Sepolia requires VERIMASK_SEPOLIA_TEST_KEY and a positive --fee-limit-wei")
        try:
            args.wallet = Account.from_key(private_key)
        except ValueError:
            parser.error("VERIMASK_SEPOLIA_TEST_KEY must be a valid Ethereum private key")
    elif args.rpc or args.fee_limit_wei or args.cold_start_from:
        parser.error("RPC, fee and prior cold-start options apply only to Sepolia")
    args.out = output_directory(args.out)
    for attr in ("accepted", "normal", "native_build"):
        path = getattr(args, attr)
        if path:
            path = path.resolve(strict=True)
            setattr(args, attr, path)
            if args.out.is_relative_to(path):
                parser.error("Use an output directory outside the input directories")
    args.cold_start_from = [path.resolve(strict=True) for path in args.cold_start_from]
    if any(args.out.is_relative_to(path) for path in args.cold_start_from):
        parser.error("Use an output directory outside the prior Sepolia results")
    if args.out.exists():
        parser.error("Use a new output directory")
    args.anvil_version = subprocess.check_output(["anvil", "--version"], text=True).splitlines()[0]
    checked(args.anvil_version == "anvil Version: 1.8.5", "Expected Anvil 1.8.5")
    args.native_node_version = None
    if args.target == "native-local":
        args.native_node_version = subprocess.check_output([args.anvil_zksync, "--version"], text=True).strip()
        checked(args.native_node_version == "anvil-zksync 0.6.10", "Expected anvil-zksync 0.6.10")
    check_manifest(PAPER)
    collect(args)


if __name__ == "__main__":
    main()
