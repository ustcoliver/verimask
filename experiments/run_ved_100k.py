"""Run the 100k VED campaign: CPU, CPU+GPU, and optional two-machine CPU+3GPU.

The multi-machine mode is deliberately non-preemptive.  It runs only when all
three GPUs pass three idle probes and the labf shard has been staged; otherwise
it records a skip and leaves the GPUs untouched.  CPU and single-GPU modes
continue independently.
"""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shlex
import shutil
import socket
import subprocess
import sys
import time

import run_ved_100k_case as case
import ved_campaign_runtime as runtime
import ved_gpu_guard as guard


PREFERRED_GPU = None


class RemoteStopError(RuntimeError):
    """The labf controller could not be confirmed stopped; abort the campaign."""


DRIVER_FILES = ('select_ved_100k.py', 'select_ved_request.py', 'prepare_ved_100k.py',
                'run_ved_100k_case.py', 'run_ved_100k.py',
                'report_ved_100k.py', 'sample_ved_cpu_memory.py',
                'ved_campaign_runtime.py', 'ved_gpu_guard.py', 'ved_shared_ro.py',
                'run_ved_shared_ro.py', 'output_paths.py')


def read(path):
    return json.loads(Path(path).read_text())


def write(path, value):
    runtime.write(path, value)


def sha256(path):
    import hashlib
    digest = hashlib.sha256()
    with Path(path).open('rb') as source:
        for block in iter(lambda: source.read(1 << 20), b''):
            digest.update(block)
    return digest.hexdigest()


def all_gpus_idle(cards, path):
    probes = {card['uuid']: [] for card in cards}
    reasons = {}
    for probe in range(3):
        for card in cards:
            uuid = card['uuid']
            try:
                sample = guard.snapshot(uuid)
                probes[uuid].append(sample)
                reason = guard.busy_reason(sample)
                if reason:
                    reasons.setdefault(uuid, []).append(reason)
            except Exception as error:
                reasons.setdefault(uuid, []).append(repr(error))
        if probe < 2:
            time.sleep(.25)
    complete = all(len(probes[card['uuid']]) == 3 and not reasons.get(card['uuid'])
                   for card in cards)
    value = {
        'complete': complete,
        'policy': 'Three idle probes per GPU; no compute processes, <=256 MiB, <=5% utilization. No waiting, killing or GPU switching.',
        'cards': cards,
        'probes': probes,
        'reasons': reasons,
    }
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    write(path, value)
    return complete, value


def single_gpu(path, uuid=None):
    try:
        reserved = uuid or os.environ.get('GPU_LEASE_UUID')
        if reserved:
            if uuid is None and not os.environ.get('GPU_LEASE_CGROUP'):
                raise RuntimeError('reserved GPU requires GPU_LEASE_CGROUP')
            cards = [card for card in guard.inventory() if card['uuid'] == reserved]
            if len(cards) != 1:
                raise RuntimeError('reserved GPU is unavailable; no fallback')
            guard.require_idle(reserved, path)
            choice = read(path)
            choice['selected_device'] = cards[0]
            choice['leased_uuid'] = reserved
            write(path, choice)
            return cards[0]
        choice = guard.choose_idle_gpu(PREFERRED_GPU, path)
    except (guard.GPUOccupancyError, RuntimeError) as error:
        write(path.with_name(path.stem + '-error.json'), {'complete': False, 'error': repr(error)})
        return None
    return choice['selected_device']


def check_shards(selection_path, shards_dir):
    """Bind every shard to its contiguous slice of the frozen full selection."""
    selection = read(selection_path)
    manifest = read(shards_dir / 'shards.json')
    parent_sha = sha256(selection_path)
    count = len(selection['records'])
    if (not manifest.get('complete') or manifest.get('count') != count
            or manifest.get('parent_selection_sha256') != parent_sha
            or not manifest.get('shards')):
        raise ValueError('shards do not refer to the frozen full selection')
    offset = 0
    for index, item in enumerate(manifest['shards']):
        path = shards_dir / item['path']
        size = item['records']
        if (item['index'] != index or item['offset'] != offset or size < 1
                or offset + size > count or sha256(path) != item['sha256']):
            raise ValueError(f'invalid contiguous shard or SHA-256: {index}')
        value = read(path)
        metadata = {'index': index, 'offset': offset, 'records': size,
                    'parent_selection_sha256': parent_sha}
        if (value.get('shard') != metadata
                or value.get('records') != selection['records'][offset:offset + size]
                or any(value.get(key) != selection.get(key)
                       for key in ('schema', 'roots', 'roots_sha256', 'request', 'input_index_sha256'))):
            raise ValueError(f'shard differs from its parent selection: {index}')
        offset += size
    if offset != count:
        raise ValueError('shards omit records from the full selection')
    return manifest


