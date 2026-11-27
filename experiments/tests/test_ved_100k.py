import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
"""Unit tests for the 100k selection, preparation, allocation and summary code."""
import json
import hashlib
import os
from pathlib import Path
from types import SimpleNamespace
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

import prepare_ved_100k as prepare
import report_ved_100k as report
import run_ved_100k
import run_ved_100k_case as case
import select_ved_100k as selection
import ved_gpu_guard as guard


def verified_run(run, records=2):
    """Small artifact fixture; tests evidence handling, not SNARK correctness."""
    items = []
    for record in range(records):
        for slot in (-1, 0, 1, 2, 3):
            directory = f'proofs/ro-{record:06d}' if slot == -1 else f'proofs/ch-{record * 4 + slot:06d}'
            files = {}
            for name in ('proof.bin', 'public.bin'):
                data = f'{record}/{slot}/{name}'.encode()
                path = run / directory / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
                files[name] = {'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest()}
            items.append({'record': record, 'slot': slot, 'directory': directory, 'files': files})
    verification = {'complete': True, 'records': records, 'ch': 4 * records, 'ro': records,
                    'independent_vk_only': True, 'request_link_source_output_opening_checks': True,
                    'negative_checks': {key: True for key in
                                        ('wrong_round', 'wrong_opening', 'wrong_roots', 'invalid_proof')}}
    summary = {'complete': True, 'records': records, 'proofs': 5 * records, 'verification': verification}
    for name, value in (('summary.json', summary), ('verification.json', verification),
                        ('worker-000.json', {'complete': True, 'items': items})):
        (run / name).write_text(json.dumps(value) + '\n')
    (run / 'independent-verify.log').write_text('verification finished\n')
    (run / 'invalid-proof').mkdir()
    for name in ('proof.bin', 'public.bin'):
        (run / 'invalid-proof' / name).write_bytes(b'invalid')
    return summary


class SelectionTests(unittest.TestCase):
    def test_campaign_rejects_duplicate_records_across_shards_even_with_valid_hashes(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            full = {'records': [{'id': index} for index in range(4)],
                    'schema': {}, 'roots': [], 'roots_sha256': 'root'}
            parent = root / 'selection.json'
            parent.write_text(json.dumps(full))
            directory = root / 'shards'
            manifest = selection.make_shards(full, selection.sha256(parent), 4, 2, directory)
            self.assertEqual(run_ved_100k.check_shards(parent, directory), manifest)
            path = directory / manifest['shards'][1]['path']
            shard = json.loads(path.read_text())
            shard['records'] = full['records'][:2]
            path.write_text(json.dumps(shard))
            manifest['shards'][1]['sha256'] = selection.sha256(path)
            (directory / 'shards.json').write_text(json.dumps(manifest))
            with self.assertRaisesRegex(ValueError, 'differs from its parent'):
                run_ved_100k.check_shards(parent, directory)

    def test_shards_are_contiguous_and_complete(self):
        records = [{'id': index} for index in range(10)]
        full = {'run': '/tmp/run', 'records': records,
                'schema': {}, 'roots': [], 'roots_sha256': 'x'}
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary) / 'shards'
            manifest = selection.make_shards(
                full, 'parent-sha', 10, 3, directory, sizes=[2, 3, 5])
            self.assertEqual([item['offset'] for item in manifest['shards']], [0, 2, 5])
            self.assertEqual([item['records'] for item in manifest['shards']], [2, 3, 5])
            first = json.loads((directory / 'selection-shard-00.json').read_text())
            third = json.loads((directory / 'selection-shard-02.json').read_text())
            self.assertEqual(first['records'], records[:2])
            self.assertEqual(third['records'], records[5:])
            self.assertEqual(first['shard']['parent_selection_sha256'], 'parent-sha')


class AllocationTests(unittest.TestCase):
    def test_cpu_allocation_uses_96_disjoint_cpus(self):
        workers = case.allocate_cpu(1000)
        self.assertEqual(len(workers), 48)
        self.assertEqual(sum(len(worker['tasks']) for worker in workers), 1000)
        flat = [cpu for worker in workers for cpu in worker['cpus']]
        self.assertEqual(len(flat), 96)
        self.assertEqual(len(set(flat)), 96)
        self.assertTrue(all(worker['role'] == 'mixed' for worker in workers))

    def test_one_gpu_allocation(self):
        workers = case.allocate_gpu(1000, ['gpu-a'])
        ch = [worker for worker in workers if worker['role'] == 'ch']
        ro = [worker for worker in workers if worker['role'] == 'ro']
        self.assertEqual((len(ch), len(ro)), (80, 8))
        self.assertEqual(sum(len(worker['tasks']) for worker in ch), 4000)
        self.assertEqual(sum(len(worker['tasks']) for worker in ro), 1000)
        self.assertTrue(all(worker['gpu_uuid'] == 'gpu-a' for worker in ro))
        flat = [cpu for worker in workers for cpu in worker['cpus']]
        self.assertEqual(len(flat), len(set(flat)))

    def test_three_gpu_allocation(self):
        workers = case.allocate_gpu(1000, ['gpu-a', 'gpu-b', 'gpu-c'])
        ch = [worker for worker in workers if worker['role'] == 'ch']
        ro = [worker for worker in workers if worker['role'] == 'ro']
        self.assertEqual((len(ch), len(ro)), (48, 24))
        self.assertEqual(sum(len(worker['tasks']) for worker in ro), 1000)
        counts = {uuid: sum(worker['gpu_uuid'] == uuid for worker in ro)
                  for uuid in ('gpu-a', 'gpu-b', 'gpu-c')}
        self.assertEqual(counts, {'gpu-a': 8, 'gpu-b': 8, 'gpu-c': 8})
        self.assertTrue(all(worker['device'] == 0 for worker in ro))
        self.assertEqual(sorted({worker['gpu_index'] for worker in ro}), [0, 1, 2])
        flat = [cpu for worker in workers for cpu in worker['cpus']]
        self.assertEqual(len(flat), 96)
        self.assertEqual(len(set(flat)), 96)


class SummaryTests(unittest.TestCase):
    def test_record_completion_is_linear(self):
        items = [
            {'record': 0, 'end_unix_ns': 1_000_000_200},
            {'record': 1, 'end_unix_ns': 1_000_000_300},
            {'record': 0, 'end_unix_ns': 1_000_000_400},
        ]
        values = case.record_completion(items, 1_000_000_000, 2)
        self.assertEqual(values, [4e-7, 3e-7])

    def test_summarise(self):
        value = case.summarise([1.0, 2.0, 3.0])
        self.assertEqual(value['count'], 3)
        self.assertEqual(value['mean'], 2.0)
        self.assertEqual(value['sample_sd'], 1.0)
        self.assertEqual((value['min'], value['max']), (1.0, 3.0))


class CampaignSummaryTests(unittest.TestCase):
    def test_single_attempt_name_avoids_orphan_plan(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / 'plans').mkdir()
            (root / 'plans' / 'm100000-100k-cpu-r1.json').write_text('{}')
            self.assertEqual(run_ved_100k.run_name(root, 'cpu-r1', 100000), 'cpu-r1-a2')
            (root / 'runs' / 'cpu-r1-a2').mkdir(parents=True)
            self.assertEqual(run_ved_100k.run_name(root, 'cpu-r1', 100000), 'cpu-r1-a3')

    def test_all_gpus_idle_creates_parent_directory(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'multi' / 'gpu-availability-r1.json'
            cards = [{'uuid': name} for name in ('a', 'b', 'c')]
            idle = {'processes': [], 'device': {'memory.used': '1', 'utilization.gpu': '0'}}
            with patch.object(run_ved_100k.guard, 'snapshot', return_value=idle), \
                    patch.object(run_ved_100k.guard, 'busy_reason', return_value=None):
                complete, value = run_ved_100k.all_gpus_idle(cards, path)
            self.assertTrue(complete)
            self.assertTrue(path.is_file())
            self.assertEqual(value['reasons'], {})

    def test_campaign_summary_uses_overall_wall_for_multi(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            state = {
                'records': 1000, 'repeats': 2, 'modes': ['multi'],
                'complete': True, 'skipped': [], 'failures': [],
                'runs': [
                    {'mode': 'multi', 'repeat': 1, 'name': 'multi-r1',
                     'summary': {'overall_wall_seconds': 10.0, 'proofs': 5000,
                                 'gpu_uuids': ['a', 'b', 'c']}},
                    {'mode': 'multi', 'repeat': 2, 'name': 'multi-r2',
                     'summary': {'overall_wall_seconds': 20.0, 'proofs': 5000,
                                 'gpu_uuids': ['a', 'b', 'c']}},
                ],
            }
            value = run_ved_100k.summarise(root, state)
            self.assertEqual(value['groups']['multi']['mean'], 15.0)

    def test_multi_verification_is_reported_per_shard_and_per_round(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            state = {
                'records': 1000, 'repeats': 2, 'modes': ['multi'],
                'complete': True, 'skipped': [], 'failures': [],
                'runs': [
                    {'mode': 'multi', 'repeat': 1, 'name': 'multi-r1',
                     'summary': {'overall_wall_seconds': 10.0, 'proofs': 5000,
                                 'gpu_uuids': ['a', 'b', 'c'],
                                 'gpu_shard': {'verification_wall_seconds': 10.0},
                                 'labf_shard': {'verification_wall_seconds': 100.0},
                                 'verification_batch_wall_seconds': 105.0}},
                    {'mode': 'multi', 'repeat': 2, 'name': 'multi-r2',
                     'summary': {'overall_wall_seconds': 12.0, 'proofs': 5000,
                                 'gpu_uuids': ['a', 'b', 'c'],
                                 'gpu_shard': {'verification_wall_seconds': 12.0},
                                 'labf_shard': {'verification_wall_seconds': 110.0},
                                 'verification_batch_wall_seconds': 115.0}},
                ],
            }
            value = run_ved_100k.summarise(root, state)
            verification = value['groups']['multi']['verification_seconds']
            self.assertEqual(verification['gpu']['count'], 2)
            self.assertEqual(verification['gpu']['mean'], 11.0)
            self.assertEqual(verification['labf']['mean'], 105.0)
            self.assertEqual(verification['batch']['mean'], 110.0)

    def test_multi_attempt_name_avoids_existing_plan_and_run(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            plan = root / 'multi' / 'gpu-shard' / 'plans' / 'm60000-100k-multi-r1.json'
            plan.parent.mkdir(parents=True)
            plan.write_text('{}')
            self.assertEqual(run_ved_100k.multi_run_name(root, 'multi-r1', 60000),
                             'multi-r1-a2')
            run = root / 'multi' / 'gpu-shard' / 'runs' / 'multi-r1-a2'
            run.mkdir(parents=True)
            self.assertEqual(run_ved_100k.multi_run_name(root, 'multi-r1', 60000),
                             'multi-r1-a3')

    def test_multi_completed_finds_retry_result(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            result = root / 'multi' / 'multi-r1-a2.json'
            result.parent.mkdir(parents=True)
            result.write_text(json.dumps({'complete': True, 'overall_wall_seconds': 12.0}) + '\n')
            found = run_ved_100k.multi_completed(root, 'multi-r1')
            self.assertEqual(found[0], 'multi-r1-a2')
            self.assertEqual(found[1]['overall_wall_seconds'], 12.0)

    def test_completed_attempt_finds_retry_and_replaces_failure(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            retry = root / 'runs' / 'cpu-r1-a2'
            retry.mkdir(parents=True)
            (retry / 'summary.json').write_text(json.dumps(
                {'complete': True, 'generation_wall_seconds': 12.0, 'proofs': 5000}) + '\n')
            found = run_ved_100k.completed_attempt(root, 'cpu-r1')
            self.assertEqual(found[0], 'cpu-r1-a2')
            state = {'runs': [], 'failures': [{'mode': 'cpu', 'repeat': 1}],
                     'skipped': [{'mode': 'cpu'}]}
            run_ved_100k.record_completed(state, 'cpu', 1, found[0], found[1])
            self.assertEqual(len(state['runs']), 1)
            self.assertEqual(state['failures'], [])
            self.assertEqual(state['skipped'], [])

    def test_campaign_summary_uses_generation_wall(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            state = {
                'records': 1000, 'repeats': 2, 'modes': ['cpu'],
                'complete': True, 'skipped': [], 'failures': [],
                'runs': [
                    {'mode': 'cpu', 'repeat': 1, 'name': 'cpu-r1',
                     'summary': {'generation_wall_seconds': 10.0, 'proofs': 5000,
                                 'gpu_uuids': []}},
                    {'mode': 'cpu', 'repeat': 2, 'name': 'cpu-r2',
                     'summary': {'generation_wall_seconds': 20.0, 'proofs': 5000,
                                 'gpu_uuids': []}},
                ],
            }
            value = run_ved_100k.summarise(root, state)
            group = value['groups']['cpu']
            self.assertEqual(group['count'], 2)
            self.assertEqual(group['mean'], 15.0)
            self.assertEqual(group['proofs'], 10000)


class PreparationTests(unittest.TestCase):
    def test_cpu_parser(self):
        self.assertEqual(prepare.parse_cpus('0-3,6'), [0, 1, 2, 3, 6])
        self.assertEqual(prepare.split_cpus([0, 1, 2, 3], 2), [[0, 1], [2, 3]])

    def test_prepare_stops_sibling_shards_and_closes_logs_on_failure(self):
        created = []

        class FakeProcess:
            def __init__(self, argv, stdout, stderr, env):
                self.index = len(created)
                self.returncode = None
                self.terminated = False
                self.killed = False
                self.stdout = stdout
                created.append(self)

            def wait(self, timeout=None):
                if self.index == 0:
                    self.returncode = 1
                    return 1
                if self.terminated:
                    self.returncode = -15
                    return -15
                if self.killed:
                    self.returncode = -9
                    return -9
                raise subprocess.TimeoutExpired(self.index, timeout)

            def poll(self):
                return self.returncode

            def terminate(self):
                self.terminated = True

            def kill(self):
                self.killed = True

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            binary = root / 'record-prove'
            binary.write_bytes(b'x')
            shards = root / 'shards'
            shards.mkdir()
            (shards / 'shards.json').write_text(json.dumps({
                'complete': True,
                'shards': [
                    {'index': 0, 'offset': 0, 'records': 1, 'path': 'a.json', 'sha256': 'a'},
                    {'index': 1, 'offset': 1, 'records': 1, 'path': 'b.json', 'sha256': 'b'},
                ],
            }) + '\n')
            args = SimpleNamespace(binary=binary, shards_dir=shards, out=root / 'prepare',
                                   cpus='0-3', parallel=2, prepare_jobs=1, timeout=10)
            with patch.object(prepare.subprocess, 'Popen', FakeProcess):
                with self.assertRaises(RuntimeError):
                    prepare.prepare(args)
            self.assertGreaterEqual(len(created), 2)
            self.assertTrue(created[1].terminated or created[1].killed)
            self.assertTrue(all(process.stdout.closed for process in created))

    def test_merge_renames_local_indices(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for index, count in ((0, 2), (1, 1)):
                source = root / 'source' / f'prepared-{index:02d}'
                source.mkdir(parents=True)
                (source / 'prepare.json').write_text(
                    json.dumps({'complete': True, 'records': count}) + '\n')
                for local in range(count):
                    (source / f'{local:04d}.gob').write_bytes(b'x')
            (root / 'shards').mkdir()
            (root / 'shards' / 'shards.json').write_text(json.dumps({
                'complete': True,
                'parent_selection_sha256': 'parent',
                'shards': [
                    {'index': 0, 'offset': 0, 'records': 2, 'path': 'a'},
                    {'index': 1, 'offset': 2, 'records': 1, 'path': 'b'},
                ],
            }) + '\n')
            args = SimpleNamespace(
                shards_dir=root / 'shards',
                prepared_root=root / 'source',
                out=root / 'merged',
                count=3,
            )
            prepare.merge(args)
            names = sorted(path.name for path in (root / 'merged').glob('*.gob'))
            self.assertEqual(names, ['0000.gob', '0001.gob', '0002.gob'])
            self.assertTrue((root / 'merged' / 'prepared-merged.json').is_file())


class ReportTests(unittest.TestCase):
    def test_finalize_rechecks_nonrepresentative_proofs_before_deleting(self):
        with tempfile.TemporaryDirectory() as temporary:
            run = Path(temporary) / 'cpu-r1'
            verified_run(run)
            (run / 'proofs/ch-000005/public.bin').write_bytes(b'corrupted')
            with self.assertRaisesRegex(ValueError, 'verified manifest'):
                report.finalize_run(run)
            self.assertEqual(len(list((run / 'proofs').iterdir())), 10)
            self.assertFalse((run / 'run-acceptance.json').exists())

    def test_interrupted_cleanup_resumes_from_pinned_evidence(self):
        with tempfile.TemporaryDirectory() as temporary:
            run = Path(temporary) / 'cpu-r1'
            verified_run(run)
            (run / 'cpu-per-core.csv').write_text('retained samples\n')
            unlink = Path.unlink
            removed = []

            def interrupt(path, *args, **kwargs):
                if 'proofs' in path.parts:
                    if removed:
                        raise InterruptedError('simulated cleanup interruption')
                    removed.append(str(path))
                return unlink(path, *args, **kwargs)

            with patch.object(Path, 'unlink', interrupt):
                with self.assertRaises(InterruptedError):
                    report.finalize_run(run)
            acceptance = json.loads((run / 'run-acceptance.json').read_text())
            self.assertTrue(acceptance['complete'])
            self.assertIn('cpu-per-core.csv', acceptance['files'])
            self.assertFalse(json.loads((run / 'cleanup-receipt.json').read_text())['complete'])
            receipt = report.finalize_run(run)
            self.assertTrue(receipt['complete'])
            self.assertEqual(receipt['deleted_bin_files'],19)
            self.assertEqual(receipt['reclaimed_original_bin_files'],20)
            self.assertEqual(receipt['deleted_bin_files_this_attempt'],19)
            self.assertEqual(receipt['already_absent_bin_files'],1)
            self.assertFalse((run / 'proofs').exists())
            self.assertEqual((run / 'cpu-per-core.csv').read_text(), 'retained samples\n')
            self.assertEqual(report.finalize_run(run), receipt)

    def test_cleanup_refuses_unregistered_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            run = Path(temporary) / 'cpu-r1'
            verified_run(run)
            extra = run / 'proofs/ch-000000/do-not-delete.txt'
            extra.write_text('unregistered')
            with self.assertRaisesRegex(ValueError, 'unexpected proof artifact'):
                report.finalize_run(run)
            self.assertTrue(extra.is_file())
            self.assertTrue((run / 'proofs/ch-000000/proof.bin').exists())

    def test_resume_rejects_changed_evidence_before_more_cleanup(self):
        with tempfile.TemporaryDirectory() as temporary:
            run = Path(temporary) / 'cpu-r1'
            verified_run(run)
            with patch.object(Path, 'unlink', side_effect=InterruptedError('interrupted')):
                with self.assertRaises(InterruptedError):
                    report.finalize_run(run)
            (run / 'worker-000.json').write_text('{}')
            with self.assertRaisesRegex(ValueError, 'accepted evidence changed'):
                report.finalize_run(run)
            self.assertEqual(len(list((run / 'proofs').glob('*/*.bin'))), 20)

    @unittest.skipUnless(os.name == 'posix', 'POSIX symlink fixture')
    def test_cleanup_refuses_proofs_symlink(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            run = root / 'cpu-r1'; run.mkdir()
            external = root / 'input-cache'; external.mkdir()
            (external / 'keep').write_text('input')
            (run / 'summary.json').write_text(json.dumps({'complete': True, 'records': 1}))
            (run / 'proofs').symlink_to(external, target_is_directory=True)
            with self.assertRaisesRegex(ValueError, 'unsafe proof root'):
                report.finalize_run(run)
            self.assertEqual((external / 'keep').read_text(), 'input')

    def test_cleanup_refuses_missing_verification_log_without_removing_proofs(self):
        with tempfile.TemporaryDirectory() as temporary:
            run = Path(temporary) / 'cpu-r1'
            verified_run(run)
            (run / 'independent-verify.log').unlink()
            with self.assertRaises(ValueError):
                report.retain_representatives(run)
            self.assertEqual(len(list((run / 'proofs').iterdir())), 10)
            self.assertFalse((run / 'representative').exists())

    def test_cleanup_rejects_tampered_representative(self):
        with tempfile.TemporaryDirectory() as temporary:
            run = Path(temporary) / 'cpu-r1'
            verified_run(run)
            path = run / 'proofs' / 'ch-000000' / 'public.bin'
            path.write_bytes(b'tampered')
            with self.assertRaises(ValueError):
                report.retain_representatives(run)
            self.assertTrue(path.is_file())

    def test_acceptance_rejects_incomplete_campaign(self):
        state = {'complete': True, 'modes': ['cpu'], 'repeats': 3,
                 'runs': [], 'skipped': [], 'failures': []}
        accepted, details = report.acceptance(state, {'groups': {}})
        self.assertFalse(accepted)
        self.assertFalse(details['campaign_complete'] and accepted)

    def test_acceptance_requires_all_repeats(self):
        state = {'complete': True, 'modes': ['cpu'], 'repeats': 3,
                 'runs': [{'mode': 'cpu', 'repeat': repeat, 'name': f'cpu-r{repeat}',
                           'summary': {'complete': True}} for repeat in (1, 2, 3)],
                 'skipped': [], 'failures': []}
        summary = {'groups': {'cpu': {'count': 2}}}
        accepted, _ = report.acceptance(state, summary)
        self.assertFalse(accepted)
        summary['groups']['cpu']['count'] = 3
        accepted, _ = report.acceptance(state, summary)
        self.assertTrue(accepted)

    def test_acceptance_rejects_both_whole_and_partial_requested_mode_skips(self):
        state = {
            'complete': True, 'modes': ['cpu', 'multi'], 'repeats': 3,
            'runs': [{'mode': 'cpu', 'repeat': repeat, 'name': f'cpu-r{repeat}',
                      'summary': {'complete': True}} for repeat in (1, 2, 3)],
            'skipped': [{'mode': 'multi', 'reason': 'three GPUs are not all idle'}],
            'failures': [],
        }
        summary = {'groups': {'cpu': {'count': 3}}}
        accepted, details = report.acceptance(state, summary)
        self.assertFalse(accepted)
        self.assertFalse(details['campaign_complete'])
        self.assertEqual(details['expected_modes'], ['cpu', 'multi'])
        state['skipped'] = [{'mode': 'multi', 'repeat': 3, 'reason': 'busy'}]
        state['runs'].append({'mode': 'multi', 'repeat': 1, 'name': 'multi-r1',
                              'summary': {'overall_wall_seconds': 10.0, 'proofs': 5000}})
        summary['groups']['multi'] = {'count': 1}
        accepted, details = report.acceptance(state, summary)
        self.assertFalse(accepted)
        self.assertEqual(details['expected_modes'], ['cpu', 'multi'])

    def test_delete_proofs_keeps_representatives_and_failed_runs(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            run = root / 'runs' / 'cpu-r1'
            summary = verified_run(run)
            failed = root / 'runs' / 'cpu-r2'
            (failed / 'proofs' / 'ch-000001').mkdir(parents=True)
            (failed / 'proofs' / 'ch-000001' / 'proof.bin').write_bytes(b'y')
            (failed / 'summary.json').write_text(json.dumps({'complete': False}) + '\n')
            state = {'runs': [{'mode': 'cpu', 'repeat': 1, 'name': 'cpu-r1',
                               'summary': summary}]}
            value = report.delete_proofs(root, state, True)
            self.assertTrue(value['deleted'])
            self.assertTrue((run / 'representative' / 'ch-000001' / 'proof.bin').is_file())
            self.assertEqual(len(list((run / 'representative').iterdir())), 5)
            for slot in range(4):
                self.assertTrue((run / 'representative' / f'ch-{slot:06d}' / 'public.bin').is_file())
            self.assertTrue((run / 'representative' / 'ro-000000' / 'proof.bin').is_file())
            self.assertTrue((run / 'invalid-proof' / 'proof.bin').is_file())
            manifest = report.manifest(root, True, True)
            self.assertIn('runs/cpu-r1/invalid-proof/proof.bin', manifest['files'])
            self.assertFalse((run / 'proofs').exists())
            self.assertTrue((failed / 'proofs' / 'ch-000001' / 'proof.bin').is_file())


class FailureHandlingTests(unittest.TestCase):
    def test_each_measurement_is_accepted_and_reclaimed_before_next(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            args = SimpleNamespace(root=root, shards_dir=root, prepared_root=root,
                                   modes='cpu', records=2, repeats=2, resume=False,
                                   dry_run=False, timeout=1)
            completed = []

            def measure(root, label, records, name, *args, **kwargs):
                if completed:
                    previous = root / 'runs' / completed[-1]
                    self.assertFalse((previous / 'proofs').exists())
                    self.assertTrue(json.loads((previous / 'cleanup-receipt.json').read_text())['complete'])
                summary = verified_run(root / 'runs' / name)
                summary.update(generation_wall_seconds=1., gpu_uuids=[])
                (root / 'runs' / name / 'summary.json').write_text(json.dumps(summary))
                completed.append(name)
                return summary

            with patch.object(run_ved_100k, 'check_root', return_value=None), \
                    patch.object(run_ved_100k, 'stage_driver'), \
                    patch.object(run_ved_100k.guard, 'inventory', return_value=[]), \
                    patch.object(run_ved_100k, 'environment'), \
                    patch.object(case, 'plan', return_value=root / 'plan.json'), \
                    patch.object(case, 'run_case', side_effect=measure):
                run_ved_100k.execute_locked(args)
            self.assertEqual(len(completed), 2)
            self.assertTrue(json.loads((root / 'campaign-100k.json').read_text())['complete'])

    def test_refused_restart_does_not_rewrite_existing_environment(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / 'campaign-100k.json').write_text('{"complete": true}\n')
            environment = root / 'environment-before.json'
            environment.write_text('original environment\n')
            args = SimpleNamespace(root=root, shards_dir=root, prepared_root=root,
                                   modes='cpu', records=100, repeats=1, resume=False, dry_run=False)
            with patch.object(run_ved_100k, 'stage_driver') as stage, \
                    patch.object(run_ved_100k, 'environment') as collect:
                with self.assertRaises(SystemExit):
                    run_ved_100k.execute_locked(args)
                stage.assert_not_called()
                collect.assert_not_called()
            self.assertEqual(environment.read_text(), 'original environment\n')

    def test_campaign_does_not_continue_after_interrupt_or_unreaped_child(self):
        for error in (KeyboardInterrupt(), run_ved_100k.runtime.UnsafeToContinue('live child')):
            with self.subTest(error=type(error).__name__), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                args = SimpleNamespace(root=root, shards_dir=root / 'shards', prepared_root=root / 'prepare',
                                       modes='cpu,gpu', records=100, repeats=1, resume=False,
                                       dry_run=False, timeout=1)
                with patch.object(run_ved_100k, 'check_root', return_value=None), \
                        patch.object(run_ved_100k, 'stage_driver'), \
                        patch.object(run_ved_100k.guard, 'inventory', return_value=[]), \
                        patch.object(run_ved_100k, 'environment'), \
                        patch.object(case, 'plan', return_value=root / 'plan.json'), \
                        patch.object(run_ved_100k, 'run_single_case', side_effect=error), \
                        patch.object(run_ved_100k, 'single_gpu') as choose_gpu:
                    with self.assertRaises(type(error)):
                        run_ved_100k.execute_locked(args)
                    choose_gpu.assert_not_called()
                state = json.loads((root / 'campaign-100k.json').read_text())
                self.assertFalse(state['complete'])

    def test_lock_rejection_leaves_campaign_untouched(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            original = '{"complete": true}\n'
            (root / 'campaign-100k.json').write_text(original)
            fake_fcntl = SimpleNamespace(LOCK_EX=2, LOCK_NB=4,
                                         flock=Mock(side_effect=BlockingIOError('locked')))
            with patch.dict(sys.modules, {'fcntl': fake_fcntl}), \
                    patch.object(run_ved_100k, 'execute_locked') as execute:
                with self.assertRaises(BlockingIOError):
                    run_ved_100k.execute(SimpleNamespace(root=root))
                execute.assert_not_called()
            self.assertEqual((root / 'campaign-100k.json').read_text(), original)

    def test_failed_ssh_exit_cannot_leave_unconfirmed_remote_workers(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / 'multi').mkdir()
            args = SimpleNamespace(records=100, prepared_root=root / 'prepare', shards_dir=root / 'shards',
                                   start_delay=1, labf_root=Path('/remote/root'), labf_host='test-host',
                                   timeout=1, stop_timeout=1)
            shards = {'shards': [{'records': 60}, {'records': 40}]}
            ssh = Mock()
            ssh.wait.return_value = 255
            with patch.object(run_ved_100k, 'make_gpu_shard_root', return_value=root), \
                    patch.object(case, 'plan', return_value=root / 'plan.json'), \
                    patch.object(case, 'run_case', return_value={}), \
                    patch.object(run_ved_100k.subprocess, 'Popen', return_value=ssh), \
                    patch.object(run_ved_100k.subprocess, 'run'), \
                    patch.object(run_ved_100k, 'remote_running', return_value=True), \
                    patch.object(run_ved_100k, 'stop_labf', return_value=(None, True)) as stop:
                with self.assertRaises(run_ved_100k.RemoteStopError):
                    run_ved_100k.multi_run(root, args, shards, ['a', 'b', 'c'], 1, 'multi-r1')
                stop.assert_called_once()

    def test_multi_checks_remote_source_and_times_each_full_batch(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / 'multi').mkdir()
            args = SimpleNamespace(records=100, prepared_root=root, shards_dir=root,
                                   start_delay=1, labf_root=Path('/remote/root'), labf_host='test-host',
                                   timeout=1, stop_timeout=1)
            shards = {'shards': [{'records': 60, 'sha256': 'gpu'}, {'records': 40, 'sha256': 'labf'}]}
            gpu = {'complete': True, 'records': 60, 'proofs': 300, 'selection_sha256': 'gpu',
                   'scheduled_start_unix_ns': 1_000_000_000, 'generation_end_unix_ns': 11_000_000_000,
                   'verification_start_unix_ns': 12_000_000_000, 'verification_end_unix_ns': 15_000_000_000}
            labf = {**gpu, 'records': 40, 'proofs': 200, 'selection_sha256': 'labf',
                    'generation_end_unix_ns': 21_000_000_000,
                    'verification_start_unix_ns': 22_000_000_000, 'verification_end_unix_ns': 25_000_000_000}
            ssh = Mock()
            ssh.wait.return_value = 0
            for digest in ('wrong-source', 'labf'):
                with self.subTest(source=digest), \
                        patch.object(run_ved_100k, 'make_gpu_shard_root', return_value=root), \
                        patch.object(case, 'plan', return_value=root / 'plan.json'), \
                        patch.object(case, 'run_case', return_value=gpu), \
                        patch.object(run_ved_100k.subprocess, 'Popen', return_value=ssh), \
                        patch.object(run_ved_100k.subprocess, 'run', return_value=SimpleNamespace(
                            returncode=0, stdout=json.dumps({**labf, 'selection_sha256': digest}), stderr='')):
                    if digest == 'wrong-source':
                        with self.assertRaisesRegex(RuntimeError, 'frozen selection'):
                            run_ved_100k.multi_run(root, args, shards, ['a', 'b', 'c'], 1, 'multi-r1')
                        self.assertFalse((root / 'multi' / 'multi-r1.json').exists())
                    else:
                        result = run_ved_100k.multi_run(root, args, shards, ['a', 'b', 'c'], 1, 'multi-r1')
                        self.assertEqual(result['overall_wall_seconds'], 20.)
                        self.assertEqual(result['verification_batch_wall_seconds'], 13.)

    def test_stop_before_verification_does_not_start_a_process(self):
        with tempfile.TemporaryDirectory() as temporary:
            stop_file = Path(temporary) / 'STOP'
            stop_file.touch()
            with patch.object(case.subprocess, 'Popen') as spawn:
                with self.assertRaises(RuntimeError):
                    case.run_verifier(['not-started'], 1, stop_file, {}, None)
                spawn.assert_not_called()

    def test_stop_is_observed_while_waiting_for_shared_start(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            plan_path = root / 'plan.json'
            plan_path.write_text('{}')
            (root / 'record-prove').write_bytes(b'fixture')
            stop_file = root / 'STOP'
            worker = Mock(pid=123)
            worker.poll.return_value = None
            worker.terminate.side_effect = lambda: setattr(worker.poll, 'return_value', -15)
            worker.wait.return_value = -15

            def spawn(argv, **kwargs):
                out = Path(argv[argv.index('-out') + 1])
                (out / 'ready-000.json').write_text('{}')
                return worker

            def request_stop(seconds):
                self.assertLessEqual(seconds, .02)
                stop_file.touch()

            spec = {'id': 0, 'role': 'mixed', 'cpus': [0], 'procs': 1,
                    'tasks': [{'record': 0, 'slot': -2}], 'gate': 'START.json'}
            with patch.object(case, 'allocate_cpu', return_value=[spec]), \
                    patch.object(case.runtime, 'check_cpu_topology'), \
                    patch.object(case.runtime, 'check_linux_entry'), \
                    patch.object(case.os, 'statvfs', return_value=SimpleNamespace(
                        f_bavail=100, f_frsize=case.GIB, f_files=10000000, f_favail=3000000), create=True), \
                    patch.object(case, 'write_environment'), \
                    patch.object(case.subprocess, 'Popen', side_effect=spawn), \
                    patch.object(case, 'CpuMemorySampler'), \
                    patch.object(case, 'worker_resources', return_value=0), \
                    patch.object(case.time, 'sleep', side_effect=request_stop):
                with self.assertRaisesRegex(RuntimeError, 'stop file observed'):
                    case.run_case(root, 'cpu', 1, 'cpu-r1', plan_path,
                                  start_at=time.time() + 3600, stop_file=stop_file)
            self.assertFalse((root / 'runs' / 'cpu-r1' / 'START.json').exists())
            worker.terminate.assert_called_once()


class StorageTests(unittest.TestCase):
    def filesystem(self, gib, inodes=3000000):
        return SimpleNamespace(f_bavail=gib, f_frsize=case.GIB, f_files=10000000, f_favail=inodes)

    def test_low_space_refuses_before_starting_workers(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / 'plan.json').write_text('{}')
            with patch.object(case.os, 'statvfs', return_value=self.filesystem(69), create=True), \
                    patch.object(case.subprocess, 'Popen') as spawn:
                with self.assertRaises(case.runtime.UnsafeToContinue):
                    case.run_case(root, 'cpu', 100000, 'cpu-r1', root / 'plan.json')
                spawn.assert_not_called()
            self.assertFalse((root / 'runs').exists())

    def test_inode_budget_is_checked_separately(self):
        with tempfile.TemporaryDirectory() as temporary:
            with patch.object(case.os, 'statvfs', return_value=self.filesystem(100, 1000), create=True):
                with self.assertRaisesRegex(case.runtime.UnsafeToContinue, 'available_inodes'):
                    case.StorageGuard(Path(temporary), 100000, 'cpu-r1')

    def test_export_requires_remaining_write_budget(self):
        with tempfile.TemporaryDirectory() as temporary:
            with patch.object(case.os, 'statvfs', side_effect=[self.filesystem(100), self.filesystem(59)], create=True):
                guard = case.StorageGuard(Path(temporary), 100000, 'cpu-r1')
                with self.assertRaises(case.runtime.UnsafeToContinue):
                    guard.poll('before-export', before_export=True)

    def test_low_space_during_verification_reaps_child(self):
        process = Mock(pid=123)
        process.poll.return_value = None
        process.terminate.side_effect = lambda: setattr(process.poll, 'return_value', -15)
        process.wait.return_value = -15
        guard = Mock()
        guard.poll.side_effect = case.runtime.UnsafeToContinue('low space')
        with patch.object(case.subprocess, 'Popen', return_value=process):
            with self.assertRaises(case.runtime.UnsafeToContinue):
                case.run_verifier(['test'], 1, None, {}, None, guard)
        process.terminate.assert_called_once()


class GpuTests(unittest.TestCase):
    def test_busy_reason(self):
        idle = {'processes': [], 'device': {'memory.used': '1', 'utilization.gpu': '0'}}
        self.assertIsNone(guard.busy_reason(idle))
        process = {'processes': [{'pid': '7', 'process_name': 'vllm', 'used_gpu_memory': '100'}],
                   'device': {'memory.used': '1', 'utilization.gpu': '0'}}
        self.assertIn('compute processes', guard.busy_reason(process))
        memory = {'processes': [], 'device': {'memory.used': '300', 'utilization.gpu': '0'}}
        self.assertIn('memory', guard.busy_reason(memory))
        utilization = {'processes': [], 'device': {'memory.used': '1', 'utilization.gpu': '10'}}
        self.assertIn('utilization', guard.busy_reason(utilization))


if __name__ == '__main__':
    unittest.main()
