"""Guard the adopted measured baseline, receipt aggregation and exact-source patch."""

import copy
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "experiments"))
sys.path.insert(0, str(ROOT / "scripts"))
from tables import verify_zkmarket
from zkmarket_sources import patch_acceptance

DATA = ROOT / "data/paper"


class ZkMarketTests(unittest.TestCase):
    def test_current_baseline_uses_all_measured_prefixes(self):
        self.assertEqual(verify_zkmarket(DATA), 600)
        config = json.loads((ROOT / "experiments/configs/paper.json").read_text())
        self.assertTrue(
            config["inputs"]["settlement"].endswith("plot-data-measured.json")
        )
        values = json.loads((DATA / "settlement/plot-data-measured.json").read_text())
        point = next(r for r in values if r["scheme"] == "zkMarket" and r["N"] == 100)
        self.assertEqual(sum(point["gas_values"]) / 3, 272682357)

    def altered(self, name, change):
        def read(path):
            result = json.loads(Path(path).read_text())
            if Path(path).name == name:
                change(result)
            return result

        with patch("tables.load", side_effect=read):
            with self.assertRaises(ValueError):
                verify_zkmarket(DATA)

    def test_missing_or_duplicate_transaction_rejected(self):
        self.altered("zkmarket-receipts.json", lambda rows: rows.pop())
        self.altered(
            "zkmarket-receipts.json", lambda rows: rows.append(copy.deepcopy(rows[0]))
        )

    def test_failed_or_changed_receipt_rejected(self):
        self.altered(
            "zkmarket-receipts.json",
            lambda rows: rows[0]["receipt"].update(status="0x0"),
        )
        self.altered("zkmarket-receipts.json", lambda rows: rows[0].update(gas=1))

    def test_estimate_cannot_replace_measured_curve(self):
        def replace(rows):
            next(r for r in rows if r["scheme"] == "zkMarket")[
                "kind"
            ] = "literature_estimate"

        self.altered("plot-data-measured.json", replace)

    def test_changed_prefix_rejected(self):
        def change(rows):
            next(r for r in rows if r["scheme"] == "zkMarket")["gas_values"][0] += 1

        self.altered("plot-data-measured.json", change)

    def test_patch_rejects_unrecognized_source(self):
        for raw in [b"unknown source", b"use libc::ELAST;\nunknown source"]:
            with self.assertRaises(ValueError):
                patch_acceptance(raw)

    def test_new_drivers_reject_protected_output_before_execution(self):
        for script, flags in [
            ("zkmarket.py", []),
            (
                "zkmarket_chain.py",
                ["--fixture", "missing", "--project", "missing", "--client", "missing"],
            ),
        ]:
            result = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "scripts" / script),
                    "--out",
                    str(DATA / "forbidden"),
                    *flags,
                ],
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("read-only", result.stderr)
        self.assertFalse((DATA / "forbidden").exists())


if __name__ == "__main__":
    unittest.main()