def check_root(args):
    root = args.root.resolve()
    if not (root / 'selection.json').is_file():
        raise SystemExit(f'missing selection: {root / "selection.json"}')
    selection = read(root / 'selection.json')
    if len(selection.get('records', [])) != args.records:
        raise SystemExit(f'selection has {len(selection.get("records", []))} records, expected {args.records}')
    prepared = list((root / 'prepared').glob('*.gob'))
    if len(prepared) != args.records:
        raise SystemExit(f'prepared has {len(prepared)} files, expected {args.records}')
    for name in ('record-prove', 'setup'):
        if not (root / name).exists():
            raise SystemExit(f'missing {root / name}')
    for name in (('record-prove-gpu', 'icicle') if any(mode in ('gpu', 'multi') for mode in args.modes) else ()):
        if not (root / name).exists():
            raise SystemExit(f'missing GPU runtime {root / name}')
    shards = check_shards(root / 'selection.json', args.shards_dir) \
        if (args.shards_dir / 'shards.json').is_file() else None
    if shards is not None:
        for item in shards['shards']:
            selection_path = args.shards_dir / item['path']
            prepared_path = args.prepared_root / f"prepared-{item['index']:02d}"
            if not selection_path.is_file() or not prepared_path.is_dir():
                raise SystemExit(f'missing staged shard {item["index"]}')
            if len(list(prepared_path.glob('*.gob'))) != item['records']:
                raise SystemExit(f'shard {item["index"]} prepared count mismatch')
    return shards


def make_gpu_shard_root(root, prepared_root, shards_dir, shard, out):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    selection = shards_dir / shard['path']
    target = out / 'selection.json'
    if target.is_file():
        if sha256(target) != shard['sha256']:
            raise SystemExit(f'existing shard selection differs: {target}')
    else:
        shutil.copy2(selection, target)
    prepared = out / 'prepared'
    if not prepared.exists():
        prepared.symlink_to(prepared_root / f"prepared-{shard['index']:02d}", target_is_directory=True)
    for name in ('setup', 'record-prove', 'record-prove-gpu', 'icicle', 'topology.json'):
        if name == 'topology.json' and not (root / name).exists():
            continue
        link = out / name
        if not link.exists():
            link.symlink_to(root / name, target_is_directory=(root / name).is_dir())
    (out / 'plans').mkdir(exist_ok=True)
    (out / 'runs').mkdir(exist_ok=True)
    return out


def labf_check(host, labf_root, shard, timeout=30):
    labf_root = Path(labf_root)
    checks = [
        f'test -f {shlex.quote(str(labf_root / "run_ved_100k_case.py"))}',
        f'test -f {shlex.quote(str(labf_root / "ved_campaign_runtime.py"))}',
        f'test -f {shlex.quote(str(labf_root / "sample_ved_cpu_memory.py"))}',
        f'test -x {shlex.quote(str(labf_root / "record-prove"))}',
        f'test -f {shlex.quote(str(labf_root / "selection.json"))}',
        f'test -f {shlex.quote(str(labf_root / "setup" / "setup.json"))}',
    ]
    command = ' && '.join(checks) + \
              f' && test "$(find {shlex.quote(str(labf_root / "prepared"))} -maxdepth 1 -name "*.gob" | wc -l)" -eq {shard["records"]}'
    hash_check = ('import hashlib,pathlib,sys; '
                  'sys.exit(hashlib.sha256(pathlib.Path(sys.argv[1]).read_bytes()).hexdigest()!=sys.argv[2])')
    command += (f' && python3 -c {shlex.quote(hash_check)} '
                f'{shlex.quote(str(labf_root / "selection.json"))} {shlex.quote(shard["sha256"])}')
    try:
        result = subprocess.run(['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=15',
                                 host, command], capture_output=True, text=True, timeout=timeout)
    except (subprocess.SubprocessError, OSError) as error:
        return f'labf check failed: {error!r}'
    if result.returncode:
        return f'labf staging incomplete or selection differs: {result.stderr.strip() or result.stdout.strip()}'
    return None


