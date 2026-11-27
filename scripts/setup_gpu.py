"""Prepare checksum-verified ICICLE/gnark patches and optionally build CUDA."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "experiments"))

from output_paths import output_directory

ROOT = Path(__file__).resolve().parents[1]


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument(
        "--prepare-only",
        action="store_true",
        help="Audit/apply patches without requiring CUDA",
    )
    p.add_argument("--jobs", type=int, default=4)
    p.add_argument("--cc", default=os.environ.get("CC", "cc"), help="Host C compiler")
    p.add_argument(
        "--cxx", default=os.environ.get("CXX", "c++"), help="Host C++ compiler"
    )
    a = p.parse_args()
    a.out = output_directory(a.out)
    a.out.mkdir(parents=True, exist_ok=False)
    env = os.environ | {"GOTOOLCHAIN": "go1.26.8", "GOAMD64": "v1"}

    def run(argv, label, **kwargs):
        with (a.out / (label + ".log")).open("wb") as log:
            subprocess.run(
                list(map(str, argv)),
                cwd=ROOT,
                env=env,
                stdout=log,
                stderr=subprocess.STDOUT,
                check=True,
                **kwargs,
            )

    pins = json.loads((ROOT / "environment/gpu/patches.json").read_text())
    meta = {"complete": False, "cuda_build": False, "modules": {}, "patches": pins}
    for name, spec in pins.items():
        result = subprocess.check_output(
            ["go", "mod", "download", "-json", spec["module"] + "@" + spec["version"]],
            cwd=ROOT,
            env=env,
            text=True,
        )
        source = json.loads(result)
        meta["modules"][name] = {
            k: source[k] for k in ["Path", "Version", "Sum", "GoModSum"]
        }
        dest = a.out / name
        shutil.copytree(source["Dir"], dest, ignore=shutil.ignore_patterns(".git"))
        for path in dest.rglob("*"):
            if path.is_file():
                path.chmod(0o644)
            elif path.is_dir():
                path.chmod(0o755)
        for rel, expected in spec["files"].items():
            if sha(dest / rel) != expected["before_sha256"]:
                raise ValueError("Unexpected upstream source: " + rel)
        with (ROOT / "environment/gpu" / (name + ".patch")).open("rb") as patch:
            run(
                ["patch", "--batch", "--fuzz=0", "-p1", "-d", dest],
                name + "-patch",
                stdin=patch,
            )
        for rel, expected in spec["files"].items():
            if sha(dest / rel) != expected["after_sha256"]:
                raise ValueError("Patched source differs: " + rel)
    (a.out / "metadata.json").write_text(json.dumps(meta, indent=2) + "\n")
    if not a.prepare_only:
        for name, args in [
            ("cuda", ["nvcc", "--version"]),
            ("gpu", ["nvidia-smi"]),
            ("cmake", ["cmake", "--version"]),
            ("cxx", [a.cxx, "--version"]),
        ]:
            run(args, name)
        run(
            [
                "cmake",
                "-S",
                a.out / "icicle/icicle",
                "-B",
                a.out / "build",
                "-DCURVE=bn254",
                "-DCUDA_BACKEND=ON",
                "-DCMAKE_BUILD_TYPE=Release",
                "-DCMAKE_INSTALL_PREFIX=" + str(a.out / "install"),
                "-DCMAKE_C_COMPILER=" + str(Path(shutil.which(a.cc)).resolve()),
                "-DCMAKE_CXX_COMPILER=" + str(Path(shutil.which(a.cxx)).resolve()),
                "-DCMAKE_CUDA_HOST_COMPILER="
                + str(Path(shutil.which(a.cxx)).resolve()),
                # Upstream switches to any installed Clang after project().
                # Honor the explicitly selected host compiler instead.
                "-DCLANG_COMPILER=CLANG_COMPILER-NOTFOUND",
                "-DCLANG_C_COMPILER=CLANG_C_COMPILER-NOTFOUND",
            ],
            "configure",
        )
        run(["cmake", "--build", a.out / "build", "--parallel", a.jobs], "compile")
        run(["cmake", "--install", a.out / "build"], "install")
        mod = a.out / "gpu.mod"
        shutil.copyfile(ROOT / "go.mod", mod)
        shutil.copyfile(ROOT / "go.sum", mod.with_suffix(".sum"))
        run(
            [
                "go",
                "mod",
                "edit",
                "-modfile",
                mod,
                "-replace=github.com/consensys/gnark=" + str(a.out / "gnark"),
                "-require=github.com/ingonyama-zk/icicle-gnark/v3@v3.2.2",
            ],
            "module",
        )
        lib = a.out / "install/lib"
        env.update(
            CGO_ENABLED="1",
            CGO_LDFLAGS=f"-L{lib} -licicle_device -licicle_field_bn254 -licicle_curve_bn254 -lstdc++ -lm -Wl,-rpath,{lib}",
            LD_LIBRARY_PATH=str(lib) + ":" + env.get("LD_LIBRARY_PATH", ""),
            ICICLE_BACKEND_INSTALL_DIR=str(lib / "backend"),
        )
        run(
            [
                "go",
                "build",
                "-mod=mod",
                "-modfile",
                mod,
                "-tags=icicle",
                "-o",
                a.out / "batch-prove-gpu",
                "./cmd/batch-prove",
            ],
            "go-build",
        )
        run(
            ["go", "build", "-mod=mod", "-modfile", mod, "-tags=icicle",
             "-o", a.out / "record-prove-gpu", "./cmd/record-prove"],
            "go-build-record-prove",
        )
        meta["cuda_build"] = True
    meta["complete"] = True
    (a.out / "metadata.json").write_text(json.dumps(meta, indent=2) + "\n")
    print(a.out)


if __name__ == "__main__":
    main()
