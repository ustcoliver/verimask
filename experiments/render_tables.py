"""Render paper or reviewer CSV tables into readable PNG and PDF images."""

import argparse
import csv
import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))

from output_paths import output_directory
from plotting.table_image import (
    render_csv_table,
    render_operations_table,
    render_ved_100k_table,
    render_verification_table,
)


def _read_csv(path):
    with Path(path).open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def render_directory(input_dir, out_dir, *, formats=("png", "pdf")):
    input_dir = Path(input_dir).resolve()
    generated = []

    for name in ("proof-verification.csv", "table-III-verification.csv"):
        p = input_dir / name
        if p.is_file():
            files = render_verification_table(
                _read_csv(p), out_dir / "table-III-verification", formats=formats
            )
            generated.extend(f.name for f in files)
            break

    for name in ("onchain-operations.csv", "table-IV-operations.csv"):
        p = input_dir / name
        if p.is_file():
            files = render_operations_table(
                _read_csv(p), out_dir / "table-IV-operations", formats=formats
            )
            generated.extend(f.name for f in files)
            break

    ved_csv = input_dir / "ved-100k-measurements.csv"
    if ved_csv.is_file():
        summary_path = input_dir / "ved-100k-summary.json"
        summary = json.loads(summary_path.read_text(encoding="utf-8")) if summary_path.is_file() else None
        files = render_ved_100k_table(
            _read_csv(ved_csv), summary, out_dir / "ved-100k-summary", formats=formats
        )
        generated.extend(f.name for f in files)

    for generic_name in ("proof-key-preparation.csv", "figure9-own-samples.csv", "measurements.csv"):
        p = input_dir / generic_name
        if p.is_file():
            files = render_csv_table(p, out_dir / p.stem, formats=formats)
            generated.extend(f.name for f in files)

    if not generated:
        raise ValueError(f"No recognized table CSV files found in {input_dir}")
    return generated


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--out",
        type=Path,
        help="New output directory (default: results/table-images-<timestamp>)",
    )
    parser.add_argument("--input", type=Path, help="Directory containing table CSVs")
    parser.add_argument("--csv", type=Path, help="Single CSV file to render")
    parser.add_argument("--title", help="Optional title when using --csv")
    parser.add_argument("--subtitle", help="Optional subtitle when using --csv")
    parser.add_argument(
        "--formats",
        nargs="+",
        choices=("png", "pdf"),
        default=["png", "pdf"],
        help="Output table image formats (default: png pdf)",
    )
    args = parser.parse_args(argv)
    if bool(args.input) == bool(args.csv):
        parser.error("Specify exactly one of --input or --csv")

    if args.out is None:
        args.out = (
            Path(__file__).resolve().parents[1]
            / "results"
            / f"table-images-{time.strftime('%Y%m%d-%H%M%S')}"
        )
    out = output_directory(args.out)
    out.mkdir(parents=True, exist_ok=False)

    if args.input:
        generated = render_directory(args.input, out, formats=args.formats)
    else:
        csv_path = args.csv.resolve()
        files = render_csv_table(
            csv_path,
            out / csv_path.stem,
            title=args.title,
            subtitle=args.subtitle,
            formats=args.formats,
        )
        generated = [f.name for f in files]

    (out / "table-images.json").write_text(
        json.dumps({"complete": True, "files": generated}, indent=2) + "\n",
        encoding="utf-8",
    )
    print(out)


if __name__ == "__main__":
    main()