def remote_running(host, labf_root, name=None, timeout=15):
    script = '''import os, sys
root = sys.argv[1].encode()
name = sys.argv[2].encode()
run_out = (sys.argv[1] + '/runs/' + sys.argv[2]).encode()
for pid in os.listdir('/proc'):
    if not pid.isdigit():
        continue
    try:
        argv = [value for value in open(f'/proc/{pid}/cmdline', 'rb').read().split(b'\\0') if value]
    except OSError:
        continue
    if any(value.endswith((b'run_ved_100k_case.py', b'ved_multi_remote.py')) for value in argv):
        has_root = any(argv[index] == b'--root' and index + 1 < len(argv) and argv[index + 1] == root
                       for index in range(len(argv)))
        has_name = any(argv[index] == b'--name' and index + 1 < len(argv) and argv[index + 1] == name
                       for index in range(len(argv)))
        if has_root and (not name or has_name):
            print(pid)
            raise SystemExit(0)
    if any(value.endswith((b'record-prove', b'record-prove-gpu')) for value in argv):
        has_out = any(argv[index] == b'-out' and index + 1 < len(argv)
                      and (argv[index + 1] == run_out if name else
                           argv[index + 1].startswith(root + b'/runs/'))
                      for index in range(len(argv)))
        if has_out:
            print(pid)
            raise SystemExit(0)
raise SystemExit(1)
'''
    command = f'python3 - {shlex.quote(str(labf_root))} {shlex.quote(name or "")}'
    try:
        result = subprocess.run(
            ['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10', host, command],
            input=script, capture_output=True, text=True, timeout=timeout)
    except (subprocess.SubprocessError, OSError):
        return None
    if result.returncode == 0:
        return True
    if result.returncode == 1:
        return False
    return None


def stop_labf(args, labf_process, name):
    stop_file = str(Path(args.labf_root) / f'STOP-{name}')
    stop_error = None
    try:
        subprocess.run(
            ['ssh', '-o', 'BatchMode=yes', args.labf_host, 'touch', stop_file],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30, check=True)
    except BaseException as error:
        stop_error = repr(error)
    try:
        labf_process.wait(timeout=args.stop_timeout)
    except subprocess.TimeoutExpired:
        labf_process.terminate()
        try:
            labf_process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            labf_process.kill()
            labf_process.wait()
    running = None
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        running = remote_running(args.labf_host, args.labf_root, name)
        if running is False:
            break
        time.sleep(1)
    return stop_error, running


def run_single_case(root, label, records, name, plan_path, timeout, gpu_uuids=None):
    summary = case.run_case(root, label, records, name, plan_path,
                            gpu_uuids=gpu_uuids, timeout=timeout)
    finalize_single_case(root, name, summary)
    return summary


def finalize_single_case(root, name, summary):
    import report_ved_100k as report
    try:
        receipt = report.finalize_run(root / 'runs' / name, summary)
    except Exception as error:
        raise runtime.UnsafeToContinue(f'Run {name} failed acceptance or cleanup; stop and preserve its files: {error}') from error
    print(json.dumps({'run': name, 'accepted': True, 'proof_cleanup_complete': receipt['complete']}), flush=True)


def finalize_multi_case(root, name, summary, args, shards):
    """Each host retains verified hashes before deleting its own raw proofs."""
    import report_ved_100k as report
    if summary.get('labf_host') != args.labf_host or Path(summary.get('labf_root', '')) != Path(args.labf_root):
        raise runtime.UnsafeToContinue('remote host/root differs from the frozen campaign; cleanup refused')
    for key, shard in zip(['gpu_shard', 'labf_shard'], shards['shards']):
        value = summary[key]
        if (value.get('records') != shard['records'] or value.get('proofs') != 5*shard['records']
                or value.get('selection_sha256') != shard['sha256'] or not value.get('complete')):
            raise runtime.UnsafeToContinue('completed multi shard differs from frozen selection; cleanup refused')
    script = '''import hashlib,json,sys
from pathlib import Path
root=Path(sys.argv[1]);sys.path.insert(0,str(root))
import report_ved_100k as report
run=root/'runs'/sys.argv[2]
expected=json.loads(sys.argv[3])
cleanup=report.finalize_run(run,expected)
def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
print(json.dumps({'complete':True,'summary_sha256':sha(run/'summary.json'),
 'verification_sha256':sha(run/'verification.json'),'verification':report.read(run/'verification.json'),
 'acceptance_sha256':sha(run/'run-acceptance.json'),'acceptance':report.read(run/'run-acceptance.json'),
 'cleanup':cleanup,'cleanup_sha256':sha(run/'cleanup-receipt.json')}))
'''
    try:
        local = report.finalize_run(root / 'multi/gpu-shard/runs' / name, summary['gpu_shard'])
        command = 'python3 -B - ' + ' '.join(shlex.quote(str(v)) for v in
                    (summary['labf_root'], name, json.dumps(summary['labf_shard'])))
        result = subprocess.run(['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=15',
                                 summary['labf_host'], command], input=script, capture_output=True,
                                text=True, timeout=7200)
        if result.returncode:
            raise RuntimeError('labf evidence acceptance failed: '+result.stderr[-3000:])
        remote = json.loads(result.stdout)
        if (not remote['complete'] or not remote['cleanup']['complete']
                or not remote['acceptance']['all_proof_hashes_rechecked']
                or remote['verification'] != summary['labf_shard']['verification']):
            raise ValueError('labf verification or cleanup differs from measured summary')
        if remote['acceptance']['files']['summary.json']['sha256'] != remote['summary_sha256']:
            raise ValueError('labf summary hash is not pinned by acceptance')
        if remote['acceptance']['files']['verification.json']['sha256'] != remote['verification_sha256']:
            raise ValueError('labf verification hash is not pinned by acceptance')
        write(root / 'multi' / f'labf-{name}-acceptance.json', remote)
        write(root / 'multi' / f'{name}-cleanup.json', {'complete': True, 'gpu': local, 'labf': remote['cleanup']})
    except Exception as error:
        raise runtime.UnsafeToContinue(f'Two-host acceptance/cleanup failed for {name}; preserve all evidence: {error}') from error


