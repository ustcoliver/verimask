"""Check the adopted 100k run data, rejected corruption and reproduction outputs."""

import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "experiments"))
from large_records import evaluate

DATA = ROOT / "data/paper/records-100k"


class LargeRecordResultsTests(unittest.TestCase):
    def setUp(self):
        self.measurements, self.summary, self.provenance = (
            json.loads((DATA / name).read_text())
            for name in ("measurements.json", "summary.json", "provenance.json")
        )

    def evaluate(self):
        return evaluate(self.measurements, self.summary, self.provenance)

    def test_all_adopted_runs_reproduce_manuscript_values(self):
        rows, summary = self.evaluate()
        self.assertEqual([r["repeat"] for r in rows], [1, 2, 3])
        self.assertEqual(summary["total_measured_proofs"], 1500000)
        metrics = summary["statistics"]
        self.assertEqual(f"{metrics['generation_seconds']['mean']:.2f}", "2008.97")
        self.assertEqual(f"{metrics['generation_seconds']['sample_sd']:.2f}", "0.46")
        self.assertEqual(f"{summary['records_per_second']:.2f}", "49.78")
        self.assertEqual(f"{summary['proofs_per_second']:.2f}", "248.88")
        self.assertEqual(f"{metrics['cpu_utilization_percent']['mean']:.2f}", "91.44")
        self.assertEqual(f"{metrics['verification_seconds']['mean']:.2f}", "38.44")

    def test_missing_or_duplicate_repeat_is_rejected(self):
        original = copy.deepcopy(self.measurements)
        self.measurements["runs"].pop()
        with self.assertRaises(ValueError):
            self.evaluate()
        self.measurements = original
        self.measurements["runs"][1] = copy.deepcopy(self.measurements["runs"][0])
        with self.assertRaises(ValueError):
            self.evaluate()

    def test_failed_verification_or_negative_is_rejected(self):
        v = self.measurements["runs"][0]["summary"]["verification"]
        v["complete"] = False
        with self.assertRaises(ValueError):
            self.evaluate()
        v["complete"] = True
        v["negative_checks"]["cross_request"] = False
        with self.assertRaises(ValueError):
            self.evaluate()

    def test_changed_mean_or_cpu_time_is_rejected(self):
        self.summary["statistics"]["generation_seconds"]["mean"] += 1
        with self.assertRaises(ValueError):
            self.evaluate()
        self.summary = json.loads((DATA / "summary.json").read_text())
        self.measurements["runs"][0]["summary"]["generation_process_cpu_seconds"] += 100
        with self.assertRaises(ValueError):
            self.evaluate()

    def test_request_coverage_and_shared_queue_counts_are_checked(self):
        s = self.measurements["runs"][0]["summary"]
        s["request_record_counts"][-1] -= 1
        with self.assertRaises(ValueError):
            self.evaluate()
        s["request_record_counts"][-1] += 1
        s["shared_ro_schedule"]["cpu_ro"] -= 1
        with self.assertRaises(ValueError):
            self.evaluate()

    def test_plan_and_phase_boundaries_are_checked(self):
        s = self.measurements["runs"][0]["summary"]
        s["plan_sha256"] = "0" * 64
        with self.assertRaises(ValueError):
            self.evaluate()
        s["plan_sha256"] = self.provenance["source_artifacts"][
            "plans/m100000-100k-gpu-r1.json"
        ]["sha256"]
        s["verification_start_unix_ns"] = s["generation_end_unix_ns"] - 1
        with self.assertRaises(ValueError):
            self.evaluate()

    def test_table_entry_point_writes_raw_and_recomputed_results(self):
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory) / "tables"
            process = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "experiments/tables.py"),
                    "--out",
                    str(out),
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
            report = (out / "ved-100k-summary.txt").read_text()
            self.assertIn("2,008.97 +/- 0.46 s", report)
            self.assertIn("91.44%", report)
            self.assertEqual(
                len((out / "ved-100k-measurements.csv").read_text().splitlines()), 4
            )
            self.assertEqual(
                json.loads((out / "validation.json").read_text())["large_record_runs"],
                3,
            )


if __name__ == "__main__":
    unittest.main()
