"""Resolve generated-output paths without allowing writes into adopted data."""

from pathlib import Path

PAPER = Path(__file__).resolve().parents[1] / "data/paper"


def output_directory(path):
    out = Path(path).resolve()
    if out.is_relative_to(PAPER.resolve()):
        raise ValueError(
            "Paper data is read-only; choose results/ or an external directory"
        )
    return out
