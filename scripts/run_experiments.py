"""Run one complete Gas or performance suite and index its collected results."""

import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from doctor import inspect_environment

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "experiments"))

from output_paths import output_directory

ROOT = Path(__file__).resolve().parents[1]


def write(path, value):
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def source_hashes():
    ignored = {
        ".git",
        ".tools",
        ".venv",
        "results",
        "output",
        "out",
        "cache",
        "__pycache__",
    }
    paths = []
    for folder, dirs, names in os.walk(ROOT):
        dirs[:] = sorted(d for d in dirs if d not in ignored)
        paths.extend(
            Path(folder) / name
            for name in sorted(names)
            if not name.endswith((".pyc", ".pyo"))
        )
    return {
        p.relative_to(ROOT).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in paths
    }


def configuration(path):
    value = json.loads(path.read_text(encoding="utf-8"))
    if value.get("version") != 1:
        raise ValueError("Unsupported suite configuration version")
    gas, perf = value["gas"], value["performance"]
    if (
        not gas["algorithms"]
        or len(set(gas["algorithms"])) != len(gas["algorithms"])
        or not set(gas["algorithms"]) <= {"sha256", "keccak256"}
    ):
        raise ValueError("Invalid payment algorithms")
    for numbers, low, high in [
        (gas["normal_rounds"], 1, 1024),
        (perf["record_sizes"], 1, 1024),
        (perf["field_counts"], 3, 22),
    ]:
        if (
            not numbers
            or numbers != sorted(set(numbers))
            or any(type(n) is not int or not low <= n <= high for n in numbers)
        ):
            raise ValueError("Invalid experiment size grid")
    if any(type(v) is not int or v < 2 for v in [gas["repeats"], perf["repeats"]]):
        raise ValueError("At least two repeats are required for sample statistics")
    if type(perf["field_records"]) is not int or not 1 <= perf["field_records"] <= 1024:
        raise ValueError("Invalid fixed record count")
    return value


def input_hashes(args):
    paths = [args.config]
    paths += [p for p in (args.selection, args.custom_input) if p]
    if args.all_input:
        paths += sorted(p for p in args.all_input.iterdir() if p.is_file())
    return {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}


