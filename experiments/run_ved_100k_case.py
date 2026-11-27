"""Run one 100k-scale VED CH/RO batch and verify every proof.

Labels:
  cpu   - 48 mixed workers x 2 logical CPUs, no GPU
  gpu1  - one GPU for RO, 80 CH workers (paper GPU configuration)
  gpu3  - three GPUs for RO, 48 CH workers (distributed-machine GPU shard)

This runner is a scale-up of run_ved_subset_gpu.py.  It keeps the same
plan/worker/verify protocol, but uses an explicit root, larger timeouts and a
linear-time per-record summary.  It never selects, waits for, or kills another
user's GPU process; the caller must ensure the requested GPUs are idle.
"""
import argparse
import hashlib
import json
import math
import os
import re
from pathlib import Path
import shutil
import statistics as stats
import subprocess
import time

from sample_ved_cpu_memory import CpuMemorySampler
import ved_campaign_runtime as runtime
from ved_campaign_runtime import run_command, stop_processes


NODES = list(runtime.topology()['cpu_nodes'].values())
PHYSICAL = sum(NODES, [])
CPUS = [v for core in PHYSICAL for v in (core, core + runtime.topology()['smt_offset'])]
BUDGET = runtime.topology()['logical_cpu_budget']
DEFAULT_SINGLE_GPU_LABEL = 'gpu1-shared-ro-1t'

CONFIGS = {
    'cpu': {'kind': 'cpu'},
    'cpu-96x1': {'kind': 'cpu', 'cpu_procs': 1},
    'cpu-48x2': {'kind': 'cpu', 'cpu_procs': 2},
    'gpu1': {'kind': 'gpu', 'ro_per_gpu': 8, 'ro_procs': 2, 'ch_procs': 1, 'window': 12},
    'gpu3': {'kind': 'gpu', 'ro_per_gpu': 8, 'ro_procs': 2, 'ch_procs': 1, 'window': 12, 'local_numa': True},
    'gpu3-4ro': {'kind': 'gpu', 'ro_per_gpu': 4, 'ro_procs': 2, 'ch_procs': 1, 'window': 12, 'local_numa': True},
    'gpu1-local': {'kind': 'gpu', 'ro_per_gpu': 8, 'ro_procs': 2, 'ch_procs': 1,
                   'window': 12, 'local_numa': True},
    'gpu1-shared-ro-1t': {'kind': 'gpu', 'ro_per_gpu': 8, 'ro_procs': 2, 'ch_procs': 1,
                          'window': 12, 'shared_ro': True, 'cpu_chunk': 1, 'gpu_chunk': 4, 'local_numa': True},
    'gpu1-shared-ro-2t': {'kind': 'gpu', 'ro_per_gpu': 8, 'ro_procs': 2, 'ch_procs': 2,
                          'window': 12, 'shared_ro': True, 'cpu_chunk': 1, 'gpu_chunk': 4, 'local_numa': True},
}

GIB = 1 << 30
STORAGE_POLICY = {'before_run_bytes': 70 * GIB, 'before_export_bytes': 60 * GIB,
                  'active_floor_bytes': 50 * GIB, 'poll_seconds': 5,
                  'active_floor_inodes': 100000}


