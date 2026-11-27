"""Reproduce all adopted figures and tables from archived data without experiments."""

import argparse
import json
from pathlib import Path
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "experiments"))

from output_paths import output_directory


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--out",
        type=Path,
        help="New output directory (default: results/paper-<timestamp>)",
    )
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    if args.out is None:
        args.out = root / "results" / f"paper-{time.strftime('%Y%m%d-%H%M%S')}"
    args.out = output_directory(args.out)
    args.out.mkdir(parents=True, exist_ok=False)
    metadata = {"complete": False, "mode": "archived-paper-data", "commands": []}
    target = args.out / "reproduction.json"
    target.write_text(json.dumps(metadata, indent=2) + "\n")
    for command, log_name in [
        ([sys.executable, str(root / "experiments" / "tables.py"), "--out", str(args.out / "tables")], "tables"),
        ([sys.executable, str(root / "experiments" / "plot.py"), "--out", str(args.out / "figures")], "figures"),
        (
            [
                sys.executable,
                str(root / "experiments" / "render_tables.py"),
                "--input",
                str(args.out / "tables"),
                "--out",
                str(args.out / "table-images"),
            ],
            "table-images",
        ),
    ]:
        p = subprocess.run(
            command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
        )
        (args.out / (log_name + ".log")).write_text(p.stdout)
        metadata["commands"].append({"argv": command, "exit_code": p.returncode})
        target.write_text(json.dumps(metadata, indent=2) + "\n")
        if p.returncode:
            raise RuntimeError(p.stdout)
    metadata["complete"] = True
    target.write_text(json.dumps(metadata, indent=2) + "\n")
    print(args.out)


if __name__ == "__main__":
    main()
