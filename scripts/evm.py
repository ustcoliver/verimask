"""Actual local Anvil transactions for the synthetic shared-VC acceptance run."""

from __future__ import annotations

import json
from pathlib import Path
import socket
import subprocess
import time
import urllib.request
from eth_utils import keccak
from eth_abi import decode, encode


def raw(value):
    return bytes.fromhex(value.removeprefix("0x"))


def word(value):
    return int(value).to_bytes(32, "big")


def uint(value):
    return word(value), False


def address(value):
    return raw(value).rjust(32, b"\0"), False


def fixed(value):
    data = raw(value)
    if len(data) != 32:
        raise ValueError("bytes32 length")
    return data, False


def dynamic_bytes(value):
    data = raw(value)
    return word(len(data)) + data + b"\0" * (-len(data) % 32), True


def struct(value):
    # Go saved abi.encode(dynamicStruct), with the initial offset word.
    data = raw(value)
    if data[:32] != word(32):
        raise ValueError("dynamic struct offset")
    return data[32:], True


def static_struct(value):
    return raw(value), False


def tuple_bytes(args):
    offset = sum(32 if dynamic else len(data) for data, dynamic in args)
    head, tail = b"", b""
    for data, dynamic in args:
        if dynamic:
            head += word(offset + len(tail))
            tail += data
        else:
            head += data
    return head + tail


def abi_type(entry):
    if entry["type"].startswith("tuple"):
        return (
            "("
            + ",".join(abi_type(c) for c in entry["components"])
            + ")"
            + entry["type"][5:]
        )
    return entry["type"]


