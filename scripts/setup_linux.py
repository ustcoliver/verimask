"""Install isolated pinned Python and Solidity/Foundry tools without sudo."""

import argparse
import hashlib
import json
from pathlib import Path
import platform
import subprocess
import sys
import tarfile
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "experiments"))

from output_paths import output_directory


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--prefix", type=Path, default=Path(".tools"))
    p.add_argument("--legacy-solc", action="store_true")
    p.add_argument(
        "--eravm", action="store_true", help="Install paired native EraVM compilers"
    )
    p.add_argument("--skip-python", action="store_true")
    a = p.parse_args()
    if platform.system() != "Linux" or platform.machine() != "x86_64":
        p.error("Linux x86_64 is required")
    root = Path(__file__).resolve().parents[1]
    prefix = output_directory(a.prefix)
    prefix.mkdir(parents=True, exist_ok=True)
    (prefix / "bin").mkdir(exist_ok=True)
    pins = json.loads((root / "environment/downloads.json").read_text())
    for name in (
        ["foundry", "solc"]
        + (["solc-legacy"] if a.legacy_solc else [])
        + (["zksolc", "solc-zksync"] if a.eravm else [])
    ):
        spec = pins[name]
        dest = prefix / (name + ".download")
        if not dest.exists():
            with (
                urllib.request.urlopen(spec["url"], timeout=120) as r,
                dest.with_suffix(".part").open("xb") as f,
            ):
                while block := r.read(1024 * 1024):
                    f.write(block)
            dest.with_suffix(".part").rename(dest)
        if hashlib.sha256(dest.read_bytes()).hexdigest() != spec["sha256"]:
            raise ValueError("Download digest differs: " + name)
        if name == "foundry":
            with tarfile.open(dest) as archive:
                for tool in ["forge", "cast", "anvil"]:
                    member = archive.getmember(tool)
                    if not member.isfile():
                        raise ValueError("Unexpected Foundry member")
                    target = prefix / "bin" / tool
                    target.write_bytes(archive.extractfile(member).read())
                    target.chmod(0o755)
        else:
            target = prefix / "bin" / ("solc-0.4.26" if name == "solc-legacy" else name)
            target.write_bytes(dest.read_bytes())
            target.chmod(0o755)
    if not a.skip_python:
        if sys.version_info[:2] != (3, 13):
            p.error("Use Python 3.13 (tested patch 3.13.5)")
        subprocess.run([sys.executable, "-m", "venv", str(prefix / "venv")], check=True)
        subprocess.run(
            [
                str(prefix / "venv/bin/python"),
                "-m",
                "pip",
                "install",
                "-r",
                str(root / "environment/requirements.lock"),
            ],
            check=True,
        )
    print(
        'export PATH="'
        + str(prefix / "bin")
        + ":"
        + str(prefix / "venv/bin")
        + ':$PATH"'
    )
    print("export GOTOOLCHAIN=go1.26.8 GOAMD64=v1 CGO_ENABLED=0")


if __name__ == "__main__":
    main()
