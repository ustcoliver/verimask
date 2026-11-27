"""Audit all frozen VED rows without cleaning or rewriting source values."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import csv
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import posixpath
import shutil
import time
import xml.etree.ElementTree as ET
import zipfile

from prepare_ved import code_state, fingerprint, new_output, save

NS = {
    "s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
}
MISSING = {"", "NAN", "NA", "N/A", "NULL", "NONE", "NO DATA"}
STATIC_HEADER = [
    "VehId",
    "VehicleType",
    "Vehicle Class",
    "Engine Configuration & Displacement",
    "Transmission",
    "Drive Wheels",
    "Generalized_Weight",
]
REQUEST_FIELDS = ["Vehicle Speed[km/h]", "Latitude[deg]", "Longitude[deg]"]


def missing(value: str) -> bool:
    return value.strip().upper() in MISSING


def exact_number(value: str) -> Decimal | None:
    if missing(value):
        return None
    try:
        number = Decimal(value)
    except InvalidOperation as exc:
        raise ValueError(f"Invalid numeric source value: {value!r}") from exc
    if not number.is_finite():
        raise ValueError(f"Nonfinite numeric source value: {value!r}")
    return number


def integer(value: str) -> int:
    number = exact_number(value)
    if number is None or number != number.to_integral_value():
        raise ValueError(f"Expected a populated integer: {value!r}")
    return int(number)


def column_index(address: str) -> int:
    result = 0
    for char in address:
        if not char.isalpha():
            break
        result = result * 26 + ord(char.upper()) - ord("A") + 1
    if result == 0:
        raise ValueError(f"Invalid XLSX cell address: {address}")
    return result - 1


def read_static(path: Path) -> list[dict]:
    """Read these simple, unmerged, formula-free OOXML tables losslessly.

    No spreadsheet engine or authoring dependency is needed. Reject structures
    this source-specific reader does not support instead of inventing values.
    """
    records = []
    with zipfile.ZipFile(path) as archive:
        workbook = ET.fromstring(archive.read("xl/workbook.xml"))
        rels = ET.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
        targets = {rel.attrib["Id"]: rel.attrib["Target"] for rel in rels}
        shared = []
        if "xl/sharedStrings.xml" in archive.namelist():
            tree = ET.fromstring(archive.read("xl/sharedStrings.xml"))
            shared = [
                "".join(t.text or "" for t in item.findall(".//s:t", NS))
                for item in tree.findall("s:si", NS)
            ]
        sheets = workbook.findall("s:sheets/s:sheet", NS)
        if len(sheets) != 1:
            raise ValueError("Expected one static-data sheet")
        sheet = sheets[0]
        target = targets[sheet.attrib[f"{{{NS['r']}}}id"]]
        target = (
            target.lstrip("/")
            if target.startswith("/")
            else posixpath.normpath("xl/" + target)
        )
        tree = ET.fromstring(archive.read(target))
        if tree.find("s:mergeCells", NS) is not None:
            raise ValueError("Merged source cells require an explicit mapping")
        header = None
        for row in tree.findall("s:sheetData/s:row", NS):
            cells = {}
            for cell in row.findall("s:c", NS):
                if cell.find("s:f", NS) is not None:
                    raise ValueError(
                        "Source formula needs a verified spreadsheet engine"
                    )
                index = column_index(cell.attrib["r"])
                kind = cell.attrib.get("t", "n")
                value_node = cell.find("s:v", NS)
                value = value_node.text or "" if value_node is not None else ""
                if kind == "s":
                    value = shared[int(value)]
                elif kind == "inlineStr":
                    value = "".join(t.text or "" for t in cell.findall("s:is//s:t", NS))
                elif kind not in ("n", "str"):
                    raise ValueError(f"Unsupported static cell type: {kind}")
                cells[index] = value
            if not any(cells.values()):
                continue
            width = max(cells) + 1
            values = [cells.get(i, "") for i in range(width)]
            if header is None:
                header = [x.strip() for x in values]
                header = [
                    "VehicleType" if x in ("Vehicle Type", "EngineType") else x
                    for x in header
                ]
                if header != STATIC_HEADER:
                    raise ValueError(
                        f"Unexpected static header in {path.name}: {header}"
                    )
            else:
                if width > len(header):
                    raise ValueError("Extra static cells outside the source table")
                values.extend([""] * (len(header) - width))
                record = dict(zip(header, values))
                record["id"] = integer(record["VehId"])
                record["source_file"] = path.name
                record["source_row"] = int(row.attrib["r"])
                record["sheet"] = sheet.attrib["name"]
                records.append(record)
    return records


class NumericStats:
    def __init__(self):
        self.count = self.missing = self.max_bytes = self.decimal_places = 0
        self.minimum = self.maximum = None
        self.tokens = Counter()
        self.cache = {}

    def add(self, raw: str):
        value = raw.strip()
        self.max_bytes = max(self.max_bytes, len(raw.encode("utf-8")))
        if missing(value):
            self.missing += 1
            self.tokens[value] += 1
            return None
        cached = self.cache.get(value)
        if cached is None:
            number = exact_number(value)
            parts = number.as_tuple()
            exponent = parts.exponent
            digits = parts.digits
            # Trailing decimal zeroes do not require additional fixed-point precision.
            trailing = 0
            for digit in reversed(digits):
                if digit != 0:
                    break
                trailing += 1
            places = 0 if number == 0 else max(0, -exponent - trailing)
            cached = (number, places)
            if len(self.cache) < 4096:
                self.cache[value] = cached
        number, places = cached
        self.count += 1
        self.decimal_places = max(self.decimal_places, places)
        if self.minimum is None or number < self.minimum:
            self.minimum = number
        if self.maximum is None or number > self.maximum:
            self.maximum = number
        return number

    def report(self):
        return {
            "present": self.count,
            "missing": self.missing,
            "minimum": str(self.minimum) if self.minimum is not None else None,
            "maximum": str(self.maximum) if self.maximum is not None else None,
            "max_utf8_bytes": self.max_bytes,
            "max_exact_decimal_places": self.decimal_places,
            "missing_tokens": dict(self.tokens),
        }


def audit(args) -> None:
    source = args.dataset.resolve()
    fetch = json.loads((source / "fetch.json").read_text(encoding="utf-8"))
    if not fetch["complete"]:
        raise ValueError("Source fetch and extraction must finish first")
    out = new_output(args.out)
    (out / "source").mkdir()
    for path in (Path(__file__), Path(__file__).with_name("prepare_ved.py")):
        shutil.copyfile(path, out / "source" / path.name)
    report = {
        "complete": False,
        "scope": "Source-data audit; no IMT or protocol performance",
        "upstream_commit": fetch["upstream_commit"],
        "code": code_state(),
        "audit_tool": fingerprint(Path(__file__)),
        "dataset_path": str(source),
    }
    save(out / "audit.json", report)
    start = time.perf_counter()
    try:
        manifest = json.loads(
            (source / "source-manifest.json").read_text(encoding="utf-8")
        )
        vehicles = {}
        for path in sorted((source / "raw/Data").glob("*.xlsx")):
            if fingerprint(path) != manifest[path.relative_to(source).as_posix()]:
                raise ValueError("Static source hash differs from the frozen manifest")
            for record in read_static(path):
                if record["id"] in vehicles:
                    raise ValueError("Duplicate static VehId")
                vehicles[record["id"]] = record
        if not vehicles:
            raise ValueError("No static vehicle records")
        save(out / "vehicles.json", [vehicles[k] for k in sorted(vehicles)])
        files = sorted((source / "dynamic").rglob("*.csv"))
        if not files or len({p.name for p in files}) != len(files):
            raise ValueError("Expected distinct dynamic source CSV files")
        all_count = len(files)
        if args.max_files:
            files = files[: args.max_files]
        stats = {}
        by_type = defaultdict(Counter)
        per_vehicle = Counter()
        per_month = defaultdict(Counter)
        trips = set()
        trip_files = defaultdict(set)
        file_reports = []
        samples = []
        row_count = duplicate_keys = 0
        columns = None
        for path in files:
            file_start = time.perf_counter()
            actual = fingerprint(path)
            if actual != manifest[path.relative_to(source).as_posix()]:
                raise ValueError(f"CSV hash mismatch: {path.name}")
            seen = set()
            local = Counter()
            local_duplicates = 0
            with path.open(encoding="utf-8-sig", newline="") as stream:
                reader = csv.reader(stream)
                header = [c.strip() for c in next(reader)]
                if columns is None:
                    columns = header
                    stats = {name: NumericStats() for name in header}
                    required = [
                        "DayNum",
                        "VehId",
                        "Trip",
                        "Timestamp(ms)",
                    ] + REQUEST_FIELDS
                    if len(set(header)) != len(header) or not set(required).issubset(
                        header
                    ):
                        raise ValueError(f"Unexpected dynamic header: {header}")
                elif header != columns:
                    raise ValueError(f"Dynamic columns change in {path.name}")
                indexes = {name: i for i, name in enumerate(header)}
                for line, raw in enumerate(reader, 2):
                    if len(raw) != len(header):
                        raise ValueError(f"Wrong column count in {path.name}:{line}")
                    numbers = [
                        stats[name].add(value) for name, value in zip(header, raw)
                    ]
                    vehicle = integer(raw[indexes["VehId"]])
                    trip = integer(raw[indexes["Trip"]])
                    timestamp = exact_number(raw[indexes["Timestamp(ms)"]])
                    day = numbers[indexes["DayNum"]]
                    if vehicle not in vehicles or timestamp is None or day is None:
                        raise ValueError(
                            f"Missing identity or unmatched VehId in {path.name}:{line}"
                        )
                    kind = vehicles[vehicle]["VehicleType"]
                    key = (vehicle, trip, timestamp)
                    if key in seen:
                        local_duplicates += 1
                    seen.add(key)
                    trips.add((vehicle, trip))
                    trip_files[(vehicle, trip)].add(path.name)
                    per_vehicle[vehicle] += 1
                    # README defines DayNum=1 as 2017-11-01; no timezone is inferred.
                    period = (
                        date(2017, 11, 1) + timedelta(days=int(day) - 1)
                    ).isoformat()[:7]
                    per_month[period][vehicle] += 1
                    local["rows"] += 1
                    by_type[kind]["rows"] += 1
                    for name, number in zip(header, numbers):
                        if number is None:
                            by_type[kind]["missing:" + name] += 1
                    valid_main = all(
                        numbers[indexes[name]] is not None for name in REQUEST_FIELDS
                    )
                    if valid_main:
                        by_type[kind]["main_fields_present"] += 1
                        local["main_fields_present"] += 1
                        speed = numbers[indexes[REQUEST_FIELDS[0]]]
                        if kind in ("PHEV", "EV") and Decimal(20) <= speed <= Decimal(
                            80
                        ):
                            by_type[kind]["main_candidate_matches"] += 1
                            local["main_candidate_matches"] += 1
                    if line <= 4 and len(samples) < 18:
                        samples.append(
                            {
                                "file": path.name,
                                "row": line,
                                "values": dict(zip(header, raw)),
                            }
                        )
            duplicate_keys += local_duplicates
            row_count += local["rows"]
            record = {
                "file": path.name,
                "path": path.relative_to(source).as_posix(),
                "source": actual,
                "rows": local["rows"],
                "main_fields_present": local["main_fields_present"],
                "main_candidate_matches": local["main_candidate_matches"],
                "repeated_vehicle_trip_timestamp_keys_within_file": local_duplicates,
                "scan_seconds": time.perf_counter() - file_start,
            }
            file_reports.append(record)
            save(
                out / "progress.json",
                {
                    "files": len(file_reports),
                    "total_files": all_count,
                    "rows": row_count,
                    "last_file": path.name,
                },
            )
            print(
                f"Audited {len(file_reports)}/{all_count}: {path.name}, {local['rows']:,} rows",
                flush=True,
            )
        report.update(
            {
                "complete": len(files) == all_count,
                "files_scanned": len(files),
                "files_total": all_count,
                "rows": row_count,
                "columns": columns,
                "static_vehicles": len(vehicles),
                "dynamic_vehicles": len(per_vehicle),
                "static_types": dict(
                    Counter(v["VehicleType"] for v in vehicles.values())
                ),
                "trip_count": len(trips),
                "numeric_columns": {k: v.report() for k, v in stats.items()},
                "by_vehicle_type": {k: dict(v) for k, v in by_type.items()},
                "repeated_keys_within_files": duplicate_keys,
                "trips_spanning_files": [
                    {"vehicle": v, "trip": t, "files": sorted(f)}
                    for (v, t), f in sorted(trip_files.items())
                    if len(f) > 1
                ],
                "static_ids_without_dynamic_rows": sorted(
                    set(vehicles) - set(per_vehicle)
                ),
                "elapsed_seconds": time.perf_counter() - start,
                "limits": [
                    "Source rows are preserved; no cleaning, filling, quantization, or proofs.",
                    "Repeated key checks are within each CSV; cross-file duplicate keys are not deduplicated or exhaustively checked.",
                    "Month assignment follows the README DayNum convention; no UTC or simultaneous sensor sampling is assumed.",
                    "Main candidate is PHEV/EV with populated speed/latitude/longitude and speed 20..80 km/h; not a frozen benchmark.",
                ],
            }
        )
        if (
            sum(per_vehicle.values()) != row_count
            or sum(v["rows"] for v in by_type.values()) != row_count
        ):
            raise ValueError("Counts do not reconcile")
        if any(s.count + s.missing != row_count for s in stats.values()):
            raise ValueError("Column coverage does not reconcile")
        save(out / "audit.json", report)
        save(out / "files.json", file_reports)
        save(out / "source-row-samples.json", samples)
        save(
            out / "vehicle-counts.json",
            {str(k): v for k, v in sorted(per_vehicle.items())},
        )
        save(
            out / "month-vehicle-counts.json",
            {
                k: {str(v): n for v, n in sorted(c.items())}
                for k, c in sorted(per_month.items())
            },
        )
        (out / "report.md").write_text(
            f"# VED source audit\n\nRows: {row_count:,}. Vehicles: {len(per_vehicle)}. "
            f"Files: {len(files)}/{all_count}.\n\n"
            "Source values are preserved. See audit.json for precision, missingness, "
            "and duplicate-key counts. No proofs or protocol execution occur.\n",
            encoding="utf-8",
        )

    except Exception as exc:
        save(
            out / "failure.json",
            {"phase": "audit", "type": type(exc).__name__, "message": str(exc)},
        )
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dataset", type=Path, required=True, help="Completed frozen-source directory"
    )
    parser.add_argument(
        "--out", type=Path, required=True, help="New audit evidence directory"
    )
    parser.add_argument(
        "--max-files",
        type=int,
        help="Diagnostic partial scan; never marks full audit complete",
    )
    args = parser.parse_args()
    if args.max_files is not None and args.max_files <= 0:
        parser.error("--max-files must be positive")
    audit(args)


if __name__ == "__main__":
    main()
