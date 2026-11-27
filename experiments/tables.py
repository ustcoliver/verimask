"""Recompute the adopted tables and validate raw archived measurements."""

import argparse
import csv
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import json
from pathlib import Path
import statistics
import sys

from plotting.data import proof_data, scaling_data, require, near
from large_records import load_results

from output_paths import output_directory

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from summarize_prices import compute_reference_prices  # noqa: E402


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_csv(path, rows):
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def verify(data):
    manifest = load(data / "manifest.json")
    for name, expected in manifest["files"].items():
        content = (data / name).read_bytes()
        require(
            len(content) == expected["bytes"]
            and hashlib.sha256(content).hexdigest() == expected["sha256"],
            "Paper data digest differs: " + name,
        )
    for kind in ["ch", "ro"]:
        summary = load(data / kind / "summary.json")
        proof_data(summary, kind)
        with (data / kind / "samples.csv").open(encoding="utf-8", newline="") as stream:
            samples = list(csv.DictReader(stream))
        for row in summary["rows"]:
            values = [r for r in samples if r["id"] == row["id"]]
            for metric in ["prove", "verify"]:
                times = [int(r[metric + "_ns"]) / 1e6 for r in values]
                require(len(times) == row[metric]["n"], "Proof sample count differs")
                near(statistics.mean(times), row[metric]["mean_ms"], "Proof mean")
                near(
                    statistics.stdev(times), row[metric]["stdev_ms"], "Proof sample SD"
                )
    scaling_data(load(data / "records/scaling-summary.json"), "records")
    scaling_data(load(data / "fields/field-summary.json"), "fields")
    receipts = load(data / "gas/settlement-transactions.json")
    txs = {r["transaction_hash"]: r for r in receipts}
    for row in load(data / "gas/settlement-samples.json"):
        require(
            sum(c["gas"] for c in row["components"]) == row["gas"],
            "Settlement sum differs",
        )
        for component in row["components"]:
            t = txs[component["transaction_hash"]]
            require(int(t["receipt"]["status"], 16) == 1, "Failed settlement receipt")
            require(
                int(t["receipt"]["gasUsed"], 16) == component["gas"],
                "Receipt Gas differs",
            )
    for row in load(data / "settlement/measurements.json"):
        require(
            row["funds_verified"]
            and sum(o["gas"] for o in row["operations"]) == row["total_gas"],
            "Normal session sum differs",
        )
    zkmarket_receipts = verify_zkmarket(data)
    large_rows, large_summary = load_results(data)
    provenance_prices = load(data / "provenance.json")["reference_prices"]
    recomputed_prices = compute_reference_prices(data / "gas/prices")
    require(
        recomputed_prices["ethereum"]["reference_gwei"] == provenance_prices["ethereum_gwei"],
        "ethereum reference price mismatch",
    )
    require(
        recomputed_prices["zksync"]["reference_gwei"] == provenance_prices["zksync_gwei"],
        "zksync reference price mismatch",
    )
    require(
        recomputed_prices["usd_per_eth"] == provenance_prices["usd_per_eth"],
        "usd_per_eth reference price mismatch",
    )
    return {
        "files": len(manifest["files"]),
        "proof_samples": 1080,
        "settlement_receipts": len(receipts),
        "zkmarket_receipts": zkmarket_receipts,
        "large_record_runs": len(large_rows),
        "large_record_proofs": large_summary["total_measured_proofs"],
        "scope": "Numerical/raw-receipt validation; no proof regeneration",
    }