class Node:
    def __init__(self, root, project, hardfork="cancun"):
        self.root, self.project = root, project
        self.hardfork = hardfork
        self.receipts, self.selectors, self.checks = [], {}, []
        self.abis = {}
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"

    def rpc(self, method, params=None):
        request = urllib.request.Request(
            self.url,
            json.dumps(
                {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or []}
            ).encode(),
            {"Content-Type": "application/json"},
        )
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
            request, timeout=120
        ) as response:
            result = json.load(response)
        if "error" in result:
            raise RuntimeError(f"{method}: {result['error']}")
        return result["result"]

    def start(self):
        self.log = (self.root / "anvil.log").open("w", encoding="utf-8")
        self.process = subprocess.Popen(
            [
                "anvil",
                "--host",
                "127.0.0.1",
                "--port",
                str(self.port),
                "--chain-id",
                "31337",
                "--hardfork",
                self.hardfork,
                "--steps-tracing",
                "--gas-limit",
                "30000000",
                "--silent",
            ],
            stdout=self.log,
            stderr=subprocess.STDOUT,
        )
        for _ in range(100):
            try:
                self.accounts = self.rpc("eth_accounts")
                break
            except (OSError, RuntimeError):
                if self.process.poll() is not None:
                    raise RuntimeError("Anvil failed to start")
                time.sleep(0.1)
        else:
            raise RuntimeError("Anvil readiness timeout")
        self.check("chain id", int(self.rpc("eth_chainId"), 16), 31337)

    def stop(self):
        if hasattr(self, "process"):
            self.process.terminate()
            try:
                self.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=10)
            self.log.close()

    def check(self, label, actual, expected):
        self.checks.append({"label": label, "actual": actual, "expected": expected})
        if actual != expected:
            raise RuntimeError(f"{label}: {actual} != {expected}")

    def artifact(self, name):
        candidates = list((self.project / "out").glob(f"*/{name}.json"))
        if len(candidates) != 1:
            raise ValueError("missing or ambiguous artifact: " + name)
        result = json.loads(candidates[0].read_text())
        self.abis[name] = result["abi"]
        return result

    def selector(self, contract, name):
        key = contract, name
        if key not in self.selectors:
            entries = [
                e
                for e in self.abis[contract]
                if e.get("type") == "function" and e["name"] == name
            ]
            if len(entries) != 1:
                raise ValueError("ambiguous method: " + name)
            signature = (
                name + "(" + ",".join(abi_type(c) for c in entries[0]["inputs"]) + ")"
            )
            result = subprocess.run(
                ["cast", "sig", signature],
                capture_output=True,
                text=True,
                timeout=30,
                check=True,
            )
            self.selectors[key] = raw(result.stdout.strip())
        return self.selectors[key]

    def calldata(self, contract, name, *args):
        return "0x" + (self.selector(contract, name) + tuple_bytes(args)).hex()

    def check_session_request(self, fixture, session, checker):
        create = next(e for e in self.abis["SharedVC"] if e.get("name") == "create")
        shape = next(e for e in self.abis["RoundVerifier"] if e.get("name") == "shape")
        params_type = abi_type(create["inputs"][0])
        request_type = abi_type(shape["inputs"][0])
        header = raw(fixture["creation_request"])
        (request,) = decode([request_type], raw(fixture["request"]))
        (params,) = decode([params_type], raw(session["params"]))
        counts = request[-1]
        self.check("creation request omits partition", header == encode([request_type], [(*request[:-1], [])]), True)
        self.check("session request header commitment", keccak(header).hex(), params[3].hex())
        self.check("session partition length", len(counts), params[9])
        self.check("session partition bounds", all(1 <= count <= 1024 for count in counts), True)
        self.check("session partition commitment", keccak(encode(["uint256[]"], [counts])).hex(), params[6].hex())
        schema = (request[5][0] >> 116) & ((1 << 64) - 1)
        self.check("ordered roots", list(request[0]), fixture["roots"])
        self.check(
            "session snapshot commitment",
            keccak(encode(["address", "uint256", "uint256[]"], [params[2], params[7], request[0]])).hex(),
            params[4].hex(),
        )
        packed_params = static_struct(session["params"])
        self.check(
            "complete request satisfies dispute checks",
            self.words(self.call(
                "RoundVerifier", checker, "matchesOpenedRequest",
                struct(fixture["request"]), packed_params, uint(schema),
            )),
            [1],
        )
        roots = (encode(["uint256[]"], [request[0]])[32:], True)
        return packed_params, roots, uint(schema), uint(session["tau"])

    def check_opened_session(self, vc, checker, fixture, session, receipt):
        agreed_args = self.check_session_request(fixture, session, checker)
        opening = self.rpc("eth_getTransactionByHash", [receipt["transactionHash"]])
        self.check("opening contract", opening["to"].lower(), vc.lower())
        self.check("opening matches independently checked terms", opening["input"],
                   self.calldata("SharedVC", "create", *agreed_args))
        sid = uint(session["sid"])
        self.check("created phase", self.state(vc, session["sid"])[0], 1)
        params = self.call("SharedVC", vc, "params", sid, static_struct(session["params"]))
        self.check("on-chain tau", self.words(params)[20], session["tau"])
        self.check("on-chain theta", "0x" + params[-32:].hex(), session["theta"])

    def transaction(self, label, sender, destination=None, data="0x", value=0):
        tx = {"from": sender, "data": data, "value": hex(value), "gas": hex(29000000)}
        if destination:
            tx["to"] = destination
        tx_hash = self.rpc("eth_sendTransaction", [tx])
        for _ in range(300):
            receipt = self.rpc("eth_getTransactionReceipt", [tx_hash])
            if receipt is not None:
                break
            time.sleep(0.1)
        else:
            raise RuntimeError("missing mined receipt: " + tx_hash)
        self.receipts.append({"label": label, "transaction": tx, "receipt": receipt})
        self.check(label + " receipt status", int(receipt["status"], 16), 1)
        return receipt

    def deploy(self, name, *args):
        artifact = self.artifact(name)
        data = "0x" + (raw(artifact["bytecode"]["object"]) + tuple_bytes(args)).hex()
        receipt = self.transaction("deploy " + name, self.accounts[0], data=data)
        location = receipt["contractAddress"]
        code = self.rpc("eth_getCode", [location, "latest"])
        if code == "0x":
            raise RuntimeError("deployment has no runtime code")
        (self.root / (name + "-runtime.hex")).write_text(code + "\n")
        return location

    def call(self, contract, location, name, *args):
        return raw(
            self.rpc(
                "eth_call",
                [
                    {"to": location, "data": self.calldata(contract, name, *args)},
                    "latest",
                ],
            )
        )

    def words(self, data):
        if len(data) % 32:
            raise ValueError("ABI return alignment")
        return [
            int.from_bytes(data[i : i + 32], "big") for i in range(0, len(data), 32)
        ]

    def state(self, vc, sid):
        return self.words(self.call("SharedVC", vc, "state", uint(sid)))

    def funds(self, vc, owner, buyer):
        return [
            int(self.rpc("eth_getBalance", [vc, "latest"]), 16),
            self.words(self.call("SharedVC", vc, "credits", address(owner)))[0],
            self.words(self.call("SharedVC", vc, "credits", address(buyer)))[0],
        ]

    def send(self, label, sender, vc, method, *args, value=0):
        return self.transaction(
            label, sender, vc, self.calldata("SharedVC", method, *args), value
        )

    def close(self, vc, sid, owner, buyer, decided=False):
        if not decided:
            self.send("start close", owner, vc, "startClose", uint(sid))
        state = self.state(vc, sid)
        self.check("closing phase", state[0], 3)
        now = int(self.rpc("eth_getBlockByNumber", ["latest", False])["timestamp"], 16)
        self.rpc("evm_increaseTime", [max(0, state[2] - now + 1)])
        self.rpc("evm_mine")
        self.send("finish close", buyer, vc, "finishClose", uint(sid))

    def save(self, complete):
        result = {
            "complete": complete,
            "environment": "local Anvil, chain 31337, synthetic data and test Setup",
            "receipts": self.receipts,
            "checks": self.checks,
            "gas_scope": "actual local transaction gasUsed; excludes deployment from protocol operation figures; not a formal performance experiment",
        }
        (self.root / "transactions.json").write_text(
            json.dumps(result, indent=2) + "\n"
        )


