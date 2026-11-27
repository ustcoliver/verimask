"""Read completed experiment summaries without depending on a host or run date.

These checks validate plotting inputs, not serialized proofs or on-chain traces.
Run the existing experiment acceptance tools before publishing a new dataset.
"""

import csv
import hashlib
import json
import math
from pathlib import Path
import re
import statistics as st

MODES = ("serial", "parallel", "gpu")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def number(value, label, positive=False):
    require(
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value),
        f"{label}: expected a finite number",
    )
    require(value > 0 if positive else value >= 0, f"{label}: invalid value {value}")
    return value


def integer(value, label, minimum=1):
    require(
        isinstance(value, int) and not isinstance(value, bool) and value >= minimum,
        f"{label}: expected an integer >= {minimum}",
    )
    return value


def near(actual, expected, label):
    number(actual, label)
    require(
        math.isclose(actual, expected, rel_tol=1e-9, abs_tol=1e-9),
        f"{label}: stored value differs from measurements ({actual} != {expected})",
    )


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class Inputs:
    """Track the exact files consumed, including directory/latest resolution."""

    def __init__(self):
        self.files = {}

    def read(self, path):
        path = Path(path).resolve()
        raw = path.read_bytes()
        self.files[str(path)] = hashlib.sha256(raw).hexdigest()
        return raw.decode("utf-8-sig")

    def json(self, path):
        return json.loads(self.read(path))

    def csv(self, path):
        return list(csv.DictReader(self.read(path).splitlines()))

    def proof_path(self, path):
        path = Path(path)
        if path.is_file():
            return path
        for root in (path, path / "benchmark", path / "measurement"):
            if (root / "summary.json").is_file():
                return root / "summary.json"
            if (root / "latest.json").is_file():
                latest = self.json(root / "latest.json")
                require(
                    latest.get("complete") is True,
                    "Benchmark latest.json is incomplete",
                )
                target = (root / latest["run"] / "summary.json").resolve()
                require(
                    target.is_relative_to(root.resolve()),
                    "Benchmark run escapes its directory",
                )
                return target
        raise ValueError(f"No summary.json or benchmark/latest.json under {path}")


def proof_data(summary, kind):
    require(kind in ("ch", "ro"), "Unknown proof figure kind")
    require(summary.get("complete") is True, "Proof benchmark is incomplete")
    for key in ("compile_calls_in_measurement", "setup_calls_in_measurement"):
        require(summary[key] == 0, f"{key} must be zero for proving-only measurements")
    rows = {}
    for row in summary["rows"]:
        require(row["id"] not in rows, f'Duplicate benchmark ID: {row["id"]}')
        rows[row["id"]] = row
    if kind == "ch":
        names = ["range", "subset", "substr"]
        labels = ["Range", "Subset", "String"]
    else:
        depths = {}
        for backend in ("groth16", "plonk"):
            pattern = re.compile(rf"{backend}_new_ro([1-9][0-9]*)$")
            depths[backend] = {
                int(m.group(1)) for key in rows if (m := pattern.fullmatch(key))
            }
        require(
            depths["groth16"] and depths["groth16"] == depths["plonk"],
            "RO depths must be nonempty and match between backends",
        )
        names = [f"ro{d}" for d in sorted(depths["groth16"])]
        labels = [str(d) for d in sorted(depths["groth16"])]
    series = []
    for backend in ("groth16", "plonk"):
        ids = [f"{backend}_new_{name}" for name in names]
        require(all(key in rows for key in ids), f"Missing {backend} configurations")
        selected = [rows[key] for key in ids]
        for row in selected:
            integer(row["constraints"], "constraints")
            integer(row["prove"]["n"], "measurement count", minimum=2)
            number(row["prove"]["mean_ms"], "prove mean", positive=True)
            number(row["prove"]["stdev_ms"], "prove sample SD")
        series.append(
            {
                "backend": backend,
                "ids": ids,
                "constraints": [r["constraints"] for r in selected],
                "mean_ms": [r["prove"]["mean_ms"] for r in selected],
                "stdev_ms": [r["prove"]["stdev_ms"] for r in selected],
                "n": [r["prove"]["n"] for r in selected],
            }
        )
    return {
        "figure": f"{kind}-proof-generation",
        "kind": kind,
        "case_names": names,
        "labels": labels,
        "series": series,
    }


