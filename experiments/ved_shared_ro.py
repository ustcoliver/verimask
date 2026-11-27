"""Audit exact ownership of dynamically claimed RO tasks, without proving keys."""
import json
from pathlib import Path
import struct


def read(path):
    return json.loads(Path(path).read_text())


def audit_shared_ro(run, records, plan_sha256):
    run = Path(run)
    config = read(run / 'configuration.json')
    specs = {spec['id']: spec for spec in config['workers']}
    if len(specs) != len(config['workers']):
        raise ValueError('duplicate scheduler worker ID')
    meta = read(run / 'ro-queue-meta.json')
    if meta != {'version': 1, 'records': records, 'plan_sha256': plan_sha256}:
        raise ValueError('RO queue identity differs from plan')
    if (run / 'ro-queue-next.bin').read_bytes() != struct.pack('<Q', records):
        raise ValueError('RO queue was not fully claimed')
    claimed = {worker: {} for worker in specs}
    cursor = 0
    first_claim = {}
    for line in (run / 'ro-claims.jsonl').read_text().splitlines():
        claim = json.loads(line)
        worker = claim['worker']
        if worker not in specs:
            raise ValueError('claim from unknown worker')
        spec = specs[worker]
        expected_backend = 'gpu' if spec['gpu'] else 'cpu'
        first, end = claim['first'], claim['end']
        if (claim['backend'] != expected_backend or first != cursor
                or not first < end <= records or end - first > spec['shared_ro']['chunk']
                or claim['unix_ns'] <= 0):
            raise ValueError('invalid, duplicated, or noncontiguous RO claim')
        first_claim.setdefault(worker, claim['unix_ns'])
        for record in range(first, end):
            claimed[worker][record] = claim['unix_ns']
        cursor = end
    if cursor != records:
        raise ValueError('missing RO claims')
    counts = {'cpu': 0, 'gpu': 0}
    input_ns = claim_ns = 0
    cpu_ch_end = 0
    worker_counts = {}
    first_cpu_claim = None
    first_gpu_claim = None
    workers = [read(path) for path in sorted(run.glob('worker-*.json'))]
    if len(workers) != len(specs) or {w['id'] for w in workers} != set(specs):
        raise ValueError('scheduler worker coverage differs')
    for worker in workers:
        identity = worker['id']
        spec = specs[identity]
        actual_ro = [item for item in worker['items'] if item['slot'] == -1]
        actual_ch = [(item['record'], item['slot']) for item in worker['items'] if item['slot'] >= 0]
        wanted_ch = [] if spec['gpu'] else [(t['record'], t['slot']) for t in spec['tasks']]
        if sorted(actual_ch) != sorted(wanted_ch):
            raise ValueError('CH ownership differs from frozen specification')
        info = worker['shared_ro']
        backend = 'gpu' if spec['gpu'] else 'cpu'
        if (not worker['complete'] or info['backend'] != backend
                or info['records'] != len(actual_ro)
                or len(actual_ro) != len(claimed[identity])
                or {item['record'] for item in actual_ro} != set(claimed[identity])):
            raise ValueError('RO completion differs from claimed ownership')
        for item in actual_ro:
            if item['end_unix_ns'] < claimed[identity][item['record']]:
                raise ValueError('RO completed before being claimed')
        if not spec['gpu']:
            if (any(item['end_unix_ns'] > info['ch_end_unix_ns'] for item in worker['items'] if item['slot'] >= 0)
                    or first_claim.get(identity, info['ch_end_unix_ns']) < info['ch_end_unix_ns']):
                raise ValueError('CPU claimed RO before completing its CH work')
            cpu_ch_end = max(cpu_ch_end, info['ch_end_unix_ns'])
        counts[backend] += len(actual_ro)
        if identity in first_claim:
            if backend == 'cpu':
                first_cpu_claim = min(first_cpu_claim or first_claim[identity], first_claim[identity])
            else:
                first_gpu_claim = min(first_gpu_claim or first_claim[identity], first_claim[identity])
        worker_counts[str(identity)] = len(actual_ro)
        input_ns += info['input_read_decode_ns']
        claim_ns += info['claim_ns']
    if sum(counts.values()) != records:
        raise ValueError('incomplete CPU/GPU RO coverage')
    return {'complete': True, 'records': records, 'cpu_ro': counts['cpu'], 'gpu_ro': counts['gpu'],
            'worker_ro_counts': worker_counts, 'cpu_ch_end_unix_ns': cpu_ch_end,
            'first_cpu_ro_claim_unix_ns': first_cpu_claim, 'first_gpu_ro_claim_unix_ns': first_gpu_claim,
            'input_read_decode_seconds': input_ns / 1e9, 'queue_claim_seconds': claim_ns / 1e9,
            'policy': 'fixed CPU affinity and threads; CPU finishes CH then claims RO; GPU claims RO from START; no retries within an attempt',
            'generation_includes_dynamic_input_and_queue_time': True}
