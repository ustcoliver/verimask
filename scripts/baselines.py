"""Run unmodified author FairSwap/OptiSwap templates on the same local Cancun node.

Only XXX parameter substitution is performed. Historical compiler is supplied
explicitly. Dedicated deployment is charged on every independent exchange.
"""

import argparse
import copy
import json
import math
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import traceback

from chain_common import CancunNode, vector
from chain_common import save, load, inventory, environment
from evm import raw, word, uint, fixed, tuple_bytes

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "experiments"))

from output_paths import output_directory


def merkle(leaves, H):
    layers = [leaves]
    while len(layers[-1]) > 1:
        a = layers[-1]
        layers.append([H(a[i] + a[i + 1]) for i in range(0, len(a), 2)])
    return layers


def material(payload, H, fault=False):
    n = 4
    length = math.ceil(len(payload) / (n * 32))
    padded = payload.ljust(n * length * 32, b"\0")
    chunks = [padded[i * length * 32 : (i + 1) * length * 32] for i in range(n)]
    tree = merkle([H(x) for x in chunks], H)
    nodes = [x for level in tree[1:] for x in level]
    key = secrets.token_bytes(32)

    def xor(a, b):
        return bytes(x ^ y for x, y in zip(a, b))

    encrypted = [
        b"".join(
            xor(chunk[j * 32 : (j + 1) * 32], H(word(i * length + j) + key))
            for j in range(length)
        )
        for i, chunk in enumerate(chunks)
    ]
    # File circuit hashes occupy indices n..2n-2. The eighth leaf pads to a full tree.
    enc_nodes = [xor(value, H(word(n + n + i) + key)) for i, value in enumerate(nodes)]
    if fault:
        enc_nodes[-1] = xor(enc_nodes[-1], word(1))
    ct_leaves = [H(x) for x in encrypted] + enc_nodes + [bytes(32)]
    ct_tree = merkle(ct_leaves, H)
    index = 2 * (n - 1)
    cursor = index
    proof = []
    for level in ct_tree[:-1]:
        proof.append(level[cursor ^ 1])
        cursor //= 2
    # Honest buyer really decrypts all chunks and verifies the clear file root.
    recovered = [
        b"".join(
            xor(chunk[j * 32 : (j + 1) * 32], H(word(i * length + j) + key))
            for j in range(length)
        )
        for i, chunk in enumerate(encrypted)
    ]
    assert (
        recovered == chunks
        and merkle([H(x) for x in recovered], H)[-1][0] == tree[-1][0]
    )
    decrypted_root = xor(enc_nodes[-1], H(word(n + index) + key))
    assert (decrypted_root != tree[-1][0]) == fault
    return dict(
        n=n,
        length=length,
        depth=3,
        key="0x" + key.hex(),
        keyCommit="0x" + H(key).hex(),
        fileRoot="0x" + tree[-1][0].hex(),
        ctRoot="0x" + ct_tree[-1][0].hex(),
        rootCipher="0x" + ct_leaves[index].hex(),
        proof=["0x" + x.hex() for x in proof],
        payload="0x" + payload.hex(),
        payload_bytes=len(payload),
        padded_bytes=len(padded),
        ciphertext_chunks=["0x" + x.hex() for x in encrypted],
        encrypted_nodes=["0x" + x.hex() for x in enc_nodes],
        offchain_checks=dict(
            full_decryption=True, file_root=True, detected_wrong_root=fault
        ),
    )