class StorageGuard:
    """Check this filesystem without changing worker or sampler settings."""
    def __init__(self, root, records, name):
        self.root, self.records, self.name = Path(root), records, name
        self.out, self.last_poll = None, 0
        self.minimum_available_bytes = None
        self.initial = self.check('before-run', STORAGE_POLICY['before_run_bytes'],
                                  18 * records + STORAGE_POLICY['active_floor_inodes'])

    def attach(self, out):
        self.out = Path(out)
        self.record(self.initial)

    def record(self, value):
        path = (self.out / 'storage-checks.jsonl') if self.out else (self.root / 'storage-events.jsonl')
        with path.open('a') as target:
            target.write(json.dumps(value) + '\n')

    def check(self, phase, minimum_bytes, minimum_inodes):
        inodes = None
        if hasattr(os, 'statvfs'):
            fs = os.statvfs(self.root)
            available = fs.f_bavail * fs.f_frsize
            if fs.f_files:
                inodes = fs.f_favail
        else:
            available = shutil.disk_usage(self.root).free
        passed = available >= minimum_bytes and (inodes is None or inodes >= minimum_inodes)
        value = {'unix_ns': time.time_ns(), 'run': self.name, 'phase': phase,
                 'available_bytes': available, 'minimum_bytes': minimum_bytes,
                 'available_inodes': inodes, 'minimum_inodes': minimum_inodes, 'passed': passed}
        self.minimum_available_bytes = available if self.minimum_available_bytes is None else \
            min(self.minimum_available_bytes, available)
        self.last_poll = time.monotonic()
        self.record(value)
        if not passed:
            raise runtime.UnsafeToContinue('Insufficient storage; preserve this attempt and stop: ' + json.dumps(value))
        return value

    def poll(self, phase, before_export=False):
        if not before_export and time.monotonic() - self.last_poll < STORAGE_POLICY['poll_seconds']:
            return
        minimum = STORAGE_POLICY['before_export_bytes'] if before_export else STORAGE_POLICY['active_floor_bytes']
        self.check(phase, minimum, STORAGE_POLICY['active_floor_inodes'])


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


def allocate_cpu(n, procs=2, profile=None):
    profile = profile or runtime.topology()
    cpus = [c for cores in profile['cpu_nodes'].values() for core in cores for c in (core, core+profile['smt_offset'])]
    if procs not in (1, 2):
        raise ValueError('CPU calibration supports one or two logical CPUs per proof')
    count = len(cpus) // procs
    if len(cpus) != count * procs:
        raise AssertionError('CPU budget changed')
    tasks = [{'record': record, 'slot': -2} for record in range(n)]
    workers = []
    for index in range(count):
        mine = tasks[index::count]
        if not mine:
            raise ValueError('each worker needs at least one record')
        workers.append({'id': index, 'role': 'mixed', 'gate': 'START.json',
                        'tasks': mine, 'cpus': cpus[index * procs:(index + 1) * procs],
                        'procs': procs, 'gpu': False})
    flat = [cpu for worker in workers for cpu in worker['cpus']]
    if len(flat) != len(set(flat)) or len(flat) != len(cpus):
        raise AssertionError('CPU allocation is not a disjoint 96-CPU budget')
    return workers


