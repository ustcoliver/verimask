"""Failure handling shared by the fixed-configuration VED campaigns.

Exit codes: 0 complete, 1 campaign invalid, 2 missing jobs, 3 unsafe to
start another campaign, 128+signal interrupted. No GPU selection or tuning.
"""
from contextlib import contextmanager
import errno
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile
import time
from output_paths import output_directory


class UnsafeToContinue(RuntimeError):
    pass


DEFAULT_TOPOLOGY = {
    'cpu_nodes': {'0': list(range(4, 28)), '1': list(range(28, 52))},
    'smt_offset': 56, 'logical_cpu_budget': 96,
    'coordinator_cpus': [0, 1, 2, 3, 56, 57, 58, 59],
    'verification_workers': 48, 'max_records': 100000, 'request_records': 1024,
    'gpu_workers': None,
}


def topology(root=None):
    """One recorded profile; deployment overrides live in root/topology.json."""
    value = json.loads(json.dumps(DEFAULT_TOPOLOGY))
    path = Path(root) / 'topology.json' if root is not None else None
    if path is not None and path.exists():
        supplied = read(path)
        if set(supplied) - set(value):
            raise ValueError('unknown topology parameters: '+str(sorted(set(supplied)-set(value))))
        value.update(supplied)
    physical = [c for cores in value['cpu_nodes'].values() for c in cores]
    cpus = [c for core in physical for c in (core, core+value['smt_offset'])]
    if (not physical or len(cpus) != len(set(cpus)) or min(cpus) < 0
            or len(cpus) != value['logical_cpu_budget'] or len(cpus) % 2
            or set(cpus) & set(value['coordinator_cpus'])
            or value['request_records'] != 1024 or value['max_records'] < 1
            or (value['gpu_workers'] is not None and
                (not isinstance(value['gpu_workers'], int) or not 1 <= value['gpu_workers'] <= 48))
            or not 1 <= value['verification_workers'] <= 96):
        raise ValueError('invalid CPU/request profile; prepare a new topology.json matching CPU topology and the protocol 1024-record limit')
    return value


def check_linux_entry(path, executable=False):
    path = Path(path)
    if not path.is_file():
        raise ValueError(f'missing entry: {path}; prepare a new bundle with this file')
    data = path.read_bytes()
    if path.suffix in ('.py', '.sh'):
        if b'\r' in data:
            raise ValueError(f'CRLF in Linux entry {path}; normalize LF in a new staging directory and regenerate hashes')
        if executable and not data.startswith(b'#!'):
            raise ValueError(f'missing shebang in {path}; rebuild the staging entry')
    if executable and os.name == 'posix' and not os.access(path, os.X_OK):
        raise ValueError(f'entry is not executable: {path}; chmod +x the entry in the new staging directory before freezing')


def check_cpu_topology(profile, sysfs=Path('/sys/devices/system/cpu')):
    """Reject a profile that binds siblings or NUMA memory on the wrong host."""
    for node, cores in profile['cpu_nodes'].items():
        for core in cores:
            siblings = (sysfs/f'cpu{core}/topology/thread_siblings_list')
            try:
                selected = set()
                for part in siblings.read_text().strip().split(','):
                    ends = list(map(int, part.split('-')))
                    selected.update(range(ends[0], ends[-1]+1))
            except (OSError, ValueError) as error:
                raise ValueError(f'CPU {core} is unavailable; inspect lscpu -e=CPU,NODE,SOCKET,CORE and create a new topology.json') from error
            if core+profile['smt_offset'] not in selected or not (sysfs/f'cpu{core}/node{node}').exists():
                raise ValueError(f'CPU {core} sibling/NUMA mismatch; inspect lscpu -e=CPU,NODE,SOCKET,CORE and regenerate topology.json in a new bundle')


class PartialCampaign(RuntimeError):
    pass


