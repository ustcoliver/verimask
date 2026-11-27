import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import json
import struct
import tempfile
import unittest
import os
import sys
import io
import contextlib
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import patch

import report_ved_100k as report
import select_ved_request as selection
import ved_campaign_runtime as runtime
import run_ved_100k_case as case
import run_ved_100k as campaign
from test_ved_100k import verified_run


class ReviewRegressionTests(unittest.TestCase):
    def test_run_path_traversal_is_rejected_before_allocation(self):
        with patch.object(case,'StorageGuard') as storage:
            with self.assertRaisesRegex(ValueError,'single directory'):
                case.run_case(Path('/unused'),'cpu',1025,'../../outside',Path('/plan.json'))
            storage.assert_not_called()

    def test_uncalibrated_large_multi_stops_before_probing_or_starting_hosts(self):
        with tempfile.TemporaryDirectory() as tmp:
            state={'runs':[],'skipped':[],'failures':[]}
            args=SimpleNamespace(resume=False,repeats=1,records=5000)
            with patch.object(campaign,'labf_check') as remote:
                with self.assertRaisesRegex(runtime.UnsafeToContinue,'calibrated three-GPU'):
                    campaign.run_mode(Path(tmp),args,state,'multi',None,[])
                remote.assert_not_called()
            self.assertTrue(state['failures'][0]['abort'])

    def test_linux_entry_crlf_shebang_and_permissions(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'entry.sh';p.write_bytes(b'#!/bin/sh\r\nexit 0\r\n')
            with self.assertRaisesRegex(ValueError,'CRLF'):runtime.check_linux_entry(p)
            p.write_bytes(b'exit 0\n')
            with self.assertRaisesRegex(ValueError,'shebang'):runtime.check_linux_entry(p,True)
            p.write_bytes(b'#!/bin/sh\nexit 0\n');p.chmod(0o600)
            if os.name=='posix':
                with self.assertRaisesRegex(ValueError,'not executable'):runtime.check_linux_entry(p,True)
            p.chmod(0o700);runtime.check_linux_entry(p,True)

    def test_gpu3_each_card_uses_its_own_numa_and_disjoint_cpu_budget(self):
        specs=case.allocate_gpu(1025,['a','b','c'],numa_nodes={'a':0,'b':1,'c':1})
        for sp in specs:
            if sp['gpu']:
                allowed=set(case.NODES[0 if sp['gpu_uuid']=='a' else 1])
                self.assertTrue(all(cpu in allowed or cpu-56 in allowed for cpu in sp['cpus']))
        flat=[cpu for sp in specs for cpu in sp['cpus']]
        self.assertEqual(len(flat),len(set(flat)));self.assertEqual(len(flat),96)

    def test_topology_preflight_rejects_wrong_smt_or_numa(self):
        profile={'cpu_nodes':{'0':[4]},'smt_offset':56}
        with tempfile.TemporaryDirectory() as tmp:
            sysfs=Path(tmp);p=sysfs/'cpu4/topology';p.mkdir(parents=True)
            (p/'thread_siblings_list').write_text('4,60\n');(sysfs/'cpu4/node0').mkdir()
            runtime.check_cpu_topology(profile,sysfs)
            (p/'thread_siblings_list').write_text('4,61\n')
            with self.assertRaisesRegex(ValueError,'sibling/NUMA mismatch'):runtime.check_cpu_topology(profile,sysfs)
            (p/'thread_siblings_list').write_text('4,60\n');(sysfs/'cpu4/node0').rmdir()
            with self.assertRaisesRegex(ValueError,'sibling/NUMA mismatch'):runtime.check_cpu_topology(profile,sysfs)

    def test_collect_includes_storage_and_phase_boundaries(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);out=root/'runs/cpu-r1';summary=verified_run(out,1)
            worker=runtime.read(out/'worker-000.json')
            for it in worker['items']:
                it.update(kind='RO' if it['slot']==-1 else 'CH',end_unix_ns=2_000_000_000,
                          start_unix_ns=1_000_000_000,assignment_ns=1,witness_ns=1,prove_ns=1)
            worker.update(num_cpu=1,gomaxprocs=1,generation_end_unix_ns=2_000_000_000,generation_cpu_seconds=.5)
            runtime.write(out/'worker-000.json',worker)
            runtime.write(root/'selection.json',{});runtime.write(root/'plan.json',{'request':{'records':1}})
            progress={'epoch':1_000_000_000,'loading_wall_seconds':.5,'samples':[{'phase':'generation','rss_bytes':100}],
                      'loading_start_unix_ns':500_000_000,'export_start_unix_ns':2_000_000_000,'export_end_unix_ns':3_000_000_000}
            result=case.collect_case(root,out,'cpu',1,[],root/'plan.json',[{'id':0,'procs':1}],{},progress,
                {'verification_start_unix_ns':3_000_000_000,'verification_end_unix_ns':4_000_000_000,'verification_wall_seconds':1},
                SimpleNamespace(minimum_available_bytes=123))
            self.assertEqual(result['minimum_available_bytes_observed'],123)
            self.assertEqual(result['phase_timeline']['CH']['wall_seconds'],1)
            self.assertEqual(result['phase_timeline']['independent_verification']['wall_seconds'],1)

    def test_resume_does_not_probe_idle_gpu_before_accepting_completed_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);args=SimpleNamespace(resume=True,repeats=1)
            state={'runs':[],'skipped':[],'failures':[]}
            with patch.object(campaign,'previous_run',return_value=('gpu-r1',{'complete':True})), \
                    patch.object(campaign,'finalize_single_case') as finalize, \
                    patch.object(campaign,'single_gpu',side_effect=AssertionError('must not probe idle GPU')):
                campaign.run_mode(root,args,state,'gpu',None,[])
            finalize.assert_called_once();self.assertEqual(len(state['runs']),1)

    def test_multi_cleanup_rejects_wrong_remote_binding_before_touching_any_host(self):
        with patch.object(report,'finalize_run') as finalize:
            with self.assertRaises(runtime.UnsafeToContinue):
                campaign.finalize_multi_case(Path('/unused'),'multi-r1',{'labf_host':'wrong','labf_root':'/x'},
                    SimpleNamespace(labf_host='labf',labf_root='/x'),{'shards':[]})
            finalize.assert_not_called()

    def test_multi_acceptance_requires_both_hosts_and_rejects_remote_hash_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);name='multi-r1'
            gpu=root/'multi/gpu-shard/runs'/name;gs=verified_run(gpu)
            local=report.finalize_run(gpu)
            remote_run=root/'remote/runs'/name;rs=verified_run(remote_run)
            remote_cleanup=report.finalize_run(remote_run)
            remote={'complete':True,'verification':rs['verification'],'cleanup':remote_cleanup,
                'acceptance':runtime.read(remote_run/'run-acceptance.json'),
                'acceptance_sha256':report.sha256(remote_run/'run-acceptance.json'),
                'summary_sha256':report.sha256(remote_run/'summary.json'),
                'verification_sha256':report.sha256(remote_run/'verification.json')}
            runtime.write(root/'multi'/f'labf-{name}-acceptance.json',remote)
            runtime.write(root/'multi'/f'{name}-cleanup.json',{'complete':True,'gpu':local,'labf':remote_cleanup})
            entry={'name':name,'summary':{'gpu_shard':gs,'labf_shard':rs}}
            report.validate_multi_evidence(root,entry)
            remote['verification_sha256']='tampered'
            runtime.write(root/'multi'/f'labf-{name}-acceptance.json',remote)
            with self.assertRaisesRegex(ValueError,'hash mismatch'):report.validate_multi_evidence(root,entry)


    def test_real_selection_small_fixture_and_duplicate_input_rejection(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);(root/'input').mkdir();(root/'months').mkdir()
            def fixtures(ids):
                rows=[]
                for record_id in ids:
                    row=[0]*23;row[0]=record_id;row[7]=30*10**14;rows.append(struct.pack('>Q22q',*row))
                p=root/'input/rows.bin';p.write_bytes(b''.join(rows))
                runtime.write(root/'input/index.json',{'complete':True,'rows':len(ids),'schema':{},'partitions':[
                    {'id':1,'month':'x','vehicle':1,'attributes':['EV'],'file':'rows.bin','rows':len(ids),'data':{'sha256':selection.sha(p)}}]})
                runtime.write(root/'months/roots.json',{'complete':True,'months':[{'metadata':{'root':'r'}}]})
            fixtures([1,2]);value=selection.select(root,root/'good.json',2,expected_rows=2,expected_eligible=2,expected_months=1)
            self.assertEqual(len(value['records']),2)
            fixtures([1,1])
            with self.assertRaisesRegex(ValueError,'duplicate'):selection.select(root,root/'bad.json',2)
            self.assertFalse((root/'bad.json').exists())

    def test_atomic_replace_failure_preserves_old_complete_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'state.json';runtime.write(path,{'status':'old'})
            with patch.object(runtime.os,'replace',side_effect=OSError('disk error')):
                with self.assertRaises(OSError):runtime.write(path,{'status':'new'})
            self.assertEqual(json.loads(path.read_text()),{'status':'old'})
            self.assertEqual(list(Path(tmp).glob('*.tmp')),[])

    def test_statuses_do_not_confuse_skips_or_duplicate_runs_with_complete(self):
        state={'modes':['cpu','gpu'],'repeats':1,'runs':[],'failures':[],'skipped':[]}
        self.assertEqual(runtime.campaign_status(state),'partial')
        state['skipped']=[{'mode':'gpu'}]
        self.assertEqual(runtime.campaign_status(state),'skipped')
        state['runs']=[{'mode':'cpu','repeat':1}]
        self.assertEqual(runtime.campaign_status(state),'partial')
        state['skipped']=[];state['runs'].append({'mode':'gpu','repeat':1})
        self.assertEqual(runtime.campaign_status(state),'complete')
        state['runs'].append({'mode':'gpu','repeat':1})
        self.assertEqual(runtime.campaign_status(state),'partial')
        state['failures']=[{'error':'worker crashed'}]
        self.assertEqual(runtime.campaign_status(state),'failed')

    def test_manifest_covers_resource_samples_and_rejects_changed_pinned_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);run=root/'runs/cpu-r1';verified_run(run)
            (run/'cpu-per-core.csv').write_text('samples\n')
            (run/'worker-000.log').write_text('worker log\n')
            report.finalize_run(run)
            m=report.manifest(root,True,True)
            self.assertIn('runs/cpu-r1/cpu-per-core.csv',m['files'])
            self.assertIn('runs/cpu-r1/worker-000.log',m['files'])
            (run/'cpu-per-core.csv').write_text('tampered\n')
            with self.assertRaisesRegex(ValueError,'accepted evidence changed'):report.manifest(root,True,True)

    def test_report_invalidates_old_success_verdict_and_retains_it_on_tampering(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);run=root/'runs/cpu-r1';summary=verified_run(run)
            summary.update(generation_wall_seconds=1,gpu_uuids=[])
            runtime.write(run/'summary.json',summary);report.finalize_run(run)
            runtime.write(root/'campaign-100k.json',{'complete':True,'records':2,'repeats':1,'modes':['cpu'],
                'runs':[{'mode':'cpu','repeat':1,'name':'cpu-r1','summary':summary}], 'skipped':[],'failures':[]})
            runtime.write(root/'evidence-manifest.json',report.manifest(root,True,True))
            original=(root/'evidence-manifest.json').read_bytes()
            (run/'independent-verify.log').write_text('tampered')
            with patch.object(sys,'argv',['report','--root',str(root)]),contextlib.redirect_stdout(io.StringIO()):
                with self.assertRaises(SystemExit) as error:report.main()
            self.assertEqual(error.exception.code,1)
            self.assertFalse(runtime.read(root/'evidence-manifest.json')['complete'])
            self.assertEqual(next(root.glob('evidence-manifest-before-rejection-*.json')).read_bytes(),original)

    def test_selection_unique_ids_and_source_positions(self):
        good=[{'record_id':1,'dataset_id':4,'record_index':0},{'record_id':2,'dataset_id':4,'record_index':1}]
        selection.validate_unique_records(good)
        for bad in [[good[0],{**good[1],'record_id':1}], [good[0],{**good[1],'record_index':0}]]:
            with self.assertRaises(ValueError):selection.validate_unique_records(bad)


if __name__=='__main__':unittest.main()
