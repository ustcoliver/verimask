"""Record GPU ownership and reject occupied devices before VED workers start."""
import csv
import hashlib
import json
from pathlib import Path
import subprocess
import shutil
import threading
import time


class GPUOccupancyError(RuntimeError):
    """Explicit resource contention; safe for an unattended supervisor to retry."""


def query(uuid, kind, fields):
    command=['nvidia-smi','-i',uuid,f'--query-{kind}='+','.join(fields),'--format=csv,noheader,nounits']
    r=subprocess.run(command,capture_output=True,text=True,timeout=15)
    if r.returncode: raise RuntimeError(f'GPU query failed: {r.stderr.strip()}')
    return [dict(zip(fields,[v.strip() for v in row])) for row in csv.reader(r.stdout.splitlines()) if row]


def snapshot(uuid):
    query_start=time.time_ns()
    fields=['uuid','memory.total','memory.used','utilization.gpu']
    devices=query(uuid,'gpu',fields)
    if len(devices)!=1 or devices[0]['uuid']!=uuid: raise RuntimeError('GPU UUID query mismatch')
    apps=query(uuid,'compute-apps',['gpu_uuid','pid','process_name','used_gpu_memory'])
    return {'unix_ns':time.time_ns(),'query_start_unix_ns':query_start,'device':devices[0],'processes':apps}


def busy_reason(sample):
    if sample['processes']:
        return 'compute processes already present: '+', '.join(f"PID {p['pid']} ({p['process_name']}, {p['used_gpu_memory']} MiB)" for p in sample['processes'])
    d=sample['device']
    if float(d['memory.used'])>256: return f"pre-existing GPU memory {d['memory.used']} MiB > 256 MiB"
    if float(d['utilization.gpu'])>5: return f"pre-existing GPU utilization {d['utilization.gpu']}% > 5%"
    return None


def require_idle(uuid, path):
    samples=[]
    try:
        for i in range(3):
            s=snapshot(uuid); samples.append(s); reason=busy_reason(s)
            if reason: raise GPUOccupancyError('Target GPU is occupied; no experiment workers started. '+reason)
            if i<2: time.sleep(.25)
    except BaseException as e:
        path.write_text(json.dumps({'complete':False,'error':repr(e),'samples':samples},indent=2)+'\n')
        raise
    path.write_text(json.dumps({'complete':True,'samples':samples,'policy':'Three idle probes; no compute processes, <=256 MiB memory and <=5% utilization. No waiting or GPU switching.'},indent=2)+'\n')


def inventory():
    fields=['index','uuid','name','memory.total','pci.bus_id']
    r=subprocess.run(['nvidia-smi','--query-gpu='+','.join(fields),'--format=csv,noheader,nounits'],capture_output=True,text=True,timeout=15)
    if r.returncode: raise RuntimeError('Cannot enumerate GPUs: '+r.stderr.strip())
    cards=[dict(zip(fields,[v.strip() for v in row])) for row in csv.reader(r.stdout.splitlines()) if row]
    if not cards or len({c['uuid'] for c in cards})!=len(cards):
        raise RuntimeError('Expected a nonempty GPU inventory with unique UUIDs; inspect nvidia-smi before preparing a new profile')
    for c in cards:
        domain,rest=c['pci.bus_id'].split(':',1)
        node=Path('/sys/bus/pci/devices')/f'{int(domain,16):04x}:{rest.lower()}'/'numa_node'
        c['numa_node']=int(node.read_text()) if node.exists() else None
    return sorted(cards,key=lambda c:int(c['index']))


def choose_idle_gpu(preferred, path):
    cards=inventory();samples={c['uuid']:[] for c in cards};rejected={}
    for i in range(3):
        for c in cards:
            uuid=c['uuid']
            try:
                s=snapshot(uuid);samples[uuid].append(s)
                reason=busy_reason(s)
                if reason: rejected.setdefault(uuid,[]).append(reason)
            except Exception as e: rejected.setdefault(uuid,[]).append(repr(e))
        if i<2: time.sleep(.25)
    eligible=[c for c in cards if c['uuid'] not in rejected and len(samples[c['uuid']])==3]
    eligible.sort(key=lambda c:(c['uuid']!=preferred,int(c['index'])))
    selected=eligible[0] if eligible else None
    result={'complete':selected is not None,'inventory':cards,'samples':samples,'rejected':rejected,
        'preferred_uuid':preferred,'selected_device':selected,
        'policy':'Before each GPU case, probe every visible GPU three times. Prefer the original UUID if idle; otherwise lowest idle index. No compute processes, <=256 MiB, <=5% utilization. Recheck chosen device before launching workers.'}
    path.write_text(json.dumps(result,indent=2)+'\n')
    if selected is None:
        # Missing/failed queries are not evidence of contention; stop for inspection.
        error=GPUOccupancyError if all(len(samples[c['uuid']])==3 for c in cards) else RuntimeError
        raise error('All visible GPUs are occupied or unavailable; no experiment workers started. See '+str(path))
    return result