class CampaignInterrupted(BaseException):
    def __init__(self, signum):
        self.signum = signum
        super().__init__(f'Interrupted by signal {signum}')


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def write(path, value):
    path = output_directory(path)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent,
                                         prefix=path.name+'.', suffix='.tmp', delete=False) as target:
            temporary = Path(target.name)
            json.dump(value, target, indent=2)
            target.write('\n')
            target.flush()
            os.fsync(target.fileno())
        os.replace(temporary, path)
        if os.name == 'posix':
            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


def campaign_status(state):
    """Execution failures remain failed even if some earlier runs succeeded."""
    if state.get('failures'):
        return 'failed'
    modes = state.get('modes', [])
    expected = {(mode, repeat) for mode in modes for repeat in range(1, state.get('repeats', 0)+1)}
    actual = [(run.get('mode'), run.get('repeat')) for run in state.get('runs', [])]
    if expected and not state.get('skipped') and len(actual) == len(set(actual)) and set(actual) == expected:
        return 'complete'
    if not actual and state.get('skipped'):
        return 'skipped'
    return 'partial'


@contextmanager
def termination_signals():
    def interrupted(signum, frame):
        # A second signal must not interrupt child reaping/checkpoint writes.
        for sig in (signal.SIGINT, signal.SIGTERM):
            signal.signal(sig, signal.SIG_IGN)
        raise CampaignInterrupted(signum)
    previous = {sig: signal.signal(sig, interrupted) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        yield
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def stop_processes(processes, grace=5):
    """Bound both termination and killing; signal all children before waiting."""
    live = [p for p in processes if p.poll() is None]
    for p in live:
        try:
            p.terminate()
        except ProcessLookupError:
            pass
    deadline = time.monotonic() + grace
    for p in live:
        try:
            p.wait(timeout=max(0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            pass
    live = [p for p in live if p.poll() is None]
    for p in live:
        try:
            p.kill()
        except ProcessLookupError:
            pass
    deadline = time.monotonic() + grace
    for p in live:
        try:
            p.wait(timeout=max(0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired as exc:
            raise UnsafeToContinue(f'Cannot reap child PID {p.pid}; no further measurements allowed') from exc
    # Reap children that exited before the initial poll as well.
    for p in processes:
        if p.poll() is not None:
            p.wait(timeout=0)


def run_command(argv, timeout=1200, **kwargs):
    process = subprocess.Popen(argv, **kwargs)
    try:
        return subprocess.CompletedProcess(argv, process.wait(timeout=timeout))
    finally:
        stop_processes([process])


def check_no_workers(root):
    prefix = str(Path(root).resolve()) + '/'
    for proc in Path('/proc').iterdir():
        if not proc.name.isdigit():
            continue
        try:
            argv = (proc / 'cmdline').read_bytes().decode(errors='replace').split('\0')
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue
        if '-out' in argv:
            i = argv.index('-out') + 1
            if i < len(argv) and (argv[i] == prefix[:-1] or argv[i].startswith(prefix)):
                raise UnsafeToContinue(f'Worker PID {proc.name} still uses {root}')


def check_storage(root, minimum_bytes=1 << 30):
    if shutil.disk_usage(root).free < minimum_bytes:
        raise UnsafeToContinue(f'Less than {minimum_bytes} bytes free at {root}; stopping measurements')












def cli(function, args):
    try:
        with termination_signals():
            function(args)
    except PartialCampaign as exc:
        print(str(exc), flush=True)
        raise SystemExit(2)
    except UnsafeToContinue as exc:
        print(f'UNSAFE: {exc}', flush=True)
        raise SystemExit(3)
    except CampaignInterrupted as exc:
        raise SystemExit(128 + exc.signum)
    except KeyboardInterrupt:
        raise SystemExit(130)
    except OSError as exc:
        if exc.errno in (errno.ENOSPC, errno.EDQUOT, errno.EROFS, errno.EIO, errno.EACCES):
            print(f'UNSAFE storage error: {exc}', flush=True)
            raise SystemExit(3)
        raise
