"""Fetch immutable author baseline templates into a separate local directory."""

import argparse
import hashlib
import json
from pathlib import Path
import urllib.request


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    out = a.out.resolve()
    root = Path(__file__).resolve().parents[1]
    if out.is_relative_to(root) and not out.is_relative_to(root / "results"):
        p.error(
            "Use results/ or a directory outside the repository for third-party templates"
        )
    out.mkdir(parents=True, exist_ok=False)
    specs = [
        (
            "FairSwap",
            "lEthDev/FairSwap",
            "07f5664de64e232a0e1a8c0a84eefc223b45ae8b",
            "FairFileSale.sol",
            "9ce33ed24c4b24ae3cde9e01422de10d1c57e3d9d2e33df99956176eb6370d19",
        ),
        (
            "OptiSwap",
            "CryBtoS/OptiSwap",
            "070ed2cd0aa34391d7e2e3f0b5b2e7cf0bf4431a",
            "fileSaleOptimistic.sol",
            "771c74f87b8f5423efbf036278b8b4af547aee4baa719bffb3863515b7108227",
        ),
        (
            "OptiSwap",
            "CryBtoS/OptiSwap",
            "070ed2cd0aa34391d7e2e3f0b5b2e7cf0bf4431a",
            "fileSalePessimistic.sol",
            "0c3414ea0b1cda5aff03d817a677a7e4b9fb8284b62ef78a647beba32e03e90e",
        ),
    ]
    rows = []
    for scheme, repo, commit, name, digest in specs:
        url = f"https://raw.githubusercontent.com/{repo}/{commit}/{name}"
        with urllib.request.urlopen(url, timeout=60) as response:
            raw = response.read()
        # Normalize only line endings for comparison with cross-platform checkouts.
        actual = hashlib.sha256(raw.replace(b"\r\n", b"\n")).hexdigest()
        if digest and actual != digest:
            raise ValueError("Source fingerprint differs: " + name)
        dest = out / scheme / name
        dest.parent.mkdir(exist_ok=True)
        dest.write_bytes(raw)
        rows.append(
            {
                "scheme": scheme,
                "file": name,
                "url": url,
                "lf_sha256": actual,
                "sha256": hashlib.sha256(raw).hexdigest(),
                "bytes": len(raw),
            }
        )
    (out / "sources.json").write_text(
        json.dumps(
            {
                "complete": True,
                "license": "Obtain redistribution permission separately; source is not vendored by VeriMask",
                "files": rows,
            },
            indent=2,
        )
        + "\n"
    )
    print(out)


if __name__ == "__main__":
    main()