def run_node(
    out: Path,
    project: Path,
    exe: Path,
    cache: Path,
    fixture: Path,
    payment_info,
    algorithm,
    run_command,
):
    root = out / "node"
    root.mkdir()
    node = Node(root, project)
    complete = False
    try:
        node.start()
        original = json.loads(fixture.read_text())
        owner, buyer = original["owner"], original["buyer"]
        for who in (owner, buyer):
            node.rpc("anvil_setBalance", [who, hex(10**21)])
            node.rpc("anvil_impersonateAccount", [who])
        generic = node.deploy("Groth16Verifier")
        hasher = node.deploy(
            "SHA256Hasher" if algorithm == "sha256" else "PoseidonHasher"
        )
        payment_verifier = node.deploy("Verifier")
        payment_key = [
            int(payment_verifier, 16),
            int.from_bytes(
                keccak(raw(node.rpc("eth_getCode", [payment_verifier, "latest"]))),
                "big",
            ),
            int(payment_info["vk_sha256"], 16),
        ]
        payment_config = root / "payment-config.json"
        payment_config.write_text(
            json.dumps(
                {
                    "algorithm": algorithm,
                    "suite": payment_info["suite"],
                    "key": payment_key,
                }
            )
            + "\n"
        )
        checker = node.deploy(
            "RoundVerifier",
            address(generic),
            address(hasher),
            address(payment_verifier),
            fixed(payment_info["circuit_id"]),
            (keccak(encode(["uint256[]"], [payment_key])), False),
        )
        vc = node.deploy("SharedVC", address(checker))
        dc = node.deploy("DataContract", address(owner))
        for contract, location, method, expected in [
            ("SharedVC", vc, "checker", checker),
            ("RoundVerifier", checker, "verifier", generic),
            ("RoundVerifier", checker, "hasher", hasher),
            ("DataContract", dc, "owner", owner),
        ]:
            node.check(
                "runtime binding " + method,
                "0x" + node.call(contract, location, method)[12:].hex(),
                expected.lower(),
            )
        (root / "deployment.json").write_text(
            json.dumps(
                {
                    "vc": vc,
                    "dc": dc,
                    "checker": checker,
                    "generic": generic,
                    "hasher": hasher,
                    "owner": owner,
                    "buyer": buyer,
                },
                indent=2,
            )
            + "\n"
        )

        for group in range(2):
            directory = root / f"group{group}"
            latest = node.rpc("eth_getBlockByNumber", ["latest", False])
            cutoff = int(latest["number"], 16) + 3
            run_command(
                f"node-prepare-{group}",
                [
                    exe,
                    "generate",
                    "--algorithm",
                    algorithm,
                    "--payment-config",
                    payment_config,
                    "-cache",
                    cache,
                    "-out",
                    directory,
                    "-vc",
                    vc,
                    "-dc",
                    dc,
                    "-keys-from",
                    fixture,
                    "-base-time",
                    str(int(latest["timestamp"], 16) + 120),
                    "-cutoff",
                    str(cutoff),
                    "-nonce-start",
                    str(group * 2),
                ],
            )
            f = json.loads((directory / "fixture.json").read_text())
            node.check("node no new Setup", f["new_setup_calls"], 0)
            for i, value in enumerate(f["roots"]):
                node.transaction(
                    "register root",
                    owner,
                    dc,
                    node.calldata(
                        "DataContract", "register", uint(i), uint(1), uint(value)
                    ),
                )
            node.check(
                "root cutoff block", int(node.rpc("eth_blockNumber"), 16), cutoff
            )
            node.rpc("evm_mine")
            encoded = node.call(
                "DataContract", dc, "schemaSnapshot", uint(cutoff), uint(1)
            )
            node.check("DC ordered roots", node.words(encoded)[2:], f["roots"])
            sessions = f["sessions"]
            for session in sessions:
                create_args = node.check_session_request(f, session, checker)
                opening = node.send(
                    "create session",
                    owner,
                    vc,
                    "create",
                    *create_args,
                    value=200,
                )
                sid = session["sid"]
                node.check_opened_session(vc, checker, f, session, opening)
                node.send(
                    "confirm session",
                    buyer,
                    vc,
                    "confirm",
                    uint(sid),
                    fixed(session["theta"]),
                    value=300,
                )
            node.check(
                "two concurrent session funds",
                node.funds(vc, owner, buyer),
                [1000, 0, 0],
            )
            for i, session in enumerate(sessions):
                sid = session["sid"]
                rounds = session["rounds"]
                if group == 0:
                    for round_number, row in enumerate(
                        rounds[: 3 if i == 0 else 1], start=1
                    ):
                        node.send(
                            "record verified payment",
                            owner,
                            vc,
                            "recordPayment",
                            uint(sid),
                            uint(round_number),
                            uint(row["token"]),
                            dynamic_bytes(row["paymentSig"]),
                        )
                    paid, punished = (3 if i == 0 else 1), False
                elif i == 0:
                    row = rounds[0]
                    variant = row["variants"]["wrongOpening"]
                    node.send(
                        "signed wrong delivery dispute",
                        buyer,
                        vc,
                        "wrongData",
                        struct(f["request"]),
                        static_struct(row["message"]),
                        struct(row["evidence"]),
                        struct(variant["data"]),
                        dynamic_bytes(row["proposalSig"]),
                        dynamic_bytes(row["confirmSig"]),
                        dynamic_bytes(variant["deliverySig"]),
                        dynamic_bytes(row["pcSig"]),
                        dynamic_bytes(row["previousSig"]),
                        static_struct(session["params"]),
                    )
                    paid, punished = 0, True
                else:
                    row = rounds[2]
                    node.send(
                        "last round refused payment, all objects",
                        owner,
                        vc,
                        "refusedPayment",
                        struct(f["request"]),
                        static_struct(row["message"]),
                        struct(row["evidence"]),
                        struct(row["data"]),
                        dynamic_bytes(row["proposalSig"]),
                        dynamic_bytes(row["confirmSig"]),
                        dynamic_bytes(row["pcSig"]),
                        dynamic_bytes(row["previousSig"]),
                        static_struct(session["params"]),
                    )
                    paid, punished = 3, False
                # A decision leaves credits empty until the payment-receipt window ends.
                node.check(
                    "credits before finalization",
                    node.funds(vc, owner, buyer)[1:],
                    [0, 0],
                )
                node.close(vc, sid, owner, buyer, decided=group == 1)
                node.check(
                    "final closed phase and paid rounds",
                    node.state(vc, sid)[:2],
                    [4, paid],
                )
                expected_owner = paid * 100 + (0 if punished else 200)
                expected_buyer = (3 - paid) * 100 + (200 if punished else 0)
                node.check(
                    "isolated settlement credits",
                    node.funds(vc, owner, buyer),
                    [1000 if i == 0 else 500, expected_owner, expected_buyer],
                )
                for who, amount in ((owner, expected_owner), (buyer, expected_buyer)):
                    if amount:
                        node.send("withdraw isolated credit", who, vc, "withdraw")
                node.check(
                    "remaining session balance",
                    node.funds(vc, owner, buyer),
                    [500 if i == 0 else 0, 0, 0],
                )
            node.check(
                "persistent owner nonce",
                node.words(node.call("SharedVC", vc, "nonces", address(owner)))[0],
                2 * (group + 1),
            )
        complete = True
    finally:
        node.save(complete)
        node.stop()
    return {
        "receipts": len(node.receipts),
        "checks": len(node.checks),
        "sessions": 4,
        "normal_paid_rounds": [3, 1],
        "disputed_paid_rounds": [0, 3],
    }
