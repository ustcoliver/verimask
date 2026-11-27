"""Validate and recompute the adopted three-run 100k-record experiment."""

import json
from pathlib import Path
import re
import statistics

from plotting.data import integer, near, number, require


def stats(values):
    return dict(
        n=len(values),
        mean=statistics.mean(values),
        sample_sd=statistics.stdev(values),
        min=min(values),
        max=max(values),
    )


def evaluate(measurements, summary, provenance):
    """Check recorded acceptance and numeric consistency, without re-verifying proofs."""
    require(
        all(x.get("version") == 1 for x in (measurements, summary, provenance)),
        "Unknown 100k results version",
    )
    require(
        measurements.get("complete") is True and summary.get("complete") is True,
        "Incomplete 100k measurements",
    )
    settings = summary["settings"]
    records, repeats, budget = (
        settings["records"],
        settings["repeats"],
        settings["logical_cpus"],
    )
    require(
        records == 100000
        and repeats == 3
        and budget == 96
        and settings["physical_cores"] == 48
        and settings["gpu_count"] == 1
        and settings["backend"] == "groth16"
        and settings["policy"] == "gpu1-shared-ro-1t"
        and settings["ch_per_record"] == 4
        and settings["ro_per_record"] == 1
        and settings["proofs_per_repeat"] == 5 * records
        and settings["request_record_limit"] == 1024
        and settings["candidate_roots"] == 13
        and settings["max_imt_depth"] == 32,
        "100k paper configuration differs",
    )
    request = settings["request"]
    require(
        request["coordinate_scale"] == 10**10
        and request["coordinate_quantum"] == 10**6
        and request["coordinate_decimal_places"] == 4
        and request["coordinate_rounding"] == "floor"
        and request["vehicle_types"] == ["PHEV", "EV"]
        and request["speed_kmh_inclusive"] == [20, 80],
        "100k request differs",
    )
    campaign = provenance["campaign"]
    require(
        campaign["complete"] is True
        and campaign["mode"] == "gpu"
        and campaign["policy"] == settings["policy"]
        and campaign["repeats"] == repeats
        and campaign["failures"] == []
        and campaign["skipped"] == [],
        "100k campaign has missing/failed runs",
    )
    acceptance = provenance["recorded_acceptance"]
    require(
        acceptance["accepted"] is True
        and acceptance["campaign_complete"] is True
        and acceptance["runs"] == acceptance["requested_repeats"] == repeats
        and acceptance["failures"] == 0
        and acceptance["skipped_modes"] == []
        and acceptance["successful_runs_by_mode"] == {"gpu": repeats},
        "100k recorded acceptance differs",
    )
    selection = provenance["selection"]
    require(
        selection["records"]
        == selection["unique_record_ids"]
        == selection["unique_dataset_positions"]
        == records,
        "100k selection uniqueness audit differs",
    )
    evidence = provenance["retained_evidence_audit"]
    require(
        evidence["missing"] == [] and evidence["bad"] == [] and evidence["files"] > 0,
        "100k retained-evidence audit failed",
    )
    for item in provenance["source_artifacts"].values():
        integer(item["bytes"], "Original evidence bytes", minimum=0)
        require(
            re.fullmatch(r"[0-9a-f]{64}", item["sha256"]) is not None,
            "Invalid original evidence fingerprint",
        )
    require(
        provenance["source_artifacts"]["selection.json"]["sha256"]
        == selection["sha256"],
        "100k source selection fingerprint differs",
    )
    runs = measurements["runs"]
    require(len(runs) == repeats, "Missing 100k repeat")
    require(
        [r["repeat"] for r in runs] == list(range(1, repeats + 1))
        and [r["name"] for r in runs]
        == campaign["runs"]
        == [f"gpu-r{i}" for i in range(1, repeats + 1)],
        "Duplicate/unexpected 100k repeat",
    )
    rows = []
    for run in runs:
        s = run["summary"]
        require(
            run["mode"] == "gpu"
            and s["complete"] is True
            and s["label"] == settings["policy"]
            and s["records"] == records
            and s["proofs"] == settings["proofs_per_repeat"]
            and s["prepared_files"] == records
            and s["compile_calls"] == s["setup_calls"] == 0,
            "100k run is incomplete or includes setup",
        )
        require(
            s["selection_sha256"] == selection["sha256"]
            and s["plan_sha256"]
            == provenance["source_artifacts"][f"plans/m100000-100k-{run['name']}.json"][
                "sha256"
            ],
            "100k run input/plan fingerprint differs",
        )
        sizes = s["request_record_counts"]
        require(
            sizes == [1024] * 97 + [672]
            and s["independent_requests"] == len(sizes)
            and sum(sizes) == records,
            "100k request partition differs",
        )
        require(
            s["types"]["CH"]["count"] == records * settings["ch_per_record"]
            and s["types"]["RO"]["count"] == records,
            "100k proof counts differ",
        )
        composition = s["request_composition"]
        require(
            composition["constraint_hash_proofs_per_record"] == 4
            and composition["root_obfuscation_proofs_per_record"] == 1,
            "100k request composition differs",
        )
        verification = s["verification"]
        require(
            verification["complete"] is True
            and verification["independent_vk_only"] is True
            and verification["request_link_source_output_opening_checks"] is True
            and verification["records"] == records
            and verification["ch"] == 4 * records
            and verification["ro"] == records
            and verification["gomaxprocs"] == budget
            and verification["record_workers"]
            == len(verification["worker_records"])
            == 48
            and sum(verification["worker_records"]) == records,
            "100k independent verification is incomplete",
        )
        negatives = verification["negative_checks"]
        require(
            set(negatives)
            == {
                "cross_record",
                "cross_request",
                "invalid_proof",
                "wrong_opening",
                "wrong_roots",
                "wrong_round",
            }
            and all(value is True for value in negatives.values()),
            "100k negative check failed",
        )
        schedule = s["shared_ro_schedule"]
        require(
            schedule["complete"] is True
            and schedule["records"] == records
            and schedule["cpu_ro"] > 0
            and schedule["gpu_ro"] > 0
            and schedule["cpu_ro"] + schedule["gpu_ro"] == records
            and sum(schedule["worker_ro_counts"].values()) == records
            and schedule["generation_includes_dynamic_input_and_queue_time"] is True,
            "100k shared RO coverage differs",
        )
        generation = number(
            s["generation_wall_seconds"], "100k generation", positive=True
        )
        cpu_seconds = number(
            s["generation_process_cpu_seconds"], "100k CPU seconds", positive=True
        )
        verification_seconds = number(
            s["verification_wall_seconds"], "100k verification", positive=True
        )
        require(
            s["scheduled_start_unix_ns"]
            < s["generation_end_unix_ns"]
            <= s["verification_start_unix_ns"]
            < s["verification_end_unix_ns"],
            "100k timing windows overlap",
        )
        near(
            (s["generation_end_unix_ns"] - s["scheduled_start_unix_ns"]) / 1e9,
            generation,
            "100k generation window",
        )
        near(s["records_per_second"], records / generation, "100k per-run throughput")
        cpu = 100 * cpu_seconds / (budget * generation)
        require(cpu <= 100.5, "100k CPU utilization exceeds budget")
        rows.append(
            dict(
                repeat=run["repeat"],
                mode="cpu+gpu",
                records=records,
                ch_proofs=4 * records,
                ro_proofs=records,
                total_proofs=5 * records,
                generation_seconds=generation,
                generation_cpu_seconds=cpu_seconds,
                cpu_utilization_percent=cpu,
                records_per_second=records / generation,
                proofs_per_second=5 * records / generation,
                verification_seconds=verification_seconds,
                loading_seconds=number(
                    s["loading_wall_seconds"], "100k loading", positive=True
                ),
                export_and_transition_seconds=(
                    s["verification_start_unix_ns"] - s["generation_end_unix_ns"]
                )
                / 1e9,
                generation_peak_rss_gib_sampled=number(
                    s["generation_peak_rss_gib_sampled"], "100k peak RSS", positive=True
                ),
                cpu_ro_proofs=schedule["cpu_ro"],
                gpu_ro_proofs=schedule["gpu_ro"],
            )
        )
    metrics = {
        key: stats([r[key] for r in rows])
        for key in (
            "generation_seconds",
            "verification_seconds",
            "cpu_utilization_percent",
            "loading_seconds",
            "export_and_transition_seconds",
            "generation_peak_rss_gib_sampled",
        )
    }
    require(set(summary["statistics"]) == set(metrics), "100k summary metrics differ")
    for key, actual in metrics.items():
        expected = summary["statistics"][key]
        require(actual["n"] == expected["n"], "100k sample count differs")
        for statistic in ("mean", "sample_sd", "min", "max"):
            near(
                actual[statistic], expected[statistic], "100k " + key + " " + statistic
            )
    records_per_second = records / metrics["generation_seconds"]["mean"]
    proofs_per_second = (
        settings["proofs_per_repeat"] / metrics["generation_seconds"]["mean"]
    )
    near(records_per_second, summary["records_per_second"], "100k throughput")
    near(proofs_per_second, summary["proofs_per_second"], "100k proof throughput")
    require(
        summary["total_measured_proofs"] == sum(r["total_proofs"] for r in rows),
        "100k total measured proofs differ",
    )
    return rows, {
        **summary,
        "statistics": metrics,
        "records_per_second": records_per_second,
        "proofs_per_second": proofs_per_second,
    }


def load_results(data):
    folder = Path(data) / "records-100k"
    return evaluate(
        *(
            json.loads((folder / name).read_text(encoding="utf-8"))
            for name in ("measurements.json", "summary.json", "provenance.json")
        )
    )
