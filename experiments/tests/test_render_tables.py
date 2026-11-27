"""Tests for publication-style table image rendering (PNG and PDF)."""

import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
RENDER = ROOT / "experiments/render_tables.py"
TABLES = ROOT / "experiments/tables.py"
DATA = ROOT / "data/paper"
HAS_MATPLOTLIB = importlib.util.find_spec("matplotlib") is not None


class RenderTablesTests(unittest.TestCase):
    def test_refuses_protected_paper_output(self):
        result = subprocess.run(
            [
                sys.executable,
                str(RENDER),
                "--input",
                str(DATA),
                "--out",
                str(DATA / "forbidden-tables"),
            ],
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("read-only", result.stderr)
        self.assertFalse((DATA / "forbidden-tables").exists())

    @unittest.skipUnless(HAS_MATPLOTLIB, "matplotlib not installed in active interpreter")
    def test_renders_archived_tables_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            tables_dir = tmp_path / "tables"
            images_dir = tmp_path / "table-images"
            subprocess.run(
                [sys.executable, str(TABLES), "--out", str(tables_dir)],
                check=True,
                capture_output=True,
                text=True,
            )
            subprocess.run(
                [
                    sys.executable,
                    str(RENDER),
                    "--input",
                    str(tables_dir),
                    "--out",
                    str(images_dir),
                ],
                check=True,
                capture_output=True,
                text=True,
            )
            meta = json.loads((images_dir / "table-images.json").read_text(encoding="utf-8"))
            self.assertTrue(meta["complete"])
            for stem in (
                "table-III-verification",
                "table-IV-operations",
                "ved-100k-summary",
                "proof-key-preparation",
            ):
                for ext in (".png", ".pdf"):
                    p = images_dir / (stem + ext)
                    self.assertTrue(p.is_file() and p.stat().st_size > 0, str(p))

    @unittest.skipUnless(HAS_MATPLOTLIB, "matplotlib not installed in active interpreter")
    def test_renders_replay_schema_and_single_csv(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            replay_dir = tmp_path / "replay"
            replay_dir.mkdir()
            (replay_dir / "table-III-verification.csv").write_text(
                "backend,circuit,repeat,public_inputs,total,pairing,scalar_mul,storage,other\n"
                "groth16,ch1,1,5,274988,181000,30000,0,63988\n"
                "groth16,ro,1,8,303897,181000,48000,0,74897\n"
                "plonk,ch1,1,5,318916,113000,114000,0,91916\n"
                "plonk,ro,1,8,323153,113000,114000,0,96153\n",
                encoding="utf-8",
            )
            (replay_dir / "table-IV-operations.csv").write_text(
                "operation,ethereum_samples,ethereum_min_gas,ethereum_max_gas,ethereum_norm,ethereum_usd,"
                "zksync_samples,zksync_min_gas,zksync_max_gas,zksync_norm,zksync_usd\n"
                "Confirm session,3,38435,38447,0.13,0.0192,3,88596,96754,0.19--0.20,0.0107--0.0117\n",
                encoding="utf-8",
            )
            (replay_dir / "figure9-own-samples.csv").write_text(
                "rounds,repeat,gas\n20,1,568338\n",
                encoding="utf-8",
            )
            out_dir = tmp_path / "out-replay"
            subprocess.run(
                [sys.executable, str(RENDER), "--input", str(replay_dir), "--out", str(out_dir)],
                check=True,
                capture_output=True,
                text=True,
            )
            for name in (
                "table-III-verification.png",
                "table-III-verification.pdf",
                "table-IV-operations.png",
                "table-IV-operations.pdf",
                "figure9-own-samples.png",
                "figure9-own-samples.pdf",
            ):
                self.assertTrue((out_dir / name).is_file())

            single_dir = tmp_path / "out-single"
            subprocess.run(
                [
                    sys.executable,
                    str(RENDER),
                    "--csv",
                    str(replay_dir / "figure9-own-samples.csv"),
                    "--title",
                    "Custom Title",
                    "--out",
                    str(single_dir),
                ],
                check=True,
                capture_output=True,
                text=True,
            )
            self.assertTrue((single_dir / "figure9-own-samples.png").is_file())
            self.assertTrue((single_dir / "figure9-own-samples.pdf").is_file())

    @unittest.skipUnless(HAS_MATPLOTLIB, "matplotlib not installed in active interpreter")
    def test_formats_filter_and_default_config(self):
        sys.path.insert(0, str(ROOT / "scripts"))
        from run_experiments import configuration

        cfg = configuration(ROOT / "experiments/configs/check.json")
        self.assertEqual(cfg["gas"]["repeats"], 2)
        self.assertEqual(cfg["performance"]["repeats"], 2)

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            csv_path = tmp_path / "sample.csv"
            csv_path.write_text("col_a,col_b\n1,2\n", encoding="utf-8")
            png_only = tmp_path / "png-only"
            subprocess.run(
                [sys.executable, str(RENDER), "--csv", str(csv_path), "--formats", "png", "--out", str(png_only)],
                check=True,
                capture_output=True,
                text=True,
            )
            self.assertTrue((png_only / "sample.png").is_file())
            self.assertFalse((png_only / "sample.pdf").exists())

            fig_out = tmp_path / "fig-png"
            subprocess.run(
                [sys.executable, str(ROOT / "experiments/plot.py"), "--only", "ch", "--formats", "png", "--out", str(fig_out)],
                check=True,
                capture_output=True,
                text=True,
            )
            self.assertTrue((fig_out / "ch-proof-generation/ch-proof-generation.png").is_file())
            self.assertFalse((fig_out / "ch-proof-generation/ch-proof-generation.pdf").exists())
            self.assertFalse((fig_out / "ch-proof-generation/ch-proof-generation.svg").exists())

            plan_res = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "scripts/run_experiments.py"),
                    "performance",
                    "--skip-doctor",
                    "--dry-run",
                    "--out",
                    str(tmp_path / "dry-perf"),
                ],
                check=True,
                capture_output=True,
                text=True,
            )
            plan_data = json.loads(plan_res.stdout)
            for cmd in plan_data["commands"]:
                if cmd["label"] in ("proofs", "records", "fields"):
                    self.assertIn("--skip-doctor", cmd["argv"])

    def test_batch_rejects_zero_repeats(self):
        res = subprocess.run(
            [sys.executable, str(ROOT / "experiments/batch.py"), "--repeats", "0", "--skip-doctor"],
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(res.returncode, 0)

    def test_summarize_prices_matches_provenance(self):
        res = subprocess.run(
            [sys.executable, str(ROOT / "scripts/summarize_prices.py")],
            capture_output=True,
            text=True,
            check=True,
        )
        summary = json.loads(res.stdout)
        self.assertEqual(summary["days"], 123)
        self.assertEqual(summary["ethereum"]["reference_gwei"], "0.1868")
        self.assertEqual(summary["zksync"]["reference_gwei"], "0.04525")
        self.assertEqual(summary["usd_per_eth"], "2672.60")


if __name__ == "__main__":
    unittest.main()