def previous_run(root, mode, base, args):
    if not args.resume:
        return None
    found = multi_completed(root, base) if mode == 'multi' else completed_attempt(root, base)
    if found and mode == 'gpu':
        label = getattr(args, 'single_gpu_label', case.DEFAULT_SINGLE_GPU_LABEL)
        if found[1].get('label', label) != label:
            raise RuntimeError('refusing to mix different single-GPU schedulers')
    return found


def run_mode(root, args, state, mode, shards, cards):
    """One recovery, failure and state-writing path for all execution modes."""
    for repeat in range(1, args.repeats+1):
        base = f'{mode}-r{repeat}'
        try:
            found = previous_run(root, mode, base, args)
            if found:
                name, summary = found
                if mode == 'multi':finalize_multi_case(root,name,summary,args,shards)
                else:finalize_single_case(root,name,summary)
            else:
                if mode == 'multi':
                    if args.records > 4096:
                        raise runtime.UnsafeToContinue('Formal multi-GPU launch is blocked until a calibrated three-GPU profile and atomic three-card lease are integrated; use a new small calibration bundle first')
                    if shards is None or len(shards['shards']) != 2:
                        state['skipped'].append({'mode': mode, 'repeat': repeat, 'reason': 'multi requires two continuous staged shards'})
                        break
                    reason = labf_check(args.labf_host, args.labf_root, shards['shards'][1])
                    if reason:
                        state['skipped'].append({'mode': mode, 'repeat': repeat, 'reason': reason})
                        break
                    if remote_running(args.labf_host, args.labf_root) is not False:
                        raise RemoteStopError('labf has unconfirmed or active campaign workers')
                    available, value = all_gpus_idle(cards, root/'multi'/f'gpu-availability-r{repeat}.json')
                    if not available:
                        state['skipped'].append({'mode':mode,'repeat':repeat,'reason':'GPU resources unavailable','gpu_reasons':value['reasons']})
                        break
                    name = multi_run_name(root, base, shards['shards'][0]['records'])
                    summary = multi_run(root, args, shards, [c['uuid'] for c in cards], repeat, name)
                    finalize_multi_case(root, name, summary,args,shards)
                else:
                    name = run_name(root, base, args.records)
                    uuids = None
                    label = getattr(args, 'cpu_label', 'cpu')
                    if mode == 'gpu':
                        selected = single_gpu(root/f'gpu-selection-r{repeat}.json', getattr(args, 'gpu_uuid', None))
                        if selected is None:
                            state['skipped'].append({'mode':mode,'repeat':repeat,'reason':'no idle GPU'})
                            break
                        uuids = [selected['uuid']]
                        label = getattr(args,'single_gpu_label',case.DEFAULT_SINGLE_GPU_LABEL)
                    plan_path = case.plan(root,args.records,f'100k-{name}')
                    summary = run_single_case(root,label,args.records,name,plan_path,args.timeout,gpu_uuids=uuids)
            record_completed(state,mode,repeat,name,summary)
            write(root/'campaign-100k.json',state)
        except guard.GPUOccupancyError as error:
            state['skipped'].append({'mode':mode,'repeat':repeat,'reason':str(error)})
            break
        except (runtime.UnsafeToContinue, RemoteStopError, runtime.CampaignInterrupted) as error:
            state['failures'].append({'mode':mode,'repeat':repeat,'error':repr(error),'abort':True})
            write(root/'campaign-100k.json',state)
            raise
        except Exception as error:
            state['failures'].append({'mode':mode,'repeat':repeat,'error':repr(error)})
            break
    write(root/'campaign-100k.json',state)


