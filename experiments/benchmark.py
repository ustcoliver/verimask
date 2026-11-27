"""Measure cached CH/RO proving, then summarize every verified sample."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import statistics
import subprocess
import sys
import time

from output_paths import output_directory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import doctor


def sources():
    paths = [
        *ROOT.glob("go.*"),
        *ROOT.glob("circuits/*.go"),
        *ROOT.glob("cmd/benchmark/*.go"),
        Path(__file__),
    ]
    return {
        p.relative_to(ROOT).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(paths)
    }


def stats(values):
    return {
        "n": len(values),
        "mean_ms": statistics.mean(values),
        "median_ms": statistics.median(values),
        "stdev_ms": statistics.stdev(values) if len(values) > 1 else 0,
        "min_ms": min(values),
        "max_ms": max(values),
    }


def main():
    if os.name != "posix" or not hasattr(os, "sched_getaffinity"):
        raise SystemExit("Linux is required")
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", type=Path, help="New output directory (default: results/benchmark-<timestamp>)")
    p.add_argument("--kind", choices=["ch", "ro", "both"], default="both")
    p.add_argument("--profile", choices=["smoke", "paper"], default="smoke")
    p.add_argument("--threads", type=int, default=min(12, len(os.sched_getaffinity(0))))
    p.add_argument("--skip-doctor", action="store_true", help="Bypass environment preflight check")
    a = p.parse_args()
    if platform.system() != "Linux":
        p.error("Linux is required")
    if a.threads < 1:
        p.error("threads must be positive")
    doctor.require_environment("performance", skip=a.skip_doctor)
    if a.out is None:
        a.out = ROOT / "results" / f"benchmark-{time.strftime('%Y%m%d-%H%M%S')}"
    a.out = output_directory(a.out)
    a.out.mkdir(parents=True, exist_ok=False)
    before = sources()
    sid = hashlib.sha256(json.dumps(before, sort_keys=True).encode()).hexdigest()
    env = dict(
        os.environ,
        GOTOOLCHAIN="go1.26.8",
        GOAMD64="v1",
        CGO_ENABLED="0",
        GOGC="100",
        GOMAXPROCS=str(a.threads),
    )
    meta = {
        "complete": False,
        "doctor_skipped": a.skip_doctor,
        "profile": a.profile,
        "threads": a.threads,
        "source_id": sid,
        "sources": before,
        "python": sys.version,
        "platform": platform.platform(),
        "commands": [],
    }

    def run(command, label):
        with (a.out / (label + ".log")).open("wb") as log:
            r = subprocess.run(
                list(map(str, command)),
                cwd=ROOT,
                env=env,
                stdout=log,
                stderr=subprocess.STDOUT,
            )
        meta["commands"].append(
            {"argv": list(map(str, command)), "returncode": r.returncode}
        )
        (a.out / "metadata.json").write_text(json.dumps(meta, indent=2) + "\n")
        if r.returncode:
            raise RuntimeError("See " + str(a.out / (label + ".log")))

    binary = a.out / "benchmark"
    run(["go", "build", "-o", binary, "./cmd/benchmark"], "build")
    for kind in ["ch", "ro"] if a.kind == "both" else [a.kind]:
        out = a.out / kind
        out.mkdir()
        common = [
            binary,
            "-cache",
            out / "setup",
            "-source-id",
            sid,
            "-only-" + kind,
            "-ro-depths",
            "10,12,14,16,18,20" if a.profile == "paper" else "10",
        ]
        run([*common, "-mode", "prepare"], kind + "-setup")
        run(
            [
                *common,
                "-mode",
                "run",
                "-output",
                out / "measurement",
                "-blocks",
                "3" if a.profile == "paper" else "1",
                "-rounds",
                "20" if a.profile == "paper" else "2",
                "-warmup",
                "3" if a.profile == "paper" else "1",
            ],
            kind + "-measure",
        )
        raw = json.loads((out / "measurement/result.json").read_text())
        if not raw["complete"] or raw["compile_calls"] or raw["setup_calls"]:
            raise ValueError("Incomplete cached measurement")
        rows = []
        for m in raw["circuits"]:
            samples = [s for s in raw["samples"] if s["id"] == m["id"]]
            rows.append(
                {
                    "id": m["id"],
                    "constraints": m["constraints"],
                    "compile_ms": m["compile_ns"] / 1e6,
                    "setup_ms": m["setup_ns"] / 1e6,
                    "pk_bytes": m["files"]["pk.bin"]["bytes"],
                    "vk_bytes": m["files"]["vk.bin"]["bytes"],
                    "ccs_bytes": m["files"]["ccs.bin"]["bytes"],
                    **{
                        k: stats([s[k + "_ns"] / 1e6 for s in samples])
                        for k in ["prove", "verify"]
                    },
                }
            )
        (out / "summary.json").write_text(
            json.dumps(
                {
                    "complete": True,
                    "compile_calls_in_measurement": 0,
                    "setup_calls_in_measurement": 0,
                    "rows": rows,
                    "source_id": sid,
                    "profile": a.profile,
                },
                indent=2,
            )
            + "\n"
        )
    if before != sources():
        raise ValueError("Source changed during measurement")
    meta["complete"] = True
    (a.out / "metadata.json").write_text(json.dumps(meta, indent=2) + "\n")
    print(a.out)


if __name__ == "__main__":
    main()
