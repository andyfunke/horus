"""Mandatory Horus release checks. A prior report is never an input."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

BASE = '12ba7eef18c8a4ccdd746a0b79d84d4b8893094a'
MANIFEST = 'e473243b5eead973028db3ae51d20230faaa267d21393fb0900443c84f3fd43c'


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def stage(home, target):
    """Copy only pinned bytes, never local report files, caches or other imports."""
    manifest = (home/'frozen.sha256').read_bytes()
    require(sha(manifest) == MANIFEST, 'different battery manifest')
    (target/'frozen.sha256').write_bytes(manifest)
    for line in manifest.decode().splitlines():
        expected, name = line.split()
        raw = (home/name).read_bytes()
        require(sha(raw) == expected, 'changed battery file '+name)
        (target/name).write_bytes(raw)
    if (home/'snapshot').exists():
        for name, info in json.loads((target/'sources.json').read_bytes()).items():
            raw = (home/'snapshot'/name).read_bytes()
            require(sha(raw) == info[-1], 'changed fixture '+name)
            path = target/'snapshot'/name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(raw)


def validate(report, inventory, reconcile):
    require(report['manifest'] == MANIFEST and report['pins'] == inventory['pins'],
            'wrong battery version')
    require(report['verdict'] == 'PASS' and report['run'] and report['modules'] == 16,
            'battery did not pass')
    require(sorted(report['rows']) == sorted([k, 'PASS'] for k in inventory['required']),
            'missing, duplicate or failed check')
    require(report['falsifiers'] == {f'F{i:02}':'PASS' for i in range(1,16)},
            'unqualified falsifier')
    require(reconcile(report['reviews']), 'crossed battery receipts')


def check_scope(scope, proof, ticket, revision):
    """Reconstruct the live writer obligations, independently of a PASS label."""
    inv = proof['inventory']
    cases = set(inv['cases'])
    require(inv['scope'] == scope and cases and cases == set(proof['tests']),
            'wrong TestGen coverage '+scope)
    # Saved receipts carry the evidence under the field's earlier name; read either one, never both.
    fields = [k for k in ('parallax', 'panoptic') if k in proof]
    require(len(fields) == 1, 'ambiguous or missing evidence field '+scope)
    seen = proof[fields[0]]
    require(seen['ascend'] is True and list(seen['scope']) == [ticket, revision],
            'stale Parallax evidence '+scope)
    needed = {'megistus.root_integration_testgen' if scope == 'ROOT' else 'megistus.testgen'}
    names = []
    for case, tests in proof['tests'].items():
        require(needed <= {proof['writers'][t] for t in tests}, 'missing writer '+case)
        names.extend(tests)
    require(len(names) == len(set(names)) and set(names) == set(proof['writers']),
            'replayed or orphaned test '+scope)


def run():
    """Fresh isolated execution. Offline when a staged snapshot is supplied."""
    with tempfile.TemporaryDirectory(prefix='false-battery-') as work:
        target = Path(work)
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1', GIT_TERMINAL_PROMPT='0')
        for key in ('PYTHONPATH','PYTHONHOME','PYTHONOPTIMIZE','PYTHONINSPECT','SUPERGIT'):
            env.pop(key, None)
        if 'FALSE_BATTERY_HOME' in env:
            require(env['FALSE_BATTERY_HOME'], 'empty battery path')
            home = Path(env['FALSE_BATTERY_HOME'])
        else:
            home = target/'upstream'
            subprocess.run(['git','clone','-q','--no-checkout',
                            'https://github.com/andyfunke/false-battery.git',str(home)],
                           check=True, timeout=120, env=env, capture_output=True)
            subprocess.run(['git','checkout','-q','--detach',BASE],cwd=home,
                           check=True,timeout=30,env=env,capture_output=True)
        stage(home,target)
        args = [sys.executable,'-B','-s','battery.py']
        if (target/'snapshot').exists():
            args.append('--offline')
        result = subprocess.run(args, cwd=target, capture_output=True,
                                env=env, stdin=subprocess.DEVNULL, timeout=1200)
        require(result.returncode == 0, 'battery exited '+str(result.returncode))
        report = json.loads((target/'report.json').read_bytes())
        judge = (target/'judge.py').read_bytes()
        require(sha(judge)+'  judge.py' in (target/'frozen.sha256').read_text().splitlines()
                and sha((target/'frozen.sha256').read_bytes()) == MANIFEST, 'changed judge')
        namespace = {}
        exec(compile(judge,'judge.py','exec'),namespace)
        validate(report,json.loads((target/'inventory.json').read_bytes()),namespace['reconcile'])
        return report