def check_received(m, key, H):
    key = raw(key)
    encrypted = list(map(raw, m["ciphertext_chunks"]))
    recovered = []
    for i, chunk in enumerate(encrypted):
        recovered.append(
            b"".join(
                bytes(
                    x ^ y
                    for x, y in zip(
                        chunk[j * 32 : (j + 1) * 32], H(word(i * m["length"] + j) + key)
                    )
                )
                for j in range(m["length"])
            )
        )
    payload = b"".join(recovered)
    if payload[: m["payload_bytes"]] != raw(m["payload"]) or payload[
        m["payload_bytes"] :
    ] != bytes(m["padded_bytes"] - m["payload_bytes"]):
        raise ValueError("received payload differs")
    if (
        "0x" + H(key).hex() != m["keyCommit"]
        or "0x" + merkle([H(c) for c in recovered], H)[-1][0].hex() != m["fileRoot"]
    ):
        raise ValueError("received key/file commitment differs")
    ct_leaves = (
        [H(c) for c in encrypted] + list(map(raw, m["encrypted_nodes"])) + [bytes(32)]
    )
    if "0x" + merkle(ct_leaves, H)[-1][0].hex() != m["ctRoot"]:
        raise ValueError("received ciphertext root")
    root_mask = H(word(m["n"] + 2 * (m["n"] - 1)) + key)
    opened = bytes(x ^ y for x, y in zip(raw(m["rootCipher"]), root_mask))
    wrong = opened != raw(m["fileRoot"])
    if wrong != m["offchain_checks"]["detected_wrong_root"]:
        raise ValueError("fault detection differs")
    return dict(
        complete=True,
        key_from_chain=True,
        payload_bytes=m["payload_bytes"],
        padding_bytes=m["padded_bytes"] - m["payload_bytes"],
        decryption_verified=True,
        commitments_verified=True,
        wrong_root_detected=wrong,
    )


