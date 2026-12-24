#!/usr/bin/env python3
"""horus patch PATCH_MD: spool a patch into an artifact, then run the regular report and its heal loop.

usage: horus_patch.py patch PATCH_MD --repo DIR --out DIR [--patrons DIR] [--tests tests]
                      [--plan PLAN.json] [--propose CMD] [--pick CMD] [--correct CMD] [--cap 3]
The repo is never edited: the patch goes into a copy in OUT/work. The spool is Legis inject.py, one
group at a time; the report is Legis report.py, run once before the patch and once after, so every
red can be told from one the artifact already had. A green report ends it. A red one is healed by
the report's own loop (spot heal, at most --cap tries per cause), never by this command.
Exit 0 nothing the patch brought is left red and nothing needed healing; 5 the patch broke something
that the heal loop then repaired; 1 refused (repo not at the pin, not clean, patch not understood); 2 stopped at a
change (its key is printed, nothing after it was written); 3 spooled, a failure the patch brought is still red; 4 could not run.
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path


def parse(text):
    """-> (pin, [change]) from the patch file. A change: key, file, group, old, new."""
    lines, pin, changes, i = text.split('\n'), None, [], 0
    while i < len(lines):
        line = lines[i]
        found = re.match(r'^\s*- pin: tree `([0-9a-f]{40})`', line)
        if found:
            pin = found.group(1)
        found = re.match(r'^- `(patch:[0-9a-f]{20})` ', line)
        if found:
            changes.append(dict(key=found.group(1), file=None, group=None, old=None, new=None))
        elif changes and re.match(r'^  - (delete|remove|rename|move)\b', line):
            raise ValueError(f"{changes[-1]['key']}: deleting, removing or renaming whole files is not supported yet")
        elif changes and (found := re.match(r'^  - (file|group): `?([^`]+)`?$', line)):
            changes[-1][found.group(1)] = found.group(2)
        elif changes and (found := re.match(r'^  - (old|new): ?(none)?$', line)):
            field, body = found.group(1), []
            if found.group(2):
                changes[-1][field] = ''
            elif lines[i + 1].strip() == '```':
                i += 2
                while lines[i] != '    ```':
                    body.append(lines[i][4:])
                    i += 1
                changes[-1][field] = '\n'.join(body) + '\n'
        i += 1
    for change in changes:
        if None in (change['file'], change['old'], change['new']):
            raise ValueError(f"{change['key']}: needs file, old and new")
        if Path(change['file']).is_absolute() or '..' in Path(change['file']).parts:
            raise ValueError(f"{change['key']}: file must stay inside the repo: {change['file']}")
    return pin, changes


def git(repo, *args):
    done = subprocess.run(['git', '-C', str(repo), *args], capture_output=True, text=True)
    return done.stdout.strip() if done.returncode == 0 else None


def sha(data):
    return hashlib.sha256(data if isinstance(data, bytes) else data.encode()).hexdigest()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    ap.add_argument('command', choices=['patch'])
    ap.add_argument('patch')
    ap.add_argument('--repo', default='.')
    ap.add_argument('--out', required=True)
    ap.add_argument('--patrons', default=os.environ.get('PATRONS'))
    ap.add_argument('--tests', default='tests')
    ap.add_argument('--plan')
    ap.add_argument('--propose')
    ap.add_argument('--pick')
    ap.add_argument('--correct')
    ap.add_argument('--cap', default='3')
    a = ap.parse_args(argv)
    scripts = Path(a.patrons or '.')/'legis/scripts'
    if not (scripts/'inject.py').is_file():
        return say(4, f'no Legis scripts at {scripts} (set --patrons or PATRONS)')
    sys.path.insert(0, str(scripts))
    import inject, keys
    repo, out = Path(a.repo).resolve(), Path(a.out).resolve()
    if out.exists() and any(out.iterdir()):
        return say(4, f'{out} is not empty')
    try:
        raw = Path(a.patch).read_text(encoding='utf-8')
        pin, changes = parse(raw)
    except (OSError, ValueError) as error:
        return say(1, f'patch not understood: {error}')
    if not changes or not pin:
        return say(1, 'patch not understood: no pin or no change')
    if git(repo, 'rev-parse', 'HEAD^{tree}') != pin:
        return say(1, 'the repo is not at the pinned tree ' + pin)
    if git(repo, 'status', '--porcelain'):
        return say(1, 'the repo has uncommitted changes')
    if any(c['file'].startswith(a.tests.rstrip('/') + '/') for c in changes):
        return say(1, 'a patch does not change tests: ' + a.tests)
    work = out/'work'
    shutil.copytree(repo, work, ignore=shutil.ignore_patterns('node_modules', '.git', '__pycache__'))
    modules = sorted(p.relative_to(work).as_posix() for p in work.rglob('*.py')
                     if a.tests not in p.relative_to(work).parts and '__pycache__' not in p.parts)
    plan = Path(a.plan) if a.plan else out/'PLAN.json'
    if not a.plan:
        plan.write_text(json.dumps(dict(features=[dict(
            name=repo.name, tests=str(work/a.tests), source=[str(work)], modules=modules, blank=False)],
            edges=[])))
    report = [sys.executable, '-B', str(scripts/'report.py'), str(plan), '--out', str(out/'report')]
    run = lambda *more: subprocess.run(report + list(more), capture_output=True, text=True)
    run('--freeze')                                   # the tests as they are, before any change
    before = run()
    shutil.copy(out/'report'/'report.json', out/'before.json')
    # The spool: one AST node per change, and the change written in whole groups.
    store, last = keys.Store(out/'ast'), None

    def node(step, **more):
        body = dict(op=more.pop('op', 'horus.patch'), step=step, to=None, scope=more.pop('scope', None), status='settled',
                    **{'in': more.pop('inputs', [])}, out=more.pop('outputs', []),
                    **{'from': [dict(step=last[0], node=last[1])] if last else []}, sg='node', at=int(time.time() * 1000), **more)
        return step, store.put('sg', 'ast', step, json.dumps(body, sort_keys=True))
    last = node('spec', op='spec', inputs=['tree@' + pin], outputs=['patch@' + sha(raw)])
    groups, i = [], 0
    while i < len(changes):
        j = i + 1
        while changes[i]['group'] and j < len(changes) and changes[j]['group'] == changes[i]['group']:
            j += 1
        groups.append(changes[i:j])
        i = j
    for group in groups:
        try:
            records = inject.apply_group(work, group)
        except inject.Stop as stop:
            (out/'STOP.json').write_text(json.dumps(dict(key=stop.key, why=stop.why)))
            return say(2, f'STOP {stop.key}: {stop.why}')
        for record in records:
            last = node('patch/' + record['key'].split(':')[1], scope=record['file'], outputs=[record['key'] + '@' + record['after']],
                        **{k: record[k] for k in ('edits', 'deleted', 'inserted', 'byte_at', 'before', 'after')})
    # The spool is complete: the hook is the report with its heal loop.
    heal = [x for k, v in (('--propose', a.propose), ('--pick', a.pick), ('--correct', a.correct)) if v for x in (k, v)]
    run('--cap', a.cap, *heal)
    done = json.loads((out/'report'/'report.json').read_text())
    was_red = {r['test'] for r in json.loads((out/'before.json').read_text())['rows'] if r['status'] != 'green'}
    heals = [dict(test=h['test'], status=h['status'], node=h.get('node'), red_before=h['test'] in was_red)
             for h in done.get('heals') or []]
    still = [r['test'] for r in done['rows'] if r['status'] != 'green']
    node('patch/report', outputs=['report@' + sha((out/'report'/'report.json').read_bytes())])
    print(json.dumps(dict(changes=len(changes), groups=len(groups), summary=done['summary'],
                          red_before=sorted(was_red), heals=heals, still_not_green=still), indent=1))
    if any(t not in was_red for t in still):
        return 3                                      # a failure the patch brought is still there
    return 5 if any(h['status'] == 'healed' and not h['red_before'] for h in heals) else 0


def say(code, text):
    print(text, file=sys.stderr)
    return code


if __name__ == '__main__':
    sys.exit(main())