def verify_zkmarket(data):
    """Recompute every adopted zkMarket prefix from its successful trade receipts."""
    receipts = load(data / "settlement/zkmarket-receipts.json")
    provenance = load(data / "settlement/zkmarket-provenance.json")
    repeat_count = provenance["repeat_count"]
    purchases = provenance["purchases_per_repeat"]
    expected = {
        (r, n, op)
        for r in range(1, repeat_count + 1)
        for n in range(1, purchases + 1)
        for op in ("generate", "accept")
    }
    indexed = {}
    hashes = set()
    for row in receipts:
        key = row["repeat"], row["purchase"], row["operation"]
        raw = row["receipt"]
        require(
            key in expected and key not in indexed,
            "Duplicate/unexpected zkMarket receipt",
        )
        require(raw["transactionHash"] not in hashes, "Repeated zkMarket transaction")
        require(
            int(raw["status"], 16) == 1 and int(raw["gasUsed"], 16) == row["gas"],
            "Invalid zkMarket receipt",
        )
        indexed[key] = row["gas"]
        hashes.add(raw["transactionHash"])
    require(indexed.keys() == expected, "Missing zkMarket trade receipts")
    current = load(data / "settlement/plot-data-measured.json")
    old = load(data / "settlement/plot-data.json")
    require(
        [r for r in current if r["scheme"] in ("FairSwap", "OptiSwap")]
        == [r for r in old if r["scheme"] in ("FairSwap", "OptiSwap")],
        "Other adopted curves changed",
    )
    ours_measured = {
        (r["N"], r["repeat"]): r["total_gas"]
        for r in load(data / "settlement/measurements.json")
    }
    for point in [r for r in current if r["scheme"] == "Our scheme"]:
        require(
            point["kind"] == "measured"
            and point["gas_values"] == [ours_measured[(point["N"], i)] for i in (1, 2, 3)],
            "Our scheme settlement series differs from measurements",
        )
    series = [r for r in current if r["scheme"] == "zkMarket"]
    require([r["N"] for r in series] == [20, 40, 60, 80, 100], "zkMarket grid differs")
    for point in series:
        require(point["kind"] == "measured", "zkMarket must use adopted measurements")
        values = [
            sum(
                gas
                for (r, n, _), gas in indexed.items()
                if r == repeat and n <= point["N"]
            )
            for repeat in range(1, repeat_count + 1)
        ]
        require(point["gas_values"] == values, "zkMarket prefixes differ from receipts")
    return len(receipts)


