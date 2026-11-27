"""Public-adapter regressions for CPU-only runs and immutable paper inputs."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import json
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import run_ved_100k as campaign
import ved_campaign_runtime as runtime
import run_ved_100k_case as case
from output_paths import PAPER


class PublicCampaignTests(unittest.TestCase):
    def test_small_gpu_profile_uses_requested_workers_with_disjoint_cpus(self):
        profile = runtime.topology()
        profile.update(cpu_nodes={'0': [4, 5, 6, 7]}, logical_cpu_budget=8, gpu_workers=2)
        cards = [{'uuid': 'test', 'numa_node': 0}]
        with tempfile.TemporaryDirectory() as directory, patch.object(campaign.guard, 'inventory', return_value=cards):
            specs, uuids, config = case.allocate_case(Path(directory), case.DEFAULT_SINGLE_GPU_LABEL, 32, ['test'], profile)
        self.assertEqual(sum(bool(spec['gpu']) for spec in specs), 2)
        cpus = [cpu for spec in specs for cpu in spec['cpus']]
        self.assertEqual(len(cpus), 8)
        self.assertEqual(len(set(cpus)), 8)
        self.assertEqual(config['ro_per_gpu'], 2)
        self.assertEqual(case.CONFIGS[case.DEFAULT_SINGLE_GPU_LABEL]['ro_per_gpu'], 8)

    def test_invalid_small_gpu_profile_is_rejected(self):
        for workers in (0, -1, 49, 1.5):
            with self.subTest(workers=workers), tempfile.TemporaryDirectory() as directory:
                (Path(directory)/'topology.json').write_text(json.dumps({'gpu_workers': workers}))
                with self.assertRaises(ValueError):
                    runtime.topology(directory)

    def test_incomplete_or_failed_campaign_cannot_report_success(self):
        for failed in (False, True):
            with self.subTest(failed=failed), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                args = SimpleNamespace(root=root, records=2, repeats=1, modes='cpu',
                    shards_dir=root/'shards', prepared_root=root/'prepare', dry_run=False, resume=False)
                def measure(*values):
                    if failed:
                        values[2]['failures'].append({'error': 'test failure'})
                with patch.object(campaign, 'check_root'), patch.object(campaign, 'stage_driver'), \
                        patch.object(campaign, 'environment'), patch.object(campaign, 'summarise', return_value={}), \
                        patch.object(campaign, 'run_mode', side_effect=measure):
                    error = RuntimeError if failed else runtime.PartialCampaign
                    with self.assertRaises(error):
                        campaign.execute_locked(args)
                state = json.loads((root/'campaign-100k.json').read_text())
                self.assertFalse(state['complete'])
                self.assertEqual(state['status'], 'failed' if failed else 'partial')

    def test_reserved_gpu_never_switches_to_another_device(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(
                campaign.os.environ, {'GPU_LEASE_UUID': 'reserved', 'GPU_LEASE_CGROUP': '/test'}), \
                patch.object(campaign.guard, 'inventory', return_value=[{'uuid': 'other'}]), \
                patch.object(campaign.guard, 'choose_idle_gpu') as choose:
            self.assertIsNone(campaign.single_gpu(Path(directory)/'gpu.json'))
            choose.assert_not_called()

    def test_reserved_gpu_is_checked_and_recorded(self):
        card = {'uuid': 'reserved', 'index': '1'}
        with tempfile.TemporaryDirectory() as directory, patch.dict(
                campaign.os.environ, {'GPU_LEASE_UUID': 'reserved', 'GPU_LEASE_CGROUP': '/test'}), \
                patch.object(campaign.guard, 'inventory', return_value=[card]), \
                patch.object(campaign.guard, 'require_idle') as check, \
                patch.object(campaign.guard, 'choose_idle_gpu') as choose:
            path = Path(directory)/'gpu.json'
            check.side_effect = lambda *_: runtime.write(path, {'complete': True})
            self.assertEqual(campaign.single_gpu(path), card)
            self.assertEqual(json.loads(path.read_text())['leased_uuid'], 'reserved')
            choose.assert_not_called()

    def test_cpu_preflight_does_not_require_cuda_runtime(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root/'selection.json').write_text(json.dumps({'records': [{}]}))
            (root/'prepared').mkdir()
            (root/'prepared/0000.gob').write_bytes(b'input')
            (root/'record-prove').touch()
            (root/'setup').mkdir()
            args = SimpleNamespace(root=root, records=1, modes=['cpu'],
                                   shards_dir=root/'shards', prepared_root=root/'prepare')
            self.assertIsNone(campaign.check_root(args))
            args.modes = ['gpu']
            with self.assertRaisesRegex(SystemExit, 'missing GPU runtime'):
                campaign.check_root(args)

    def test_cpu_environment_does_not_invoke_nvidia_tools(self):
        result = SimpleNamespace(returncode=0, stdout='', stderr='')
        with tempfile.TemporaryDirectory() as directory, patch.object(
                campaign.subprocess, 'run', return_value=result) as execute:
            args = SimpleNamespace(records=1, repeats=1, modes=['cpu'])
            campaign.environment(Path(directory), args, [])
            self.assertEqual([call.args[0] for call in execute.call_args_list],
                             [['uname', '-a'], ['lscpu']])

    def test_durable_writer_refuses_adopted_paper_directory(self):
        with self.assertRaisesRegex(ValueError, 'Paper data is read-only'):
            runtime.write(PAPER/'campaign.json', {'complete': True})

    def test_durable_writer_refuses_symlink_into_paper_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            alias = Path(directory)/'alias'
            alias.symlink_to(PAPER, target_is_directory=True)
            with self.assertRaisesRegex(ValueError, 'Paper data is read-only'):
                runtime.write(alias/'campaign.json', {})


if __name__ == '__main__':
    unittest.main()
