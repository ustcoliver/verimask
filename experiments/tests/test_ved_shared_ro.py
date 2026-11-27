import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import copy
import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

import run_ved_100k_case as case
from ved_shared_ro import audit_shared_ro
import run_ved_100k as campaign
import run_ved_shared_ro as comparison


class SharedROTests(unittest.TestCase):
    def test_single_gpu_default_is_calibrated_one_thread_shared_scheduler(self):
        self.assertEqual(case.DEFAULT_SINGLE_GPU_LABEL, 'gpu1-shared-ro-1t')
        self.assertEqual(case.CONFIGS[case.DEFAULT_SINGLE_GPU_LABEL]['ch_procs'], 1)

    def test_shared_work_cannot_be_reported_when_cpu_did_not_generate_ro(self):
        summary={'label':comparison.SHARED,'complete':True,'records':1025,'proofs':5125,
                 'shared_ro_schedule':{'complete':True,'cpu_ro':0,'gpu_ro':1025}}
        with self.assertRaises(ValueError): comparison.check_complete_shared(summary)
        summary['shared_ro_schedule'].update(cpu_ro=400,gpu_ro=625)
        comparison.check_complete_shared(summary)

    def test_paired_ranking_does_not_claim_success_without_actual_gain(self):
        def entry(label,wall):
            return {'label':label,'summary':{'generation_wall_seconds':wall,
                    'shared_ro_schedule':{'cpu_ro':4,'gpu_ro':6}}}
        runs=[entry(label,wall) for label,wall in [(comparison.STATIC,10),(comparison.SHARED,12),
                                                 (comparison.SHARED,11),(comparison.STATIC,10)]]
        self.assertFalse(comparison.paired_summary(runs)['shared_is_faster'])
        runs[1]['summary']['generation_wall_seconds']=6
        self.assertTrue(comparison.paired_summary(runs)['shared_is_faster'])

    def test_one_repeat_reports_actual_work_without_requiring_a_speedup(self):
        runs = [{'label': label, 'summary': {'generation_wall_seconds': wall,
                 'shared_ro_schedule': {'cpu_ro': 0, 'gpu_ro': 4}}}
                for label, wall in [(comparison.STATIC, 1.), (comparison.SHARED, 2.)]]
        result = comparison.paired_summary(runs, 1)
        self.assertFalse(result['shared_is_faster'])
        self.assertFalse(result['both_backends_used'])
        self.assertEqual(result['groups'][comparison.SHARED]['sample_sd_seconds'], 0.)

    def test_existing_driver_manifest_is_not_rewritten(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary); campaign.stage_driver(root)
            with patch.object(campaign,'write') as writer:
                campaign.stage_driver(root)
                writer.assert_not_called()
            path=root/'driver/driver-manifest.json'
            path.write_text('{}')
            with self.assertRaises(SystemExit): campaign.stage_driver(root)

    def test_resume_rejects_legacy_static_campaign_before_any_mutation(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary)
            path=root/'campaign-100k.json'
            path.write_text(json.dumps({'records':1025,'repeats':3,'modes':['gpu']}))
            before=path.read_bytes()
            args=SimpleNamespace(root=root,shards_dir=root/'shards',prepared_root=root/'prepare',
                                 modes='gpu',records=1025,repeats=3,dry_run=False,resume=True,
                                 single_gpu_label=case.DEFAULT_SINGLE_GPU_LABEL)
            with patch.object(campaign,'stage_driver') as stage:
                with self.assertRaisesRegex(SystemExit,'scheduler differs'):
                    campaign.execute_locked(args)
                stage.assert_not_called()
            self.assertEqual(path.read_bytes(),before)

    def test_fixed_cpu_budget_and_ch_coverage(self):
        for label, count, threads in [('gpu1-shared-ro-1t', 80, 1), ('gpu1-shared-ro-2t', 40, 2)]:
            specs = case.allocate_shared_ro(1025, ['gpu'], case.CONFIGS[label])
            cpu = [s for s in specs if not s['gpu']]
            gpu = [s for s in specs if s['gpu']]
            self.assertEqual((len(cpu), len(gpu)), (count, 8))
            self.assertTrue(all(s['procs'] == threads and s['role'] == 'ch-ro' for s in cpu))
            self.assertTrue(all(s['procs'] == 2 and s['shared_ro']['chunk'] == 4 for s in gpu))
            self.assertEqual(sum(len(s['tasks']) for s in cpu), 4100)
            self.assertEqual(len({(t['record'], t['slot']) for s in cpu for t in s['tasks']}), 4100)
            cpus = [c for s in specs for c in s['cpus']]
            self.assertEqual((len(cpus), len(set(cpus))), (96, 96))

    def fixture(self, root):
        def write(name, data): (root / name).write_text(json.dumps(data))
        specs = [{'id': 0, 'gpu': False, 'shared_ro': {'chunk': 1}, 'tasks': [{'record': 0, 'slot': 0}]},
                 {'id': 1, 'gpu': True, 'shared_ro': {'chunk': 4}, 'tasks': []}]
        write('configuration.json', {'workers': specs})
        write('ro-queue-meta.json', {'version': 1, 'records': 2, 'plan_sha256': 'plan'})
        (root / 'ro-queue-next.bin').write_bytes(struct.pack('<Q', 2))
        claims = [{'worker': 1, 'backend': 'gpu', 'first': 0, 'end': 1, 'unix_ns': 10},
                  {'worker': 0, 'backend': 'cpu', 'first': 1, 'end': 2, 'unix_ns': 20}]
        (root / 'ro-claims.jsonl').write_text(''.join(json.dumps(c) + '\n' for c in claims))
        for identity, backend, record in [(0, 'cpu', 1), (1, 'gpu', 0)]:
            items = [{'record': record, 'slot': -1, 'end_unix_ns': 30}]
            if identity == 0: items.append({'record': 0, 'slot': 0, 'end_unix_ns': 15})
            write(f'worker-{identity:03d}.json', {'id': identity, 'complete': True, 'items': items,
                  'shared_ro': {'backend': backend, 'records': 1, 'ch_end_unix_ns': 16,
                                'input_read_decode_ns': 3, 'claim_ns': 4}})

    def test_audit_matches_cpu_gpu_claims_to_completed_proofs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); self.fixture(root)
            value = audit_shared_ro(root, 2, 'plan')
            self.assertEqual((value['cpu_ro'], value['gpu_ro']), (1, 1))

    def test_audit_rejects_misassigned_duplicate_and_incomplete_work(self):
        for change in ['duplicate-claim', 'wrong-backend', 'unknown-worker', 'missing-claim',
                       'wrong-owner', 'duplicate-proof', 'cpu-before-ch', 'wrong-plan', 'unclaimed']:
            with self.subTest(change=change), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp); self.fixture(root)
                path = root / 'ro-claims.jsonl'
                claims = [json.loads(s) for s in path.read_text().splitlines()]
                if change == 'duplicate-claim': claims[1]['first'] = 0
                if change == 'wrong-backend': claims[0]['backend'] = 'cpu'
                if change == 'unknown-worker': claims[0]['worker'] = 9
                if change == 'missing-claim': claims.pop()
                if change == 'cpu-before-ch': claims[1]['unix_ns'] = 5
                path.write_text(''.join(json.dumps(c) + '\n' for c in claims))
                if change in ['wrong-owner', 'duplicate-proof']:
                    path = root / 'worker-000.json'; value = json.loads(path.read_text())
                    if change == 'wrong-owner': value['items'][0]['record'] = 0
                    else: value['items'].append(copy.deepcopy(value['items'][0]))
                    path.write_text(json.dumps(value))
                if change == 'unclaimed': (root / 'ro-queue-next.bin').write_bytes(struct.pack('<Q', 1))
                with self.assertRaises(ValueError): audit_shared_ro(root, 2, 'wrong' if change == 'wrong-plan' else 'plan')


if __name__ == '__main__': unittest.main()
