"""Compare static and shared RO generation with explicit records and repeats.

The default compares 4096 records over two repeats. Small correctness checks
override records and repeats explicitly and do not establish paper performance.
"""
import argparse
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import time

import report_ved_100k as report
import run_ved_100k_case as case
import ved_campaign_runtime as runtime
import ved_gpu_guard as guard


SHARED = case.DEFAULT_SINGLE_GPU_LABEL
STATIC = 'gpu1-local'


def paired_summary(runs, repeats=2):
    if repeats < 1:
        raise ValueError('repeats must be positive')
    groups = {}
    for label in [STATIC, SHARED]:
        values = [r['summary']['generation_wall_seconds'] for r in runs if r['label'] == label]
        if len(values) != repeats:
            raise ValueError('paired comparison requires every requested run per scheduler')
        groups[label] = {'repeats': len(values), 'mean_seconds': statistics.mean(values),
                         'sample_sd_seconds': statistics.stdev(values) if len(values) > 1 else 0.}
    shared = [r['summary']['shared_ro_schedule'] for r in runs if r['label'] == SHARED]
    faster = groups[SHARED]['mean_seconds'] < groups[STATIC]['mean_seconds']
    return {'complete': True, 'groups': groups, 'shared_is_faster': faster,
            'generation_reduction_percent': 100 * (1 - groups[SHARED]['mean_seconds'] / groups[STATIC]['mean_seconds']),
            'cpu_ro_counts': [s['cpu_ro'] for s in shared], 'gpu_ro_counts': [s['gpu_ro'] for s in shared],
            'both_backends_used': all(s['cpu_ro'] > 0 and s['gpu_ro'] > 0 for s in shared),
            'scope': 'requested repeats per policy; same CPU budget, GPU UUID and NUMA placement; small counts check correctness, not paper-scale speedup'}


def check_complete_shared(summary, require_both=True):
    schedule = summary.get('shared_ro_schedule', {})
    if (summary.get('label') != SHARED or not summary.get('complete')
            or summary.get('proofs') != 5 * summary.get('records', 0)
            or not schedule.get('complete') or schedule.get('cpu_ro', -1) < 0 or schedule.get('gpu_ro', -1) < 0
            or (require_both and (schedule['cpu_ro'] == 0 or schedule['gpu_ro'] == 0))
            or schedule['cpu_ro'] + schedule['gpu_ro'] != summary['records']):
        raise ValueError('shared scheduling did not complete the required CPU/GPU RO workload')


def run_accepted(root, uuid, records, label, name):
    guard.require_idle(uuid, root / f'{name}-gpu-idle.json')
    print(json.dumps({'event': 'case_started', 'name': name, 'records': records, 'label': label, 'uuid': uuid}), flush=True)
    plan = case.plan(root, records, name)
    summary = case.run_case(root, label, records, name, plan, gpu_uuids=[uuid])
    if label == SHARED:
        check_complete_shared(summary, require_both=False)
    cleanup = report.finalize_run(root / 'runs' / name, summary)
    if not cleanup['complete']:
        raise RuntimeError('accepted proof reclamation incomplete')
    return summary


def check_frozen_evidence(root):
    state = case.read(root / 'comparison-state.json')
    if not state.get('complete') or state.get('failure'):
        raise RuntimeError('paired comparison is incomplete')
    for entry in state['runs']:
        run = root / 'runs' / entry['name']
        summary = case.read(run / 'summary.json')
        if summary != entry['summary']:
            raise RuntimeError('comparison summary differs from accepted state')
        # This verifies the pinned retained files even after raw proofs are gone.
        report.finalize_run(run, summary)
    previous = case.read(root / 'comparison-summary.json')
    current = paired_summary(state['runs'], state['repeats'])
    if any(previous.get(key) != value for key, value in current.items()):
        raise RuntimeError('comparison ranking differs from accepted runs')
    return previous


def execute(args):
    root = args.root.resolve()
    uuid = args.gpu_uuid
    if os.geteuid() == 0:
        raise RuntimeError('run the experiment as an ordinary user')
    selection = case.read(root/'selection.json')
    if not 1 <= args.records <= len(selection['records']):
        raise ValueError('records outside the prepared selection')
    subprocess.run([sys.executable, '-B', str(root / 'validate_deployment.py'), '--root', str(root)], check=True)
    frozen = case.read(root / 'deployment.json')
    if frozen.get('single_gpu_label') != SHARED:
        raise RuntimeError('deployment does not freeze the selected shared scheduler')
    state_path = root / 'comparison-state.json'
    if state_path.exists():
        raise RuntimeError('comparison attempt already exists; preserve it and use a new directory')
    state = {'complete': False, 'gpu_uuid': uuid, 'records': args.records, 'repeats': args.repeats,
             'shared_label': SHARED, 'static_label': STATIC, 'runs': [], 'started_unix_ns': time.time_ns()}
    case.write(state_path, state)
    try:
        for repeat in range(1, args.repeats+1):
            labels = [STATIC, SHARED] if repeat % 2 else [SHARED, STATIC]
            for label in labels:
                name = f"paired-r{repeat}-{'shared' if label == SHARED else 'static'}"
                summary = run_accepted(root, uuid, args.records, label, name)
                state['runs'].append({'name': name, 'label': label, 'repeat': repeat, 'summary': summary})
                case.write(state_path, state)
        value = paired_summary(state['runs'], args.repeats)
        value['gpu_uuid'] = uuid
        case.write(root / 'comparison-summary.json', value)
        state.update(complete=True, finished_unix_ns=time.time_ns())
        case.write(state_path, state)
        manifest = report.manifest(root, True, True)
        for name in ['deployment.json', 'comparison-summary.json', 'comparison-state.json']:
            p = root / name
            manifest['files'][name] = {'bytes': p.stat().st_size, 'sha256': case.sha256(p)}
        case.write(root / 'comparison-evidence.json', manifest)
        print(json.dumps({'event': 'paired_comparison_complete', **value}, indent=2), flush=True)
    except BaseException as error:
        state.update(complete=False, failure=repr(error))
        case.write(state_path, state)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--records', type=int, default=4096)
    parser.add_argument('--repeats', type=int, default=2)
    parser.add_argument('--gpu-uuid', required=True, help='Allocated idle GPU; never switch to another card')
    args = parser.parse_args()
    if args.records < 1 or args.repeats < 1:
        parser.error('records and repeats must be positive')
    args.root = runtime.output_directory(args.root)
    profile = runtime.topology(args.root)
    runtime.check_cpu_topology(profile)
    os.sched_setaffinity(0, profile['coordinator_cpus'])
    import fcntl
    with (args.root.resolve() / 'shared-run.lock').open('a') as lock, runtime.termination_signals():
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        execute(args)


if __name__ == '__main__': main()
