"""Native EraVM transactions for the Table IV synthetic workload."""

import hashlib
import json
import subprocess
import time

import rlp
from eth_abi import encode
from eth_account import Account
from eth_account.messages import encode_typed_data
from eth_utils import keccak, to_checksum_address

from chain_common import load, save
from evm import Node, raw, static_struct, tuple_bytes, uint

CHAIN_ID = 300
DEPLOYER = "0x0000000000000000000000000000000000008006"
KNOWN_CODES = "0x0000000000000000000000000000000000008004"
ACCOUNT_CODE = "0x0000000000000000000000000000000000008002"
DEPLOYED = keccak(text="ContractDeployed(address,bytes32,address)")
LOCAL_MNEMONIC = "test test test test test test test test test test test junk"
TRANSACTION_FIELDS = (
    ("txType", "uint256"),
    ("from", "uint256"),
    ("to", "uint256"),
    ("gasLimit", "uint256"),
    ("gasPerPubdataByteLimit", "uint256"),
    ("maxFeePerGas", "uint256"),
    ("maxPriorityFeePerGas", "uint256"),
    ("paymaster", "uint256"),
    ("nonce", "uint256"),
    ("value", "uint256"),
    ("data", "bytes"),
    ("factoryDeps", "bytes32[]"),
    ("paymasterInput", "bytes"),
)


def bytecode_hash(code):
    words, extra = divmod(len(code), 32)
    if extra or words % 2 != 1 or words >= 2**16:
        raise ValueError("Native bytecode requires an odd number of 32-byte words")
    return b"\x01\0" + words.to_bytes(2, "big") + hashlib.sha256(code).digest()[4:]


