"""Freeze a real request and deterministic prefixes from the complete VED input."""
import argparse
import hashlib
import json
from pathlib import Path
import struct
import time
from output_paths import output_directory

def sha(p):
    h = hashlib.sha256()
    with p.open('rb') as f:
        for b in iter(lambda: f.read(1 << 20), b''):
            h.update(b)
    return h.hexdigest()

def validate_unique_records(records):
    ids = [record['record_id'] for record in records]
    positions = [(record['dataset_id'], record['record_index']) for record in records]
    if len(set(ids)) != len(ids) or len(set(positions)) != len(positions):
        raise ValueError('selection contains duplicate record_id or dataset_id/record_index')


def select(run, out, count=1024, *, expected_rows=None, expected_eligible=None, expected_months=None):
    out = output_directory(out)
    if count < 1:
        raise ValueError('records must be positive')
    start = time.perf_counter()
    index = json.loads((run/'input/index.json').read_text())
    roots = json.loads((run/'months/roots.json').read_text())
    if not index['complete'] or not roots['complete']:
        raise ValueError('input index and roots must be complete')
    if index['rows'] != sum(p['rows'] for p in index['partitions']):
        raise ValueError('input row count differs from its partitions')
    if expected_rows is not None and index['rows'] != expected_rows:
        raise ValueError('input row count differs from requested preflight expectation')
    if expected_months is not None and len(roots['months']) != expected_months:
        raise ValueError('root month count differs from requested expectation')
    candidates, total, parts = [], 0, 0
    for p in sorted(index['partitions'], key=lambda p: (p['month'], p['vehicle'])):
        if p['attributes'][0] not in ('PHEV', 'EV'):
            continue
        path = run/'input'/p['file']
        assert path.stat().st_size == p['rows']*184 and sha(path) == p['data']['sha256']
        first, matches = [], 0
        with path.open('rb') as f:
            for i in range(p['rows']):
                row = struct.unpack('>Q22q', f.read(184))
                lat, lon, speed = row[5], row[6], row[7]
                if not (20*10**14 <= speed <= 80*10**14 and
                        -90*10**10 <= lat <= 90*10**10 and -180*10**10 <= lon <= 180*10**10):
                    continue
                if matches < count:
                    first.append({'dataset_id': p['id'], 'month': p['month'], 'vehicle': p['vehicle'],
                        'record_index': i, 'record_id': row[0], 'type': p['attributes'][0],
                        'speed': speed, 'latitude': lat, 'longitude': lon,
                        'latitude_output': lat//10**6*10**6, 'longitude_output': lon//10**6*10**6,
                        'source_csv_ordinal': row[0]//10**9, 'source_physical_line': row[0]%10**9})
                matches += 1
        total += matches
        if first:
            parts += 1
            candidates.append(first)
    # Interleave eligible partitions in (month, original VehId) order. Each
    # partition retains original record order. No timing enters this selection.
    selected = []
    for rank in range(count):
        for group in candidates:
            if rank < len(group):
                selected.append(group[rank])
                if len(selected) == count:
                    break
        if len(selected) == count:
            break
    if len(selected) != count:
        raise ValueError(f'only {len(selected)} selected records, need {count}')
    if expected_eligible is not None and total != expected_eligible:
        raise ValueError('eligible record count differs from requested expectation')
    validate_unique_records(selected)
    result = {'version': 1, 'complete': True, 'run': str(run.resolve()),
        'input_index_sha256': sha(run/'input/index.json'),
        'roots_sha256': sha(run/'months/roots.json'), 'schema': index['schema'],
        'roots': [m['metadata']['root'] for m in roots['months']],
        'eligible_records': total, 'eligible_partitions': parts,
        'ordering': 'round-robin by qualifying record rank, then calendar month and original VehId',
        'request': {'vehicle_type': ['PHEV', 'EV'], 'speed_kmh_inclusive': [20,80],
            'output': ['VehicleType', 'Vehicle Speed[km/h]', 'Latitude[deg]', 'Longitude[deg]'],
            'speed_scale': 10**14, 'coordinate_scale': 10**10, 'coordinate_quantum': 10**6,
            'coordinate_mask': 'floor(value / quantum) * quantum; four decimal places, including negative longitude',
            'missing': 'INT64_MIN excluded by the numeric domain bounds',
            'round_records': 1, 'max_session_rounds': 64, 'k': 4,
            'shared_attribute': 'fresh CH per record/round with fresh opening; no shared CH proof reuse'},
        'records': selected, 'selection_wall_seconds': time.perf_counter()-start}
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open('x') as f:
        json.dump(result, f, indent=2)
        f.write('\n')
    return result

if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--run', type=Path, required=True)
    ap.add_argument('--out', type=Path, required=True)
    ap.add_argument('--records', type=int, default=1024)
    ap.add_argument('--expected-rows', type=int)
    ap.add_argument('--expected-eligible', type=int)
    ap.add_argument('--expected-months', type=int)
    args = ap.parse_args()
    r = select(args.run, args.out, args.records, expected_rows=args.expected_rows,
               expected_eligible=args.expected_eligible, expected_months=args.expected_months)
    print(json.dumps({k:r[k] for k in ('complete','eligible_records','eligible_partitions','selection_wall_seconds')}))
