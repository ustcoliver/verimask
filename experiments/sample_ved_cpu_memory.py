"""Linux /proc CPU and memory collection for the VED worker CPU budget."""
import csv
import json
import os
from pathlib import Path
import time

CPU_FIELDS = ('user', 'nice', 'system', 'idle', 'iowait', 'irq', 'softirq', 'steal')


def cpu_counters(text, selected):
    # guest/guest_nice are already included in user/nice: never add them again.
    return {int(p[0][3:]): tuple(map(int, p[1:9])) for line in text.splitlines()
            if (p := line.split()) and p[0].startswith('cpu') and p[0][3:].isdigit()
            and int(p[0][3:]) in selected}


def cpu_interval(before, after):
    delta = tuple(b - a for a, b in zip(before, after))
    total = sum(delta)
    # Linux iowait can decrease. Preserve the counters and mark such intervals invalid.
    valid = total > 0 and all(v >= 0 for v in delta)
    return {'valid': valid, 'total_ticks': total,
            'busy_percent': 100 * (total - delta[3] - delta[4]) / total if valid else '',
            **{name + '_ticks': value for name, value in zip(CPU_FIELDS, delta)}}


def process_stat(text):
    # comm may contain spaces and ')'; all fields after the final ')' are numeric/state.
    p = text.rsplit(')', 1)[1].split()
    return {'cpu_ticks': int(p[11]) + int(p[12]), 'start_ticks': int(p[19]),
            'rss_pages': int(p[21]), 'vsize_bytes': int(p[20]), 'os_threads': int(p[17])}


def memory_counters(text):
    return {line.split(':', 1)[0]: int(line.split()[1]) * 1024
            for line in text.splitlines() if len(line.split()) >= 3 and line.split()[2] == 'kB'}


