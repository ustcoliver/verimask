"""Summarise a 100k campaign and write an evidence manifest.

Each CPU/GPU measurement is accepted and its raw proofs reclaimed before the
next measurement. Acceptance pins the per-proof hashes, logs, statistics and
samples, plus one proof for each CH circuit, one RO proof and the negative proof.
A campaign is accepted only when no failure or skipped mode remains and each requested mode
has all requested repeats. Failed runs are preserved.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import time
import ved_campaign_runtime as runtime


def read(path):
    return json.loads(Path(path).read_text())


def write(path, value):
    runtime.write(path, value)


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as source:
        for block in iter(lambda: source.read(1 << 20), b''):
            digest.update(block)
    return digest.hexdigest()


def acceptance(state, summary):
    skipped = {item['mode'] for item in state.get('skipped', [])}
    groups = summary.get('groups', {})
    counts = {mode: groups.get(mode, {}).get('count', 0) for mode in state.get('modes', [])}
    expected = state.get('modes', [])
    accepted = (
        state.get('complete') is True
        and runtime.campaign_status(state) == 'complete'
        and not state.get('failures')
        and not skipped
        and bool(state.get('runs'))
        and bool(expected)
        and all(entry.get('summary',{}).get('complete') is True for entry in state.get('runs',[]))
        and all(counts.get(mode) == state.get('repeats') for mode in expected)
    )
    details = {
        'accepted': accepted,
        'campaign_complete': accepted,
        'expected_modes': expected,
        'skipped_modes': sorted(skipped),
        'successful_runs_by_mode': counts,
        'requested_repeats': state.get('repeats'),
        'failures': len(state.get('failures', [])),
        'runs': len(state.get('runs', [])),
    }
    return accepted, details


def manifest(root, accepted, campaign_complete):
    root = Path(root)
    files = {}
    for directory in ('driver', 'plans', 'shards', 'multi'):
        base = root / directory
        if not base.exists():
            continue
        for path in sorted(base.rglob('*')):
            if not path.is_file() or path.suffix == '.gob':
                continue
            if 'proofs' in path.parts or any(part in ('icicle', 'prepared', 'setup')
                                             for part in path.parts):
                continue
            files[path.relative_to(root).as_posix()] = {
                'bytes': path.stat().st_size, 'sha256': sha256(path)}
    for name in ('selection.json', 'summary.json', 'summary.csv', 'summary-multi.csv', 'campaign-100k.json',
                 'environment-before.json',
                 'prepare/prepare-summary.json', 'prepared/prepared-merged.json',
                 'prepared/verify.json'):
        path = root / name
        if path.is_file():
            files[name] = {'bytes': path.stat().st_size, 'sha256': sha256(path)}
    for path in sorted(root.glob('environment-check-*.json')):
        files[path.name] = {'bytes': path.stat().st_size, 'sha256': sha256(path)}
    for run in sorted(list((root / 'runs').glob('*')) + list((root/'multi/gpu-shard/runs').glob('*'))):
        if not run.is_dir():
            continue
        for name in ('summary.json', 'failure.json', 'commands.json', 'configuration.json',
                     'environment.json', 'verification.json', 'independent-verify.log',
                     'resource-collection-summary.json', 'run-acceptance.json', 'cleanup-receipt.json',
                     'storage-checks.jsonl', 'generation-recovery.json'):
            path = run / name
            if path.is_file():
                files[path.relative_to(root).as_posix()] = {
                    'bytes': path.stat().st_size, 'sha256': sha256(path)}
        for name in ('ro-queue-meta.json', 'ro-queue-next.bin', 'ro-claims.jsonl', 'ro-schedule.json'):
            path = run / name
            if path.is_file():
                files[path.relative_to(root).as_posix()] = {'bytes': path.stat().st_size, 'sha256': sha256(path)}
        for path in sorted(run.glob('worker-*.json')):
            files[path.relative_to(root).as_posix()] = {
                'bytes': path.stat().st_size, 'sha256': sha256(path)}
        for path in sorted(run.glob('representative/**/*')) + sorted(run.glob('invalid-proof/*')):
            if path.is_file():
                files[path.relative_to(root).as_posix()] = {
                    'bytes': path.stat().st_size, 'sha256': sha256(path)}
        # Acceptance already pins logs, timings, specifications and resource
        # samples. Publish that same inventory instead of a lossy shortlist.
        if (run / 'run-acceptance.json').is_file():
            pinned = read(run / 'run-acceptance.json')['files']
            for name, artifact in pinned.items():
                path = run / name
                if (path.is_symlink() or not path.resolve().is_relative_to(run.resolve())
                        or not path.is_file() or path.stat().st_size != artifact['bytes']
                        or sha256(path) != artifact['sha256']):
                    raise ValueError(f'accepted evidence changed: {path}')
                files[path.relative_to(root).as_posix()] = artifact
    return {'complete': accepted, 'campaign_complete': campaign_complete,
            'root': str(root), 'files': files,
            'scope': 'proof files are not rehashed; verifier outcomes and per-proof hashes are in worker metadata; representative CH/RO proofs are retained for accepted runs'}


def cleanup_evidence(run, check_all_proofs=False):
    """Require verification and per-proof hashes before allowing any cleanup."""
    summary = read(run / 'summary.json')
    verified = read(run / 'verification.json')
    records = summary.get('records', 0)
    negatives = ['wrong_round', 'wrong_opening', 'wrong_roots', 'invalid_proof']
    if summary.get('independent_requests', 0) and records > 1:
        negatives.append('cross_record')
    if summary.get('independent_requests', 0) > 1:
        negatives.append('cross_request')
    if (summary.get('complete') is not True or (run / 'failure.json').exists()
            or records < 1 or summary.get('proofs') != 5 * records
            or summary.get('verification') != verified
            or not verified.get('complete')
            or verified.get('records') != records
            or verified.get('ch') != 4 * records or verified.get('ro') != records
            or not verified.get('independent_vk_only')
            or not verified.get('request_link_source_output_opening_checks')
            or not all(verified.get('negative_checks', {}).get(key) is True for key in negatives)
            or not (run / 'independent-verify.log').is_file()):
        raise ValueError(f'missing or inconsistent verification evidence: {run}')
    seen = set()
    representatives = {}
    for path in sorted(run.glob('worker-*.json')):
        worker = read(path)
        if not worker.get('complete'):
            raise ValueError(f'incomplete worker evidence: {path}')
        for item in worker.get('items', []):
            key = item['record'], item['slot']
            if key in seen or not 0 <= key[0] < records or key[1] not in (-1, 0, 1, 2, 3):
                raise ValueError(f'invalid proof coverage: {path}')
            seen.add(key)
            expected = f'proofs/ro-{key[0]:06d}' if key[1] == -1 else \
                f'proofs/ch-{key[0] * 4 + key[1]:06d}'
            if item.get('directory') != expected or set(item.get('files', {})) != {'proof.bin', 'public.bin'}:
                raise ValueError(f'invalid proof manifest: {path}')
            for artifact in item['files'].values():
                digest = artifact.get('sha256', '')
                if (artifact.get('bytes', 0) <= 0 or len(digest) != 64
                        or any(char not in '0123456789abcdef' for char in digest)):
                    raise ValueError(f'missing per-proof SHA-256: {path}')
            if check_all_proofs:
                directory = run / item['directory']
                if directory.is_symlink() or not directory.is_dir():
                    raise ValueError(f'invalid proof directory: {directory}')
                for name, artifact in item['files'].items():
                    proof_file = directory / name
                    if (proof_file.is_symlink() or not proof_file.is_file()
                            or proof_file.stat().st_size != artifact['bytes']
                            or sha256(proof_file) != artifact['sha256']):
                        raise ValueError(f'proof differs from verified manifest: {proof_file}')
            representatives.setdefault(key[1], item)
    if len(seen) != 5 * records:
        raise ValueError(f'incomplete per-proof manifest: {run}')
    if summary.get('shared_ro_schedule'):
        from ved_shared_ro import audit_shared_ro
        schedule = audit_shared_ro(run, records, summary['plan_sha256'])
        if schedule != summary['shared_ro_schedule'] or read(run / 'ro-schedule.json') != schedule:
            raise ValueError('shared RO schedule evidence differs')
    # Check every representative and the existing verifier-generated negative
    # before moving or deleting any files. Other proofs are covered by the log.
    for item in representatives.values():
        for name, artifact in item['files'].items():
            path = run / item['directory'] / name
            if not path.is_file() or path.stat().st_size != artifact['bytes'] or sha256(path) != artifact['sha256']:
                raise ValueError(f'representative differs from verified proof: {path}')
    for name in ('proof.bin', 'public.bin'):
        if not (run / 'invalid-proof' / name).is_file():
            raise ValueError(f'missing negative proof: {run}')
    return representatives


def copy_representatives(run, items):
    representatives = run / 'representative'
    if representatives.is_symlink():
        raise ValueError(f'unsafe representative directory: {representatives}')
    # Preflight existing targets too, so cleanup never overwrites evidence.
    for item in items.values():
        target = representatives / Path(item['directory']).name
        if target.is_symlink():
            raise ValueError(f'unsafe representative target: {target}')
        if target.exists():
            for name, artifact in item['files'].items():
                if not (target / name).is_file() or sha256(target / name) != artifact['sha256']:
                    raise ValueError(f'existing representative differs: {target}')
    representatives.mkdir(exist_ok=True)
    kept = []
    for slot, item in sorted(items.items()):
        source = run / item['directory']
        target = representatives / source.name
        if not target.exists():
            shutil.copytree(source, target)
        kept.append(target.relative_to(run).as_posix())
    return kept


def checked_proof_directories(run, records):
    """Refuse symlinks, unexpected files, or paths outside this run's proofs."""
    proofs = run / 'proofs'
    if proofs.is_symlink() or (proofs.exists() and not proofs.is_dir()):
        raise ValueError(f'unsafe proof root: {proofs}')
    if not proofs.exists():
        return []
    if proofs.resolve().parent != run.resolve():
        raise ValueError(f'proof root outside run: {proofs}')
    directories = []
    for path in proofs.iterdir():
        match = re.fullmatch(r'(ch|ro)-(\d{6,})', path.name)
        if not match or path.is_symlink() or not path.is_dir():
            raise ValueError(f'unexpected proof directory: {path}')
        kind, number = match[1], int(match[2])
        bound = records * (4 if kind == 'ch' else 1)
        if number >= bound or path.name != f'{kind}-{number:06d}':
            raise ValueError(f'proof index outside accepted records: {path}')
        for child in path.iterdir():
            if child.name not in ('proof.bin', 'public.bin') or child.is_symlink() or not child.is_file():
                raise ValueError(f'unexpected proof artifact: {child}')
        directories.append(path)
    return directories


