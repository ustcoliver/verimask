"""Protect frozen data even through alternate paths and standalone entry points."""

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from output_paths import PAPER, output_directory

ROOT = PAPER.parents[1]


class OutputPathTests(unittest.TestCase):
    def test_protected_paths_and_parent_traversal(self):
        for path in [PAPER, PAPER / "new", PAPER / "../paper/new"]:
            with self.assertRaisesRegex(ValueError, "read-only"):
                output_directory(path)
        self.assertEqual(output_directory(ROOT / "results/new"), ROOT / "results/new")

    def test_symlink_alias(self):
        with tempfile.TemporaryDirectory() as directory:
            alias = Path(directory) / "alias"
            try:
                alias.symlink_to(PAPER, target_is_directory=True)
            except (OSError, NotImplementedError):
                self.skipTest("Symlinks unavailable")
            with self.assertRaisesRegex(ValueError, "read-only"):
                output_directory(alias / "new")

    def test_standalone_reproduction_cannot_create_partial_output(self):
        target = PAPER / "must-not-be-created-by-tests"
        result = subprocess.run(
            [sys.executable, str(ROOT / "scripts/reproduce.py"), "--out", str(target)],
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("read-only", result.stderr)
        self.assertFalse(target.exists())

    def test_verifier_export_guards_both_output_files_before_reading_template(self):
        for flag in ["--solidity", "--key"]:
            paths = {
                "--solidity": ROOT / "results/unwritten.sol",
                "--key": ROOT / "results/unwritten.json",
            }
            paths[flag] = PAPER / "must-not-be-written"
            result = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "scripts/build_generic_plonk_verifier.py"),
                    "--template",
                    "missing-template",
                    "--solidity",
                    str(paths["--solidity"]),
                    "--key",
                    str(paths["--key"]),
                ],
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("read-only", result.stderr)


if __name__ == "__main__":
    unittest.main()