def allocate_gpu(n, uuids, ro_per_gpu=8, ro_procs=2, ch_procs=1, numa_node=1, *, numa_nodes=None, profile=None):
    profile = profile or runtime.topology()
    nodes = {int(node): cores for node, cores in profile['cpu_nodes'].items()}
    physical = [c for cores in nodes.values() for c in cores]
    offset = profile['smt_offset']
    if not uuids:
        raise ValueError('GPU UUIDs are required')
    ro_count = len(uuids) * ro_per_gpu
    ro_cpu_count = ro_count * ro_procs
    if ro_procs != 2:
        raise ValueError('GPU host workers require two SMT siblings in this profile')
    numa_nodes = numa_nodes or {uuid: numa_node for uuid in uuids}
    selected, card_cpus = [], {}
    for uuid in uuids:
        near = [core for core in nodes.get(numa_nodes.get(uuid), []) if core not in selected]
        if len(near) < ro_per_gpu:
            raise ValueError(f'insufficient local CPU cores for GPU {uuid}; choose a new NUMA/worker profile')
        local = near[:ro_per_gpu]; selected.extend(local)
        card_cpus[uuid] = [c for core in local for c in (core, core+offset)]
    rest = [core for core in physical if core not in selected]
    ch_count = len(rest) * 2 // ch_procs
    ch_tasks = [{'record': record, 'slot': slot}
                for record in range(n) for slot in range(4)]
    ro_tasks = [{'record': record, 'slot': -1} for record in range(n)]
    ch_cpus = [value for core in rest for value in (core, core + offset)]
    workers = []
    for index in range(ch_count):
        mine = ch_tasks[index::ch_count]
        if not mine:
            raise ValueError('each CH worker needs at least one proof')
        workers.append({'id': len(workers), 'role': 'ch', 'gate': 'START.json',
                        'tasks': mine, 'cpus': ch_cpus[index * ch_procs:(index + 1) * ch_procs],
                        'procs': ch_procs, 'gpu': False})
    for index in range(ro_count):
        mine = ro_tasks[index::ro_count]
        if not mine:
            raise ValueError('each RO worker needs at least one proof')
        uuid = uuids[index % len(uuids)]
        workers.append({'id': len(workers), 'role': 'ro', 'gate': 'START.json',
                        'tasks': mine, 'cpus': card_cpus[uuid][(index // len(uuids))*ro_procs:(index // len(uuids)+1)*ro_procs],
                        'procs': ro_procs, 'gpu': True, 'gpu_uuid': uuid,
                        'gpu_index': uuids.index(uuid), 'device': 0})
    flat = [cpu for worker in workers for cpu in worker['cpus']]
    if len(flat) != len(set(flat)) or len(flat) != profile['logical_cpu_budget']:
        raise AssertionError('GPU CPU allocation is not a disjoint 96-CPU budget')
    if len(workers) != ch_count + ro_count:
        raise AssertionError('worker count mismatch')
    return workers


def base(root, mode, out, plan):
    return [str(root / 'record-prove'), '-mode', mode,
            '-selection', str(root / 'selection.json'),
            '-setup', str(root / 'setup'),
            '-prepared', str(root / 'prepared'),
            '-out', str(out), '-plan', str(plan)]


def allocate_shared_ro(n, uuids, config, numa_node=1, profile=None):
    if len(uuids) != 1:
        raise ValueError('shared RO scheduling requires exactly one GPU')
    specs = allocate_gpu(n, uuids, config['ro_per_gpu'], config['ro_procs'], config['ch_procs'], numa_node, profile=profile)
    for spec in specs:
        if not spec['gpu']:
            spec['role'] = 'ch-ro'
        spec['shared_ro'] = {'records': n,
                             'chunk': config['gpu_chunk'] if spec['gpu'] else config['cpu_chunk']}
    return specs


def plan(root, n, tag):
    path = root / 'plans' / f'm{n}-{tag}.json'
    path.parent.mkdir(exist_ok=True)
    result = run_command(base(root, 'plan', root, path) + ['-records', str(n)], timeout=3600)
    result.check_returncode()
    return path


def worker_resources(pids):
    rss = 0
    for pid in pids:
        try:
            fields = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()
            rss += int(fields[21]) * os.sysconf('SC_PAGE_SIZE')
        except (FileNotFoundError, ProcessLookupError):
            pass
    return rss


def record_completion(items, epoch, n):
    end_by_record = {}
    for item in items:
        record = item['record']
        end = item['end_unix_ns']
        if end > end_by_record.get(record, 0):
            end_by_record[record] = end
    missing = [record for record in range(n) if record not in end_by_record]
    if missing:
        raise ValueError(f'missing record completion for {len(missing)} records')
    return [(end_by_record[record] - epoch) / 1e9 for record in range(n)]


def summarise(values):
    return {
        'count': len(values),
        'mean': stats.mean(values) if values else None,
        'sample_sd': stats.stdev(values) if len(values) > 1 else 0.0,
        'min': min(values) if values else None,
        'max': max(values) if values else None,
    }


def write_environment(out, root, label, config, uuids):
    commands = {}
    for command in (['uname', '-a'], ['lscpu'], ['python3', '--version']):
        result = subprocess.run(command, capture_output=True, text=True)
        commands[' '.join(command)] = {'returncode': result.returncode,
                                       'stdout': result.stdout, 'stderr': result.stderr}
    if uuids:
        result = subprocess.run(['nvidia-smi'], capture_output=True, text=True)
        commands['nvidia-smi'] = {'returncode': result.returncode,
                                  'stdout': result.stdout, 'stderr': result.stderr}
    selection = read(root / 'selection.json')
    value = {
        'label': label,
        'config': config,
        'gpu_uuids': uuids,
        'hostname': os.uname().nodename if hasattr(os, 'uname') else '',
        'commands': commands,
        'selection_sha256': sha256(root / 'selection.json'),
        'setup_sha256': sha256(root / 'setup' / 'setup.json') if (root / 'setup' / 'setup.json').is_file() else None,
        'prepared_files': len(list((root / 'prepared').glob('*.gob'))),
        'allocation_cpus': runtime.topology(root)['logical_cpu_budget'],
        'request': selection.get('request'),
        'request_composition': {
            'constraint_hash_proofs_per_record': 4,
            'root_obfuscation_proofs_per_record': 1,
            'constraint_objects': ['vehicle-type attribute', 'speed', 'latitude', 'longitude'],
            'note': 'the four CH objects are three record fields plus one vehicle-type attribute; no payment-commitment proof is generated',
        },
        'measurement_scope': 'proof generation after input/key loading and warmup; preparation, loading, independent verification, export, signatures, communication and on-chain steps are outside generation_wall_seconds',
    }
    write(out / 'environment.json', value)


def run_verifier(argv, timeout, stop_file, env, log, storage_guard=None, resource_out=None, cpus=None):
    if stop_file is not None and Path(stop_file).exists():
        raise RuntimeError(f'stop file observed before verification: {stop_file}')
    process = subprocess.Popen(argv, stdout=log, stderr=subprocess.STDOUT, env=env)
    deadline = time.monotonic() + timeout
    sampler = None
    try:
        if resource_out is not None:
            resource_out.mkdir()
            sampler = CpuMemorySampler(resource_out,[{'id':0,'role':'independent-verifier','pid':process.pid,'cpus':cpus}],cpus)
            sampler.sample('independent-verification',force=True)
        while True:
            if sampler:sampler.sample('independent-verification')
            code = process.poll()
            if code is not None:
                return code
            if storage_guard:
                storage_guard.poll('independent-verification')
            if stop_file is not None and Path(stop_file).exists():
                stop_processes([process], grace=30)
                raise RuntimeError(f'stop file observed during verification: {stop_file}')
            if time.monotonic() > deadline:
                stop_processes([process], grace=30)
                raise RuntimeError('independent verifier timeout')
            time.sleep(.2)
    finally:
        try:
            stop_processes([process], grace=5)
        finally:
            if sampler:sampler.close('complete' if process.returncode == 0 else 'failed')


def allocate_case(root, label, n, gpu_uuids, profile):
    config = dict(CONFIGS[label])
    if config['kind'] == 'gpu' and profile.get('gpu_workers') is not None:
        config['ro_per_gpu'] = profile['gpu_workers']
    if config['kind'] == 'cpu':
        if (root / 'topology.json').exists():
            specs = allocate_cpu(n, config.get('cpu_procs', 2), profile)
        else:
            specs = allocate_cpu(n, config['cpu_procs']) if 'cpu_procs' in config else allocate_cpu(n)
        uuids = []
    else:
        if not gpu_uuids:
            raise ValueError(f'{label} requires GPU UUIDs')
        if label.startswith('gpu1') and len(gpu_uuids) != 1:
            raise ValueError('gpu1 requires exactly one GPU UUID')
        if label.startswith('gpu3') and len(gpu_uuids) != 3:
            raise ValueError('gpu3 requires exactly three GPU UUIDs')
        numa = 1
        node_map = None
        if config.get('local_numa'):
            import ved_gpu_guard as guard
            cards = {c['uuid']:c for c in guard.inventory()}
            if any(uuid not in cards or str(cards[uuid]['numa_node']) not in profile['cpu_nodes'] for uuid in gpu_uuids):
                raise RuntimeError('cannot match selected GPU to recorded CPU topology')
            node_map = {uuid:cards[uuid]['numa_node'] for uuid in gpu_uuids}
            numa = node_map[gpu_uuids[0]]
        specs = (allocate_shared_ro(n, gpu_uuids, config, numa, profile) if config.get('shared_ro') else
                 allocate_gpu(n, gpu_uuids, config['ro_per_gpu'], config['ro_procs'], config['ch_procs'], numa, numa_nodes=node_map, profile=profile))
        uuids = list(gpu_uuids)
    return specs, uuids, config


def launch_gpu_monitors(root, out, uuids, monitors, handles):
    if uuids:
        for index, uuid in enumerate(uuids):
            handle = (out / f'gpu-{index}.csv').open('w')
            handles.append(handle)
            monitor = subprocess.Popen(
                ['nvidia-smi', '-i', uuid,
                 '--query-gpu=timestamp,index,uuid,power.draw,utilization.gpu,'
                 'memory.used,clocks.current.sm,temperature.gpu',
                 '--format=csv', '-lms', '200'],
                stdout=handle, stderr=subprocess.STDOUT)
            monitors.append(monitor)


def launch_workers(root, out, plan_path, specs, config, processes, handles, commands):
    for spec in specs:
        spec_path = out / f"spec-{spec['id']:03d}.json"
        write(spec_path, spec)
        argv = ['taskset', '-c', ','.join(map(str, spec['cpus']))] + \
               base(root, 'worker', out, plan_path) + ['-spec', str(spec_path)]
        binary = root / ('record-prove-gpu' if spec.get('gpu') else 'record-prove')
        argv[3] = str(binary)
        handle = (out / f"worker-{spec['id']:03d}.log").open('wb')
        handles.append(handle)
        env = {**os.environ, 'GOMAXPROCS': str(spec['procs']), 'GOGC': '100',
               'CUDA_VISIBLE_DEVICES': spec.get('gpu_uuid', '')}
        if spec.get('gpu'):
            env.update({
                'ICICLE_BACKEND_INSTALL_DIR': str(root / 'icicle' / 'lib' / 'backend'),
                'LD_LIBRARY_PATH': str(root / 'icicle' / 'lib') + ':' + os.environ.get('LD_LIBRARY_PATH', ''),
                'ICICLE_MSM_MAX_WINDOW': str(config.get('window', 12)),
            })
        process = subprocess.Popen(argv, env=env, stdout=handle, stderr=subprocess.STDOUT)
        processes.append(process)
        commands.append({
            'argv': argv, 'pid': process.pid, 'role': spec['role'],
            'gomaxprocs': spec['procs'], 'gogc': 100,
            'gpu_uuid': spec.get('gpu_uuid'),
            'binary_sha256': sha256(binary),
            'env': {key: env[key] for key in
                    ('GOMAXPROCS', 'GOGC', 'CUDA_VISIBLE_DEVICES',
                     'ICICLE_BACKEND_INSTALL_DIR', 'LD_LIBRARY_PATH',
                     'ICICLE_MSM_MAX_WINDOW') if key in env},
        })
        write(out/'launch.json', {'complete':len(processes)==len(specs),'unix_ns':time.time_ns(),
                                 'controller_pid':os.getpid(),'commands':commands})


def monitor_workers(out, specs, processes, cpu_memory, storage_guard, timeout, start_at, stop_file, launch_started, progress):
    deadline = time.monotonic() + timeout
    start_at_ns = None if start_at is None else int(float(start_at) * 1e9)
    epoch = None
    loading_wall_seconds = None
    phase = 'load_and_warmup'
    samples = []
    progress['phase'] = phase
    cpu_memory.sample(phase, force=True)

    def release(name):
        target = time.time_ns() + 100_000_000
        write(out / name, {'start_unix_ns': target})
        return target

    while True:
        storage_guard.poll(phase)
        if stop_file is not None and Path(stop_file).exists():
            raise RuntimeError(f'stop file observed: {stop_file}')
        codes = [process.poll() for process in processes]
        failed = [{'id': spec['id'], 'role': spec['role'], 'exit': code,
                   'log': f"worker-{spec['id']:03d}.log"}
                  for spec, code in zip(specs, codes)
                  if code is not None and code != 0]
        if failed:
            raise RuntimeError('worker failed: ' + json.dumps(failed))
        ready = all((out / f"ready-{spec['id']:03d}.json").exists() for spec in specs)
        done = [(out / f"generated-{spec['id']:03d}.json").exists() for spec in specs]
        if epoch is None and ready:
            if loading_wall_seconds is None:
                loading_wall_seconds = time.monotonic() - launch_started
                progress['loading_end_unix_ns'] = time.time_ns()
            if start_at_ns is None or time.time_ns() >= start_at_ns:
                epoch = release('START.json')
                phase = 'generation'
        if epoch is not None and all(done) and phase == 'generation':
            storage_guard.poll('before-export', before_export=True)
            progress['export_start_unix_ns'] = release('EXPORT.json')
            phase = 'verify_and_export'
        samples.append({'unix_ns': time.time_ns(), 'phase': phase,
                        'rss_bytes': worker_resources([process.pid for process in processes])})
        cpu_memory.sample(phase)
        progress['phase'] = phase
        if all(code is not None for code in codes):
            if epoch is None or not all(done):
                raise RuntimeError('worker exited before completing the START/generation barriers')
            break
        if time.monotonic() > deadline:
            raise RuntimeError('case timeout')
        time.sleep(.02)
    cpu_memory.sample(phase, force=True)
    progress.update(epoch=epoch, loading_wall_seconds=loading_wall_seconds, samples=samples, export_end_unix_ns=time.time_ns())


def verify_case(root, out, plan_path, timeout, stop_file, storage_guard, profile):
    cpu_list = [c for cores in profile['cpu_nodes'].values() for core in cores for c in (core, core+profile['smt_offset'])]
    verify_argv = ['taskset', '-c', ','.join(map(str, cpu_list)),
                   str(root / 'record-prove')] + base(root, 'verify', out, plan_path)[1:] + ['-verify-workers', str(profile['verification_workers'])]
    verification_start_unix_ns = time.time_ns()
    verify_started = time.monotonic()
    with (out / 'independent-verify.log').open('wb') as handle:
        verify_code = run_verifier(
            verify_argv, timeout, stop_file,
            {**os.environ, 'GOMAXPROCS': str(len(cpu_list)), 'GOGC': '100'}, handle, storage_guard,
            resource_out=out/'verification-resources',cpus=cpu_list)
    verification_wall_seconds = time.monotonic() - verify_started
    verification_end_unix_ns = time.time_ns()
    if verify_code:
        raise RuntimeError('independent verifier failed')
    return {'verification_start_unix_ns': verification_start_unix_ns, 'verification_end_unix_ns': verification_end_unix_ns, 'verification_wall_seconds': verification_wall_seconds}


def collect_case(root, out, label, n, uuids, plan_path, specs, config, progress, verified, storage_guard):
    epoch, loading_wall_seconds, samples = progress['epoch'], progress['loading_wall_seconds'], progress['samples']
    verification_start_unix_ns = verified['verification_start_unix_ns']
    verification_end_unix_ns = verified['verification_end_unix_ns']
    verification_wall_seconds = verified['verification_wall_seconds']
    workers = [read(out / f"worker-{spec['id']:03d}.json") for spec in specs]
    if not all(worker['complete'] for worker in workers):
        raise RuntimeError('worker did not complete')
    if not all(worker['num_cpu'] == worker['gomaxprocs'] == spec['procs']
               for worker, spec in zip(workers, specs)):
        raise RuntimeError('worker CPU accounting mismatch')
    items = [item for worker in workers for item in worker['items']]
    if len(items) != 5 * n or sum(item['kind'] == 'RO' for item in items) != n:
        raise RuntimeError('proof count mismatch')
    end = max(worker['generation_end_unix_ns'] for worker in workers)
    wall = (end - epoch) / 1e9
    per_record = record_completion(items, epoch, n)
    types = {
        kind: {
            'count': sum(item['kind'] == kind for item in items),
            'assignment_seconds': sum(item['assignment_ns'] for item in items
                                      if item['kind'] == kind) / 1e9,
            'witness_seconds': sum(item['witness_ns'] for item in items
                                   if item['kind'] == kind) / 1e9,
            'prove_seconds': sum(item['prove_ns'] for item in items
                                 if item['kind'] == kind) / 1e9,
        }
        for kind in ('CH', 'RO')
    }
    batch_plan = read(plan_path)
    requests = batch_plan.get('requests') or [batch_plan['request']]
    result = {
        'complete': True,
        'label': label,
        'records': n,
        'proofs': 5 * n,
        'storage_policy': STORAGE_POLICY,
        'minimum_available_bytes_observed': storage_guard.minimum_available_bytes,
        'independent_requests': len(requests),
        'request_record_counts': [request['records'] for request in requests],
        'gpu_uuids': uuids,
        'loading_wall_seconds': loading_wall_seconds,
        'generation_wall_seconds': wall,
        'records_per_second': n / wall,
        'record_completion_p50_seconds': stats.median(per_record),
        'record_completion_p95_seconds': sorted(per_record)[math.ceil(.95 * n) - 1],
        'generation_process_cpu_seconds': sum(worker['generation_cpu_seconds'] for worker in workers),
        'generation_peak_rss_gib_sampled': max(
            sample['rss_bytes'] for sample in samples if sample['phase'] == 'generation') / 2 ** 30,
        'types': types,
        'verification': read(out / 'verification.json'),
        'verification_wall_seconds': verification_wall_seconds,
        'verification_start_unix_ns': verification_start_unix_ns,
        'verification_end_unix_ns': verification_end_unix_ns,
        'measurement_scope': 'proof generation after input/key loading and warmup; preparation, loading, independent verification, export, signatures, communication and on-chain steps are outside generation_wall_seconds',
        'request_composition': {
            'constraint_hash_proofs_per_record': 4,
            'root_obfuscation_proofs_per_record': 1,
            'constraint_objects': ['vehicle-type attribute', 'speed', 'latitude', 'longitude'],
        },
        'compile_calls': 0,
        'setup_calls': 0,
        'scheduled_start_unix_ns': epoch,
        'generation_end_unix_ns': end,
        'selection_sha256': sha256(root / 'selection.json'),
        'plan_sha256': sha256(plan_path),
        'prepared_files': len(list((root / 'prepared').glob('*.gob'))),
    }
    phases = {
        'load_and_warmup': (progress['loading_start_unix_ns'], progress.get('loading_end_unix_ns',epoch)),
        'wait_start': (progress.get('loading_end_unix_ns',epoch),epoch),
        'generation': (epoch, end),
        'verify_and_export': (progress['export_start_unix_ns'], progress['export_end_unix_ns']),
        'independent_verification': (verification_start_unix_ns, verification_end_unix_ns),
    }
    for kind in ('CH', 'RO'):
        subset = [item for item in items if item['kind'] == kind]
        # Old binaries lack start timestamps: identify the bound rather than
        # inventing a measured per-kind start time for historical artifacts.
        phases[kind] = (min(item.get('start_unix_ns', epoch) for item in subset),
                        max(item['end_unix_ns'] for item in subset))
    total = (verification_end_unix_ns-progress['loading_start_unix_ns'])/1e9
    result['phase_timeline'] = {name: {
        'start_unix_ns': start, 'end_unix_ns': finish,
        'wall_seconds': (finish-start)/1e9,
        'fraction_of_case_before_acceptance': (finish-start)/1e9/total,
    } for name, (start, finish) in phases.items()}
    result['phase_timeline_scope'] = 'CH/RO overlap; fractions are not additive. Acceptance/cleanup are separately timed in their receipts. Per-kind starts are generation bounds for binaries without item start timestamps.'
    if config.get('shared_ro'):
        from ved_shared_ro import audit_shared_ro
        schedule = audit_shared_ro(out, n, result['plan_sha256'])
        write(out / 'ro-schedule.json', schedule)
        result['shared_ro_schedule'] = schedule
        result['measurement_scope'] += '; shared RO input reads/decoding and queue claims during generation are included'
    return result


def run_case(root, label, n, name, plan_path, gpu_uuids=None, timeout=7200,
             start_at=None, resource_interval=.1, stop_file=None):
    root, plan_path = Path(root).resolve(), Path(plan_path).resolve()
    if not re.fullmatch(r'[A-Za-z0-9_-][A-Za-z0-9_.-]*',name) or (root/'runs').is_symlink():
        raise ValueError('run must be a new single directory inside root/runs')
    profile = runtime.topology(root)
    if label not in CONFIGS:
        raise ValueError(f'unknown label: {label}')
    if not plan_path.is_file():
        raise FileNotFoundError(plan_path)
    if not 1 <= n <= profile['max_records']:
        raise ValueError('records outside configured experiment limit')
    if stop_file is not None and Path(stop_file).exists():
        raise RuntimeError(f'stop file already exists: {stop_file}')
    storage_guard = StorageGuard(root, n, name)
    if os.name == 'posix':
        runtime.check_cpu_topology(profile)
        runtime.check_linux_entry(Path(__file__))
        runtime.check_linux_entry(root/'record-prove',executable=True)
    specs, uuids, config = allocate_case(root, label, n, gpu_uuids, profile)
    out = root / 'runs' / name
    out.mkdir(parents=True, exist_ok=False)
    (out / 'proofs').mkdir()
    storage_guard.attach(out)
    physical = [c for cores in profile['cpu_nodes'].values() for c in cores]
    write(out/'configuration.json', {'label':label,'records':n,'config':config,'gpu_uuids':uuids,
          'total_budget_logical_cpus':profile['logical_cpu_budget'],'physical_cpus':physical,
          'topology':profile,'workers':specs})
    write_environment(out, root, label, config, uuids)
    processes, monitors, handles, commands = [], [], [], []
    cpu_memory, generation_window = None, None
    collection_status = 'failed'
    progress = {'phase':'allocate'}
    try:
        if config.get('shared_ro'):
            run_command(base(root,'init-ro-queue',out,plan_path)+['-records',str(n)],timeout=60).check_returncode()
        launch_gpu_monitors(root,out,uuids,monitors,handles)
        launch_started = time.monotonic()
        progress['loading_start_unix_ns'] = time.time_ns()
        progress['phase'] = 'launch'
        launch_workers(root,out,plan_path,specs,config,processes,handles,commands)
        cpu_memory = CpuMemorySampler(out,
            [{'id':s['id'],'role':s['role'],'pid':p.pid,'cpus':s['cpus']} for s,p in zip(specs,processes)],
            sorted({c for spec in specs for c in spec['cpus']}),resource_interval)
        monitor_workers(out,specs,processes,cpu_memory,storage_guard,timeout,start_at,stop_file,launch_started,progress)
        progress['phase'] = 'independent-verification'
        verified = verify_case(root,out,plan_path,timeout,stop_file,storage_guard,profile)
        progress['phase'] = 'collect'
        result = collect_case(root,out,label,n,uuids,plan_path,specs,config,progress,verified,storage_guard)
        generation_window = {'start_unix_ns':result['scheduled_start_unix_ns'],'end_unix_ns':result['generation_end_unix_ns']}
        collection_status = 'complete'
        cpu_memory.close(collection_status,generation_window)
        result['cpu_memory_collection'] = 'resource-collection-summary.json'
        write(out/'resource-samples.json',progress['samples'])
        write(out/'commands.json',commands)
        write(out/'summary.json',result)
        print(json.dumps({'run':name,**{k:result[k] for k in
              ['generation_wall_seconds','records_per_second','generation_process_cpu_seconds']},
              **({'cpu_ro':result['shared_ro_schedule']['cpu_ro'],'gpu_ro':result['shared_ro_schedule']['gpu_ro']}
                 if 'shared_ro_schedule' in result else {})}),flush=True)
        return result
    except BaseException as error:
        write(out/'failure.json',{'error':repr(error),'phase':progress['phase'],'commands':commands,
              'inputs':{'selection':str(root/'selection.json'),'prepared':str(root/'prepared'),
                        'setup':str(root/'setup'),'plan':str(plan_path)}})
        raise
    finally:
        try:
            stop_processes(processes+monitors)
        finally:
            try:
                if cpu_memory:cpu_memory.close(collection_status,generation_window)
            finally:
                for handle in handles:handle.close()


def execute(args):
    uuids = None
    if args.gpu_uuids:
        uuids = [value.strip() for value in args.gpu_uuids.split(',') if value.strip()]
    plan_path = plan(args.root.resolve(), args.records, args.make_plan) if args.make_plan else args.plan
    run_case(args.root, args.label, args.records, args.name, plan_path,
             gpu_uuids=uuids, timeout=args.timeout,
             start_at=args.start_at, resource_interval=args.resource_interval,
             stop_file=args.stop_file)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--label', choices=sorted(CONFIGS), required=True)
    parser.add_argument('--records', type=int, required=True)
    parser.add_argument('--name', required=True)
    parser.add_argument('--plan', type=Path)
    parser.add_argument('--make-plan', metavar='TAG')
    parser.add_argument('--gpu-uuids', help='Comma-separated UUIDs')
    parser.add_argument('--timeout', type=float, default=7200)
    parser.add_argument('--resource-interval', type=float, default=.1)
    parser.add_argument('--start-at', type=float, help='Unix epoch for the common start gate')
    parser.add_argument('--stop-file', type=Path)
    args = parser.parse_args()
    if bool(args.plan) == bool(args.make_plan):
        raise SystemExit('specify exactly one of --plan or --make-plan')
    if args.resource_interval < .02:
        raise SystemExit('--resource-interval must be at least 0.02 seconds')
    runtime.cli(execute, args)


if __name__ == '__main__':
    main()
