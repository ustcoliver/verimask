"""Check public source language, local-path leakage and paper data integrity."""

import hashlib
import json
import os
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
SKIP = {
    ".git",
    ".tools",
    ".venv",
    "results",
    "output",
    "cache",
    "out",
    "broadcast",
    "__pycache__",
    ".pytest_cache",
}


def files(root):
    for folder, dirs, names in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in SKIP)
        for name in sorted(names):
            if name.endswith((".pyc", ".pyo")):
                continue
            yield Path(folder) / name


def main():
    errors = []
    count = 0
    for path in files(ROOT):
        count += 1
        if path.is_symlink():
            errors.append(
                str(path.relative_to(ROOT))
                + ": symlink is not a portable public source"
            )
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            errors.append(str(path.relative_to(ROOT)) + ": unexpected binary file")
            continue
        if re.search("[\u3400-\u9fff]", text):
            errors.append(str(path.relative_to(ROOT)) + ": non-English CJK text")
        if re.search(r"/(?:home|Users)/[A-Za-z0-9_.-]+/", text) or re.search(
            r"[A-Za-z]:[\\/]Users[\\/][^\\/\s]+[\\/]", text
        ):
            errors.append(str(path.relative_to(ROOT)) + ": machine-local home path")
        if re.search("BEGIN " + r"(?:RSA |OPENSSH |EC )?PRIVATE KEY", text):
            errors.append(str(path.relative_to(ROOT)) + ": private key material")
    paper = ROOT / "data/paper"
    manifest = json.loads((paper / "manifest.json").read_text())
    for name, expected in manifest["files"].items():
        raw = (paper / name).read_bytes()
        if (
            len(raw) != expected["bytes"]
            or hashlib.sha256(raw).hexdigest() != expected["sha256"]
        ):
            errors.append("Paper manifest differs: " + name)
    print(
        json.dumps({"complete": not errors, "files": count, "errors": errors}, indent=2)
    )
    return bool(errors)


if __name__ == "__main__":
    raise SystemExit(main())