class CpuMemorySampler:
    def __init__(self, out, workers, cpus, interval_seconds=.1):
        if interval_seconds < .02:
            raise ValueError('CPU/memory sample interval must be at least 0.02 seconds')
        self.out, self.workers, self.cpus = Path(out), workers, set(cpus)
        self.interval, self.ticks = interval_seconds, os.sysconf('SC_CLK_TCK')
        self.page_size = os.sysconf('SC_PAGE_SIZE')
        self.previous, self.previous_workers, self.previous_phase = None, {}, None
        self.count, self.cpu_ns, self.wall_ns, self.next_sample = 0, 0, 0, 0
        self.handles, self.writers = [], {}
        self.closed = False
        topology = []
        for cpu in sorted(self.cpus):
            p = Path(f'/sys/devices/system/cpu/cpu{cpu}')
            siblings = (p / 'topology/thread_siblings_list').read_text().strip()
            topology.append({'logical_cpu': cpu,
                             'socket': int((p / 'topology/physical_package_id').read_text()),
                             'core': int((p / 'topology/core_id').read_text()),
                             'smt_siblings': siblings,
                             'numa_nodes': sorted(int(n.name[4:]) for n in p.glob('node[0-9]*')),
                             'worker_ids': [w['id'] for w in workers if cpu in w['cpus']]})
        self.topology = {c['logical_cpu']: c for c in topology}
        (self.out / 'cpu-topology.json').write_text(json.dumps({'cpus': topology,
              'physical_core_key': ['socket', 'core'], 'logical_cpus': len(topology),
              'physical_cores': len({(c['socket'], c['core']) for c in topology})}, indent=2) + '\n')
        (self.out / 'resource-collection.json').write_text(json.dumps({
            'schema': 1, 'interval_seconds_requested': interval_seconds, 'clock_ticks_per_second': self.ticks,
            'collector_affinity': sorted(os.sched_getaffinity(0)), 'workers': workers,
            'per_core_scope': 'All host tasks on the selected logical CPUs; NOT attribution to experiment workers.',
            'busy_percent': '100*(total-idle-iowait)/total; total sums the first 8 /proc/stat fields, excluding duplicated guest fields. Steal is separately retained.',
            'worker_cpu_percent': 'Process CPU seconds / monotonic elapsed seconds * 100; 100 means one logical CPU. Includes all process threads, excludes child processes.',
            'memory': 'Bytes. RSS includes shared pages and its sum is not unique physical memory. VmHWM is lifetime peak. Memory belongs to processes/the host, not CPU cores.',
            'boundaries': 'phase_from/to are coordinator observations. Use sample timestamps and the exact generation window in resource-collection-summary.json. A sample interval may straddle a boundary.',
            'cadence': 'Best effort; actual monotonic intervals recorded. Collection is synchronous on the coordinator; overhead is measured, not assumed zero.',
            'files': ['cpu-per-core.csv', 'worker-cpu-memory.csv', 'host-memory.csv']}, indent=2) + '\n')

    def row(self, name, data):
        if name not in self.writers:
            f = (self.out / name).open('x', newline='')
            self.handles.append(f)
            self.writers[name] = csv.DictWriter(f, fieldnames=list(data))
            self.writers[name].writeheader()
        self.writers[name].writerow(data)

    def sample(self, phase, force=False):
        started = time.monotonic_ns()
        if not force and started < self.next_sample:
            return
        cpu_started = time.thread_time_ns()
        stamp = {'unix_ns': time.time_ns(), 'monotonic_ns': started,
                 'phase_from': self.previous_phase or phase, 'phase_to': phase}
        counters = cpu_counters(Path('/proc/stat').read_text(), self.cpus)
        if set(counters) != self.cpus:
            raise RuntimeError('A selected logical CPU disappeared from /proc/stat')
        interval = (started - self.previous[0]) / 1e9 if self.previous else None
        if self.previous:
            for cpu, ticks in sorted(counters.items()):
                t = self.topology[cpu]
                self.row('cpu-per-core.csv', {**stamp, 'interval_seconds': interval,
                         'logical_cpu': cpu, 'socket': t['socket'], 'core': t['core'],
                         **cpu_interval(self.previous[1][cpu], ticks)})
        rss_sum = 0
        for worker in self.workers:
            p = Path(f"/proc/{worker['pid']}")
            try:
                s = process_stat((p / 'stat').read_text())
                status = (p / 'status').read_text()
            except (FileNotFoundError, ProcessLookupError):
                continue
            previous = self.previous_workers.get(worker['id'])
            if previous and previous['start_ticks'] != s['start_ticks']:
                # A reaped worker's PID may be reused: do not attribute its replacement's memory either.
                continue
            same = previous and previous['start_ticks'] == s['start_ticks']
            delta = s['cpu_ticks'] - previous['cpu_ticks'] if same else None
            worker_interval = (started - previous['monotonic_ns']) / 1e9 if same else None
            # Missing/reused PIDs never receive another process's CPU delta.
            valid = same and delta >= 0 and worker_interval and worker_interval > 0
            mem = memory_counters(status)
            affinity = next(line.split(':', 1)[1].strip() for line in status.splitlines() if line.startswith('Cpus_allowed_list:'))
            rss = s['rss_pages'] * self.page_size
            rss_sum += rss
            self.row('worker-cpu-memory.csv', {**stamp, 'interval_seconds': worker_interval or '',
                     'worker_id': worker['id'], 'role': worker['role'], 'pid': worker['pid'],
                     'start_ticks': s['start_ticks'], 'configured_logical_cpus': len(worker['cpus']),
                     'actual_allowed_cpus': affinity, 'process_cpu_ticks': s['cpu_ticks'],
                     'cpu_percent': delta / self.ticks / worker_interval * 100 if valid else '',
                     'rss_bytes': rss, 'vsize_bytes': s['vsize_bytes'], 'os_threads': s['os_threads'],
                     'rss_anon_bytes': mem.get('RssAnon', ''), 'rss_file_bytes': mem.get('RssFile', ''),
                     'rss_shared_bytes': mem.get('RssShmem', ''), 'lifetime_peak_rss_bytes': mem.get('VmHWM', ''),
                     'swap_bytes': mem.get('VmSwap', '')})
            self.previous_workers[worker['id']] = {**s, 'monotonic_ns': started}
        host = memory_counters(Path('/proc/meminfo').read_text())
        self.row('host-memory.csv', {**stamp, 'interval_seconds': interval or '', 'workers_rss_sum_bytes': rss_sum,
                 **{name + '_bytes': host.get(name, '') for name in
                    ('MemTotal', 'MemAvailable', 'MemFree', 'Buffers', 'Cached', 'SReclaimable', 'Shmem', 'SwapTotal', 'SwapFree')}})
        self.previous, self.previous_phase = (started, counters), phase
        self.count += 1
        self.next_sample = started + int(self.interval * 1e9)
        if self.count % 10 == 0:
            for f in self.handles:
                f.flush()
        self.cpu_ns += time.thread_time_ns() - cpu_started
        self.wall_ns += time.monotonic_ns() - started

    def close(self, status, generation_window=None):
        if self.closed:
            return
        for f in self.handles:
            f.close()
        self.closed = True
        (self.out / 'resource-collection-summary.json').write_text(json.dumps({
            'status': status, 'samples': self.count, 'interval_seconds_requested': self.interval,
            'collection_thread_cpu_seconds': self.cpu_ns / 1e9, 'collection_wall_seconds': self.wall_ns / 1e9,
            'generation_window': generation_window,
            'scope': 'Worker loading/warmup, generation and worker verify/export; independent VK-only verifier is outside collection.'}, indent=2) + '\n')