def retained_files(run):
    paths = [p for p in run.iterdir() if p.is_file() and not p.name.endswith('.tmp')
             and p.name not in ('run-acceptance.json', 'cleanup-receipt.json')]
    paths += list((run / 'representative').glob('*/*')) + list((run / 'invalid-proof').glob('*'))
    paths += [p for p in (run/'verification-resources').rglob('*') if p.is_file()]
    files = {}
    for path in sorted(paths):
        if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(run.resolve()):
            raise ValueError(f'unsafe retained evidence: {path}')
        files[path.relative_to(run).as_posix()] = {'bytes': path.stat().st_size, 'sha256': sha256(path)}
        if os.name == 'posix':
            with path.open('rb') as source:
                os.fsync(source.fileno())
    if os.name == 'posix':
        directories = {run, run / 'representative', run / 'invalid-proof'} | {path.parent for path in paths}
        for path in sorted(directories, key=lambda p: len(p.parts), reverse=True):
            fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
    return files


def finalize_run(run, expected_summary=None):
    """Accept one complete measurement, then reclaim only its raw proofs.

    The acceptance record pins all surviving evidence before deletion begins.
    A restart validates that record and resumes an interrupted cleanup, without
    rerunning a successful measurement or losing its per-proof hash inventory.
    """
    validation_started = time.monotonic()
    validation_start_ns, validation_cpu_start = time.time_ns(), time.process_time()
    run = Path(run)
    summary = read(run / 'summary.json')
    if expected_summary is not None and summary != expected_summary:
        raise ValueError(f'run summary differs from campaign result: {run}')
    acceptance_path = run / 'run-acceptance.json'
    if acceptance_path.exists():
        acceptance = read(acceptance_path)
        if (not acceptance.get('complete') or not acceptance.get('all_proof_hashes_rechecked')
                or acceptance.get('records') != summary.get('records')
                or acceptance.get('proofs') != summary.get('proofs')):
            raise ValueError(f'invalid acceptance record: {run}')
        for name, artifact in acceptance['files'].items():
            path = run / name
            if (path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(run.resolve())
                    or path.stat().st_size != artifact['bytes'] or sha256(path) != artifact['sha256']):
                raise ValueError(f'accepted evidence changed: {path}')
        if retained_files(run) != acceptance['files']:
            raise ValueError(f'accepted evidence inventory changed: {run}')
    else:
        checked_proof_directories(run, summary.get('records', 0))
        items = cleanup_evidence(run, check_all_proofs=True)
        copy_representatives(run, items)
        files = retained_files(run)
        acceptance = {'complete': True, 'accepted_unix_ns': time.time_ns(),
                      'records': summary['records'], 'proofs': summary['proofs'],
                      'validation_wall_seconds': time.monotonic() - validation_started,
                      'validation_start_unix_ns': validation_start_ns,
                      'validation_end_unix_ns': time.time_ns(),
                      'validation_process_cpu_seconds': time.process_time()-validation_cpu_start,
                      'all_proof_hashes_rechecked': True, 'files': files,
                      'scope': 'independent verification, negative checks and complete per-proof SHA-256 coverage; generation timing is already complete'}
        write(acceptance_path, acceptance)
    directories = checked_proof_directories(run, acceptance['records'])
    receipt_path = run / 'cleanup-receipt.json'
    if receipt_path.exists() and read(receipt_path).get('complete') and not (run / 'proofs').exists():
        return read(receipt_path)
    cleanup_started = time.monotonic()
    cleanup_cpu_start = time.process_time()
    receipt = {'complete': False, 'run': run.name, 'started_unix_ns': time.time_ns(),
               'acceptance_sha256': sha256(acceptance_path), 'expected_original_bin_files': 10 * acceptance['records'],
               'kept': sorted({str(Path(name).parent) for name in acceptance['files'] if name.startswith('representative/')}),
               'negative': 'invalid-proof/proof.bin and public.bin retained',
               'scope': 'only raw proof/public files of this accepted run; failed runs and all inputs remain intact'}
    write(receipt_path, receipt)
    removed = 0
    # No recursive delete: each path was checked above against the fixed output
    # layout. Missing files/directories are valid after an interrupted cleanup.
    for directory in directories:
        for name in ('proof.bin', 'public.bin'):
            path = directory / name
            if path.exists():
                path.unlink()
                removed += 1
        directory.rmdir()
    if (run / 'proofs').exists():
        (run / 'proofs').rmdir()
    receipt.update(complete=True, finished_unix_ns=time.time_ns(),
                   deleted_bin_files=removed,
                   reclaimed_original_bin_files=receipt['expected_original_bin_files'],
                   deleted_bin_files_this_attempt=removed,
                   already_absent_bin_files=receipt['expected_original_bin_files']-removed,
                   cleanup_process_cpu_seconds=time.process_time()-cleanup_cpu_start,
                   cleanup_wall_seconds=time.monotonic() - cleanup_started,
                   available_bytes_after_cleanup=shutil.disk_usage(run).free)
    write(receipt_path, receipt)
    return receipt