def plan(args, config):
    commands = []
    reports = {}
    plots = {}

    def add(label, script, flags, report=None):
        commands.append(
            {
                "label": label,
                "argv": [sys.executable, str(ROOT / script), *map(str, flags)],
            }
        )
        if report:
            reports[label] = report

    if args.suite == "gas":
        spec = config["gas"]
        algorithm = "both" if len(spec["algorithms"]) == 2 else spec["algorithms"][0]
        add(
            "protocol",
            "scripts/run_protocol.py",
            ["--algorithm", algorithm, "--out", args.out / "protocol"],
            "protocol/report.json",
        )
        add(
            "verification",
            "scripts/measure_verification.py",
            ["--out", args.out / "verification"],
            "verification/results.json",
        )
        for algorithm in spec["algorithms"]:
            add(
                "normal-" + algorithm,
                "scripts/measure_chain.py",
                [
                    "--accepted",
                    args.out / "protocol",
                    "--algorithm",
                    algorithm,
                    "--rounds",
                    *spec["normal_rounds"],
                    "--repeats",
                    spec["repeats"],
                    "--out",
                    args.out / ("normal-" + algorithm),
                ],
                "normal-" + algorithm + "/results.json",
            )
        if args.include_baselines:
            if "keccak256" not in spec["algorithms"]:
                raise ValueError(
                    "Baseline payload generation requires the Keccak protocol fixture"
                )
            add(
                "baseline-sources",
                "scripts/fetch_baselines.py",
                ["--out", args.out / "author-baselines"],
                "author-baselines/sources.json",
            )
            add(
                "baselines",
                "scripts/baselines.py",
                [
                    "--phase",
                    "preflight",
                    "--rounds",
                    "1,3",
                    "--repeats",
                    spec["repeats"],
                    "--fairswap",
                    args.out / "author-baselines/FairSwap",
                    "--optiswap",
                    args.out / "author-baselines/OptiSwap",
                    "--solc",
                    args.legacy_solc,
                    "--payload-fixture",
                    args.out / "protocol/keccak256/run/fixture.json",
                    "--out",
                    args.out / "baselines",
                ],
                "baselines/summary.json",
            )
        plots["settlement"] = "settlement-plot-data.json"
        if args.include_zkmarket:
            flags = [
                "--out",
                args.out / "zkmarket",
                "--counts",
                *spec["normal_rounds"],
                "--repeats",
                spec["repeats"],
                "--rust-toolchain",
                args.zkmarket_rust_toolchain,
                "--solc",
                args.zkmarket_solc,
            ]
            if args.zkmarket_author_source:
                flags += ["--author-source", args.zkmarket_author_source]
            if args.zkmarket_mimc_source:
                flags += ["--mimc-source", args.zkmarket_mimc_source]
            add("zkmarket", "scripts/zkmarket.py", flags, "zkmarket/summary.json")
    else:
        spec = config["performance"]
        proof_flags = [
            "--profile",
            "smoke",
            "--threads",
            len(args.cpus),
            "--out",
            args.out / "proofs",
        ]
        if args.skip_doctor:
            proof_flags.append("--skip-doctor")
        add(
            "proofs",
            "experiments/benchmark.py",
            proof_flags,
            "proofs/metadata.json",
        )
        commands[-1]["argv"] = [
            "taskset",
            "-c",
            ",".join(map(str, args.cpus)),
            *commands[-1]["argv"],
        ]
        base = [
            "--cpus",
            ",".join(map(str, args.cpus)),
            "--workers",
            args.workers,
            "--repeats",
            spec["repeats"],
        ]
        if args.skip_doctor:
            base.append("--skip-doctor")
        if args.gpu_binary:
            base += [
                "--gpu-binary",
                args.gpu_binary,
                "--gpu-workers",
                args.gpu_workers,
                "--device",
                args.device,
            ]
        if args.selection:
            base += ["--selection", args.selection, "--all-input", args.all_input]
        elif args.custom_input:
            base += ["--custom-input", args.custom_input]
        for kind in ("records", "fields"):
            modes = (
                ["serial", "parallel", "gpu"]
                if args.gpu_binary
                else ["serial", "parallel"]
            )
            if kind == "fields" and args.gpu_binary:
                modes = ["parallel", "gpu"]
            sizes = spec["record_sizes"] if kind == "records" else spec["field_counts"]
            add(
                kind,
                "experiments/batch.py",
                [
                    "--kind",
                    kind,
                    "--sizes",
                    *sizes,
                    "--records",
                    spec["field_records"],
                    "--modes",
                    *modes,
                    *base,
                    "--out",
                    args.out / kind,
                ],
                kind + "/metadata.json",
            )
        plots = {
            "ch": "proofs/ch/summary.json",
            "ro": "proofs/ro/summary.json",
            "records": "records/summary.json",
            "fields": "fields/summary.json",
        }
    if args.plots:
        add(
            "figures",
            "experiments/plot.py",
            [
                "--config",
                args.out / "plot-inputs.json",
                "--auto-axes",
                "--out",
                args.out / "figures",
            ],
            "figures/plot-metadata.json",
        )
    return commands, reports, plots


def collect(args, config):
    """Write one readable measurement index; retain full component reports."""
    rows = []

    def row(measure, variant, case, repeat, samples, value, unit, source, sd=""):
        rows.append(
            dict(
                measure=measure,
                variant=variant,
                case=case,
                repeat=repeat,
                samples=samples,
                value=value,
                unit=unit,
                sample_sd=sd,
                source=source,
            )
        )

    if args.suite == "gas":
        plot_data = []
        for algorithm in config["gas"]["algorithms"]:
            source = "normal-" + algorithm + "/results.json"
            values = json.loads((args.out / source).read_text())["rows"]
            for value in values:
                row(
                    "normal-session",
                    algorithm,
                    value["N"],
                    value["repeat"],
                    1,
                    value["total_gas"],
                    "Gas",
                    source,
                )
            title = "Our scheme / " + (
                "SHA-256" if algorithm == "sha256" else "Keccak-256"
            )
            for n in config["gas"]["normal_rounds"]:
                plot_data.append(
                    dict(
                        scheme=title,
                        N=n,
                        kind="measured",
                        gas_values=[r["total_gas"] for r in values if r["N"] == n],
                    )
                )
        source = "verification/results.json"
        for value in json.loads((args.out / source).read_text())["rows"]:
            row(
                "verification",
                value["backend"],
                value["circuit"],
                value["repeat"],
                1,
                value["total"],
                "Gas",
                source,
            )
        if args.include_baselines:
            source = "baselines/summary.json"
            values = json.loads((args.out / source).read_text())["results"]
            for value in values:
                row(
                    "normal-session",
                    value["scheme"],
                    value["N"],
                    value["repeat"],
                    1,
                    value["total_gas"],
                    "Gas",
                    source,
                )
            for scheme in ("FairSwap", "OptiSwap"):
                for n in sorted({r["N"] for r in values if r["scheme"] == scheme}):
                    plot_data.append(
                        dict(
                            scheme=scheme,
                            N=n,
                            kind="measured",
                            gas_values=[
                                r["total_gas"]
                                for r in values
                                if r["scheme"] == scheme and r["N"] == n
                            ],
                        )
                    )
        if args.include_zkmarket:
            source = "zkmarket/summary.json"
            value = json.loads((args.out / source).read_text())
            if not value.get("complete"):
                raise ValueError("Incomplete zkMarket experiment")
            for sample in value["results"]:
                row(
                    "normal-session",
                    "zkMarket",
                    sample["count"],
                    sample["repeat"],
                    1,
                    sample["total"],
                    "Gas",
                    source,
                )
            plot_data.extend(
                json.loads((args.out / "zkmarket/plot-data.json").read_text())
            )
        write(args.out / "settlement-plot-data.json", plot_data)
    else:
        for kind in ("ch", "ro"):
            source = "proofs/" + kind + "/summary.json"
            for value in json.loads((args.out / source).read_text())["rows"]:
                row(
                    "single-proof",
                    value["id"].split("_", 1)[0],
                    value["id"],
                    "",
                    value["prove"]["n"],
                    value["prove"]["mean_ms"],
                    "ms",
                    source,
                    value["prove"]["stdev_ms"],
                )
        for kind in ("records", "fields"):
            source = kind + "/summary.json"
            for value in json.loads((args.out / source).read_text())["measurements"]:
                row(
                    "batch-" + kind,
                    value["mode"],
                    value[kind],
                    value["repeat"],
                    1,
                    value["generation_wall_seconds"],
                    "s",
                    source,
                )
    with (args.out / "measurements.csv").open(
        "w", encoding="utf-8", newline=""
    ) as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    return len(rows)


