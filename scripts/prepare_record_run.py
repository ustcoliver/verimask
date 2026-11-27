"""Prepare a self-contained record-batch run with fresh keys and pinned inputs."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'experiments'))
from output_paths import output_directory
from select_ved_request import validate_unique_records
import run_ved_100k as campaign
import ved_campaign_runtime as runtime


def fingerprint(path):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1 << 20), b''):
            digest.update(block)
    return {'bytes': path.stat().st_size, 'sha256': digest.hexdigest()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--topology', type=Path, required=True,
                        help='Explicit SMT/NUMA profile checked against this Linux host')
    parser.add_argument('--selection', type=Path)
    parser.add_argument('--all-input', type=Path, help='Existing all-field prepared inputs')
    parser.add_argument('--records', type=int, help='Selection prefix; synthetic default: 2')
    parser.add_argument('--gpu-binary', type=Path)
    parser.add_argument('--gpu-install', type=Path, help='setup_gpu.py install directory')
    parser.add_argument('--prepare-jobs', type=int, default=1)
    args = parser.parse_args()
    if sys.platform != 'linux':
        parser.error('Linux is required')
    if bool(args.gpu_binary) != bool(args.gpu_install):
        parser.error('--gpu-binary and --gpu-install must be supplied together')
    if args.all_input and not args.selection:
        parser.error('--all-input requires --selection')
    if args.records is not None and not 1 <= args.records <= 100000:
        parser.error('--records must be in 1..100000')
    if not 1 <= args.prepare_jobs <= 16:
        parser.error('--prepare-jobs must be in 1..16')
    out = output_directory(args.out)
    out.mkdir(parents=True, exist_ok=False)
    (out/'preflight').mkdir()
    shutil.copyfile(args.topology, out/'topology.json')
    profile = runtime.topology(out)
    runtime.check_cpu_topology(profile)
    env = os.environ | {'GOTOOLCHAIN': 'go1.26.8', 'GOAMD64': 'v1',
                        'CGO_ENABLED': '0', 'GOMAXPROCS': str(profile['logical_cpu_budget'])}
    commands = []

    def execute(argv, name):
        commands.append(list(map(str, argv)))
        runtime.write(out/'preparation-commands.json', commands)
        with (out/(name+'.log')).open('wb') as log:
            subprocess.run(commands[-1], cwd=ROOT, env=env, stdout=log,
                           stderr=subprocess.STDOUT, check=True)

    source_paths = [*ROOT.glob('go.*'), *ROOT.glob('circuits/*.go'),
                    *ROOT.glob('payment/*.go'), *ROOT.glob('cmd/record-prove/*.go'),
                    *ROOT.glob('cmd/batch-prove/*.go'), Path(__file__)]
    source_pins = {p.relative_to(ROOT).as_posix(): fingerprint(p) for p in source_paths}
    runtime.write(out/'source-hashes.json', source_pins)
    native = out/'record-prove'
    execute(['go', 'build', '-o', native, './cmd/record-prove'], 'build-records')
    batch = out/'batch-prove'
    execute(['go', 'build', '-o', batch, './cmd/batch-prove'], 'build-inputs')
    if args.selection:
        original = json.loads(args.selection.read_text())
        records = args.records or len(original['records'])
        if not 1 <= records <= min(100000, len(original['records'])):
            parser.error('record count exceeds the selected inputs')
        selection = original | {'records': original['records'][:records],
                                'requested_fields': [6, 4, 5]}
        if selection.get('shard'):
            parser.error('supply the parent selection, not a preparation shard')
        all_input = args.all_input
    else:
        records = args.records or 2
        if records > 1024:
            parser.error('synthetic demo supports at most 1024 records; larger runs require real inputs')
        execute([batch, '-mode', 'ingest', '-out', out/'input', '-records', records], 'ingest')
        selection = json.loads((out/'input/selection.json').read_text())
        selection['requested_fields'] = [6, 4, 5]
        all_input = out/'input/all-input'
    if not selection.get('complete'):
        parser.error('selection is incomplete')
    validate_unique_records(selection['records'])
    runtime.write(out/'selection.json', selection)
    if all_input:
        execute([batch, '-mode', 'prepare', '-selection', out/'selection.json',
                 '-all-input', all_input.resolve(), '-prepared', out/'prepared'], 'prepare')
    else:
        execute([native, '-mode', 'prepare', '-selection', out/'selection.json',
                 '-out', out/'prepared', '-prepare-jobs', args.prepare_jobs], 'prepare')
    execute([native, '-mode', 'check-inputs', '-selection', out/'selection.json',
             '-prepared', out/'prepared', '-out', out], 'check-inputs')
    execute([native, '-mode', 'setup', '-selection', out/'selection.json',
             '-out', out/'setup'], 'setup')
    if args.gpu_binary:
        shutil.copyfile(args.gpu_binary, out/'record-prove-gpu')
        (out/'record-prove-gpu').chmod(0o755)
        (out/'icicle').symlink_to(args.gpu_install.resolve(), target_is_directory=True)
    campaign.stage_driver(out)
    if source_pins != {p.relative_to(ROOT).as_posix(): fingerprint(p) for p in source_paths}:
        raise RuntimeError('source changed during preparation; preserve this failed run')
    paths = [out/'record-prove', out/'batch-prove', out/'selection.json', out/'topology.json',
             *sorted((out/'driver').glob('*')), *sorted((out/'prepared').glob('*.gob')),
             *sorted(p for p in (out/'setup').rglob('*') if p.is_file())]
    if args.gpu_binary:
        paths.append(out/'record-prove-gpu')
    manifest = {p.relative_to(out).as_posix(): fingerprint(p) for p in paths if p.is_file()}
    runtime.write(out/'deployment.json', {'complete': True, 'records': records, 'files': manifest,
                  'single_gpu_label': campaign.case.DEFAULT_SINGLE_GPU_LABEL if args.gpu_binary else None,
                  'scope': 'fresh local research setup; generation excludes preparation and setup'})
    # This standard-library validator can be run in another process without
    # importing the source checkout or reading private proving witnesses.
    validator = '''import argparse, hashlib, json
from pathlib import Path
p=argparse.ArgumentParser()
p.add_argument('--root', type=Path, required=True)
a=p.parse_args()
root=a.root.resolve()
deployment=json.loads((root/'deployment.json').read_text())
if not deployment.get('complete'): raise SystemExit('incomplete deployment')
for name, expected in deployment['files'].items():
    path=(root/name).resolve()
    if not path.is_relative_to(root) or not path.is_file(): raise SystemExit('invalid file: '+name)
    digest=hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1 << 20), b''): digest.update(block)
    if path.stat().st_size!=expected['bytes'] or digest.hexdigest()!=expected['sha256']:
        raise SystemExit('deployment differs: '+name)
print(json.dumps({'complete': True, 'files': len(deployment['files'])}))
'''
    (out/'validate_deployment.py').write_text(validator)
    print(json.dumps({'complete': True, 'root': str(out), 'records': records,
                      'files': len(manifest)}))


if __name__ == '__main__':
    main()