def multi_completed(root, base):
    multi_dir = root / 'multi'
    if not multi_dir.is_dir():
        return None
    candidates = [multi_dir / f'{base}.json'] + sorted(multi_dir.glob(f'{base}-a*.json'))
    for path in reversed(candidates):
        if path.is_file():
            value = read(path)
            if value.get('complete'):
                return path.stem, value
    return None


def multi_run_name(root, base, records):
    for attempt in [base] + [f'{base}-a{index}' for index in range(2, 100)]:
        run_dir = root / 'multi' / 'gpu-shard' / 'runs' / attempt
        plan = root / 'multi' / 'gpu-shard' / 'plans' / f'm{records}-100k-{attempt}.json'
        if not run_dir.exists() and not plan.exists():
            return attempt
    raise RuntimeError(f'too many multi attempts for {base}')


def multi_run(root, args, shards, gpu_uuids, repeat, name):
    shard_gpu, shard_labf = shards['shards'][0], shards['shards'][1]
    if shard_gpu['records'] + shard_labf['records'] != args.records:
        raise ValueError('shard sizes do not sum to the campaign record count')
    gpu_root = make_gpu_shard_root(root, args.prepared_root, args.shards_dir, shard_gpu,
                                   root / 'multi' / 'gpu-shard')
    tag = f'100k-{name}'
    gpu_plan = case.plan(gpu_root, shard_gpu['records'], tag)
    start_at = time.time() + args.start_delay
    stop_file = str(Path(args.labf_root) / f'STOP-{name}')
    subprocess.run(
        ['ssh', '-o', 'BatchMode=yes', args.labf_host, 'rm', '-f', stop_file],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30, check=False)
    labf_command = (
        f'cd {shlex.quote(str(args.labf_root))} && '
        f'python3 -u {shlex.quote(str(Path(args.labf_root) / "run_ved_100k_case.py"))} '
        f'--root {shlex.quote(str(args.labf_root))} --label {shlex.quote(getattr(args,"labf_cpu_label","cpu-96x1"))} '
        f'--records {shard_labf["records"]} --name {name} --make-plan {tag} '
        f'--start-at {start_at:.3f} --timeout {args.timeout} '
        f'--stop-file {shlex.quote(stop_file)}')
    labf_log = (root / 'multi' / f'labf-{name}.log').open('wb')
    labf_process = subprocess.Popen(
        ['ssh', '-o', 'BatchMode=yes', args.labf_host, labf_command],
        stdout=labf_log, stderr=subprocess.STDOUT)
    gpu_summary = None
    try:
        try:
            gpu_summary = case.run_case(
                gpu_root, getattr(args, 'multi_gpu_label', 'gpu3'), shard_gpu['records'], name, gpu_plan,
                gpu_uuids=gpu_uuids, timeout=args.timeout, start_at=start_at)
        except BaseException as gpu_error:
            stop_error, running = stop_labf(args, labf_process, name)
            if running is not False:
                raise RemoteStopError(
                    f'labf controller {name} did not exit after GPU failure; '
                    f'stop_error={stop_error}; remote_running={running}') from gpu_error
            raise
        try:
            labf_code = labf_process.wait(timeout=args.timeout + 300)
        except BaseException as wait_error:
            stop_error, running = stop_labf(args, labf_process, name)
            if running is not False:
                raise RemoteStopError(
                    f'labf controller {name} did not exit after wait failure; '
                    f'stop_error={stop_error}; remote_running={running}') from wait_error
            if isinstance(wait_error, subprocess.TimeoutExpired):
                raise RuntimeError(
                    f'labf shard {name} timed out; stop was confirmed') from wait_error
            raise
    finally:
        labf_log.close()
    if labf_code:
        # A failed SSH client does not establish that its remote children exited.
        if remote_running(args.labf_host, args.labf_root, name) is not False:
            stop_error, running = stop_labf(args, labf_process, name)
            if running is not False:
                raise RemoteStopError(
                    f'labf processes {name} remain after SSH exit {labf_code}; '
                    f'stop_error={stop_error}; remote_running={running}')
        raise RuntimeError(f'labf shard failed with {labf_code}; see {root / "multi" / f"labf-{name}.log"}')
    remote_summary = Path(args.labf_root) / 'runs' / name / 'summary.json'
    result = subprocess.run(
        ['ssh', '-o', 'BatchMode=yes', args.labf_host, 'cat', str(remote_summary)],
        capture_output=True, text=True, timeout=120)
    if result.returncode:
        raise RuntimeError(f'cannot read labf summary: {result.stderr.strip()}')
    labf_summary = json.loads(result.stdout)
    for item, shard in ((gpu_summary, shard_gpu), (labf_summary, shard_labf)):
        if (item.get('complete') is not True or item.get('records') != shard['records']
                or item.get('proofs') != 5 * shard['records']
                or item.get('selection_sha256') != shard['sha256']):
            raise RuntimeError('completed shard does not match its frozen selection')
    start = min(gpu_summary['scheduled_start_unix_ns'], labf_summary['scheduled_start_unix_ns'])
    end = max(gpu_summary['generation_end_unix_ns'], labf_summary['generation_end_unix_ns'])
    verification_starts = [item for item in
                           (gpu_summary.get('verification_start_unix_ns'),
                            labf_summary.get('verification_start_unix_ns')) if item]
    verification_ends = [item for item in
                         (gpu_summary.get('verification_end_unix_ns'),
                          labf_summary.get('verification_end_unix_ns')) if item]
    batch_start = min(verification_starts) if verification_starts else None
    batch_end = max(verification_ends) if verification_ends else None
    value = {
        'complete': True,
        'label': 'multi',
        'records': args.records,
        'gpu_records': shard_gpu['records'],
        'labf_records': shard_labf['records'],
        'gpu_uuids': gpu_uuids,
        'start_at_unix': start_at,
        'overall_wall_seconds': (end - start) / 1e9,
        'gpu_shard': gpu_summary,
        'labf_shard': labf_summary,
        'labf_host': args.labf_host,
        'labf_root': str(args.labf_root),
        'proofs': 5 * args.records,
    }
    if batch_start is not None and batch_end is not None:
        value['verification_batch_start_unix_ns'] = batch_start
        value['verification_batch_end_unix_ns'] = batch_end
        value['verification_batch_wall_seconds'] = (batch_end - batch_start) / 1e9
    write(root / 'multi' / f'{name}.json', value)
    return value


