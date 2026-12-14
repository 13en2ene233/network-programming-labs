"""Whitelist source and sanitized evidence; never bundle runtime data or keys."""
import argparse
import hashlib
import json
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--experiment', type=Path, help='A completed experiment directory')
    args = parser.parse_args()
    choices = sorted((ROOT / 'logs').glob('experiment-*/summary.json'))
    experiment = args.experiment or (choices[-1].parent if choices else None)
    if experiment is None or not (experiment / 'tasks-audit.json').exists():
        raise SystemExit('Run scripts/verify.py before packaging.')
    evidence = json.loads((experiment / 'summary.json').read_text(encoding='utf-8'))
    if len(evidence) != 9 or not all(row['passed'] for row in evidence):
        raise SystemExit('Experiment did not pass all nine scenarios.')
    entries = {}

    def add(source, destination):
        if source.is_file():
            entries[destination] = source.read_bytes()

    for folder, extensions in {'checode':{'.py'}, 'web':{'.html','.css','.js'},
                               'tests':{'.py'}, 'docs':{'.md'}, 'samples':{'.zip'}}.items():
        for source in sorted((ROOT / folder).rglob('*')):
            if source.suffix in extensions and '__pycache__' not in source.parts:
                add(source, source.relative_to(ROOT).as_posix())
    for name in ['README.md','requirements.txt','requirements-lock.txt','run.py','start.ps1',
                 'Start-Checode.cmd','启动网站.bat','Stop-Checode.cmd','Verify-Checode.cmd','.gitignore']:
        add(ROOT/name, name)
    for name in ['experiment.py','verify.py','make_samples.py','package.py','check_frontend.cjs']:
        add(ROOT/'scripts'/name, 'scripts/'+name)
    for source in sorted(experiment.iterdir()):
        if source.is_file() and source.suffix in {'.log','.json','.jsonl','.md'}:
            add(source, 'evidence/experiment/'+source.name)
    add(ROOT/'logs'/'unit-tests.xml', 'evidence/unit-tests.xml')
    add(ROOT/'logs'/'large-archive-recheck.json', 'evidence/large-archive-recheck.json')
    add(ROOT/'logs'/'package-tests.xml', 'evidence/package-tests.xml')
    for source in sorted((ROOT/'logs'/'ui-qa').glob('*')):
        if source.suffix in {'.png', '.jpg'}:
            add(source, 'evidence/ui/'+source.name)
    # Ensure current production/experiment credentials cannot leak into textual evidence.
    secrets_to_exclude = []
    for keys_path in [ROOT/'data'/'keys.json', experiment/'data'/'keys.json']:
        if keys_path.exists():
            secrets_to_exclude.extend(json.loads(keys_path.read_text()).values())
    for name, raw in entries.items():
        if any(secret.encode() in raw for secret in secrets_to_exclude):
            raise SystemExit('Credential detected in '+name)
        if any(part in {'data','.venv','__pycache__'} for part in Path(name).parts):
            raise SystemExit('Unexpected runtime path '+name)
    manifest = '\n'.join(hashlib.sha256(raw).hexdigest()+'  '+name for name,raw in sorted(entries.items()))+'\n'
    entries['MANIFEST.sha256'] = manifest.encode()
    dist = ROOT/'dist'
    dist.mkdir(exist_ok=True)
    target = dist/'Checode-source.zip'
    with zipfile.ZipFile(target,'w',zipfile.ZIP_DEFLATED) as archive:
        for name,raw in sorted(entries.items()):
            archive.writestr('Checode/'+name,raw)
    with zipfile.ZipFile(target) as archive:
        assert archive.testzip() is None
        for name,raw in entries.items():
            assert archive.read('Checode/'+name) == raw
    print(json.dumps({'archive':str(target),'files':len(entries),'bytes':target.stat().st_size,
                      'sha256':hashlib.sha256(target.read_bytes()).hexdigest()},ensure_ascii=False))


if __name__ == '__main__':
    main()
