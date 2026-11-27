"""Recompute the paper's mainnet reference prices from archived daily inputs."""

from __future__ import annotations

import argparse
import csv
from decimal import Decimal, ROUND_HALF_UP
import json
from pathlib import Path
from statistics import median, quantiles
import sys

ROOT = Path(__file__).resolve().parents[1]
EXPERIMENTS_DIR = ROOT / "experiments"
if str(EXPERIMENTS_DIR) not in sys.path:
    sys.path.insert(0, str(EXPERIMENTS_DIR))

from output_paths import output_directory  # noqa: E402

START = 1782864000
END = 1793491200
FIRST_BLOCK = 71002252
END_BLOCK = 72710524
SECONDS_PER_DAY = 86400


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"), parse_float=Decimal)


def ethereum_daily(prices_dir: Path) -> list[Decimal]:
    points = _read_json(prices_dir / "ethereum-daily-median.json")["points"]
    expected_timestamps = list(range(START, END, SECONDS_PER_DAY))
    if [point["t"] for point in points] != expected_timestamps:
        raise ValueError("ethereum-daily-median.json timestamps do not match expected UTC window")
    if not all(point["finality"] == "final" for point in points):
        raise ValueError("ethereum-daily-median.json contains non-final entries")
    return [Decimal(point["v"]) for point in points]


def zksync_daily(prices_dir: Path) -> tuple[list[Decimal], int]:
    csv_path = prices_dir / "zksync-daily-median.csv"
    with csv_path.open("r", encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    expected_days = (END - START) // SECONDS_PER_DAY
    if len(rows) != expected_days:
        raise ValueError(f"zksync-daily-median.csv has {len(rows)} rows, expected {expected_days}")
    prices = [
        Decimal(row["median_wei"]).scaleb(-9).quantize(Decimal("0.000000001"))
        for row in rows
    ]
    tx_count = sum(int(row["included_transactions"]) for row in rows)
    return prices, tx_count


def network_summary(prices: list[Decimal], decimals: str) -> dict[str, str]:
    observed = median(prices)
    p10, p90 = quantiles(prices, n=10, method="inclusive")[::8]
    unit = Decimal(decimals)
    return {
        "exact_median_gwei": str(observed),
        "reference_gwei": str(observed.quantize(unit, rounding=ROUND_HALF_UP)),
        "p10_gwei": str(p10.quantize(unit, rounding=ROUND_HALF_UP)),
        "p90_gwei": str(p90.quantize(unit, rounding=ROUND_HALF_UP)),
    }


def compute_reference_prices(prices_dir: Path) -> dict[str, object]:
    eth_prices = ethereum_daily(prices_dir)
    zk_prices, zk_transactions = zksync_daily(prices_dir)
    fx_prices = _read_json(prices_dir / "coinbase-closes.json")["daily_closes"]
    if len(fx_prices) != 30:
        raise ValueError(f"coinbase-closes.json has {len(fx_prices)} entries, expected 30")
    exchange_rate = median(Decimal(str(row["close"])) for row in fx_prices).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    result: dict[str, object] = {
        "window_start_utc": "2026-07-01",
        "window_end_utc_inclusive": "2026-10-31",
        "days": len(zk_prices),
        "usd_per_eth": str(exchange_rate),
        "ethereum": network_summary(eth_prices, "0.0001"),
        "zksync": network_summary(zk_prices, "0.00001"),
        "zksync_blocks": END_BLOCK - FIRST_BLOCK,
        "zksync_transactions": zk_transactions,
    }
    archived_summary_path = prices_dir / "summary.json"
    if archived_summary_path.exists():
        archived = json.loads(archived_summary_path.read_text(encoding="utf-8"))
        if result != archived:
            raise ValueError("recomputed reference prices do not match archived summary.json")
    return result


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--prices-dir",
        type=Path,
        default=ROOT / "data/paper/gas/prices",
        help="Directory containing archived mainnet price inputs",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Optional output directory to write reference-prices.json",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    result = compute_reference_prices(args.prices_dir)
    payload = json.dumps(result, indent=2) + "\n"
    if args.out is not None:
        out_dir = output_directory(args.out)
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / "reference-prices.json"
        out_path.write_text(payload, encoding="utf-8")
    print(payload, end="")


if __name__ == "__main__":
    main()
