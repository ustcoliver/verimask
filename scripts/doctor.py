"""Check only the tools needed by the selected experiment suite."""

import argparse
from importlib import metadata
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys


def inspect_environment(
    suite="all", gpu_binary=None, env=None, plots=False, legacy_solc=None
):
    env = dict(os.environ if env is None else env)
    env["GOTOOLCHAIN"] = "go1.26.8"
    report = {
        "suite": suite,
        "platform": platform.platform(),
        "python": sys.version,
        "checks": {},
        "complete": True,
    }

    def check(name, ok, actual):
        report["checks"][name] = {"ok": bool(ok), "actual": actual}
        report["complete"] &= bool(ok)

    check(
        "platform",
        sys.platform == "linux" and platform.machine() == "x86_64",
        platform.platform(),
    )
    needs_python_packages = suite in ("all", "gas", "plots") or plots
    check(
        "python",
        (
            sys.version_info[:2] == (3, 13)
            if needs_python_packages
            else sys.version_info >= (3, 10)
        ),
        sys.version.split()[0],
    )
    tools = {}
    if suite != "plots":
        tools["go"] = (["go", "version"], "go1.26.8")
    if suite in ("all", "gas"):
        tools.update(
            {
                name: ([name, "--version"], "1.8.5")
                for name in ("forge", "cast", "anvil")
            }
        )
        tools["solc"] = (["solc", "--version"], "0.8.28+commit.7893614a")
        if legacy_solc:
            tools["legacy_solc"] = (
                [str(legacy_solc), "--version"],
                "0.4.26+commit.4563c3fc",
            )
    if suite in ("all", "dataset"):
        tools["7z"] = (["7z", "--help"], None)
    if gpu_binary:
        tools["nvidia-smi"] = (
            [
                "nvidia-smi",
                "--query-gpu=name,driver_version,memory.total",
                "--format=csv",
            ],
            None,
        )
        path = Path(gpu_binary).resolve()
        check("gpu_binary", path.is_file() and os.access(path, os.X_OK), str(path))
        if path.is_file():
            tools["gpu_libraries"] = (["ldd", str(path)], None)
        backend = Path(env.get("ICICLE_BACKEND_INSTALL_DIR", ""))
        check(
            "icicle_backend",
            bool(env.get("ICICLE_BACKEND_INSTALL_DIR")) and backend.is_dir(),
            str(backend),
        )
    for name, (argv, version) in tools.items():
        try:
            actual = subprocess.check_output(
                argv, text=True, stderr=subprocess.STDOUT, env=env, timeout=30
            ).strip()
            ok = (
                bool(
                    re.search(
                        r"(?<![\w.])" + re.escape(version) + r"(?!\w|\.\d)", actual
                    )
                )
                if version
                else bool(actual)
            )
            if name == "gpu_libraries":
                ok &= "not found" not in actual
        except (OSError, subprocess.SubprocessError) as error:
            actual, ok = str(error), False
        check(name, ok, actual)
    packages = {}
    if suite in ("all", "gas"):
        packages.update(
            {"eth-account": "0.13.7", "eth-abi": "6.0.0", "eth-utils": "6.0.0"}
        )
    if suite in ("all", "plots") or plots:
        packages.update({"matplotlib": "3.11.2", "numpy": "2.5.4", "pillow": "12.3.0"})
    for name, expected in packages.items():
        try:
            actual = metadata.version(name)
        except metadata.PackageNotFoundError:
            actual = "not installed"
        check(name, actual == expected, actual)
    return report


def require_environment(suite="all", *, skip=False, **kwargs):
    """Verify required tools for suite unless skip=True is explicitly requested."""
    report = inspect_environment(suite, **kwargs)
    if not report["complete"] and not skip:
        failed = [k for k, v in report["checks"].items() if not v["ok"]]
        raise SystemExit(
            f"Environment check failed for suite '{suite}': {', '.join(failed)}. "
            f"Run 'python scripts/doctor.py --suite {suite}' and see docs/setup.md, "
            "or pass --skip-doctor to bypass."
        )
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--suite",
        choices=["all", "gas", "performance", "plots", "dataset"],
        default="all",
    )
    parser.add_argument("--gpu-binary", type=Path)
    parser.add_argument("--legacy-solc", type=Path)
    args = parser.parse_args()
    report = inspect_environment(
        args.suite, args.gpu_binary, legacy_solc=args.legacy_solc
    )
    print(json.dumps(report, indent=2))
    return 0 if report["complete"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