class EraVMNode(Node):
    def __init__(self, root, compiler_output, wallet, owner, buyer, fee_limit, rpc_url=None):
        super().__init__(root, root)
        self.local = rpc_url is None
        if not self.local:
            self.url = rpc_url
        self.wallet = wallet
        self.signers = {a.address.lower(): a for a in (wallet, owner, buyer)}
        self.fee_limit = fee_limit
        self.fees_paid = 0
        self.deployments = []
        self.compiled = {
            name: artifact
            for contracts in load(compiler_output)["contracts"].values()
            for name, artifact in contracts.items()
        }

    def start_local(self, executable):
        self.log = (self.root / "anvil.log").open("w", encoding="utf-8")
        self.process = subprocess.Popen(
            [executable, "--offline", "--host", "127.0.0.1", "--port", str(self.port),
             "--protocol-version", "29", "--chain-id", str(CHAIN_ID),
             "--l1-pubdata-price", "1", "--l1-gas-price", "1", "--mnemonic", LOCAL_MNEMONIC],
            stdout=self.log, stderr=subprocess.STDOUT,
        )
        for _ in range(100):
            if self.process.poll() is not None:
                raise RuntimeError("anvil-zksync exited during startup; see node/anvil.log")
            try:
                self.rpc("eth_blockNumber")
                return
            except (OSError, RuntimeError):
                time.sleep(0.1)
        raise RuntimeError("anvil-zksync did not become ready")

    def rpc(self, method, params=None):
        if method == "eth_call":
            tx, block = params
            params = [{"gas": hex(20_000_000), **tx}, block]
        return super().rpc(method, params)

    def artifact(self, name):
        artifact = self.compiled[name]
        self.abis[name] = artifact["abi"]
        return artifact

    def check_opened_session(self, vc, checker, fixture, session, receipt):
        args = self.check_session_request(fixture, session, checker)
        mined = self.rpc("eth_getTransactionByHash", [receipt["transactionHash"]])
        expected = self.calldata("SharedVC", "create", *args)
        actual = mined["input"]
        self.check("opening contract", mined["to"].lower(), vc.lower())
        if self.local and actual != expected:
            # Some anvil-zksync releases return the raw legacy envelope here.
            signed = raw(actual)
            self.check("opening hash", "0x" + keccak(signed).hex(), receipt["transactionHash"])
            fields = rlp.decode(signed)
            self.check("signed opening contract", "0x" + fields[3].hex(), vc.lower())
            actual = "0x" + fields[5].hex()
        self.check("opening matches independently checked terms", actual, expected)
        sid = uint(session["sid"])
        self.check("created phase", self.state(vc, session["sid"])[0], 1)
        params = self.call("SharedVC", vc, "params", sid, static_struct(session["params"]))
        self.check("on-chain tau", self.words(params)[20], session["tau"])
        self.check("on-chain theta", "0x" + params[-32:].hex(), session["theta"])

    def priced_nonce(self, sender, gas, value):
        price = (5 * int(self.rpc("eth_gasPrice"), 16) + 3) // 4
        budget = gas * price
        if self.fees_paid + budget > self.fee_limit:
            raise ValueError("Campaign fee ceiling would be exceeded")
        balance = int(self.rpc("eth_getBalance", [sender, "latest"]), 16)
        if budget + value > balance:
            raise ValueError("Insufficient test ETH for the transaction gas limit and value")
        nonce = int(self.rpc("eth_getTransactionCount", [sender, "pending"]), 16)
        return price, nonce

    def submit(self, label, transaction, signed, tx_hash):
        pending = dict(label=label, transaction=transaction, transaction_hash=tx_hash, receipt=None)
        self.receipts.append(pending)
        self.save(False)
        try:
            returned = self.rpc("eth_sendRawTransaction", ["0x" + bytes(signed).hex()])
        except (OSError, RuntimeError):
            # After a transport failure, check the signed hash before proceeding.
            if self.rpc("eth_getTransactionByHash", [tx_hash]) is None:
                raise
        else:
            self.check(label + " signed hash", returned.lower(), tx_hash.lower())

        deadline = time.monotonic() + 300
        while time.monotonic() < deadline:
            receipt = self.rpc("eth_getTransactionReceipt", [tx_hash])
            if receipt is not None:
                break
            time.sleep(0.2 if self.local else 1)
        else:
            raise RuntimeError(f"Receipt timeout; see recorded transaction {tx_hash}")
        pending["receipt"] = receipt
        self.check(label + " receipt hash", receipt["transactionHash"].lower(), tx_hash.lower())
        fee = int(receipt["gasUsed"], 16) * int(receipt["effectiveGasPrice"], 16)
        pending["fee_wei"] = str(fee)
        self.fees_paid += fee
        self.save(False)
        self.check(label + " receipt status", int(receipt["status"], 16), 1)
        for _ in range(10):
            details = self.rpc("zks_getTransactionDetails", [tx_hash])
            if details is not None:
                break
            time.sleep(0.5)
        else:
            raise RuntimeError(f"Native transaction details unavailable: {tx_hash}")
        self.check(label + " fee", int(details["fee"], 16), fee)
        pending["zksync_transaction_details"] = details
        self.save(False)
        return receipt

    def transaction(self, label, sender, destination=None, data="0x", value=0):
        gas = 200_000 if data == "0x" else 20_000_000
        price, nonce = self.priced_nonce(sender, gas, value)
        fields = dict(chainId=CHAIN_ID, gas=gas, gasPrice=price, nonce=nonce, value=value, data=data)
        if destination:
            fields["to"] = to_checksum_address(destination)
        signed = self.signers[sender.lower()].sign_transaction(fields)
        public = dict(fields, **{"from": sender})
        return self.submit(label, public, signed.raw_transaction, "0x" + signed.hash.hex())

    def deploy(self, name, *args):
        return self.deploy_as("deploy " + name, name, *args)

    def deploy_as(self, label, name, *args):
        code = raw(self.artifact(name)["evm"]["bytecode"]["object"])
        digest = bytecode_hash(code)
        query = keccak(text="getMarker(bytes32)")[:4] + digest
        marker = None if self.local else int(self.rpc(
            "eth_call", [{"to": KNOWN_CODES, "data": "0x" + query.hex()}, "latest"]
        ), 16)
        gas = 160_000_000 if self.local else 50_000_000 if marker == 0 else 5_000_000
        sender = self.wallet.address
        price, nonce = self.priced_nonce(sender, gas, 0)
        data = keccak(text="create(bytes32,bytes32,bytes)")[:4] + encode(
            ["bytes32", "bytes32", "bytes"], [bytes(32), digest, tuple_bytes(args)]
        )
        typed = encode_typed_data(
            domain_data={"name": "zkSync", "version": "2", "chainId": CHAIN_ID},
            message_types={"Transaction": [{"name": n, "type": t} for n, t in TRANSACTION_FIELDS]},
            message_data={
                "txType": 113, "from": int(sender, 16), "to": int(DEPLOYER, 16),
                "gasLimit": gas, "gasPerPubdataByteLimit": 50_000, "maxFeePerGas": price,
                "maxPriorityFeePerGas": price, "paymaster": 0, "nonce": nonce, "value": 0,
                "data": data, "factoryDeps": [digest], "paymasterInput": b"",
            },
        )
        signed = self.wallet.sign_message(typed)
        encoded = b"\x71" + rlp.encode([
            nonce, price, price, gas, raw(DEPLOYER), 0, data, CHAIN_ID, b"", b"", CHAIN_ID,
            raw(sender), 50_000, [code], bytes(signed.signature), [],
        ])
        tx_hash = "0x" + keccak(bytes(signed.message_hash) + keccak(bytes(signed.signature))).hex()
        receipt = self.submit(
            label,
            {"type": "0x71", "from": sender, "to": DEPLOYER, "data": "0x" + data.hex(),
             "nonce": nonce, "gas": gas, "gasPrice": price, "factory_bytecode_hash": "0x" + digest.hex()},
            encoded, tx_hash,
        )
        (event,) = [log for log in receipt["logs"] if log["address"].lower() == DEPLOYER
                    and log["topics"] and raw(log["topics"][0]) == DEPLOYED]
        self.check(label + " native deployment hash", event["topics"][2].lower(), "0x" + digest.hex())
        location = to_checksum_address("0x" + event["topics"][3][-40:])
        deployed = self.rpc("eth_getCode", [location, "latest"])
        self.check(label + " native deployment code", raw(deployed) == code, True)
        if not self.local:
            query = keccak(text="isAccountEVM(address)")[:4] + encode(["address"], [location])
            flag = self.rpc("eth_call", [{"to": ACCOUNT_CODE, "data": "0x" + query.hex()}, "latest"])
            self.check(label + " native execution", int(flag, 16), 0)
        (self.root / (name + "-runtime.hex")).write_text(deployed + "\n", encoding="utf-8")
        self.deployments.append(dict(
            label=label, contract=name, address=location,
            known_code_marker_before=marker, bytecode_hash="0x" + digest.hex(),
            transaction_hash=receipt["transactionHash"],
        ))
        save(self.root.parent / "deployments.json", self.deployments)
        return location

    def save(self, complete):
        save(self.root / "transactions.json", dict(
            complete=complete, chain_id=CHAIN_ID, receipts=self.receipts, checks=self.checks,
            fee_limit_wei=self.fee_limit, fees_paid_wei=self.fees_paid,
            environment="local native EraVM preflight" if self.local else "zkSync Era Sepolia native EraVM",
        ))