class Baselines:
    def __init__(self, a):
        self.a = a
        self.out = output_directory(a.out)
        self.out.mkdir(parents=True, exist_ok=False)
        self.project = self.out / "project"
        (self.project / "out").mkdir(parents=True)
        (self.out / "source").mkdir()
        for name in ("baselines.py", "chain_common.py", "evm.py"):
            shutil.copyfile(Path(__file__).with_name(name), self.out / "source" / name)
        save(self.out / "environment.json", environment())
        # Use the already bundled SDK for off-chain Keccak, avoiding a separate
        # JSON-RPC round trip per encrypted word. EVM code and gas scope do not change.
        from eth_utils import keccak

        self.H = keccak
        save(
            self.out / "offchain-hash.json",
            dict(
                algorithm="Keccak-256",
                implementation="eth_utils.keccak",
                dependencies="environment/requirements.lock",
                scope="off-chain fixture and receiver checks only; no gas/timing metric changes",
            ),
        )
        self.provenance = {}
        self.results = []
        self.diagnostics = []
        for scheme, repo, filename in [
            ("FairSwap", a.fairswap, "FairFileSale.sol"),
            ("OptiSwap", a.optiswap, "fileSaleOptimistic.sol"),
        ]:
            original = repo.resolve() / filename
            import hashlib

            expected = {
                "FairSwap": "9ce33ed24c4b24ae3cde9e01422de10d1c57e3d9d2e33df99956176eb6370d19",
                "OptiSwap": "771c74f87b8f5423efbf036278b8b4af547aee4baa719bffb3863515b7108227",
            }
            digest = hashlib.sha256(
                original.read_bytes().replace(b"\r\n", b"\n")
            ).hexdigest()
            if digest != expected[scheme]:
                raise ValueError(
                    "Author source differs from frozen revision: " + scheme
                )
            self.provenance[scheme] = dict(
                source=filename,
                source_sha256=digest,
                commit={
                    "FairSwap": "07f5664de64e232a0e1a8c0a84eefc223b45ae8b",
                    "OptiSwap": "070ed2cd0aa34391d7e2e3f0b5b2e7cf0bf4431a",
                }[scheme],
                license="No redistribution grant identified; obtain source separately from its authors",
                modifications="XXX parameter substitution only",
            )
            shutil.copyfile(original, self.out / "source" / (scheme + ".original.sol"))
        shutil.copyfile(
            a.optiswap / "fileSalePessimistic.sol",
            self.out / "source" / "OptiSwap.pessimistic.original.sol",
        )
        save(self.out / "provenance.json", self.provenance)
        save(
            self.out / "inputs.json",
            dict(
                rounds=a.rounds,
                repeats=a.repeats,
                phase=a.phase,
                payload_fixture=str(a.payload_fixture.resolve()),
                purchase_unit="one complete independent exchange per delivery round",
                compiler=str(a.solc.resolve()),
                optimizer=True,
                optimizer_runs=200,
                compiler_evm_target="byzantium",
                execution_hardfork="cancun",
                scope="fair delivery module; no CH/RO or transaction anonymity",
                OptiSwap_variant="author split optimistic/pessimistic contracts; pessimistic dedicated deployment only when disputed",
            ),
        )

    def compile(self, scheme, root, m, buyer, pessimistic=False, verifier=None):
        repo = self.a.fairswap if scheme == "FairSwap" else self.a.optiswap
        filename = (
            "FairFileSale.sol"
            if scheme == "FairSwap"
            else (
                "fileSalePessimistic.sol" if pessimistic else "fileSaleOptimistic.sol"
            )
        )
        contract = (
            "fileSale"
            if scheme == "FairSwap"
            else ("fileSalePessimistic" if pessimistic else "fileSaleOptimistic")
        )
        original = (repo / filename).read_text()
        params = dict(
            XXXDEPTHXXX=m["depth"],
            XXXLENGTHXXX=m["length"],
            XXXNXXX=m["n"],
            XXXAddressRXXX=buyer,
            XXXcommitmentXXX=m["keyCommit"],
            XXXrZXXX=m["ctRoot"],
            XXXfileRootXXX=m["fileRoot"],
            XXXPROOFLENGTHXXX=m["depth"],
            XXXPRICEXXX=100,
            XXXADDRESSRECEIVERXXX=buyer,
            XXXKEYCOMMITMENTXXX=m["keyCommit"],
            XXXCIPHERTEXTROOTXXX=m["ctRoot"],
            XXXFILEROOTXXX=m["fileRoot"],
            XXXCOMPUTATIONROOTZXXX=m["ctRoot"],
            XXXCHALLENGELIMITXXX=8,
            XXXSENDERFEEXXX=100,
            XXXRECEIVERFEEXXX=100,
            XXXVERIFIERCONTRACTADDRESSXXX=verifier or "0x" + "00" * 20,
        )
        source = original
        for key, value in params.items():
            source = source.replace(key, str(value))
        if re.search(r"XXX\w+XXX", re.sub(r"//[^\n]*", "", source)):
            raise ValueError("unresolved author parameter")
        input_json = dict(
            language="Solidity",
            sources={"Exchange.sol": {"content": source}},
            settings={
                "optimizer": {"enabled": True, "runs": 200},
                "evmVersion": "byzantium",
                "outputSelection": {"*": {"*": ["abi", "evm.bytecode.object"]}},
            },
        )
        (root / "Exchange.sol").write_text(source)
        save(root / "solc-input.json", input_json)
        p = subprocess.run(
            [str(self.a.solc.resolve()), "--standard-json"],
            input=json.dumps(input_json),
            capture_output=True,
            text=True,
            timeout=60,
        )
        (root / "solc-stderr.txt").write_text(p.stderr)
        result = json.loads(p.stdout)
        save(root / "solc-output.json", result)
        if p.returncode or any(
            e["severity"] == "error" for e in result.get("errors", [])
        ):
            raise RuntimeError("historical compiler failed")
        artifact = result["contracts"]["Exchange.sol"][contract]
        return dict(
            abi=artifact["abi"],
            bytecode={"object": "0x" + artifact["evm"]["bytecode"]["object"]},
        )

    def instance(self, scheme, n, repeat, fault=False):
        label = f"{scheme}-n{n}-r{repeat}" + ("-wrongRoot-diagnostic" if fault else "")
        print(label, flush=True)
        root = self.out / label
        root.mkdir()
        node = CancunNode(root, self.project)
        complete = False
        try:
            node.start()
            node.rpc("anvil_setBlockTimestampInterval", [1])
            owner, buyer = node.accounts[:2]
            fixture = load(self.a.payload_fixture)
            rows = fixture["sessions"][0]["rounds"]
            start_balances = {
                who: int(node.rpc("eth_getBalance", [who, "latest"]), 16)
                for who in (owner, buyer)
            }
            for j in range(1, n + 1):
                exchange = root / f"exchange{j}"
                exchange.mkdir()
                payload = raw(rows[(j - 1) % len(rows)]["data"])
                H = self.H
                # Cross-check the local hash against the actual node before using it.
                node.check(
                    "off-chain Keccak agrees with EVM node",
                    "0x" + H(b"complete exchange").hex(),
                    node.rpc("web3_sha3", ["0x" + b"complete exchange".hex()]),
                )
                m = material(payload, H, fault and j == n)
                save(exchange / "material.json", m)
                # Optimistic code binds the address of the seller's future
                # dedicated pessimistic CREATE, exactly as supplied by the author.
                nonce = (
                    int(node.rpc("eth_getTransactionCount", [owner, "latest"]), 16) + 2
                )
                nonce_bytes = (
                    b""
                    if nonce == 0
                    else nonce.to_bytes((nonce.bit_length() + 7) // 8, "big")
                )
                enc_nonce = (
                    nonce_bytes
                    if 0 < nonce < 128
                    else bytes([128 + len(nonce_bytes)]) + nonce_bytes
                )
                rlp = b"\x94" + raw(owner) + enc_nonce
                verifier = "0x" + H(bytes([192 + len(rlp)]) + rlp)[-20:].hex()
                artifact = self.compile(scheme, exchange, m, buyer, verifier=verifier)
                node.abis["fileSale"] = artifact["abi"]
                begin = len(node.receipts)
                receipt = node.transaction(
                    "dedicated deployment", owner, data=artifact["bytecode"]["object"]
                )
                location = receipt["contractAddress"]
                node.transaction(
                    "accept exchange",
                    buyer,
                    location,
                    node.calldata("fileSale", "accept"),
                    100,
                )
                node.transaction(
                    "reveal key",
                    owner,
                    location,
                    node.calldata("fileSale", "revealKey", fixed(m["key"])),
                )
                revealed = "0x" + node.call("fileSale", location, "key").hex()
                save(
                    exchange / "receiver-verification.json",
                    check_received(m, revealed, H),
                )
                if m["offchain_checks"]["detected_wrong_root"]:
                    if scheme == "OptiSwap":
                        pessimistic_dir = exchange / "pessimistic"
                        pessimistic_dir.mkdir()
                        pessimistic = self.compile(
                            scheme, pessimistic_dir, m, buyer, True
                        )
                        deployed = node.transaction(
                            "dedicated dispute deployment",
                            owner,
                            data=pessimistic["bytecode"]["object"],
                        )
                        node.check(
                            "precomputed verifier address",
                            deployed["contractAddress"].lower(),
                            verifier.lower(),
                        )
                        node.transaction(
                            "challenge wrong root",
                            buyer,
                            location,
                            node.calldata("fileSale", "challenge", vector([6])),
                            100,
                        )
                        location = verifier
                        node.abis["fileSale"] = pessimistic["abi"]
                        node.selectors = {}
                        proof_array = (
                            word(1) + b"".join(raw(x) for x in m["proof"]),
                            True,
                        )
                        node.transaction(
                            "seller supplies root witness",
                            owner,
                            location,
                            node.calldata(
                                "fileSale",
                                "respond",
                                vector([6]),
                                (word(1) + raw(m["rootCipher"]), True),
                                proof_array,
                            ),
                            100,
                        )
                    try:
                        node.transaction(
                            "complain wrong root",
                            buyer,
                            location,
                            node.calldata(
                                "fileSale",
                                "complainAboutRoot",
                                fixed(m["rootCipher"]),
                                (b"".join(raw(x) for x in m["proof"]), False),
                            ),
                        )
                    except RuntimeError as exc:
                        if (
                            not node.receipts
                            or int(node.receipts[-1]["receipt"]["status"], 16) != 0
                        ):
                            raise
                        self.diagnostics.append(
                            dict(
                                scheme=scheme,
                                scenario="wrongRoot",
                                success=False,
                                label=label,
                                error=str(exc),
                                reason="author vrfy reads proof[3] for a fixed bytes32[3] proof on its first iteration",
                                stranded_wei=int(
                                    node.rpc("eth_getBalance", [location, "latest"]), 16
                                ),
                            )
                        )
                        save(root / "diagnosis.json", self.diagnostics[-1])
                        complete = True
                        return
                    raise RuntimeError(
                        "unexpected successful dispute; reassess source diagnosis"
                    )
                node.transaction(
                    "buyer finalizes",
                    buyer,
                    location,
                    node.calldata("fileSale", "noComplain"),
                )
                node.check(
                    "exchange balance zero",
                    int(node.rpc("eth_getBalance", [location, "latest"]), 16),
                    0,
                )
                for t in node.receipts[begin:]:
                    t["exchange"] = j
            # Charge all deployment and finalization. Verify actual role balances net of gas.
            for who, expected in ((owner, n * 100), (buyer, -n * 100)):
                fees = sum(
                    int(t["receipt"]["gasUsed"], 16)
                    * int(t["receipt"]["effectiveGasPrice"], 16)
                    for t in node.receipts
                    if t["transaction"]["from"] == who
                )
                balance = int(node.rpc("eth_getBalance", [who, "latest"]), 16)
                node.check(
                    "role net transfer " + who,
                    balance - start_balances[who] + fees,
                    expected,
                )
            txs = node.receipts
            result = dict(
                scheme=scheme,
                version=self.provenance[scheme]["commit"],
                N=n,
                scenario="normal",
                repeat=repeat,
                fault_round=None,
                records_per_round=1,
                objects_per_round=4,
                payload_bytes=len(payload),
                padded_bytes=m["padded_bytes"],
                source_type="local measured",
                funds_verified=True,
                total_gas=sum(int(t["receipt"]["gasUsed"], 16) for t in txs),
                transactions=len(txs),
                calldata_bytes=sum(len(raw(t["transaction"]["data"])) for t in txs),
                gas_by_role={
                    role: sum(
                        int(t["receipt"]["gasUsed"], 16)
                        for t in txs
                        if t["transaction"]["from"] == who
                    )
                    for role, who in [("DO", owner), ("DR", buyer)]
                },
                tx_by_role={
                    role: sum(t["transaction"]["from"] == who for t in txs)
                    for role, who in [("DO", owner), ("DR", buyer)]
                },
                calldata_by_role={
                    role: sum(
                        len(raw(t["transaction"]["data"]))
                        for t in txs
                        if t["transaction"]["from"] == who
                    )
                    for role, who in [("DO", owner), ("DR", buyer)]
                },
                deployment_gas=sum(
                    int(t["receipt"]["gasUsed"], 16)
                    for t in txs
                    if t["label"] == "dedicated deployment"
                ),
                infrastructure_gas=0,
                independently_verified_rounds=n,
            )
            result["first_use_total_gas"] = result["total_gas"]
            save(root / "result.json", result)
            self.results.append(dict(path=label, **result))
            complete = True
        finally:
            node.save(complete)
            p = root / "transactions.json"
            saved = load(p)
            saved["environment"] = (
                "Local Anvil Cancun; unmodified author contract templates; phase in inputs.json"
            )
            saved["gas_scope"] = (
                "All dedicated deployments and complete exchanges from transaction receipts; failed disputes are diagnostics only"
            )
            save(p, saved)
            node.stop()
            save(root / "manifest.json", inventory(root))

    def run(self):
        complete = False
        try:
            for scheme in ("FairSwap", "OptiSwap"):
                for n in self.a.rounds:
                    for repeat in range(1, self.a.repeats + 1):
                        self.instance(scheme, n, repeat)
                if self.a.phase == "preflight":
                    self.instance(scheme, 1, 1, True)
            complete = True
        except Exception:
            (self.out / "failure.txt").write_text(traceback.format_exc())
            raise
        finally:
            save(
                self.out / "summary.json",
                dict(
                    complete=complete,
                    phase=self.a.phase,
                    results=self.results,
                    dispute_diagnostics=self.diagnostics,
                    common_wrong_delivery_dispute=False,
                ),
            )
            save(self.out / "manifest.json", inventory(self.out))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("out", "fairswap", "optiswap", "solc", "payload-fixture"):
        p.add_argument("--" + name, type=Path, required=True)
    p.add_argument("--rounds", default="20,40,60,80,100")
    p.add_argument("--repeats", type=int, default=3)
    p.add_argument("--phase", choices=("preflight", "formal"), required=True)
    p.add_argument("--preflight", type=Path)
    a = p.parse_args()
    a.rounds = list(map(int, a.rounds.split(",")))
    if a.phase == "formal" and (
        not a.preflight or not load(a.preflight)["complete"] or a.repeats != 3
    ):
        raise ValueError("formal requires passed baseline preflight and three repeats")
    os.environ["GOMAXPROCS"] = "12"
    os.environ["GOGC"] = "100"
    if a.phase == "formal":
        # Re-accept the local-hash implementation before the formal repetitions.
        check = copy.copy(a)
        check.phase = "preflight"
        check.rounds = [1, 10]
        check.repeats = 1
        check.out = a.out.with_name(a.out.name + "-hash-preflight")
        Baselines(check).run()
    Baselines(a).run()


if __name__ == "__main__":
    main()