def belongs_to_run(args, out):
    return '-out' in args and args.index('-out')+1<len(args) and args[args.index('-out')+1]==str(out)


class ProcessMonitor:
    def __init__(self, uuid, out, folder):
        self.uuid,self.out,self.folder=uuid,out,folder
        self.stop=threading.Event(); self.owned=set(); self.external=set(); self.errors=[];self.samples=0
        self.error_events=[];self.started_unix_ns=time.time_ns()
        self.thread=threading.Thread(target=self.loop,daemon=True)

    def loop(self):
        with (self.folder/'gpu-processes.jsonl').open('w') as f:
            while not self.stop.is_set():
                query_start=time.time_ns()
                try:
                    s=snapshot(self.uuid)
                    for p in s['processes']:
                        pid=p['pid']
                        if pid in self.owned: p['classification']='experiment';continue
                        try: args=Path(f'/proc/{pid}/cmdline').read_bytes().decode(errors='replace').split('\0')
                        except (FileNotFoundError,ProcessLookupError): p['classification']='exited_before_inspection';continue
                        except PermissionError: args=[]
                        if belongs_to_run(args,self.out): self.owned.add(pid);p['classification']='experiment'
                        else: self.external.add(pid);p['classification']='external_or_unreadable'
                    f.write(json.dumps(s)+'\n');f.flush();self.samples+=1
                except Exception as e:
                    self.errors.append(repr(e))
                    self.error_events.append({'query_start_unix_ns':query_start,'unix_ns':time.time_ns(),'error':repr(e)})
                self.stop.wait(1)

    def __enter__(self): self.thread.start();return self
    def __exit__(self,*args):
        self.stop.set();self.thread.join(timeout=35)
        if self.thread.is_alive(): self.errors.append('GPU process monitor did not stop')
        report={'complete':not self.errors,'samples':self.samples,'experiment_pids':sorted(self.owned),
            'external_pids':sorted(self.external),'errors':self.errors,'error_events':self.error_events,
            'started_unix_ns':self.started_unix_ns,'prover_or_affinity_changed':False,
            'scope':'Extra controller-side NVML polling at 1 s; no affinity/prover/concurrency changes. Occupancy checks precede workers.'}
        (self.folder/'guard-summary.json').write_text(json.dumps(report,indent=2)+'\n')


def assess_generation_occupancy(folder, result):
    """Judge warmup/generation overlap, excluding later verification/export.

    For older rows without query bounds, use the previous sample's timestamp
    as a conservative lower bound. A query straddling generation end counts
    as possibly overlapping; late post-generation activity cannot reject it.
    """
    rows=[json.loads(line) for line in (folder/'gpu-processes.jsonl').read_text().splitlines()]
    monitor=json.loads((folder/'guard-summary.json').read_text())
    start=result['scheduled_start_unix_ns'];end=result['generation_end_unix_ns']
    before=set();after=set();previous=monitor.get('started_unix_ns',0)
    for row in rows:
        lower=row.get('query_start_unix_ns',previous)
        pids={p['pid'] for p in row['processes'] if p.get('classification')=='external_or_unreadable'}
        (before if lower<=end else after).update(pids)
        previous=row['unix_ns']
    error_events=monitor.get('error_events',[])
    errors_before=[e for e in error_events if e.get('query_start_unix_ns',0)<=end]
    if len(monitor.get('errors',[]))>len(error_events):
        errors_before.append({'error':'Unbounded monitor error; conservatively reject'})
    covered=bool(rows) and rows[0]['unix_ns']<=start and rows[-1]['unix_ns']>=end
    result={'complete':True,'passed':covered and not before and not errors_before,
        'generation_window':{'start_unix_ns':start,'end_unix_ns':end},'sampling_covers_generation':covered,
        'external_before_generation_end':sorted(before),'external_after_generation_end':sorted(after),
        'errors_before_generation_end':errors_before,'errors_after_generation_end':[e for e in error_events if e.get('query_start_unix_ns',0)>end],
        'policy':'Reject observed external activity or monitor errors before generation end (including loading/warmup). Preserve later activity as evidence; it does not invalidate proof generation time. Straddling queries count as possible overlap.',
        'source_files':{n:hashlib.sha256((folder/n).read_bytes()).hexdigest() for n in ('gpu-processes.jsonl','guard-summary.json')}}
    return result


def attach_gpu_evidence(result, folder, run, choice, assessment):
    for name in ('gpu-processes.jsonl','guard-summary.json'):
        if (folder/name).resolve()!=(run/name).resolve():shutil.copy2(folder/name,run/name)
    path=run/'gpu-generation-guard.json'
    path.write_text(json.dumps(assessment,indent=2)+'\n')
    result['gpu_guard']={'file':path.name,'sha256':hashlib.sha256(path.read_bytes()).hexdigest()}
    if choice is not None:
        if (folder/'gpu-selection.json').resolve()!=(run/'gpu-selection.json').resolve():shutil.copy2(folder/'gpu-selection.json',run/'gpu-selection.json')
        device=choice['selected_device']
        result['gpu_selection']={'file':'gpu-selection.json','sha256':hashlib.sha256((run/'gpu-selection.json').read_bytes()).hexdigest(),
            'uuid':device['uuid'],'index':device['index'],'name':device['name'],'pci_bus_id':device['pci.bus_id'],'numa_node':device.get('numa_node')}


