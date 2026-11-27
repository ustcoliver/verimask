"""Tests for self-contained archived Gas replay and output-path guards."""

from pathlib import Path
import json
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/replay_gas.py"
DATA = ROOT / "data/paper"


class ReplayGasTests(unittest.TestCase):
    def test_refuses_protected_paper_output(self):
        result = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "--out",
                str(DATA / "forbidden"),
                "--skip-anvil",
            ],
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("read-only", result.stderr)
        self.assertFalse((DATA / "forbidden").exists())

    def test_offline_sepolia_and_manifest_checks(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "replay-check"
            result = subprocess.run(
                [sys.executable, str(SCRIPT), "--out", str(out), "--skip-anvil"],
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            summary = json.loads((out / "summary.json").read_text(encoding="utf-8"))
            self.assertTrue(summary["complete"])
            self.assertEqual(summary["sepolia_archived"], 277)
            self.assertEqual(summary["sepolia_cold_start_deployments"], 4)
            self.assertEqual(summary["zksync_reference_ro_gas"], 475873)
            self.assertEqual(summary["zksync_deploy_contracts_gas"], 19155335)


if __name__ == "__main__":
    unittest.main()
