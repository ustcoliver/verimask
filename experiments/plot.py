"""Plot adopted paper data or validated new measurements through one interface."""

import argparse
import json
from pathlib import Path
import sys
import time

from plotting.data import Inputs, digest, proof_data, require, scaling_data

from output_paths import output_directory

GROUPS = ("ch", "ro", "records", "fields", "settlement")


def main(argv=None):
    repo = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--config", type=Path, default=Path(__file__).parent / "configs/paper.json"
    )
    parser.add_argument(
        "--out",
        type=Path,
        help="New output directory (default: results/figures-<timestamp>)",
    )
    parser.add_argument("--only", choices=GROUPS, nargs="+")
    parser.add_argument(
        "--formats",
        nargs="+",
        choices=("pdf", "png", "svg"),
        default=["pdf", "png", "svg"],
        help="Output figure formats (default: pdf png svg)",
    )
    parser.add_argument("--auto-axes", action="store_true")
    parser.add_argument("--check-only", action="store_true")
    for key, flag in [
        ("ch", "ch-summary"),
        ("ro", "ro-summary"),
        ("records", "records-summary"),
        ("fields", "fields-summary"),
        ("settlement", "settlement-data"),
    ]:
        parser.add_argument("--" + flag, dest=key + "_input", type=Path)
    args = parser.parse_args(argv)
    inputs = Inputs()
    config = inputs.json(args.config)
    require(config.get("version") == 1, "Unknown plotting config version")
    paths = {
        k: (args.config.resolve().parent / v).resolve()
        for k, v in config["inputs"].items()
    }
    for key in GROUPS:
        override = getattr(args, key + "_input")
        if override is not None:
            paths[key] = override.resolve()
    selected = args.only or list(paths)
    require(
        selected and len(selected) == len(set(selected)), "Empty or duplicate selection"
    )
    require(
        all(k in GROUPS and k in paths for k in selected),
        "Missing or unknown figure group",
    )
    models = []
    for key in selected:
        value = inputs.json(paths[key])
        if key in ("ch", "ro"):
            models.append(proof_data(value, key))
        elif key in ("records", "fields"):
            models.append(scaling_data(value, key))
        else:
            from plotting.normal import model

            models.append(model(value))
    if args.check_only:
        print(
            json.dumps(
                {"figures": [m["figure"] for m in models], "inputs": inputs.files},
                indent=2,
            )
        )
        return
    if args.out is None:
        args.out = repo / "results" / f"figures-{time.strftime('%Y%m%d-%H%M%S')}"
    out = output_directory(args.out)
    require(not out.exists(), "Output exists; choose a new directory")
    out.mkdir(parents=True)
    metadata = {
        "complete": False,
        "input_sha256": inputs.files,
        "figures": [],
        "source_sha256": {},
    }
    sources = [
        Path(__file__),
        *sorted((Path(__file__).parent / "plotting").glob("*.py")),
    ]
    metadata["source_sha256"] = {p.name: digest(p) for p in sources}
    (out / "plot-metadata.json").write_text(json.dumps(metadata, indent=2) + "\n")
    from plotting.render import save
    from plotting.normal import save as normal_save
    import matplotlib, numpy

    metadata["versions"] = {
        "matplotlib": matplotlib.__version__,
        "numpy": numpy.__version__,
    }
    for value in models:
        folder = out / value["figure"]
        folder.mkdir()
        limits = (
            {} if args.auto_axes else config.get("axes", {}).get(value["figure"], {})
        )
        actual = (normal_save if value["kind"] == "settlement" else save)(
            value, folder, limits, formats=args.formats
        )
        (folder / "figure-data.json").write_text(json.dumps(value, indent=2) + "\n")
        metadata["figures"].append({"name": value["figure"], "axes": actual})
    require(
        all(digest(Path(p)) == sha for p, sha in inputs.files.items()),
        "Plotting input changed",
    )
    metadata["outputs"] = {
        p.relative_to(out).as_posix(): digest(p)
        for p in out.rglob("*")
        if p.is_file() and p.name != "plot-metadata.json"
    }
    metadata["complete"] = True
    (out / "plot-metadata.json").write_text(json.dumps(metadata, indent=2) + "\n")
    print(out)


if __name__ == "__main__":
    main()