def guarded_run(driver, original, label, n, name, plan, folder, auto_select=False, **kwargs):
    cfg=driver.CONFIGS[label]
    if 'gpu' not in cfg: return original(label,n,name,plan,**kwargs)
    folder.mkdir(parents=True,exist_ok=False)
    choice=None
    if auto_select:
        choice=choose_idle_gpu(cfg['gpu'],folder/'gpu-selection.json')
        cfg={**cfg,'gpu':choice['selected_device']['uuid']}
        print(f"Selected GPU {choice['selected_device']['index']}: {cfg['gpu']}",flush=True)
    require_idle(cfg['gpu'],folder/'gpu-before.json')
    monitor=ProcessMonitor(cfg['gpu'],driver.ROOT/'runs'/name,folder)
    previous=driver.CONFIGS[label]
    try:
        driver.CONFIGS[label]=cfg
        with monitor:
            result=original(label,n,name,plan,**kwargs)
    finally:
        driver.CONFIGS[label]=previous
        if choice is not None and (driver.ROOT/'runs'/name).exists():
            shutil.copy2(folder/'gpu-selection.json',driver.ROOT/'runs'/name/'gpu-selection.json')
    assessment=assess_generation_occupancy(folder,result)
    attach_gpu_evidence(result,folder,driver.ROOT/'runs'/name,choice,assessment)
    driver.write(driver.ROOT/'runs'/name/'summary.json',result)
    if not assessment['passed']:
        # Preserve all artifacts but prevent normal resume from treating an
        # externally occupied case as a clean completed measurement.
        summary=driver.ROOT/'runs'/name/'summary.json'
        summary.rename(summary.with_name('summary-with-gpu-interference.json'))
        error=GPUOccupancyError if (assessment['sampling_covers_generation'] and
            assessment['external_before_generation_end'] and not assessment['errors_before_generation_end']) else RuntimeError
        raise error(f'GPU ownership check failed; preserve this attempt and retry later. See {folder}')
    return result


def validate_selected_run(original, root, job, entry, *args, **kwargs):
    guard=entry['summary'].get('gpu_guard')
    if guard is not None:
        if guard['file']!='gpu-generation-guard.json':raise ValueError('Unexpected GPU time-window evidence')
        run=root/'runs'/entry['run'];path=run/guard['file']
        if hashlib.sha256(path.read_bytes()).hexdigest()!=guard['sha256']:raise ValueError('GPU time-window SHA mismatch')
        assessment=json.loads(path.read_text())
        if not assessment['passed'] or assessment!=assess_generation_occupancy(run,entry['summary']):raise ValueError('GPU time-window evidence mismatch')
    meta=entry['summary'].get('gpu_selection')
    if meta is None: return original(root,job,entry,*args,**kwargs)
    if job['mode']!='gpu' or meta['file']!='gpu-selection.json': raise ValueError('Unexpected GPU choice metadata')
    run=root/'runs'/entry['run'];path=run/meta['file']
    if hashlib.sha256(path.read_bytes()).hexdigest()!=meta['sha256']: raise ValueError('GPU choice SHA mismatch')
    choice=json.loads(path.read_text());cards=choice['inventory'];selected=choice['selected_device']
    if not choice['complete'] or len(cards)!=3 or len({c['uuid'] for c in cards})!=3 or any(c['name']!='NVIDIA GeForce RTX 4090' for c in cards) or len({c['memory.total'] for c in cards})!=1:
        raise ValueError('GPU inventory mismatch')
    if selected not in cards or selected['uuid']!=meta['uuid'] or selected['index']!=meta['index'] or selected['uuid'] in choice['rejected']:
        raise ValueError('GPU selection mismatch')
    if meta['name']!=selected['name'] or meta['pci_bus_id']!=selected['pci.bus_id'] or meta.get('numa_node')!=selected.get('numa_node'):
        raise ValueError('GPU topology metadata mismatch')
    probes=choice['samples'][selected['uuid']]
    if len(probes)!=3 or any(busy_reason(s) for s in probes): raise ValueError('Chosen GPU was not idle')
    cfg=json.loads((run/'configuration.json').read_text());commands=json.loads((run/'commands.json').read_text())
    if cfg['config']['gpu']!=meta['uuid'] or any(c['env']['CUDA_VISIBLE_DEVICES']!=meta['uuid'] for c in commands):
        raise ValueError('Actual GPU worker environment differs from selection')
    effective={**job,'configuration':{**job['configuration'],'gpu':meta['uuid']}}
    return original(root,effective,entry,*args,**kwargs)