def run_name(root, base, records=None):
    for name in [base] + [f'{base}-a{attempt}' for attempt in range(2, 100)]:
        candidate = root / 'runs' / name
        plans = root / 'plans'
        existing_plan = (plans / f'm{records}-100k-{name}.json').exists() if records is not None else \
            any(plans.glob(f'm*-100k-{name}.json'))
        if not candidate.exists() and not existing_plan:
            return name
    raise RuntimeError(f'too many attempts for {base}')


def summarise(root, state):
    groups = {}
    for entry in state['runs']:
        groups.setdefault(entry['mode'], []).append(entry)
    summary = {'complete': state.get('complete', False), 'records': state['records'],
               'repeats': state['repeats'], 'modes': state['modes'],
               'storage_policy': state.get('storage_policy'),
               'proof_retention': state.get('proof_retention'),
               'skipped': state['skipped'], 'groups': {}}
    for mode, entries in groups.items():
        if mode == 'multi':
            walls = [entry['summary']['overall_wall_seconds'] for entry in entries]
        else:
            walls = [entry['summary']['generation_wall_seconds'] for entry in entries]
        values = case.summarise(walls)
        values['runs'] = [entry['name'] for entry in entries]
        values['proofs'] = sum(entry['summary']['proofs'] for entry in entries)
        values['gpu_uuids'] = entries[-1]['summary'].get('gpu_uuids')
        if mode == 'multi':
            gpu_values, labf_values, batch_values = [], [], []
            for entry in entries:
                value = entry['summary']
                if 'verification_wall_seconds' in value.get('gpu_shard', {}):
                    gpu_values.append(value['gpu_shard']['verification_wall_seconds'])
                if 'verification_wall_seconds' in value.get('labf_shard', {}):
                    labf_values.append(value['labf_shard']['verification_wall_seconds'])
                if 'verification_batch_wall_seconds' in value:
                    batch_values.append(value['verification_batch_wall_seconds'])
            values['verification_seconds'] = {
                'gpu': case.summarise(gpu_values),
                'labf': case.summarise(labf_values),
                'batch': case.summarise(batch_values),
            }
        else:
            verification = [entry['summary']['verification_wall_seconds']
                            for entry in entries
                            if 'verification_wall_seconds' in entry['summary']]
            if verification:
                values['verification_seconds'] = case.summarise(verification)
        summary['groups'][mode] = values
    prepare_summary = root / 'prepare' / 'prepare-summary.json'
    if prepare_summary.is_file():
        summary['preparation_wall_seconds'] = read(prepare_summary).get('wall_seconds')
    write(root / 'summary.json', summary)
    for multi, filename in [(False,'summary.csv'),(True,'summary-multi.csv')]:
        lines = ['mode,repeats,mean_seconds,sample_sd_seconds,min_seconds,max_seconds']
        for mode, values in summary['groups'].items():
            if (mode == 'multi') != multi:continue
            lines.append(f"{mode},{values['count']},{values['mean']},{values['sample_sd']},"
                         f"{values['min']},{values['max']}")
        (root / filename).write_text('\n'.join(lines) + '\n')
    return summary