def tables(data):
    verification = load(data / "gas/verification-samples.json")
    columns = []
    for backend, circuit in [
        ("groth16", "ch1"),
        ("groth16", "ro"),
        ("plonk", "ch1"),
        ("plonk", "ro"),
    ]:
        rows = sorted(
            [
                r
                for r in verification
                if r["backend"] == backend and r["circuit"] == circuit
            ],
            key=lambda r: r["total"],
        )
        require(len(rows) == 3, "Verification matrix differs")
        chosen = rows[1]
        require(
            sum(chosen[k] for k in ["pairing", "scalar_mul", "storage", "other"])
            == chosen["total"],
            "Verification decomposition differs",
        )
        columns.append(chosen)
    adopted = load(data / "gas/verification-columns.json")
    for row, expected in zip(columns, adopted):
        require(
            all(
                row[k] == expected[k]
                for k in [
                    "backend",
                    "circuit",
                    "total",
                    "pairing",
                    "scalar_mul",
                    "storage",
                    "other",
                ]
            ),
            "Median verification costs differ from adopted columns",
        )
    verification_rows = [
        {
            k: r[k]
            for k in [
                "backend",
                "circuit",
                "public_inputs",
                "pairing",
                "scalar_mul",
                "storage",
                "other",
                "total",
            ]
        }
        for r in columns
    ]
    groups = load(data / "gas/operation-receipts.json")
    operations = load(data / "gas/operations.json")
    settled = load(data / "gas/settlement-samples.json")
    prices = load(data / "provenance.json")["reference_prices"]
    networks = {}
    for network in ["ethereum", "zksync"]:
        indexed = {r["operation"]: r for r in groups if r["network"] == network}
        reference_values = [
            s["gas"]
            for s in indexed["Verify one proof"]["samples"]
            if s["label"].endswith("verify proof 4")
        ]
        reference = int(statistics.median(reference_values))
        values = {}
        for name, row in indexed.items():
            for sample in row["samples"]:
                if "receipt" in sample:
                    require(
                        int(sample["receipt"]["status"], 16) == 1
                        and int(sample["receipt"]["gasUsed"], 16) == sample["gas"],
                        "Invalid operation receipt",
                    )
                if "components" in sample:
                    require(
                        all(c["status"] == 1 for c in sample["components"]),
                        "Failed deployment",
                    )
                    require(
                        sum(c["gas"] for c in sample["components"]) == sample["gas"],
                        "Deployment sum differs",
                    )
            numbers = [r["gas"] for r in row["samples"]]
            values[name] = min(numbers), max(numbers)
            expected = next(
                r
                for r in operations
                if r["network"] == network and r["operation"] == name
            )
            require(
                values[name] == (expected["min_gas"], expected["max_gas"]),
                "Operation range differs: " + name,
            )
        numbers = [r["gas"] for r in settled if r["network"] == network]
        values["Payment settlement"] = min(numbers), max(numbers)

        def rounded(value, digits):
            return str(value.quantize(Decimal(10) ** -digits, rounding=ROUND_HALF_UP))

        def pair(lo, hi, fn):
            a, b = fn(lo), fn(hi)
            return a if a == b else a + "--" + b

        output = {}
        for name, (lo, hi) in values.items():
            output[name] = {
                "gas": pair(lo, hi, lambda g: format(g, ",")),
                "norm": pair(
                    lo, hi, lambda g: rounded(Decimal(g) / Decimal(reference), 2)
                ),
                "usd": pair(
                    lo,
                    hi,
                    lambda g: rounded(
                        Decimal(g)
                        * Decimal(prices[network + "_gwei"])
                        * Decimal("1e-9")
                        * Decimal(prices["usd_per_eth"]),
                        4,
                    ),
                ),
                "min_gas": lo,
                "max_gas": hi,
                "reference_ro_gas": reference,
            }
        networks[network] = output
    order = [
        "Verify one proof",
        "Create session",
        "Confirm session",
        "Payment settlement",
        "Dispute: invalid proof",
        "Dispute: incorrect opening",
        "Dispute: payment refusal",
        "Deploy contracts",
    ]
    operation_rows = []
    for name in order:
        row = {"operation": name}
        for network in ["ethereum", "zksync"]:
            row.update(
                {
                    network + "_" + key: value
                    for key, value in networks[network][name].items()
                }
            )
        operation_rows.append(row)
    return verification_rows, operation_rows


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--data", type=Path, default=Path(__file__).resolve().parents[1] / "data/paper"
    )
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    verification = verify(args.data)
    v, operations = tables(args.data)
    args.out = output_directory(args.out)
    args.out.mkdir(parents=True, exist_ok=False)
    write_csv(args.out / "proof-verification.csv", v)
    write_csv(args.out / "onchain-operations.csv", operations)
    row_end = " " + chr(92) * 2
    proof_tex = ["Component & Groth16 CH & Groth16 RO & PLONK CH & PLONK RO" + row_end]
    for key in ["public_inputs", "pairing", "scalar_mul", "storage", "other", "total"]:
        proof_tex.append(
            key.replace("_", " ")
            + " & "
            + " & ".join(format(r[key], ",") for r in v)
            + row_end
        )
    (args.out / "proof-verification.tex").write_text("\n".join(proof_tex) + "\n")
    lines = [
        "Operation & Ethereum Gas & Norm. & Est. USD & zkSync Gas & Norm. & Est. USD"
        + row_end
    ]
    for r in operations:
        lines.append(
            r["operation"]
            + " & "
            + " & ".join(
                r[n + "_" + k]
                for n in ["ethereum", "zksync"]
                for k in ["gas", "norm", "usd"]
            )
            + row_end
        )
    (args.out / "onchain-operations.tex").write_text("\n".join(lines) + "\n")
    sizes = []
    for kind in ["ch", "ro"]:
        for row in load(args.data / kind / "summary.json")["rows"]:
            sizes.append(
                {
                    "id": row["id"],
                    "constraints": row["constraints"],
                    "compile_ms": row["compile_ms"],
                    "setup_ms": row["setup_ms"],
                    "proving_key_bytes": row["pk_bytes"],
                    "verification_key_bytes": row["vk_bytes"],
                }
            )
    write_csv(args.out / "proof-key-preparation.csv", sizes)
    large_rows, large_summary = load_results(args.data)
    write_csv(args.out / "ved-100k-measurements.csv", large_rows)
    (args.out / "ved-100k-summary.json").write_text(
        json.dumps(large_summary, indent=2) + "\n"
    )
    measured = large_summary["statistics"]
    (args.out / "ved-100k-summary.txt").write_text(
        "100,000 records and 500,000 Groth16 proofs per run; three runs.\n"
        f"Generation: {measured['generation_seconds']['mean']:,.2f} +/- "
        f"{measured['generation_seconds']['sample_sd']:.2f} s (sample SD).\n"
        f"Throughput: {large_summary['records_per_second']:.2f} records/s; "
        f"{large_summary['proofs_per_second']:.2f} proofs/s.\n"
        f"Mean CPU utilization: {measured['cpu_utilization_percent']['mean']:.2f}%.\n"
        f"Mean independent verification: {measured['verification_seconds']['mean']:.2f} s.\n"
        "Offline numerical and recorded-acceptance checks; no proof regeneration.\n"
    )
    (args.out / "validation.json").write_text(
        json.dumps({"complete": True, **verification}, indent=2) + "\n"
    )
    print(args.out)


if __name__ == "__main__":
    main()
