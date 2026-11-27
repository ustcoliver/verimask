"""Freeze a 100,000-record VED selection and contiguous shard selections.

The full selection is produced by select_ved_request.select(), so the
request, roots, ordering and interleaving rules are identical to the frozen
1,024-record selection.  A larger count is a longer prefix of the same
ordering; --verify-prefix checks that the first records have not changed.

Shard selections are contiguous slices of the full selection.  They are used
only for preparing leaves in parallel and for the two-machine campaign; the
full selection remains the parent of record for every shard.
"""
import argparse
import hashlib
import json
from pathlib import Path

from select_ved_request import select


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as source:
        for block in iter(lambda: source.read(1 << 20), b''):
            digest.update(block)
    return digest.hexdigest()


def write_json(path, value):
    path = Path(path)
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(json.dumps(value, indent=2) + '\n')
    temporary.replace(path)


def shard_selection(full, index, start, stop, parent_sha256):
    records = full['records'][start:stop]
    if not records:
        raise ValueError(f'empty shard {index}')
    shard = {key: value for key, value in full.items() if key != 'records'}
    shard['records'] = records
    shard['shard'] = {
        'index': index,
        'offset': start,
        'records': len(records),
        'parent_selection_sha256': parent_sha256,
    }
    return shard


def make_shards(full, parent_sha256, count, shards, directory, sizes=None):
    directory = Path(directory)
    if directory.exists():
        raise FileExistsError(f'shard directory already exists: {directory}')
    directory.mkdir(parents=True)
    if sizes is None:
        size = (count + shards - 1) // shards
        bounds = []
        start = 0
        while start < count:
            stop = min(count, start + size)
            bounds.append((start, stop))
            start = stop
    else:
        if len(sizes) != shards or any(value < 1 for value in sizes) or sum(sizes) != count:
            raise ValueError('--shard-sizes must be positive and sum to --count')
        bounds = []
        start = 0
        for size in sizes:
            bounds.append((start, start + size))
            start += size
    manifest = {
        'complete': True,
        'parent': full.get('run'),
        'parent_selection_sha256': parent_sha256,
        'count': count,
        'shards': [],
    }
    for index, (start, stop) in enumerate(bounds):
        value = shard_selection(full, index, start, stop, parent_sha256)
        path = directory / f'selection-shard-{index:02d}.json'
        write_json(path, value)
        manifest['shards'].append({
            'index': index,
            'path': path.name,
            'offset': start,
            'records': stop - start,
            'sha256': sha256(path),
        })
    if sum(item['records'] for item in manifest['shards']) != count:
        raise AssertionError('shard record counts do not sum to the selection')
    write_json(directory / 'shards.json', manifest)
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', type=Path, required=True, help='Completed VED run directory')
    parser.add_argument('--out', type=Path, required=True, help='New full selection JSON')
    parser.add_argument('--count', type=int, default=100000)
    parser.add_argument('--shards', type=int, default=4)
    parser.add_argument('--shard-sizes', type=lambda value: [int(part) for part in value.split(',')],
                        help='Comma-separated shard sizes, e.g. 60000,40000')
    parser.add_argument('--shard-dir', type=Path, help='New directory for shard selections')
    parser.add_argument('--verify-prefix', type=Path,
                        help='Existing selection whose records must equal the new prefix')
    args = parser.parse_args()

    if args.count < 1:
        raise SystemExit('--count must be positive')
    if args.shards < 1:
        raise SystemExit('--shards must be positive')
    if args.out.exists():
        raise SystemExit(f'output already exists: {args.out}')

    full = select(args.run, args.out, args.count)
    parent_sha256 = sha256(args.out)

    if args.verify_prefix is not None:
        previous = json.loads(args.verify_prefix.read_text())['records']
        if full['records'][:len(previous)] != previous:
            raise SystemExit(
                'the first records of the new selection differ from '
                f'{args.verify_prefix}; do not mix selections')
        print(json.dumps({'prefix_checked': len(previous), 'match': True}), flush=True)

    if args.shard_sizes is not None:
        args.shards = len(args.shard_sizes)
    shard_dir = args.shard_dir or args.out.with_name(args.out.stem + '-shards')
    manifest = make_shards(full, parent_sha256, args.count, args.shards, shard_dir,
                           sizes=args.shard_sizes)
    print(json.dumps({
        'complete': True,
        'selection': str(args.out),
        'selection_sha256': parent_sha256,
        'count': len(full['records']),
        'shard_dir': str(shard_dir),
        'shards': len(manifest['shards']),
    }, indent=2), flush=True)


if __name__ == '__main__':
    main()