def stage_driver(root):
    source_dir = Path(__file__).resolve().parent
    driver = root / 'driver'
    driver.mkdir(exist_ok=True)
    manifest = {}
    for name in DRIVER_FILES:
        source = source_dir / name
        if not source.is_file():
            raise SystemExit(f'missing driver script: {source}')
        target = driver / name
        if target.exists():
            if sha256(target) != sha256(source):
                raise SystemExit(f'driver script changed in the frozen root: {target}')
        else:
            shutil.copy2(source, target)
        manifest[name] = sha256(target)
    path = driver / 'driver-manifest.json'
    value = {'files': manifest}
    if path.exists():
        if read(path) != value:
            raise SystemExit(f'driver manifest differs from frozen scripts: {path}')
    else:
        write(path, value)


def environment(root, args, cards):
    commands = {}
    for command in (['uname', '-a'], ['lscpu']) + ((['nvidia-smi'],) if cards else ()):
        result = subprocess.run(command, capture_output=True, text=True)
        commands[' '.join(command)] = {'returncode': result.returncode,
                                       'stdout': result.stdout, 'stderr': result.stderr}
    path = root / 'environment-before.json'
    if path.exists():
        path = root / f'environment-check-{time.time_ns()}.json'
    write(path, {
        'hostname': socket.gethostname(),
        'utc': datetime.now(timezone.utc).isoformat(),
        'records': args.records,
        'repeats': args.repeats,
        'modes': args.modes,
        'gpu_cards': cards,
        'commands': commands,
    })


def completed_attempt(root, base):
    run_root = root / 'runs'
    if not run_root.is_dir():
        return None
    candidates = [run_root / base] + sorted(run_root.glob(base + '-a*'))
    for path in reversed(candidates):
        summary = path / 'summary.json'
        if summary.is_file():
            value = read(summary)
            if value.get('complete'):
                return path.name, value
    return None


def record_completed(state, mode, repeat, name, summary):
    state['runs'] = [entry for entry in state['runs']
                     if not (entry.get('mode') == mode and entry.get('repeat') == repeat)]
    state['runs'].append({'mode': mode, 'repeat': repeat, 'name': name, 'summary': summary})
    state['failures'] = [entry for entry in state['failures']
                         if not (entry.get('mode') == mode and entry.get('repeat') == repeat)]
    state['skipped'] = [entry for entry in state['skipped']
                        if not (entry.get('mode') == mode
                                and entry.get('repeat') in (None, repeat))]


def execute(args):
    import fcntl
    root = args.root.resolve()
    lock_path = root.parent / (root.name + '.lock')
    # Acquire ownership before writing drivers, environment or campaign state.
    with lock_path.open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        runtime.check_no_workers(root)
        runtime.check_storage(root)
        return execute_locked(args)


