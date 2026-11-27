# Custom-data example

`custom-data.json` contains two synthetic records in the supported 22-field
layout. Edit the exact integer values and dataset attributes to try your data.

| Position | Meaning | Scale |
| --- | --- | --- |
| 4 | Latitude | `10^10` |
| 5 | Longitude | `10^10` |
| 6 | Vehicle speed | `10^14` |
| Other fields | Illustrative numeric values | Defined by the caller |

The first static attribute is the vehicle type. `RVY=` is the JSON base64
encoding of `EV`. Each record's values follow `schema.Fields` order. Schema
capacities must accommodate the number of fields, records, attributes and
datasets. This example uses fresh roots when ingested.

For a complete CPU run with this small input:

```bash
python scripts/run_experiments.py performance \
  --custom-input examples/custom-data.json --config examples/check.json \
  --out results/custom-performance --plots
```

For CPU/GPU comparison, add `--gpu-binary .tools/gpu-build/batch-prove-gpu` and
an appropriate `--cpus` allocation. See [the run guide](../docs/running.md).
