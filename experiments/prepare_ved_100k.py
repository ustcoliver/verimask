"""Prepare, merge and verify 100,000 VED leaf inputs in contiguous shards.

Each shard is a valid selection slice, so record-prove -mode prepare can
run independently.  Prepared files are named by the shard-local record index;
merge renames them to the parent selection index.  The worker later checks the
embedded selection record against the parent selection, so a wrong merge fails
before any proof is generated.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import time

from ved_campaign_runtime import cli, stop_processes


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as source:
        for block in iter(lambda: source.read(1 << 20), b''):
            digest.update(block)
    return digest.hexdigest()


def read_json(path):
    return json.loads(Path(path).read_text())


def write_json(path, value):
    path = Path(path)
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(json.dumps(value, indent=2) + '\n')
    temporary.replace(path)


def parse_cpus(text):
    cpus = []
    for token in text.split(','):
        token = token.strip()
        if not token:
            continue
        if '-' in token:
            first, last = map(int, token.split('-', 1))
            if first > last:
                raise ValueError(f'invalid CPU range: {token}')
            cpus.extend(range(first, last + 1))
        else:
            cpus.append(int(token))
    if not cpus or len(cpus) != len(set(cpus)):
        raise ValueError('CPU list must be nonempty and distinct')
    return cpus


def split_cpus(cpus, groups):
    size = (len(cpus) + groups - 1) // groups
    result = [cpus[index:index + size] for index in range(0, len(cpus), size)]
    if len(result) != groups or not all(result):
        raise ValueError(f'cannot split {len(cpus)} CPUs into {groups} nonempty groups')
    return result


def shard_items(shards_dir):
    manifest = read_json(Path(shards_dir) / 'shards.json')
    if not manifest.get('complete') or not manifest.get('shards'):
        raise ValueError('shard manifest is incomplete')
    return manifest


def prepare(args):
    binary = args.binary.resolve()
    if not binary.is_file():
        raise SystemExit(f'prepare binary not found: {binary}')
    if not 1 <= args.prepare_jobs <= 16:
        raise SystemExit('--prepare-jobs must be in 1..16')
    if args.parallel < 1:
        raise SystemExit('--parallel must be positive')
    manifest = shard_items(args.shards_dir)
    items = manifest['shards']
    cpus = parse_cpus(args.cpus)
    parallel = min(args.parallel, len(items))
    groups = split_cpus(cpus, parallel)
    root = args.out.resolve()
    root.mkdir(parents=True, exist_ok=False)
    summary = {
        'complete': False,
        'binary': str(binary),
        'binary_sha256': sha256(binary),
        'prepare_jobs': args.prepare_jobs,
        'cpu_groups': groups,
        'parallel_processes': parallel,
        'shards': [],
    }
    started = time.time()
    try:
        pending = list(items)
        while pending:
            wave = pending[:parallel]
            pending = pending[parallel:]
            processes = []
            try:
                for item, group in zip(wave, groups):
                    selection = (Path(args.shards_dir) / item['path']).resolve()
                    out = root / f"prepared-{item['index']:02d}"
                    if out.exists():
                        raise FileExistsError(f'prepared shard already exists: {out}')
                    log = root / f"prepare-{item['index']:02d}.log"
                    argv = ['taskset', '-c', ','.join(map(str, group)), str(binary),
                            '-mode', 'prepare', '-selection', str(selection),
                            '-out', str(out), '-prepare-jobs', str(args.prepare_jobs)]
                    handle = log.open('wb')
                    try:
                        process = subprocess.Popen(
                            argv, stdout=handle, stderr=subprocess.STDOUT,
                            env={**os.environ, 'GOMAXPROCS': str(len(group)), 'GOGC': '100'})
                    except BaseException:
                        handle.close()
                        raise
                    processes.append((item, group, selection, out, log, handle, process,
                                      time.monotonic()))
                for item, group, selection, out, log, handle, process, start in processes:
                    try:
                        returncode = process.wait(timeout=args.timeout)
                    except subprocess.TimeoutExpired:
                        process.terminate()
                        try:
                            process.wait(timeout=30)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            process.wait()
                        returncode = -9
                    elapsed = time.monotonic() - start
                    entry = {
                        'index': item['index'],
                        'offset': item['offset'],
                        'records': item['records'],
                        'selection': str(selection),
                        'selection_sha256': item['sha256'],
                        'prepared': str(out),
                        'log': str(log),
                        'cpu_group': group,
                        'returncode': returncode,
                        'wall_seconds': elapsed,
                    }
                    if returncode == 0:
                        prepare_json = out / 'prepare.json'
                        if not prepare_json.is_file():
                            raise RuntimeError(f'missing prepare.json for shard {item["index"]}')
                        value = read_json(prepare_json)
                        files = list(out.glob('*.gob'))
                        entry['prepare'] = value
                        entry['files'] = len(files)
                        if not value.get('complete') or value.get('records') != item['records']:
                            raise RuntimeError(f'prepare record count mismatch for shard {item["index"]}')
                        if len(files) != item['records']:
                            raise RuntimeError(f'prepared file count mismatch for shard {item["index"]}')
                    summary['shards'].append(entry)
                    if returncode != 0:
                        raise RuntimeError(f'prepare failed for shard {item["index"]}; see {log}')
            finally:
                try:
                    stop_processes([entry[6] for entry in processes])
                finally:
                    for entry in processes:
                        entry[5].close()
        summary['complete'] = True
        summary['wall_seconds'] = time.time() - started
        summary['records'] = sum(item['records'] for item in items)
        write_json(root / 'prepare-summary.json', summary)
        print(json.dumps({key: summary[key] for key in
                          ('complete', 'records', 'wall_seconds', 'parallel_processes')}), flush=True)
    except BaseException as error:
        summary['error'] = repr(error)
        summary['wall_seconds'] = time.time() - started
        write_json(root / 'prepare-summary.json', summary)
        raise


def merge(args):
    manifest = shard_items(args.shards_dir)
    prepared_root = args.prepared_root.resolve()
    out = args.out.resolve()
    if out.exists():
        raise FileExistsError(f'merged prepared directory already exists: {out}')
    out.mkdir(parents=True)
    shards = []
    records = 0
    files = 0
    byte_count = 0
    hardlinked = 0
    for item in manifest['shards']:
        source = prepared_root / f"prepared-{item['index']:02d}"
        prepare_json = source / 'prepare.json'
        if not prepare_json.is_file():
            raise FileNotFoundError(f'missing {prepare_json}')
        value = read_json(prepare_json)
        if not value.get('complete') or value.get('records') != item['records']:
            raise ValueError(f'prepare record count mismatch for shard {item["index"]}')
        source_files = sorted(source.glob('*.gob'))
        if len(source_files) != item['records']:
            raise ValueError(f'prepared file count mismatch for shard {item["index"]}')
        shard_bytes = 0
        shard_hardlinks = 0
        for path in source_files:
            try:
                local = int(path.stem)
            except ValueError as error:
                raise ValueError(f'unexpected prepared file name: {path}') from error
            if not 0 <= local < item['records']:
                raise ValueError(f'prepared index outside shard: {path}')
            target = out / f'{item["offset"] + local:04d}.gob'
            if target.exists():
                raise ValueError(f'duplicate merged index: {target}')
            try:
                os.link(path, target)
                hardlinked += 1
                shard_hardlinks += 1
            except OSError:
                shutil.copy2(path, target)
            shard_bytes += path.stat().st_size
        byte_count += shard_bytes
        files += len(source_files)
        records += item['records']
        shards.append({
            'index': item['index'],
            'offset': item['offset'],
            'records': item['records'],
            'files': len(source_files),
            'bytes': shard_bytes,
            'hardlinks': shard_hardlinks,
            'prepare_sha256': sha256(prepare_json),
        })
    if records != args.count:
        raise ValueError(f'merged records {records} != expected {args.count}')
    if files != records:
        raise ValueError(f'merged files {files} != records {records}')
    result = {
        'complete': True,
        'records': records,
        'files': files,
        'bytes': byte_count,
        'hardlinks': hardlinked,
        'shards': shards,
        'parent_selection_sha256': manifest['parent_selection_sha256'],
        'scope': 'contiguous shard prepared files renamed to parent record indices',
    }
    write_json(out / 'prepared-merged.json', result)
    print(json.dumps({key: result[key] for key in ('complete', 'records', 'files', 'bytes', 'hardlinks')}),
          flush=True)


def verify(args):
    manifest = shard_items(args.shards_dir)
    prepared_root = args.prepared_root.resolve()
    merged = args.merged.resolve()
    records = 0
    files = 0
    shards = []
    for item in manifest['shards']:
        source = prepared_root / f"prepared-{item['index']:02d}"
        value = read_json(source / 'prepare.json')
        source_files = sorted(source.glob('*.gob'))
        if value.get('records') != item['records'] or len(source_files) != item['records']:
            raise ValueError(f'shard evidence mismatch: {item["index"]}')
        missing = []
        mismatched = []
        for path in source_files:
            local = int(path.stem)
            target = merged / f'{item["offset"] + local:04d}.gob'
            if not target.is_file():
                missing.append(target.name)
            elif target.stat().st_size != path.stat().st_size:
                mismatched.append(target.name)
        if missing or mismatched:
            raise ValueError(f'merged files differ for shard {item["index"]}: '
                             f'{len(missing)} missing, {len(mismatched)} size mismatches')
        records += item['records']
        files += len(source_files)
        shards.append({'index': item['index'], 'offset': item['offset'],
                       'records': item['records'], 'files': len(source_files)})
    merged_files = list(merged.glob('*.gob'))
    if records != args.count or len(merged_files) != args.count:
        raise ValueError(f'merged count mismatch: shards {records}, files {len(merged_files)}')
    result = {'complete': True, 'records': records, 'files': len(merged_files), 'shards': shards,
              'scope': 'counts and sizes only; worker rechecks embedded selection records'}
    write_json(merged / 'verify.json', result)
    print(json.dumps(result), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)

    run = sub.add_parser('prepare', help='Prepare every shard concurrently or in waves')
    run.add_argument('--binary', type=Path, required=True, help='record-prove binary')
    run.add_argument('--shards-dir', type=Path, required=True)
    run.add_argument('--out', type=Path, required=True, help='New directory for prepared-shard-*')
    run.add_argument('--cpus', default='0-111', help='CPU list or ranges for all prepare processes')
    run.add_argument('--parallel', type=int, default=4)
    run.add_argument('--prepare-jobs', type=int, default=12, help='Concurrent dataset loads per process (1..16)')
    run.add_argument('--timeout', type=float, default=21600)
    run.set_defaults(function=prepare)

    combine = sub.add_parser('merge', help='Rename shard-local files to parent record indices')
    combine.add_argument('--shards-dir', type=Path, required=True)
    combine.add_argument('--prepared-root', type=Path, required=True)
    combine.add_argument('--out', type=Path, required=True)
    combine.add_argument('--count', type=int, default=100000)
    combine.set_defaults(function=merge)

    check = sub.add_parser('verify', help='Check shard and merged counts and file sizes')
    check.add_argument('--shards-dir', type=Path, required=True)
    check.add_argument('--prepared-root', type=Path, required=True)
    check.add_argument('--merged', type=Path, required=True)
    check.add_argument('--count', type=int, default=100000)
    check.set_defaults(function=verify)

    args = parser.parse_args()
    cli(args.function, args)


if __name__ == '__main__':
    main()
