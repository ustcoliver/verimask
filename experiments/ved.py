"""Build fresh full VED monthly IMTs and export selected all-field inputs."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
from batch import ORDER, read, write

from output_paths import output_directory

ROOT = Path(__file__).resolve().parents[1]


def main():
    if os.name != "posix" or not hasattr(os, "sched_getaffinity"):
        raise SystemExit("Linux is required")
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--dataset",
        type=Path,
        required=True,
        help="Completed prepare_ved.py fetch output",
    )
    p.add_argument("--out", type=Path, required=True)
    p.add_argument(
        "--jobs",
        type=int,
        default=1,
        help="Concurrent dataset builds; choose from measured RAM capacity",
    )
    p.add_argument("--threads", type=int, default=4, help="Threads per dataset build")
    p.add_argument("--records", type=int, default=1024)
    a = p.parse_args()
    if min(a.jobs, a.threads, a.records) < 1:
        p.error("Counts must be positive")
    a.out = output_directory(a.out)
    a.out.mkdir(parents=True, exist_ok=False)
    env = os.environ | {
        "GOTOOLCHAIN": "go1.26.8",
        "GOAMD64": "v1",
        "CGO_ENABLED": "0",
        "GOGC": "100",
        "GOMAXPROCS": str(a.threads),
    }
    binary = a.out / "ved"
    batch = a.out / "batch-prove"
    control = ROOT / "experiments/configs/ved-control.json"

    def run(argv, label):
        with (a.out / (label + ".log")).open("wb") as log:
            subprocess.run(
                list(map(str, argv)),
                cwd=ROOT,
                env=env,
                stdout=log,
                stderr=subprocess.STDOUT,
                check=True,
            )

    run(["go", "build", "-o", binary, "./cmd/ved"], "build")
    run(["go", "build", "-o", batch, "./cmd/batch-prove"], "build-batch")
    write(
        a.out / "metadata.json",
        {
            "complete": False,
            "jobs": a.jobs,
            "threads_per_job": a.threads,
            "records": a.records,
        },
    )
    run(
        [
            binary,
            "-phase",
            "import",
            "-control",
            control,
            "-source",
            a.dataset.resolve(),
            "-out",
            a.out / "input",
        ],
        "import",
    )
    index = read(a.out / "input/index.json")

    def build(part):
        folder = a.out / "datasets" / f"{part['id']:012d}"
        folder.mkdir(parents=True)
        run(
            [
                binary,
                "-phase",
                "build",
                "-control",
                control,
                "-input",
                a.out / "input",
                "-out",
                folder,
                "-id",
                part["id"],
            ],
            f"dataset-{part['id']}",
        )

    with ThreadPoolExecutor(max_workers=a.jobs) as pool:
        list(pool.map(build, index["partitions"]))
    run(
        [
            binary,
            "-phase",
            "finalize",
            "-control",
            control,
            "-input",
            a.out / "input",
            "-built",
            a.out,
            "-out",
            a.out / "months",
        ],
        "finalize",
    )
    from select_ved_request import select

    selection = select(a.out, a.out / "base-selection.json", a.records)
    # Export needs bounds before it reads the source. Source-specific field
    # domains are full signed int64 values; observed bounds replace them below.
    selection.update(
        requested_fields=ORDER,
        field_bounds={
            str(j): [-9223372036854775807, 9223372036854775807] for j in range(22)
        },
    )
    initial = a.out / "export-selection.json"
    write(initial, selection)
    run(
        [
            batch,
            "-mode",
            "export",
            "-selection",
            initial,
            "-raw-root",
            a.out,
            "-out",
            a.out / "all-input",
            "-records",
            a.records,
        ],
        "export",
    )
    selection["field_bounds"] = read(a.out / "all-input/export.json")["field_bounds"]
    write(a.out / "selection.json", selection)
    meta = read(a.out / "metadata.json")
    meta["complete"] = True
    write(a.out / "metadata.json", meta)
    print(a.out)


if __name__ == "__main__":
    main()
