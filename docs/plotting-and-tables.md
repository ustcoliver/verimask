# Plotting Figures and Rendering Table Images

Once you have either the archived `data/paper/` measurements or newly generated experiment outputs, you can render publication-ready figures (`PDF`, `PNG`, `SVG`) and booktabs table images (`PNG`, `PDF`) with a single command.

## 1. One-Line Paper Reproduction (Figures + Tables + Table Images)

```bash
python scripts/reproduce.py
```

By default, this creates `results/paper-<timestamp>/` containing:
- `figures/` — all 5 paper figures in `pdf`, `png`, and `svg`, plus `figure-data.json` and `plot-metadata.json`.
- `tables/` — `proof-verification.{csv,tex}`, `onchain-operations.{csv,tex}`, `proof-key-preparation.csv`, `ved-100k-measurements.csv`, and `ved-100k-summary.{json,txt}`.
- `table-images/` — readable `png` and `pdf` booktabs images for every table (`table-III-verification`, `table-IV-operations`, `ved-100k-summary`, `proof-key-preparation`).

Pass `--out <new-dir>` to specify an explicit output directory.

---

## 2. Figure Plotter (`experiments/plot.py`)

Use `experiments/plot.py` to draw all figures or selected figures from archived or newly measured summaries (`repeats >= 2` for sample statistics):

```bash
python experiments/plot.py
python experiments/plot.py --only ch ro --formats png pdf
python experiments/plot.py --only records --records-summary results/new-records/summary.json --auto-axes
```

| Flag | Default | Description |
| --- | --- | --- |
| `--out` | `results/figures-<timestamp>` | New output directory (not required with `--check-only`) |
| `--config` | `experiments/configs/paper.json` | JSON specifying input paths and axis limits |
| `--only` | all 5 groups | Space-separated subset of `ch`, `ro`, `records`, `fields`, `settlement` |
| `--formats` | `pdf png svg` | Output image formats (any subset of `pdf`, `png`, `svg`) |
| `--auto-axes` | `False` | Ignore fixed paper axis limits and compute axes from input data |
| `--ch-summary` | from `--config` | Override `ch` input `summary.json` |
| `--ro-summary` | from `--config` | Override `ro` input `summary.json` |
| `--records-summary` | from `--config` | Override `records` input `scaling-summary.json` / `summary.json` |
| `--fields-summary` | from `--config` | Override `fields` input `field-summary.json` / `summary.json` |
| `--settlement-data` | from `--config` | Override `settlement` input `plot-data-measured.json` / `plot-data.json` |
| `--check-only` | `False` | Validate inputs and print SHA-256 digests without rendering |

---

## 3. Table Image Renderer (`experiments/render_tables.py`)

Use `experiments/render_tables.py` to convert either a whole directory of CSVs (from `reproduce.py`, `tables.py`, `replay_gas.py`, or `run_experiments.py`) or any single CSV file into readable booktabs `PNG` and `PDF` images:

```bash
python experiments/render_tables.py --input results/gas-replay
python experiments/render_tables.py --csv results/gas/measurements.csv --formats png
```

| Flag | Default | Description |
| --- | --- | --- |
| `--out` | `results/table-images-<timestamp>` | New output directory |
| `--input` | `None` | Directory containing recognized table CSVs (`proof-verification.csv`, `table-III-verification.csv`, `onchain-operations.csv`, `table-IV-operations.csv`, `ved-100k-measurements.csv`, `proof-key-preparation.csv`, `figure9-own-samples.csv`, `measurements.csv`) |
| `--csv` | `None` | Path to a single arbitrary CSV file (mutually exclusive with `--input`) |
| `--formats` | `png pdf` | Output image formats (any subset of `png`, `pdf`) |
| `--title` | derived from filename | Custom table title (used with `--csv`) |
| `--subtitle` | `None` | Optional subtitle line (used with `--csv`) |
