"""Small Linux receipt helpers shared by the baseline driver."""

import hashlib
import json
import os
import platform
import subprocess
from evm import Node, word

CancunNode = Node


def vector(values):
    return word(len(values)) + b"".join(word(int(x)) for x in values), True


def save(p, x):
    p.write_text(json.dumps(x, indent=2) + "\n")


def load(p):
    return json.loads(p.read_text())


def inventory(root):
    return {
        p.relative_to(root).as_posix(): {
            "bytes": p.stat().st_size,
            "sha256": hashlib.sha256(p.read_bytes()).hexdigest(),
        }
        for p in root.rglob("*")
        if p.is_file() and p.name != "manifest.json"
    }


def environment():
    return {
        "platform": platform.platform(),
        "affinity": sorted(os.sched_getaffinity(0)),
        "anvil": subprocess.check_output(["anvil", "--version"], text=True),
        "scope": "Local Anvil, synthetic accounts",
    }