def execute_locked(args):
    root = args.root.resolve()
    args.root = root
    args.shards_dir = args.shards_dir.resolve()
    args.prepared_root = args.prepared_root.resolve()
    args.modes = [value.strip() for value in args.modes.split(',') if value.strip()]
    unknown = [value for value in args.modes if value not in ('multi', 'gpu', 'cpu')]
    if unknown:
        raise SystemExit(f'unknown modes: {unknown}')
    if args.records < 1 or args.repeats < 1:
        raise SystemExit('records and repeats must be positive')
    single_label = getattr(args, 'single_gpu_label', case.DEFAULT_SINGLE_GPU_LABEL)
    state_path = root / 'campaign-100k.json'
    state = None
    if not args.dry_run and state_path.exists():
        if not args.resume:
            raise SystemExit(f'campaign already exists; use --resume or a new --root: {state_path}')
        state = read(state_path)
        if state['records'] != args.records or state['repeats'] != args.repeats or state['modes'] != args.modes:
            raise SystemExit('resume settings differ from the frozen campaign')
        if 'gpu' in args.modes and state.get('single_gpu_label', 'gpu1') != single_label:
            raise SystemExit('resume single-GPU scheduler differs; use a new result directory')
        if 'cpu' in args.modes and state.get('cpu_label', 'cpu') != getattr(args, 'cpu_label', 'cpu'):
            raise SystemExit('resume CPU scheduler differs; use a new result directory')
        if 'gpu' in args.modes and state.get('gpu_uuid') != getattr(args, 'gpu_uuid', None):
            raise SystemExit('resume GPU UUID differs; use a new result directory')
    shards = check_root(args)
    stage_driver(root)
    cards = guard.inventory() if any(mode in ('gpu', 'multi') for mode in args.modes) else []
    environment(root, args, cards)
    if args.dry_run:
        available, value = all_gpus_idle(cards, root / 'dry-run-gpu-availability.json')
        print(json.dumps({'root': str(root), 'records': args.records,
                          'prepared_files': len(list((root / 'prepared').glob('*.gob'))),
                          'shards': [item['records'] for item in shards['shards']] if shards else None,
                          'three_gpus_idle': available,
                          'gpu_reasons': value['reasons']}, indent=2), flush=True)
        return

    if state is None:
        state = {'complete': False, 'root': str(root), 'records': args.records,
                 'repeats': args.repeats, 'modes': args.modes,
                 'storage_policy': case.STORAGE_POLICY,
                 'proof_retention': 'accept and reclaim each CPU/GPU run; retain representatives, negative proof and all evidence; preserve failed runs',
                 'started_unix': time.time(), 'runs': [], 'skipped': [], 'failures': []}
        if 'gpu' in args.modes:
            state['single_gpu_label'] = single_label
            state['gpu_uuid'] = getattr(args, 'gpu_uuid', None)
        if 'cpu' in args.modes:
            state['cpu_label'] = getattr(args, 'cpu_label', 'cpu')
        write(state_path, state)

    # A resumed run must cease to advertise the previous completion status.
    state['complete'] = False
    state['status'] = 'running'
    write(state_path, state)

    for mode in args.modes:
        run_mode(root, args, state, mode, shards, cards)

    state['status'] = runtime.campaign_status(state)
    state['complete'] = state['status'] == 'complete'
    state['finished_unix'] = time.time()
    write(state_path, state)
    summary = summarise(root, state)
    print(json.dumps(summary, indent=2), flush=True)
    if state['status'] == 'failed':
        raise RuntimeError('campaign has failed runs; inspect campaign-100k.json')
    if not state['complete']:
        raise runtime.PartialCampaign('campaign is incomplete; skipped or missing runs remain')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--records', type=int, default=100000)
    parser.add_argument('--repeats', type=int, default=3)
    parser.add_argument('--modes', default='cpu')
    parser.add_argument('--cpu-label', choices=['cpu', 'cpu-96x1', 'cpu-48x2'], default='cpu')
    parser.add_argument('--single-gpu-label', choices=['gpu1', 'gpu1-local', 'gpu1-shared-ro-1t', 'gpu1-shared-ro-2t'], default=case.DEFAULT_SINGLE_GPU_LABEL)
    parser.add_argument('--gpu-uuid', help='Explicit allocated GPU; do not select another card')
    parser.add_argument('--shards-dir', type=Path)
    parser.add_argument('--prepared-root', type=Path)
    parser.add_argument('--labf-host', help='Explicit SSH peer for optional multi mode')
    parser.add_argument('--labf-root', type=Path)
    parser.add_argument('--labf-cpu-label', choices=['cpu-96x1','cpu-48x2','cpu'], default='cpu-96x1')
    parser.add_argument('--start-delay', type=float, default=180)
    parser.add_argument('--stop-timeout', type=float, default=180)
    parser.add_argument('--timeout', type=float, default=7200)
    parser.add_argument('--resume', action='store_true')
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args()
    args.root = runtime.output_directory(args.root)
    profile = runtime.topology(args.root)
    runtime.check_cpu_topology(profile)
    os.sched_setaffinity(0, profile['coordinator_cpus'])
    args.shards_dir = (args.shards_dir or args.root / 'shards').resolve()
    args.prepared_root = (args.prepared_root or args.root / 'prepare').resolve()
    if 'multi' in args.modes.split(',') and (not args.labf_host or not args.labf_root):
        parser.error('multi mode requires --labf-host and --labf-root')
    if args.labf_root is not None and not args.labf_root.is_absolute():
        parser.error('--labf-root must be an absolute path on the peer')
    runtime.cli(execute, args)


if __name__ == '__main__':
    main()
