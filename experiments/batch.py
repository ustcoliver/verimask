"""Run verified CH/RO batch measurements with explicit CPU/GPU allocations."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import time

from output_paths import output_directory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import doctor
ORDER = [6, 4, 5] + [j for j in range(22) if j not in (6, 4, 5)]


def read(p):
    return json.loads(p.read_text())


def write(p, x):
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(x, indent=2) + "\n")
    tmp.replace(p)


def run_case(
    binary,
    gpu_binary,
    selection,
    setup,
    prepared,
    out,
    plan,
    mode,
    cpus,
    workers,
    gpu_workers,
    device,
    env,
    timeout,
    paper_records=False,
):
    out.mkdir()
    (out / "proofs").mkdir()
    sel = read(selection)
    n = len(sel["records"])
    ch = len(sel["requested_fields"]) + 1
    common = [
        "-selection",
        str(selection),
        "-setup",
        str(setup),
        "-prepared",
        str(prepared),
        "-out",
        str(out),
        "-plan",
        str(plan),
    ]
    specs = []

    def group(role, number, assigned, gpu=False):
        tasks = (
            [{"record": r, "slot": -2} for r in range(n)]
            if role == "mixed"
            else (
                [{"record": r, "slot": -1} for r in range(n)]
                if role == "ro"
                else [{"record": r, "slot": j} for r in range(n) for j in range(ch)]
            )
        )
        number = min(number, len(tasks), len(assigned))
        for j in range(number):
            mine = assigned[
                j * len(assigned) // number : (j + 1) * len(assigned) // number
            ]
            specs.append(
                {
                    "id": len(specs),
                    "role": role,
                    "gate": "START.json",
                    "tasks": tasks[j::number],
                    "cpus": mine,
                    "gpu": gpu,
                    "device": device,
                    "procs": len(mine),
                }
            )

    if mode == "serial":
        group("mixed", 1, cpus)
    elif mode == "parallel":
        if paper_records and n == 64:
            group("ch", 16, cpus[:32])
            group("ro", 32, cpus[32:])
        else:
            group("mixed", workers, cpus)
    else:
        if not gpu_binary:
            raise ValueError("GPU mode requires --gpu-binary; no CPU fallback")
        reserve = 2 * gpu_workers
        if reserve >= len(cpus):
            raise ValueError("GPU workers need two CPU threads each plus CH capacity")
        group("ch", len(cpus) - reserve, cpus[:-reserve])
        group("ro", gpu_workers, cpus[-reserve:], True)
    write(
        out / "configuration.json",
        {
            "mode": mode,
            "cpus": cpus,
            "workers": specs,
            "records": n,
            "ch_per_record": ch,
        },
    )
    processes = []
    handles = []
    try:
        for sp in specs:
            path = out / f"spec-{sp['id']:03d}.json"
            write(path, sp)
            log = (out / f"worker-{sp['id']:03d}.log").open("wb")
            handles.append(log)
            executable = gpu_binary if sp["gpu"] else binary
            argv = [
                "taskset",
                "-c",
                ",".join(map(str, sp["cpus"])),
                str(executable),
                "-mode",
                "worker",
                *common,
                "-spec",
                str(path),
            ]
            processes.append(
                subprocess.Popen(
                    argv,
                    env=env | {"GOMAXPROCS": str(sp["procs"])},
                    stdout=log,
                    stderr=subprocess.STDOUT,
                )
            )
        deadline = time.monotonic() + timeout
        started_unix = None
        started_mono = None
        exported = False
        while True:
            codes = [p.poll() for p in processes]
            if any(c not in (None, 0) for c in codes):
                raise RuntimeError("Worker failed; see " + str(out))
            if started_unix is None and all(
                (out / f"ready-{s['id']:03d}.json").exists() for s in specs
            ):
                started_unix = time.time_ns() + 100_000_000
                started_mono = time.clock_gettime_ns(time.CLOCK_MONOTONIC_RAW) + 100_000_000
                write(
                    out / "START.json",
                    {"start_unix_ns": started_unix, "start_monotonic_ns": started_mono},
                )
            if (
                started_unix
                and not exported
                and all((out / f"generated-{s['id']:03d}.json").exists() for s in specs)
            ):
                write(out / "EXPORT.json", {"start_unix_ns": time.time_ns()})
                exported = True
            if all(c is not None for c in codes):
                break
            if time.monotonic() > deadline:
                raise TimeoutError("Batch timed out")
            time.sleep(0.02)
        with (out / "verify.log").open("wb") as log:
            subprocess.run(
                [str(binary), "-mode", "verify", *common],
                env=env,
                stdout=log,
                stderr=subprocess.STDOUT,
                check=True,
                timeout=timeout,
            )
        rows = [read(out / f"worker-{s['id']:03d}.json") for s in specs]
        if not all(
            r["complete"] and r["compile_calls"] == r["setup_calls"] == 0 for r in rows
        ):
            raise ValueError("Invalid timing scope")
        items = [i for r in rows for i in r["items"]]
        if len(items) != n * (ch + 1):
            raise ValueError("Incorrect proof count")
        end = max(r["generation_end_unix_ns"] for r in rows)
        end_mono = max(r["generation_end_monotonic_ns"] for r in rows)
        wall = (end_mono - started_mono) / 1e9
        cpu = sum(r["generation_cpu_seconds"] for r in rows)
        result = {
            "complete": True,
            "records": n,
            "fields": ch - 1,
            "ch_per_record": ch,
            "mode": mode,
            "generation_wall_seconds": wall,
            "generation_process_cpu_seconds": cpu,
            "generation_cpu_seconds": cpu,
            "cpu_utilization_percent": 100 * cpu / (len(cpus) * wall),
            "verification": read(out / "verification.json"),
            "compile_calls": 0,
            "setup_calls": 0,
            "scheduled_start_unix_ns": started_unix,
            "generation_end_unix_ns": end,
            "scheduled_start_monotonic_ns": started_mono,
            "generation_end_monotonic_ns": end_mono,
            "ch_complete_seconds": (
                max(i["end_monotonic_ns"] for i in items if i["kind"] == "CH") - started_mono
            )
            / 1e9,
            "ro_complete_seconds": (
                max(i["end_monotonic_ns"] for i in items if i["kind"] == "RO") - started_mono
            )
            / 1e9,
        }
        write(out / "summary.json", result)
        return result
    finally:
        for p in processes:
            if p.poll() is None:
                p.terminate()
        for p in processes:
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
        for h in handles:
            h.close()


def summarize(kind, settings, rows):
    points = []
    for x in settings[kind]:
        for mode in settings["modes"]:
            group = sorted(
                [r for r in rows if r[kind] == x and r["mode"] == mode],
                key=lambda r: r["repeat"],
            )
            wall = [r["generation_wall_seconds"] for r in group]
            cpu = [r["cpu_utilization_percent"] for r in group]
            item = {kind: x, "mode": mode, "repeats": len(group)}
            if kind == "records":
                item.update(
                    wall_values_seconds=wall,
                    wall_mean_seconds=statistics.mean(wall),
                    wall_sample_sd_seconds=statistics.stdev(wall),
                )
            else:
                for prefix, values in [
                    ("generation_wall_seconds", wall),
                    ("cpu_utilization_percent", cpu),
                ]:
                    item.update(
                        {
                            prefix + "_values": values,
                            prefix + "_mean": statistics.mean(values),
                            prefix + "_sample_sd": statistics.stdev(values),
                        }
                    )
            points.append(item)
    return {
        "complete": True,
        "settings": settings,
        "runs": len(rows),
        "measurements": rows,
        "points": points,
        "all_independent_verification_and_negatives": True,
        "scope": "CH/RO generation only; no payment, signatures or chain execution",
    }


def main():
    if os.name != "posix" or not hasattr(os, "sched_getaffinity"):
        raise SystemExit("Linux is required")
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", type=Path, help="New output directory (default: results/batch-<kind>-<timestamp>)")
    p.add_argument("--kind", choices=["records", "fields"], default="records")
    p.add_argument("--profile", choices=["smoke", "paper"], default="smoke")
    p.add_argument("--sizes", type=int, nargs="+")
    p.add_argument("--records", type=int, help="Fixed records for field scaling")
    p.add_argument("--repeats", type=int)
    p.add_argument("--cpus", help="Ordered comma-separated allowed logical CPU IDs")
    p.add_argument("--workers", type=int)
    p.add_argument("--modes", nargs="+", choices=["serial", "parallel", "gpu"])
    p.add_argument("--selection", type=Path)
    p.add_argument("--all-input", type=Path)
    p.add_argument(
        "--custom-input",
        type=Path,
        help="Schema/datasets JSON; otherwise use synthetic data",
    )
    p.add_argument("--gpu-binary", type=Path)
    p.add_argument("--gpu-workers", type=int)
    p.add_argument("--device", type=int, default=0)
    p.add_argument("--timeout", type=float, default=1800)
    p.add_argument("--skip-doctor", action="store_true", help="Bypass environment preflight check")
    a = p.parse_args()
    paper = a.profile == "paper"
    a.sizes = (
        a.sizes
        or (
            [64, 128, 256, 384, 512, 640, 768, 896, 1024]
            if a.kind == "records"
            else [3, 6, 9, 12, 16, 20, 22]
        )
        if paper
        else a.sizes or ([1, 2] if a.kind == "records" else [3, 6])
    )
    a.records = (512 if paper else 2) if a.records is None else a.records
    a.repeats = (10 if paper else 2) if a.repeats is None else a.repeats
    a.workers = (48 if paper else 2) if a.workers is None else a.workers
    a.gpu_workers = (8 if paper else 1) if a.gpu_workers is None else a.gpu_workers
    a.modes = (
        a.modes
        or (
            ["serial", "parallel", "gpu"]
            if a.kind == "records"
            else ["parallel", "gpu"]
        )
        if paper
        else a.modes or ["serial", "parallel"]
    )
    cpus = (
        list(map(int, a.cpus.split(",")))
        if a.cpus
        else sorted(os.sched_getaffinity(0))[:4]
    )
    if (
        not cpus
        or len(set(cpus)) != len(cpus)
        or not set(cpus) <= os.sched_getaffinity(0)
    ):
        p.error("Invalid CPU list")
    if a.records < 1 or a.repeats < 2 or a.workers < 1 or a.gpu_workers < 1:
        p.error("Use >=1 records, >=2 repeats and positive worker counts")
    if a.sizes != sorted(set(a.sizes)) or min(a.sizes) < (
        3 if a.kind == "fields" else 1
    ):
        p.error("Invalid sizes")
    if a.kind == "fields" and max(a.sizes) > 22:
        p.error("At most 22 fields")
    if a.selection and not a.all_input:
        p.error("--selection requires --all-input")
    if paper and (len(cpus) != 96 or not a.selection or not a.gpu_binary):
        p.error(
            "Paper profile requires an explicit 96-thread CPU list, full VED selection and GPU binary"
        )
    if paper:
        topology = {}
        for line in subprocess.check_output(
            ["lscpu", "-p=CPU,CORE,SOCKET"], text=True
        ).splitlines():
            if line.startswith("#"):
                continue
            cpu, core, socket = map(int, line.split(","))
            topology[cpu] = (socket, core)
        if len({topology[c] for c in cpus}) != 48:
            p.error("Paper profile requires 48 physical cores / 96 logical CPUs")
    doctor.require_environment("performance", gpu_binary=a.gpu_binary, skip=a.skip_doctor)
    if a.out is None:
        a.out = ROOT / "results" / f"batch-{a.kind}-{time.strftime('%Y%m%d-%H%M%S')}"
    a.out = output_directory(a.out)
    a.out.mkdir(parents=True, exist_ok=False)
    env = os.environ | {
        "GOTOOLCHAIN": "go1.26.8",
        "GOAMD64": "v1",
        "CGO_ENABLED": "0",
        "GOMAXPROCS": str(len(cpus)),
        "GOGC": "100",
    }
    binary = a.out / "batch-prove"

    def command(argv, label):
        with (a.out / (label + ".log")).open("wb") as log:
            subprocess.run(
                list(map(str, argv)),
                cwd=ROOT,
                env=env,
                stdout=log,
                stderr=subprocess.STDOUT,
                check=True,
            )

    command(["go", "build", "-o", binary, "./cmd/batch-prove"], "build")
    maximum = max(a.sizes) if a.kind == "records" else a.records
    if not a.selection:
        command(
            [
                binary,
                "-mode",
                "ingest",
                "-out",
                a.out / "input",
                "-records",
                maximum,
                *(["-input", a.custom_input.resolve()] if a.custom_input else []),
            ],
            "ingest",
        )
        a.selection = a.out / "input/selection.json"
        a.all_input = a.out / "input/all-input"
    original = read(a.selection)
    if maximum > len(original["records"]):
        p.error("Selection too small")
    settings = {
        a.kind: a.sizes,
        "repeats": a.repeats,
        "logical_cpus": len(cpus),
        "modes": a.modes,
        "fixed_attributes": 1,
    }
    if a.kind == "fields":
        settings["records"] = a.records
    source_paths = [
        *ROOT.glob("go.*"),
        *ROOT.glob("circuits/*.go"),
        *ROOT.glob("cmd/batch-prove/*.go"),
        Path(__file__),
    ]
    source_pins = {
        str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in source_paths
    }
    write(
        a.out / "metadata.json",
        {
            "complete": False,
            "doctor_skipped": a.skip_doctor,
            "settings": settings,
            "cpus": cpus,
            "profile": a.profile,
            "source_hashes": source_pins,
            "input_sha256": hashlib.sha256(a.selection.read_bytes()).hexdigest(),
            "synthetic": not a.custom_input
            and a.selection == a.out / "input/selection.json",
        },
    )
    rows = []
    for x in a.sizes:
        n = x if a.kind == "records" else a.records
        k = 3 if a.kind == "records" else x
        folder = a.out / f"point-{x}"
        folder.mkdir()
        sel = original | {
            "records": original["records"][:n],
            "requested_fields": ORDER[:k],
        }
        selection = folder / "selection.json"
        write(selection, sel)
        prepared = folder / "prepared"
        setup = folder / "setup"
        command(
            [
                binary,
                "-mode",
                "prepare",
                "-selection",
                selection,
                "-all-input",
                a.all_input.resolve(),
                "-prepared",
                prepared,
            ],
            f"project-{x}",
        )
        command(
            [binary, "-mode", "setup", "-selection", selection, "-setup", setup],
            f"setup-{x}",
        )
        for repeat in range(1, a.repeats + 1):
            plan = folder / f"plan-{repeat}.json"
            command(
                [
                    binary,
                    "-mode",
                    "plan",
                    "-selection",
                    selection,
                    "-records",
                    n,
                    "-plan",
                    plan,
                ],
                f"plan-{x}-{repeat}",
            )
            modes = a.modes[repeat % len(a.modes) :] + a.modes[: repeat % len(a.modes)]
            for mode in modes:
                result = run_case(
                    binary,
                    a.gpu_binary,
                    selection,
                    setup,
                    prepared,
                    folder / f"r{repeat}-{mode}",
                    plan,
                    mode,
                    cpus,
                    a.workers,
                    a.gpu_workers,
                    a.device,
                    env,
                    a.timeout,
                    paper and a.kind == "records",
                )
                result["repeat"] = repeat
                rows.append(result)
                print(x, repeat, mode, result["generation_wall_seconds"], flush=True)
    write(a.out / "summary.json", summarize(a.kind, settings, rows))
    if source_pins != {
        str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in source_paths
    }:
        raise ValueError("Source changed during measurement")
    meta = read(a.out / "metadata.json")
    meta["complete"] = True
    write(a.out / "metadata.json", meta)


if __name__ == "__main__":
    main()
