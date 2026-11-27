import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import tempfile
import hashlib
import json
from pathlib import Path, PurePosixPath
import unittest
from unittest.mock import patch
import ved_gpu_guard as g


class GuardTests(unittest.TestCase):
    def assessment(self,rows,errors=()):
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            (folder/'gpu-processes.jsonl').write_text(''.join(json.dumps(x)+'\n' for x in rows))
            (folder/'guard-summary.json').write_text(json.dumps({'errors':[x['error'] for x in errors],'error_events':list(errors)}))
            return g.assess_generation_occupancy(folder,{'scheduled_start_unix_ns':1000,'generation_end_unix_ns':2000})

    def test_post_generation_activity_does_not_reject_measurement(self):
        rows=[{'unix_ns':500,'processes':[]},{'unix_ns':1500,'processes':[]},{'unix_ns':2100,'processes':[]},
              {'unix_ns':3000,'processes':[{'pid':'456','classification':'external_or_unreadable'}]}]
        a=self.assessment(rows)
        self.assertTrue(a['passed']);self.assertEqual(a['external_after_generation_end'],['456'])
        a=self.assessment(rows,[{'query_start_unix_ns':3000,'unix_ns':3100,'error':'late monitoring timeout'}])
        self.assertTrue(a['passed']);self.assertEqual(len(a['errors_after_generation_end']),1)

    def test_generation_and_straddling_queries_reject_measurement(self):
        for query_start,stamp in ((1400,1500),(1900,2100)):
            rows=[{'unix_ns':500,'processes':[]},{'unix_ns':stamp,'query_start_unix_ns':query_start,
                   'processes':[{'pid':'456','classification':'external_or_unreadable'}]},{'unix_ns':3000,'processes':[]}]
            a=self.assessment(rows)
            self.assertFalse(a['passed']);self.assertEqual(a['external_before_generation_end'],['456'])

    def test_monitoring_error_during_generation_or_missing_coverage_rejects(self):
        rows=[{'unix_ns':500,'processes':[]},{'unix_ns':2500,'processes':[]}]
        a=self.assessment(rows,[{'query_start_unix_ns':1500,'unix_ns':1800,'error':'query failed'}])
        self.assertFalse(a['passed'])
        self.assertFalse(self.assessment([{'unix_ns':2500,'processes':[]}])['passed'])

    def cards(self):
        return [{'index':str(i),'uuid':f'card{i}','name':'NVIDIA GeForce RTX 4090','memory.total':'24564','pci.bus_id':f'0000:0{i}:00.0','numa_node':i%2} for i in range(3)]

    def probe(self,uuid,busy=()):
        active=uuid in busy
        return {'processes':[{'pid':'123','process_name':'other','used_gpu_memory':'22720'}] if active else [],
                'device':{'uuid':uuid,'memory.used':'22720' if active else '1','utilization.gpu':'100' if active else '0'}}

    def test_selection_checks_all_cards_and_prefers_original_when_idle(self):
        calls=[]
        def probe(uuid): calls.append(uuid);return self.probe(uuid)
        with tempfile.TemporaryDirectory() as tmp,patch.object(g,'inventory',return_value=self.cards()),patch.object(g,'snapshot',side_effect=probe),patch.object(g.time,'sleep'):
            choice=g.choose_idle_gpu('card1',Path(tmp)/'selection.json')
            self.assertEqual(choice['selected_device']['uuid'],'card1')
            self.assertEqual(calls.count('card0'),3);self.assertEqual(calls.count('card1'),3);self.assertEqual(calls.count('card2'),3)

    def test_original_busy_selects_other_card_and_all_busy_stops(self):
        with tempfile.TemporaryDirectory() as tmp,patch.object(g,'inventory',return_value=self.cards()),patch.object(g.time,'sleep'):
            with patch.object(g,'snapshot',side_effect=lambda u:self.probe(u,('card1',))):
                choice=g.choose_idle_gpu('card1',Path(tmp)/'selection.json')
                self.assertEqual(choice['selected_device']['uuid'],'card0')
            with patch.object(g,'snapshot',side_effect=lambda u:self.probe(u,('card0','card1'))):
                choice=g.choose_idle_gpu('card1',Path(tmp)/'selection-two-busy.json')
                self.assertEqual(choice['selected_device']['uuid'],'card2')
            with patch.object(g,'snapshot',side_effect=lambda u:self.probe(u,('card0','card1','card2'))):
                with self.assertRaisesRegex(RuntimeError,'All visible GPUs are occupied'):
                    g.choose_idle_gpu('card1',Path(tmp)/'busy.json')

    def test_selected_gpu_is_used_and_original_config_restored_and_validated(self):
        cards=self.cards()
        class Monitor:
            external=set();errors=[]
            def __init__(self,uuid,out,folder):self.folder=folder
            def __enter__(self):return self
            def __exit__(self,*args):
                rows=[{'unix_ns':50,'processes':[]},{'unix_ns':150,'processes':[{'pid':p,'classification':'external_or_unreadable'} for p in self.external]},{'unix_ns':250,'processes':[]}]
                (self.folder/'gpu-processes.jsonl').write_text(''.join(json.dumps(x)+'\n' for x in rows))
                (self.folder/'guard-summary.json').write_text(json.dumps({'errors':[]}))
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);(root/'runs').mkdir()
            class Driver:
                ROOT=root;CONFIGS={'gpu':{'gpu':'card1','ro':[8,2],'ch_procs':1}}
                @staticmethod
                def write(p,x):p.write_text(json.dumps(x))
            original_cfg=Driver.CONFIGS['gpu']
            def original(*args,**kwargs):
                self.assertEqual(Driver.CONFIGS['gpu']['gpu'],'card0')
                run=root/'runs/r1';run.mkdir()
                Driver.write(run/'configuration.json',{'config':Driver.CONFIGS['gpu']})
                Driver.write(run/'commands.json',[{'env':{'CUDA_VISIBLE_DEVICES':'card0'}}])
                Driver.write(run/'summary.json',{'complete':True,'scheduled_start_unix_ns':100,'generation_end_unix_ns':200})
                return {'complete':True,'scheduled_start_unix_ns':100,'generation_end_unix_ns':200}
            with patch.object(g,'inventory',return_value=cards),patch.object(g,'snapshot',side_effect=lambda u:self.probe(u,('card1',))),patch.object(g.time,'sleep'),patch.object(g,'ProcessMonitor',Monitor):
                result=g.guarded_run(Driver,original,'gpu',64,'r1',Path('plan'),root/'guard',auto_select=True)
            self.assertIs(Driver.CONFIGS['gpu'],original_cfg)
            self.assertEqual(original_cfg['gpu'],'card1')
            self.assertEqual(result['gpu_selection']['uuid'],'card0')
            job={'mode':'gpu','configuration':original_cfg}
            entry={'run':'r1','summary':result}
            seen=[]
            def validate(root,effective,entry,*args,**kw):seen.append(effective);return 'passed'
            self.assertEqual(g.validate_selected_run(validate,root,job,entry),'passed')
            self.assertEqual(seen[0]['configuration']['gpu'],'card0')
            self.assertEqual(job['configuration']['gpu'],'card1')
            path=root/'runs/r1/gpu-selection.json';path.write_text(path.read_text()+' ')
            with self.assertRaisesRegex(ValueError,'SHA mismatch'):g.validate_selected_run(validate,root,job,entry)

    def test_occupied_gpu_never_starts_workers(self):
        class Driver:
            CONFIGS={'gpu':{'gpu':'test'}}
        calls=[]
        s={'processes':[{'pid':'123','process_name':'other','used_gpu_memory':'22720'}],
            'device':{'memory.used':'22720','utilization.gpu':'100'}}
        with tempfile.TemporaryDirectory() as tmp,patch.object(g,'snapshot',return_value=s):
            folder=Path(tmp)/'attempt'
            with self.assertRaisesRegex(RuntimeError,'no experiment workers started'):
                g.guarded_run(Driver,lambda *a,**kw:calls.append(a),'gpu',64,'run',Path('plan'),folder)
            self.assertFalse(calls)
            self.assertTrue((folder/'gpu-before.json').exists())

    def test_run_ownership_uses_exact_output_path(self):
        self.assertTrue(g.belongs_to_run(['worker','-out','/a/runs/r1','-spec','a'],PurePosixPath('/a/runs/r1')))
        self.assertFalse(g.belongs_to_run(['worker','-out','/a/runs/r10'],PurePosixPath('/a/runs/r1')))
        self.assertFalse(g.belongs_to_run(['other','--out','/a/runs/r1'],PurePosixPath('/a/runs/r1')))

    def test_memory_and_activity_without_process_visibility_are_rejected(self):
        for memory,util in [('22720','0'),('1','100')]:
            self.assertIsNotNone(g.busy_reason({'processes':[],'device':{'memory.used':memory,'utilization.gpu':util}}))
        self.assertIsNone(g.busy_reason({'processes':[],'device':{'memory.used':'1','utilization.gpu':'0'}}))

    def test_interfered_result_is_preserved_but_not_recovered_as_clean(self):
        class Monitor:
            external={'456'};errors=[]
            def __init__(self,uuid,out,folder):self.folder=folder
            def __enter__(self):return self
            def __exit__(self,*args):
                rows=[{'unix_ns':50,'processes':[]},{'unix_ns':150,'processes':[{'pid':p,'classification':'external_or_unreadable'} for p in self.external]},{'unix_ns':250,'processes':[]}]
                (self.folder/'gpu-processes.jsonl').write_text(''.join(json.dumps(x)+'\n' for x in rows))
                (self.folder/'guard-summary.json').write_text(json.dumps({'errors':[]}))
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            class Driver:
                CONFIGS={'gpu':{'gpu':'test'}};ROOT=root
                @staticmethod
                def write(p,x):p.write_text(json.dumps(x))
            run=root/'runs/r1';run.mkdir(parents=True)
            def original(*args,**kwargs):
                (run/'summary.json').write_text(json.dumps({'complete':True,'scheduled_start_unix_ns':100,'generation_end_unix_ns':200}))
                return {'complete':True,'scheduled_start_unix_ns':100,'generation_end_unix_ns':200}
            with patch.object(g,'require_idle'),patch.object(g,'ProcessMonitor',Monitor):
                with self.assertRaisesRegex(RuntimeError,'ownership check failed'):
                    g.guarded_run(Driver,original,'gpu',64,'r1',Path('plan'),root/'guard')
            self.assertFalse((run/'summary.json').exists())
            self.assertTrue(json.loads((run/'summary-with-gpu-interference.json').read_text())['complete'])


if __name__=='__main__':unittest.main()
