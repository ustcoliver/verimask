"""Acquire pinned third-party zkMarket sources and apply exact, audited edits."""

import hashlib
import json
from pathlib import Path
import shutil
import urllib.request
from concurrent.futures import ThreadPoolExecutor

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "baselines/zkmarket"
APP_COMMIT = "bf91096ddbc67e79089470a26d05aafe454d6576"
MIMC_PATH = "zk-Market/azeroth-trade-dev/tradeContract/contracts/MiMC7.sol"
MIMC_SHA = "ad6dcb7450ab117f6d35a5edbb7c935bcfb46564acb271b2dc5711fbd3508c39"
BEFORE = "d758649b11b9ce100c39803e2ddbb2c474a2e8f02d927d9579a19e02bc730f46"
AFTER = "8ba1b7ca5a98bc7775cc52c36311a1a9353de464e1349baa0e2e7d200b6b5e2e"
ANCHOR = """        c1.enforce_equal(&check_c_1)?;

        let Plain: Vec<FpVar<C::BaseField>> = vec![k_data.k.clone()];"""
REPLACEMENT = """        c1.enforce_equal(&check_c_1)?;

        // Bind the symmetric key to the x-coordinate encrypted by ElGamal.
        // This is the same link already enforced by the author's GenerateTrade circuit.
        let delivered_key_bits = CT_k_key.plaintext.to_bits_le()?;
        let delivered_key_x = Boolean::le_bits_to_fp_var(
            &delivered_key_bits[..delivered_key_bits.len() / 2],
        )?;
        delivered_key_x.enforce_equal(&CT_k_x.k)?;

        let Plain: Vec<FpVar<C::BaseField>> = vec![k_data.k.clone()];"""


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def patch_acceptance(raw):
    text = raw.decode("utf-8").replace("\r\n", "\n")
    if text.count("use libc::ELAST;\n") != 1:
        raise ValueError("Unexpected author portability import")
    portable = text.replace("use libc::ELAST;\n", "")
    if digest(portable.encode()) != BEFORE or portable.count(ANCHOR) != 1:
        raise ValueError("Author acceptance circuit differs from the audited source")
    fixed = portable.replace(ANCHOR, REPLACEMENT).encode()
    if digest(fixed) != AFTER:
        raise ValueError("Delivery-key binding patch differs")
    return fixed


def fetch(url, expected):
    with urllib.request.urlopen(url, timeout=60) as response:
        raw = response.read()
    if digest(raw) != expected:
        raise ValueError("Source fingerprint differs: " + url)
    return raw


def prepare(out, author_source=None, mimc_source=None):
    """Download into a new generated project; never vendor or modify an author clone."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=False)
    spec = json.loads((TEMPLATE / "author-sources.json").read_text())

    def acquire(item):
        name = item["path"]
        path = Path(name)
        if path.is_absolute() or ".." in path.parts or not name.startswith("snark/"):
            raise ValueError("Unexpected author source path")
        url = f"{spec['repo'].replace('https://github.com/', 'https://raw.githubusercontent.com/')}/{spec['commit']}/{name}"
        if author_source is None:
            raw = fetch(url, item["sha256"])
        else:
            raw = (Path(author_source) / name).read_bytes().replace(b"\r\n", b"\n")
            if digest(raw) != item["sha256"]:
                raise ValueError("Local author source fingerprint differs: " + name)
        target = out / "author" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        changed = (
            patch_acceptance(raw) if name == "snark/src/accepttrade/circuit.rs" else raw
        )
        target.write_bytes(changed)
        return dict(
            path=target.relative_to(out).as_posix(),
            url=url,
            original_sha256=digest(raw),
            sha256=digest(changed),
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        rows = list(pool.map(acquire, spec["files"]))
    for name in (
        "Cargo.toml",
        "Cargo.lock",
        "src/main.rs",
        "examples/check_delivery_binding.rs",
        "evm/src/AdaptedMarket.sol",
        "evm/foundry.toml",
    ):
        target = out / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(TEMPLATE / name, target)
    url = f"https://raw.githubusercontent.com/jason11489/zkMarket/{APP_COMMIT}/{MIMC_PATH}"
    target = out / "evm/src/MiMC7.sol"
    raw = (
        Path(mimc_source).read_bytes().replace(b"\r\n", b"\n")
        if mimc_source
        else fetch(url, MIMC_SHA)
    )
    if digest(raw) != MIMC_SHA:
        raise ValueError("Historical MiMC7 source fingerprint differs")
    target.write_bytes(raw)
    rows.append(
        dict(
            path="evm/src/MiMC7.sol", url=url, original_sha256=MIMC_SHA, sha256=MIMC_SHA
        )
    )
    result = dict(
        complete=True,
        author_commit=spec["commit"],
        files=rows,
        adaptations=[
            "Remove unused macOS-only import",
            "Bind acceptance symmetric key to ElGamal plaintext x-coordinate",
        ],
        binding_before_sha256=BEFORE,
        binding_after_sha256=AFTER,
    )
    (out / "sources.json").write_text(json.dumps(result, indent=2) + "\n")
    return result
