# VED data preparation

The public source is [gsoh/VED](https://github.com/gsoh/VED), frozen at commit
`6baa4963782d515a67d32a5490bd5d11f5d9bf0d`. Cite **VED: A Large-scale Vehicle
Dataset for Automotive Applications**, DOI
[10.1109/TITS.2020.3035596](https://doi.org/10.1109/TITS.2020.3035596), and retain
the upstream Apache-2.0 license. The repository does not redistribute the full
raw archives or private salted trees.

```bash
python experiments/prepare_ved.py fetch --out /data/ved-source
python experiments/audit_ved.py --dataset /data/ved-source --out /data/ved-audit
python experiments/ved.py --dataset /data/ved-source --out /data/ved-run \
  --jobs 1 --threads 4 --records 1024
```

Choose your own writable `/data` location. Fetch verifies each immutable Git
blob, records SHA-256, validates archive member paths and extracts with 7-Zip.
Audit reads the original CSV/XLSX content without filling, cleaning, quantizing
or removing duplicate rows. A partial `--max-files` audit is marked incomplete.

The frozen control contains 54 CSVs, 22 numeric columns, six static attributes,
22,436,808 records, 384 vehicles, 3,389 vehicle-month partitions and 13 months.
The upstream README's vehicle count differs from the actual files; the adapter
uses audited source counts. Exact decimal parsing avoids float64 conversion.
Missing numeric fields use the explicit `INT64_MIN` sentinel. Month assignment
follows the source DayNum convention; no inferred timestamp timezone is used.

The pipeline imports source rows to pinned binary partitions, builds and reads
back each vehicle-month dataset, assembles 13 monthly IMTs and checks coverage.
Dataset wrapper roots are not monthly roots. Roots are freshly salted, so their
bytes need not match archived roots. Record identities preserve source file and
physical-row references.

The selected request is PHEV/EV, populated coordinates and speed 20..80 km/h.
Eligible records are interleaved by record rank, then month and original vehicle
ID, preserving order within each partition. Selection does not use timing. The
all-field exporter authenticates source leaves and paths and records observed
bounds before subsequent field projections.

`--jobs` controls concurrent dataset builders. Each builder uses `--threads`
Go threads. Start with one job, inspect peak RAM, then increase only within your
resource budget. Full preparation requires many gigabytes of source/cache space
and substantial hashing time. A small custom or synthetic tree is an execution
smoke test and must never be labeled the full VED experiment.

The frozen importer, exact-decimal tests and projection relation tests are
included. Existing full-dataset preparation/results remain the paper evidence.
Use this preparation workflow for a new full reconstruction, or reuse an
already prepared selection and authenticated input directory when running
new measurements. See [the run guide](running.md).