def scaling_data(summary, kind):
    require(kind in ("records", "fields"), "Unknown scaling figure kind")
    require(summary.get("complete") is True, "Scaling campaign is incomplete")
    require(
        summary.get("all_independent_verification_and_negatives") is True,
        "Scaling summary lacks successful verification/negative checks",
    )
    settings = summary["settings"]
    capacity = integer(settings["logical_cpus"], "logical_cpus")
    repeats = integer(settings["repeats"], "repeats", minimum=2)
    coordinate = "records" if kind == "records" else "fields"
    x = settings[coordinate]
    require(
        x and x == sorted(set(x)), f"{coordinate} must be sorted, unique and nonempty"
    )
    for value in x:
        integer(value, coordinate)
    modes = settings.get("modes", MODES if kind == "records" else ("parallel", "gpu"))
    require(
        len(modes) >= 2 and len(modes) == len(set(modes)) and set(modes) <= set(MODES),
        "Invalid compute modes",
    )
    rows = summary["measurements"]
    require(
        len(rows) == len(x) * len(modes) * repeats == summary["runs"],
        "Incomplete measurement grid",
    )
    groups = {(value, mode): [] for value in x for mode in modes}
    seen = set()
    for row in rows:
        key = row[coordinate], row["mode"]
        require(key in groups, f"Unexpected scaling point: {key}")
        repeat = integer(row["repeat"], "repeat")
        unique = (*key, repeat)
        require(
            repeat <= repeats and unique not in seen,
            f"Duplicate/invalid repeat: {unique}",
        )
        seen.add(unique)
        groups[key].append(row)
    stored = {}
    for point in summary["points"]:
        key = point[coordinate], point["mode"]
        require(
            key in groups and key not in stored,
            f"Duplicate/unexpected summary point: {key}",
        )
        stored[key] = point
    require(stored.keys() == groups.keys(), "Missing stored summary points")
    points = []
    for (value, mode), group in groups.items():
        group.sort(key=lambda row: row["repeat"])
        require(len(group) == repeats, f"Missing repeats: {value}, {mode}")
        times, cpus = [], []
        for row in group:
            wall = number(
                row["generation_wall_seconds"], "generation time", positive=True
            )
            cpu_key = (
                "generation_process_cpu_seconds"
                if kind == "records"
                else "generation_cpu_seconds"
            )
            cpu_seconds = number(row[cpu_key], cpu_key)
            cpu = 100 * cpu_seconds / (capacity * wall)
            require(cpu <= 100.5, f"CPU utilization exceeds capacity: {cpu}")
            if kind == "fields":
                near(row["cpu_utilization_percent"], cpu, "CPU utilization")
                require(
                    row["records"] == settings["records"],
                    "Field experiment record counts differ",
                )
                require(
                    row["ch_per_record"] == value + settings["fixed_attributes"],
                    "Field experiment CH count differs from requested objects",
                )
                for key in ("ch_complete_seconds", "ro_complete_seconds"):
                    number(row[key], key)
                require(
                    math.isclose(
                        max(row["ch_complete_seconds"], row["ro_complete_seconds"]),
                        wall,
                        abs_tol=1e-3,
                    ),
                    "CH/RO completion time disagrees with wall time",
                )
            times.append(wall)
            cpus.append(cpu)
        p = stored[value, mode]
        require(p["repeats"] == repeats, "Stored repeat count differs")
        time_prefix = "wall" if kind == "records" else "generation_wall_seconds"
        value_key = (
            "wall_values_seconds" if kind == "records" else time_prefix + "_values"
        )
        mean_key = "wall_mean_seconds" if kind == "records" else time_prefix + "_mean"
        sd_key = (
            "wall_sample_sd_seconds"
            if kind == "records"
            else time_prefix + "_sample_sd"
        )
        require(len(p[value_key]) == repeats, "Stored time sample count differs")
        for a, b in zip(p[value_key], times):
            near(a, b, "Stored time sample")
        near(p[mean_key], st.mean(times), "Stored time mean")
        near(p[sd_key], st.stdev(times), "Stored time SD")
        if kind == "fields":
            require(
                len(p["cpu_utilization_percent_values"]) == repeats,
                "Stored CPU sample count differs",
            )
            for a, b in zip(p["cpu_utilization_percent_values"], cpus):
                near(a, b, "Stored CPU sample")
            near(p["cpu_utilization_percent_mean"], st.mean(cpus), "Stored CPU mean")
            near(
                p["cpu_utilization_percent_sample_sd"], st.stdev(cpus), "Stored CPU SD"
            )
        points.append(
            {
                "x": value,
                "mode": mode,
                "repeats": repeats,
                "time_values": times,
                "cpu_values": cpus,
                "time_mean": st.mean(times),
                "time_sd": st.stdev(times),
                "cpu_mean": st.mean(cpus),
                "cpu_sd": st.stdev(cpus),
            }
        )
    return {
        "figure": "ved-subset-scaling" if kind == "records" else "ved-field-scaling",
        "kind": kind,
        "x": x,
        "modes": list(modes),
        "points": points,
        "settings": settings,
    }
