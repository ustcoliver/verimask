"""Check Table IV deployment selection against the published receipts."""

from copy import deepcopy
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

from replay_gas import CONTRACT_DEPLOYED_TOPIC0
from measure_table_iv import (
    PAPER,
    ROOT,
    cold_start_deployments,
    load,
)


class ColdStartDeploymentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        archive = load(PAPER / "gas/replay/sepolia-receipts.json")
        cls.receipts = archive["receipts"]
        cls.adopted = archive["cold_start_deployments"] + load(
            ROOT / "environment/eravm-cold-start.json"
        )["deployments"]

    def test_warm_batch_reuses_published_first_deployments(self):
        deployments = [dict(d, known_code_marker_before=1) for d in self.adopted]
        node = SimpleNamespace(
            deployments=deployments,
            receipts=self.receipts + self.adopted[:4],
        )
        with tempfile.TemporaryDirectory() as tmp:
            selected = cold_start_deployments(Path(tmp), node, [])
            self.assertEqual(len(selected), 6)
            self.assertEqual(sum(row["gas"] for row in selected), 19_155_335)
            self.assertTrue(load(Path(tmp) / "cold-start-deployments.json")["complete"])

    def test_unarchived_warm_bytecode_leaves_cold_table_incomplete(self):
        original = self.adopted[-1]
        row = deepcopy(next(
            row for row in self.receipts
            if row["receipt"]["transactionHash"] == original["transaction_hash"]
        ))
        tx = "0x" + "ab" * 32
        bytecode = "0x01000003" + "ab" * 28
        receipt = row["receipt"]
        receipt["transactionHash"] = tx
        event = next(log for log in receipt["logs"]
                     if log["topics"][0].lower() == CONTRACT_DEPLOYED_TOPIC0)
        event["topics"][2] = bytecode
        missing = dict(original, transaction_hash=tx, bytecode_hash=bytecode,
                       known_code_marker_before=1)
        node = SimpleNamespace(
            deployments=self.adopted[:-1] + [missing],
            receipts=self.receipts + self.adopted[:4] + [row],
        )
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(cold_start_deployments(Path(tmp), node, []))
            report = load(Path(tmp) / "cold-start-deployments.json")
            self.assertFalse(report["complete"])
            self.assertEqual(report["missing"], [
                {"label": missing["label"], "bytecode_hash": missing["bytecode_hash"]}
            ])


if __name__ == "__main__":
    unittest.main()