def main():
    if sys.platform != "linux":
        raise SystemExit("This runner supports Linux only.")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("suite", choices=["gas", "performance"])
    parser.add_argument(
        "--out",
        type=Path,
        help="New output directory under results/ or outside the repo (default: results/<suite>-<timestamp>)",
    )
    parser.add_argument(
        "--config", type=Path, default=ROOT / "experiments/configs/check.json"
    )
    parser.add_argument("--cpus", help="Ordered, comma-separated logical CPU IDs")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--gpu-workers", type=int, default=2)
    parser.add_argument("--gpu-binary", type=Path)
    parser.add_argument("--device", type=int, default=0)
    parser.add_argument("--selection", type=Path)
    parser.add_argument("--all-input", type=Path)
    parser.add_argument("--custom-input", type=Path)
    parser.add_argument("--include-baselines", action="store_true")
    parser.add_argument("--include-zkmarket", action="store_true")
    parser.add_argument("--zkmarket-rust-toolchain", default="1.95.0")
    parser.add_argument("--zkmarket-solc", default="0.8.2")
    parser.add_argument("--zkmarket-author-source", type=Path)
    parser.add_argument("--zkmarket-mimc-source", type=Path)
    parser.add_argument(
        "--legacy-solc", type=Path, default=ROOT / ".tools/bin/solc-0.4.26"
    )
    parser.add_argument(
        "--plots",
        action="store_true",
        help="Render figures here; otherwise save a portable plot configuration",
    )
    parser.add_argument(
        "--skip-doctor",
        action="store_true",
        help="Bypass environment preflight failures (recorded in run.json)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print commands without creating files or executing tools",
    )
    args = parser.parse_args()
    if args.include_zkmarket and args.suite != "gas":
        parser.error("--include-zkmarket requires the Gas suite")
    if args.out is None:
        args.out = ROOT / "results" / f"{args.suite}-{time.strftime('%Y%m%d-%H%M%S')}"
    args.out = output_directory(args.out)
    for name in (
        "gpu_binary",
        "selection",
        "all_input",
        "custom_input",
        "legacy_solc",
        "config",
        "zkmarket_author_source",
        "zkmarket_mimc_source",
    ):
        path = getattr(args, name)
        if path is not None:
            setattr(args, name, path.resolve())
    if args.out.is_relative_to(ROOT) and not args.out.is_relative_to(ROOT / "results"):
        parser.error("Use results/ or a new directory outside the repository")
    if (
        bool(args.selection) != bool(args.all_input)
        or args.selection
        and args.custom_input
    ):
        parser.error("Use --selection with --all-input, or --custom-input")
    if min(args.workers, args.gpu_workers) < 1:
        parser.error("Worker counts must be positive")
    available = sorted(os.sched_getaffinity(0))
    args.cpus = (
        list(map(int, args.cpus.split(",")))
        if args.cpus
        else available[: 8 if args.gpu_binary else 4]
    )
    if (
        not args.cpus
        or len(set(args.cpus)) != len(args.cpus)
        or not set(args.cpus) <= set(available)
    ):
        parser.error("CPU IDs must be distinct and available")
    if args.gpu_binary and (args.device < 0 or 2 * args.gpu_workers >= len(args.cpus)):
        parser.error(
            "GPU workers need two host threads each plus CH capacity; the device ID must be nonnegative"
        )
    config = configuration(args.config)
    if args.include_zkmarket and max(config["gas"]["normal_rounds"]) > 100:
        parser.error("The zkMarket comparison supports at most 100 purchases")
    commands, reports, plots = plan(args, config)
    if args.dry_run:
        print(
            json.dumps(
                {"suite": args.suite, "commands": commands, "reports": reports},
                indent=2,
            )
        )
        return
    if args.all_input and not args.all_input.is_dir():
        parser.error("Prepared input directory does not exist")
    inputs = input_hashes(args)
    args.out.mkdir(parents=True, exist_ok=False)
    (args.out / "logs").mkdir()
    env = os.environ | {"GOTOOLCHAIN": "go1.26.8", "GOAMD64": "v1", "CGO_ENABLED": "0"}
    if args.gpu_binary:
        lib = args.gpu_binary.parent / "install/lib"
        env["LD_LIBRARY_PATH"] = str(lib) + ":" + env.get("LD_LIBRARY_PATH", "")
        env["ICICLE_BACKEND_INSTALL_DIR"] = str(lib / "backend")
        env.setdefault("ICICLE_MSM_MAX_WINDOW", "12")
    state = {
        "complete": False,
        "suite": args.suite,
        "doctor_skipped": args.skip_doctor,
        "scope": "New execution-check measurements; archived paper results are unchanged",
        "config": config[args.suite],
        "commands": [],
        "reports": reports,
        "source_sha256": source_hashes(),
        "input_sha256": inputs,
        "resources": {
            "cpus": args.cpus,
            "workers": args.workers,
            "gpu_workers": args.gpu_workers if args.gpu_binary else 0,
            "gpu_device": args.device if args.gpu_binary else None,
            "cuda_visible_devices": env.get("CUDA_VISIBLE_DEVICES"),
        },
        "started_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    target = args.out / "run.json"
    write(target, state)
    write(args.out / "plot-inputs.json", {"version": 1, "inputs": plots})
    try:
        environment = inspect_environment(
            args.suite,
            args.gpu_binary,
            env=env,
            plots=args.plots,
            legacy_solc=args.legacy_solc if args.include_baselines else None,
        )
        if args.include_zkmarket:
            for name, command in [
                (
                    "zkmarket_rustc",
                    ["rustc", "+" + args.zkmarket_rust_toolchain, "--version"],
                ),
                (
                    "zkmarket_cargo",
                    ["cargo", "+" + args.zkmarket_rust_toolchain, "--version"],
                ),
            ]:
                try:
                    actual = subprocess.check_output(
                        command, text=True, stderr=subprocess.STDOUT, timeout=30
                    ).strip()
                    ok = bool(actual)
                except (OSError, subprocess.SubprocessError) as error:
                    actual, ok = str(error), False
                environment["checks"][name] = dict(ok=ok, actual=actual)
                environment["complete"] &= ok
        write(args.out / "environment.json", environment)
        if not environment["complete"] and not args.skip_doctor:
            raise RuntimeError(
                "Environment checks failed; see environment.json (or pass --skip-doctor)"
            )
        if args.gpu_binary:
            state["gpu_binary_sha256"] = hashlib.sha256(
                args.gpu_binary.read_bytes()
            ).hexdigest()
        for item in commands:
            if item["label"] == "figures":
                state["collected_rows"] = collect(args, config)
            print(item["label"], flush=True)
            start = time.monotonic()
            with (args.out / "logs" / (item["label"] + ".log")).open("wb") as log:
                process = subprocess.run(
                    item["argv"],
                    cwd=ROOT,
                    env=env,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                )
            state["commands"].append(
                {
                    **item,
                    "returncode": process.returncode,
                    "elapsed_seconds": time.monotonic() - start,
                }
            )
            write(target, state)
            if process.returncode:
                raise RuntimeError("Command failed: " + item["label"])
            if item["label"] in reports:
                result = json.loads((args.out / reports[item["label"]]).read_text())
                if result.get("complete") is not True:
                    raise RuntimeError("Incomplete report: " + item["label"])
        if not args.plots:
            state["collected_rows"] = collect(args, config)
        if state["source_sha256"] != source_hashes():
            raise RuntimeError("Source changed during the suite")
        if inputs != input_hashes(args):
            raise RuntimeError("Input changed during the suite")
        state["complete"] = True
        state["completed_utc"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    except Exception as error:
        state["error"] = str(error)
        raise
    finally:
        write(target, state)
    print(args.out)


if __name__ == "__main__":
    main()
