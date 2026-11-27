"""Fetch an immutable original VED release and audit its public source data.

Raw data and generated reports belong outside this code repository. This tool
does not build IMTs, generate proofs, load wallets, or send blockchain calls.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import platform
import shutil
import subprocess
import sys
import time
import urllib.parse
import urllib.request

REPO = Path(__file__).resolve().parents[1]
UPSTREAM = "https://api.github.com/repos/gsoh/VED"
RELEASE = "6baa4963782d515a67d32a5490bd5d11f5d9bf0d"
FILES = [
    "README.md",
    "LICENSE",
    "Data/VED_DynamicData_Part1.7z",
    "Data/VED_DynamicData_Part2.7z",
    "Data/VED_Static_Data_ICE&HEV.xlsx",
    "Data/VED_Static_Data_PHEV&EV.xlsx",
]


def save(path: Path, value) -> None:
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def new_output(path: Path) -> Path:
    out = path.resolve()
    if out == REPO or REPO in out.parents:
        raise ValueError("Output must be outside the code repository")
    out.mkdir(parents=True, exist_ok=False)
    return out


def get_json(url: str):
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "VED-reproduction",
            "Accept": "application/vnd.github+json",
        },
    )
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.load(response)


def fingerprint(path: Path) -> dict:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
            size += len(block)
    return {"bytes": size, "sha256": digest.hexdigest()}


def code_state() -> dict:
    p = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=REPO, capture_output=True, text=True
    )
    return {
        "head": p.stdout.strip() if p.returncode == 0 else None,
        "tool": fingerprint(Path(__file__)),
        "python": sys.version,
        "platform": platform.platform(),
        "argv": sys.argv,
    }


def download(root: Path, name: str, commit: str) -> dict:
    encoded = urllib.parse.quote(name, safe="/")
    metadata_url = f"{UPSTREAM}/contents/{encoded}?ref={commit}"
    metadata = get_json(metadata_url)
    if metadata["type"] != "file" or metadata["path"] != name:
        raise ValueError(f"Unexpected upstream object: {name}")
    target = root / name
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + ".part")
    # Verify the actual Git blob, not just a server-provided Content-Length.
    expected_size = metadata["size"]
    git_digest = hashlib.sha1(f"blob {expected_size}\0".encode("ascii"))
    digest = hashlib.sha256()
    size = 0
    url = f"https://raw.githubusercontent.com/gsoh/VED/{commit}/{encoded}"
    start = time.perf_counter()
    request = urllib.request.Request(url, headers={"User-Agent": "VED-reproduction"})
    with (
        urllib.request.urlopen(request, timeout=60) as response,
        temporary.open("xb") as dest,
    ):
        for block in iter(lambda: response.read(1024 * 1024), b""):
            dest.write(block)
            size += len(block)
            digest.update(block)
            git_digest.update(block)
    if size != expected_size or git_digest.hexdigest() != metadata["sha"]:
        raise ValueError(f"Downloaded bytes do not match frozen Git blob: {name}")
    temporary.rename(target)
    print(f"Fetched {name}: {size:,} bytes", flush=True)
    return {
        "path": name,
        "metadata_url": metadata_url,
        "url": url,
        "bytes": size,
        "sha256": digest.hexdigest(),
        "git_blob_sha1": git_digest.hexdigest(),
        "seconds": time.perf_counter() - start,
    }


def archive_members(tool: str, archive: Path, logs: Path) -> list[str]:
    result = subprocess.run(
        [tool, "l", "-slt", str(archive)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    (logs / (archive.stem + "-list.log")).write_text(result.stdout, encoding="utf-8")
    body = result.stdout.split("----------\n", 1)[1]
    names = [line[7:] for line in body.splitlines() if line.startswith("Path = ")]
    for name in names:
        path = PurePosixPath(name.replace("\\", "/"))
        if path.is_absolute() or ".." in path.parts or ":" in name:
            raise ValueError(f"Unsafe archive member: {name}")
    if not names or len(names) != len(set(names)):
        raise ValueError("Archive must have distinct relative members")
    return names


def fetch(args) -> None:
    out = new_output(args.out)
    (out / "source").mkdir()
    shutil.copyfile(Path(__file__), out / "source" / Path(__file__).name)
    logs = out / "logs"
    logs.mkdir()
    raw = out / "raw"
    raw.mkdir()
    report = {
        "complete": False,
        "phase": "fetch",
        "upstream_commit": args.commit,
        "code": code_state(),
        "files": [],
        "extraction": [],
    }
    save(out / "fetch.json", report)
    try:
        if len(args.commit) != 40 or any(
            c not in "0123456789abcdef" for c in args.commit
        ):
            raise ValueError("Specify an immutable 40-character upstream commit")
        for name in FILES:
            report["files"].append(download(raw, name, args.commit))
            save(out / "fetch.json", report)
        tool = shutil.which(args.seven_zip)
        if not tool:
            raise RuntimeError("7z is required to extract the original archives")
        report["seven_zip"] = subprocess.check_output(
            [tool], text=True, encoding="utf-8", errors="replace"
        ).splitlines()[:8]
        for archive in sorted((raw / "Data").glob("*.7z")):
            names = archive_members(tool, archive, logs)
            dest = out / "dynamic" / archive.stem
            dest.mkdir(parents=True)
            command = [tool, "x", "-y", "-bd", f"-o{dest}", str(archive)]
            start = time.perf_counter()
            with (logs / (archive.stem + "-extract.log")).open(
                "w", encoding="utf-8"
            ) as log:
                result = subprocess.run(command, stdout=log, stderr=subprocess.STDOUT)
            report["extraction"].append(
                {
                    "command": command,
                    "exit_code": result.returncode,
                    "seconds": time.perf_counter() - start,
                    "members": names,
                }
            )
            save(out / "fetch.json", report)
            if result.returncode:
                raise RuntimeError(f"Extraction failed: {archive.name}")
            print(f"Extracted {archive.name}: {len(names)} members", flush=True)
        manifest = {}
        for path in sorted(raw.rglob("*")) + sorted((out / "dynamic").rglob("*")):
            if path.is_file():
                manifest[path.relative_to(out).as_posix()] = fingerprint(path)
        save(out / "source-manifest.json", manifest)
        report["manifest_files"] = len(manifest)
        report["complete"] = True
        save(out / "fetch.json", report)
        print(f"Frozen source ready: {out}", flush=True)
    except Exception as exc:
        save(
            out / "failure.json",
            {"phase": "fetch", "type": type(exc).__name__, "message": str(exc)},
        )
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="phase", required=True)
    get = sub.add_parser(
        "fetch", help="Download and extract frozen original source files"
    )
    get.add_argument("--out", type=Path, required=True)
    get.add_argument("--commit", default=RELEASE)
    get.add_argument("--seven-zip", default="7z")
    get.set_defaults(run=fetch)
    args = parser.parse_args()
    args.run(args)


if __name__ == "__main__":
    main()
