"""Copy a bounded public source snapshot and record exact file checksums."""

import argparse
import hashlib
import json
from pathlib import Path
import shutil
from audit_repository import ROOT, files


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    out = a.out.resolve()
    if out == ROOT or out.is_relative_to(ROOT):
        p.error("Export must be outside this source repository")
    out.mkdir(parents=True, exist_ok=False)
    manifest = {}
    for path in files(ROOT):
        if path.is_symlink():
            raise ValueError("Refusing symlink: " + str(path))
        name = path.relative_to(ROOT)
        target = out / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)
        raw = target.read_bytes()
        manifest[name.as_posix()] = {
            "bytes": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest(),
        }
    (out / "source-manifest.json").write_text(
        json.dumps({"version": 1, "files": manifest}, indent=2) + "\n"
    )
    print(out)


if __name__ == "__main__":
    main()
