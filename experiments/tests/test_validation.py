"""Reject incomplete/tampered plotting data rather than silently drawing it."""

import copy
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from plotting.data import proof_data, scaling_data
from tables import verify, tables

DATA = Path(__file__).resolve().parents[2] / "data/paper"


class ValidationTests(unittest.TestCase):
    def test_archived_raw_data_and_receipts(self):
        self.assertEqual(verify(DATA)["proof_samples"], 1080)
        verification, operations = tables(DATA)
        self.assertEqual(len(verification), 4)
        self.assertEqual(len(operations), 8)

    def test_missing_configuration(self):
        x = json.loads((DATA / "ch/summary.json").read_text())
        x["rows"].pop()
        with self.assertRaises(ValueError):
            proof_data(x, "ch")

    def test_incomplete_run(self):
        x = json.loads((DATA / "ro/summary.json").read_text())
        x["complete"] = False
        with self.assertRaises(ValueError):
            proof_data(x, "ro")

    def test_missing_repeat(self):
        x = json.loads((DATA / "records/scaling-summary.json").read_text())
        x["measurements"].pop()
        with self.assertRaises(ValueError):
            scaling_data(x, "records")

    def test_duplicate_repeat(self):
        x = json.loads((DATA / "fields/field-summary.json").read_text())
        x["measurements"][1] = copy.deepcopy(x["measurements"][0])
        with self.assertRaises(ValueError):
            scaling_data(x, "fields")

    def test_changed_statistic(self):
        x = json.loads((DATA / "records/scaling-summary.json").read_text())
        x["points"][0]["wall_mean_seconds"] += 1
        with self.assertRaises(ValueError):
            scaling_data(x, "records")

    def test_changed_cpu_normalization(self):
        x = json.loads((DATA / "fields/field-summary.json").read_text())
        x["measurements"][0]["cpu_utilization_percent"] += 1
        with self.assertRaises(ValueError):
            scaling_data(x, "fields")


if __name__ == "__main__":
    unittest.main()