def retain_representatives(run):
    return finalize_run(run)


def validate_multi_evidence(root, entry):
    name, summary = entry['name'], entry['summary']
    local = finalize_run(root/'multi/gpu-shard/runs'/name, summary['gpu_shard'])
    remote = read(root/'multi'/f'labf-{name}-acceptance.json')
    cleanup = read(root/'multi'/f'{name}-cleanup.json')
    if (not remote.get('complete') or not remote['acceptance'].get('complete')
            or not remote['acceptance'].get('all_proof_hashes_rechecked')
            or not remote['cleanup'].get('complete') or not cleanup.get('complete')
            or cleanup['gpu'] != local or cleanup['labf'] != remote['cleanup']
            or remote['verification'] != summary['labf_shard']['verification']
            or remote['cleanup']['acceptance_sha256'] != remote['acceptance_sha256']):
        raise ValueError('multi-host acceptance or cleanup missing/inconsistent')
    for file, key in [('summary.json','summary_sha256'),('verification.json','verification_sha256')]:
        if remote['acceptance']['files'][file]['sha256'] != remote[key]:
            raise ValueError('labf accepted evidence hash mismatch: '+file)


def delete_proofs(root, state, accepted):
    if not accepted:
        return {'deleted': False, 'reason': 'campaign is not accepted; proofs were not deleted'}
    successful = {entry['name'] for entry in state.get('runs', [])}
    deleted = []
    skipped = []
    candidates = list((root / 'runs').glob('*'))
    multi_runs = root / 'multi' / 'gpu-shard' / 'runs'
    if multi_runs.is_dir():
        candidates.extend(multi_runs.glob('*'))
    for run in sorted(candidates):
        if not run.is_dir() or run.name not in successful:
            skipped.append({'run': run.name, 'reason': 'not a successful state entry'})
            continue
        summary = run / 'summary.json'
        if not summary.is_file() or not read(summary).get('complete'):
            skipped.append({'run': run.name, 'reason': 'summary missing or incomplete'})
            continue
        deleted.append(retain_representatives(run))
    return {'deleted': True, 'runs': deleted, 'skipped': skipped,
            'labf_note': 'labf proofs are remote; clean them separately after verifying the remote summary'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--delete-proofs', action='store_true')
    parser.add_argument('--yes', action='store_true')
    parser.add_argument('--finalize-run', help='accept and reclaim one verified run, including a labf shard')
    parser.add_argument('--expected-summary-sha256')
    args = parser.parse_args()
    root = args.root.resolve()
    if args.finalize_run:
        if not args.yes or not args.expected_summary_sha256:
            parser.error('--finalize-run requires --yes and --expected-summary-sha256')
        name = args.finalize_run
        if not re.fullmatch(r'[A-Za-z0-9_-][A-Za-z0-9_.-]*', name):
            parser.error('run must be a single safe directory name')
        run = root/'runs'/name
        if run.is_symlink() or run.resolve().parent != (root/'runs').resolve():
            parser.error('run is outside the experiment directory')
        if sha256(run/'summary.json') != args.expected_summary_sha256:
            raise ValueError('summary hash mismatch; raw proofs preserved')
        print(json.dumps(finalize_run(run)), flush=True)
        return
    state = read(root / 'campaign-100k.json')
    import run_ved_100k
    summary = run_ved_100k.summarise(root, state)
    accepted, details = acceptance(state, summary)
    if accepted:
        try:
            for entry in state['runs']:
                if entry['mode'] in ('cpu', 'gpu'):
                    finalize_run(root / 'runs' / entry['name'], entry['summary'])
                elif entry['mode'] == 'multi':
                    validate_multi_evidence(root,entry)
        except Exception as error:
            accepted = details['accepted'] = False
            details['campaign_complete'] = False
            details['evidence_validation_error'] = repr(error)
    try:
        value = manifest(root, accepted, details['campaign_complete'])
    except ValueError as error:
        # Do not leave an old successful verdict as the latest report after a
        # retained artifact was changed. Keep its exact bytes for investigation.
        previous = root/'evidence-manifest.json'
        if previous.exists():
            backup = root/f'evidence-manifest-before-rejection-{time.time_ns()}.json'
            with backup.open('xb') as target:
                target.write(previous.read_bytes());target.flush();os.fsync(target.fileno())
        accepted = details['accepted'] = details['campaign_complete'] = False
        details['evidence_validation_error'] = repr(error)
        value = {'complete':False,'campaign_complete':False,'root':str(root),'files':{},
                 'evidence_validation_error':repr(error)}
    value['acceptance'] = details
    value['summary'] = summary
    write(root / 'evidence-manifest.json', value)
    if args.delete_proofs:
        if not accepted:
            raise SystemExit('refusing to delete proofs: campaign is not accepted')
        if not args.yes:
            raise SystemExit('--delete-proofs requires --yes')
        deleted = delete_proofs(root, state, accepted)
        value = manifest(root, accepted, details['campaign_complete'])
        value['acceptance'] = details
        value['summary'] = summary
        value['deleted_proofs'] = deleted
        write(root / 'evidence-manifest.json', value)
    print(json.dumps({
        'complete': accepted,
        'campaign_complete': details['campaign_complete'],
        'groups': {mode: {'count': item['count'], 'mean': item['mean'],
                          'min': item['min'], 'max': item['max'],
                          'verification_seconds': item.get('verification_seconds')}
                   for mode, item in summary['groups'].items()},
        'skipped': summary['skipped'],
        'failures': details['failures'],
        'evidence_validation_error': details.get('evidence_validation_error'),
        'manifest_files': len(value['files']),
        'deleted_proofs': value.get('deleted_proofs'),
    }, indent=2), flush=True)
    if not accepted:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
