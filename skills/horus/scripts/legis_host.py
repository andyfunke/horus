"""Horus host bridge. The host executes the bound procedures and owns their evidence."""
import copy
import hashlib
import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]


class Hold(RuntimeError):
    """Keep this occurrence open for evidence or reconciliation."""


def require(test, reason):
    if not test:
        raise Hold(reason)


def load(path):
    return json.loads(path.read_bytes())


def installed(directory):
    """Use only pinned bytes. Chiron packages rename SKILL.md to PROCEDURE.md."""
    entries = {}
    for register in ('pin-lock.json', 'constellation-lock.json'):
        for name, module in load(ROOT / register)['skills'].items():
            for relative, item in module['files'].items():
                path = Path(directory) / name / relative
                if relative == 'SKILL.md':
                    if not path.exists():
                        path = path.with_name('PROCEDURE.md')
                    entries[name] = str(path)
                require(hashlib.sha256(path.read_bytes()).hexdigest() == item['sha256'],
                        'changed procedure: ' + str(path))
    return entries


def module(path):
    scope = {'__file__': str(path), '__name__': 'horus_bound_operator'}
    exec(compile(path.read_bytes(), str(path), 'exec'), scope)
    return scope


class Run:
    def __init__(self, directory, manifest, workspace, act):
        self.entries = installed(directory)
        self.entries['horus'] = str(ROOT / ('SKILL.md' if (ROOT/'SKILL.md').exists() else 'PROCEDURE.md'))
        root = Path(directory)
        self.compile = module(root/'legis/scripts/legis.py')['compile_rail']
        self.book = load(root/'legis/references/Legis.json')
        self.guards = self.book['guards']
        self.manifest = copy.deepcopy(manifest)
        require('healing' not in manifest, 'Healing needs a suspended parent')
        self.execution = self.compile(self.manifest)
        self.act = act
        self.lock = threading.RLock()
        self.directory = Path(workspace)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.path = self.directory/'CanaryBox.json'
        try:
            self.path.touch(exist_ok=False)
        except FileExistsError:
            raise Hold('existing session: reconcile before restarting') from None
        self.state = dict(identity=self.execution['identity'], active={}, accepted={},
                          attempts={}, jobs={}, children={}, history=[], complete=False)
        self.save()
        observer = module(root/'canary/scripts/canary.py')
        self.canonical = observer['canonical']
        self.canary = observer['Canary'](
            self.directory, manifest['authority'], manifest['execution'])

    def save(self):
        tmp = self.path.with_suffix('.tmp')
        tmp.write_text(json.dumps(self.state, sort_keys=True))
        os.replace(tmp, self.path)

    @property
    def complete(self):
        return self.state['complete']

    def invoke(self, actor, op, frame, phase):
        request = dict(frame, phase=phase, procedure=self.entries.get(actor, actor))
        with self.lock:
            self.state['active'][frame['ticket']] = dict(
                address=frame['address'], run=frame['run'], attempt=frame['attempt'],
                recipient=actor, operator=op, phase=phase, revision=frame['revision'])
            self.save()
        reply = self.act(actor, op, copy.deepcopy(request))
        require(isinstance(reply, dict) and reply.get('ticket') == frame['ticket']
                and reply.get('evidence') and reply.get('consumed') is True,
                f'{op}: missing evidence, unconsumed or wrong ticket')
        return copy.deepcopy(reply)

    def perform(self, node, run, revision, context, inputs):
        key = run + '/' + node['address']
        with self.lock:
            attempt = self.state['attempts'].get(key, 0) + 1
            self.state['attempts'][key] = attempt
        frame = dict(node, ticket=uuid4().hex, run=run, attempt=attempt, revision=revision,
                     identity=self.execution['identity'], manifest=self.manifest,
                     inputs=inputs, **context)
        selection = self.invoke('lovelace','ada.checkpoint',frame,'select')
        require(selection.get('decision') == 'dispatch' and selection.get('imminent')
                and selection.get('epochal'), 'Ada withheld dispatch')
        # Observe the actual handoff to the receiving adapter. Internal product
        # reads and independent effect judgments still belong to the recipient.
        ticket = frame['ticket']
        self.canary.declare(ticket, 'ada.checkpoint', site='instruction')
        raw = self.canonical(selection)
        self.canary.register_attempt(ticket, attempt,
                                     {'ada.checkpoint': hashlib.sha256(raw).hexdigest()})
        observed = []

        def read_instruction():
            require(not observed, 'duplicate instruction read')
            observed.append(self.canary.observe_read(ticket, 'ada.checkpoint', attempt,
                                                     raw, site='instruction'))
            return json.loads(raw)

        frame['read_instruction'] = read_instruction
        result = self.invoke(node['recipient'], node['operator'], frame, 'execute')
        require(result.get('output') == node['output'] and 'value' in result, 'wrong output')
        del frame['read_instruction']
        require(len(observed)==1, 'recipient skipped instruction')
        frame.update(selection=selection, observation=observed[0])
        require(not self.canary.observer_gaps, 'missing observation')
        frame['result'] = result
        review = self.invoke('lovelace','ada.checkpoint',frame,'review')
        return frame, result, review

    def accept(self, frame, result):
        op = frame['operator']
        require(result.get('current') is True, 'stale receipt')
        if op in self.guards['tiers']:
            require(result.get('tiers') == self.guards['tiers'][op], 'incomplete tiers')
        if op == 'hecate.reduce':
            require(result.get('authorization'), 'unauthorized contraction')
        if frame.get('gate') == 'hecate':
            require(result.get('coverage') and all(result.get(k) is True for k in
                    self.guards['hecate']), 'open Hecate scope')
        elif frame.get('gate'):
            require(result.get('claim') == frame['address'] and
                    all(result.get(k) == 'PASS' for k in self.guards['megistus']),
                    'unqualified crossing')
        if op == 'examiner.independent':
            require(result.get('independent_witness'), 'missing independent examiner')
        if op == 'horus.deliver':
            require(result.get('recipient_effect'), 'missing delivery effect')
        if op != 'horus.flash':
            require(result.get('revision') == frame['revision'], 'stale effect')

    def retire(self, frame, result, action):
        with self.lock:
            del self.state['active'][frame['ticket']]
            self.state['history'].append([frame['run'],frame['address'],frame['ticket'],
                                          action,result['evidence']])
            self.save()

    def heal(self, parent, request):
        caller = {k:parent[k] for k in ('identity','ticket','attempt','address','operator')}
        child = dict(run=uuid4().hex, caller=caller, owner=request['owner'],
                     original_revision=parent['revision'], readers=request['readers'])
        program = self.compile(dict(self.manifest, healing=child))
        with self.lock:
            self.state['children'][child['run']] = child
            self.save()
        context = dict(caller=caller, fault=parent['result'], child=child)
        outputs = self.lane(program['nodes'], child['run'], parent['revision'], context)
        end = program['nodes'][-1]
        ret = outputs[end['address']]
        require(end['resume']['consumed_ticket'] == caller['ticket'] and
                end['resume']['address'] == caller['address'] and
                ret.get('caller_ticket') == caller['ticket'] and
                ret.get('healing_run') == child['run'], 'wrong healing return')
        with self.lock:
            self.state['children'][child['run']]['returned'] = ret['evidence']
            self.save()
        return ret

    def lane(self, nodes, run, revision, context):
        outputs, seen = {}, set()
        indexes = {n['address']:i for i,n in enumerate(nodes)}
        pos = 0
        while pos < len(nodes):
            n = nodes[pos]
            op = n['operator']
            with self.lock:
                inputs = {p:outputs[p] if p in outputs else self.state['accepted'][p]
                          for p in n['requires']}
            if op == 'horus.flash':
                require(context.get('finding',{}).get('grant'), 'no grant')
            frame, result, review = self.perform(n, run, revision, context, inputs)
            action = review['decision']
            if action in self.book['branches']:
                require('branch' not in context, 'recursive conditional branch')
                code = self.book['branches'][action]
                require(action!='released' or review.get('release_condition'), 'no release')
                require(review.get('new_premise') and (n['address'],action,review['new_premise']) not in seen,
                        'unchanged branch')
                seen.add((n['address'],action,review['new_premise']))
                sub = dict(address=n['address']+'/'+action,operator=code,job=n['job'],
                           scope=n['scope'],requires=[],**self.book['operators'][code])
                effects = self.lane([sub],run,revision,dict(context,branch=review,operand=result))
                require(action not in ('blocked','terminal_hold'), 'saved continuation')
                context['branch_result'] = effects[sub['address']]
            elif action == 'heal':
                require('caller' not in context and 'branch' not in context, 'settle in existing caller')
                ret = self.heal(frame, review)
                revision = ret['revision']
                context = dict(context, resumed_from=frame['ticket'], repair=ret)
            elif action == 'repeat':
                token = (n['address'],review.get('new_premise'))
                require(token[1] and token not in seen and review.get('counterexample'),
                        'spent route or missing counterexample')
                seen.add(token)
                if review.get('repair_failed') and 'caller' in context:
                    pos = 0
                    context.pop('finding', None)
                    context['fault'] = result
                else:
                    require(n.get('restart') in indexes, 'no restart for position')
                    pos = indexes[n['restart']]
                context['counterexample'] = review
                for old in nodes[pos:]:
                    outputs.pop(old['address'],None)
            elif action == 'accept':
                self.accept(frame,result)
                if op == 'reaper.inquire':
                    require(all(result.get(k) for k in self.guards['flash']) and
                            result['owner']==context['child']['owner'] and
                            result['original_revision']==revision, 'missing finding or grant')
                    context['finding'] = result
                if op == 'horus.flash':
                    require(result.get('revision') and result['revision']!=revision and result['revision'] not in seen,
                            'unchanged correction')
                    seen.add(revision)
                    revision = result['revision']
                if op == 'canary.actual':
                    require(result.get('reader')==n['scope'][7:] and result.get('receipt'),
                            'wrong reader observation')
                if op == 'canary.settle':
                    require(result.get('matrix') and (n['scope']!='JOIN' or
                            result.get('clear') is True),'unsettled population')
                if op == 'horus.reopen':
                    require(result.get('readers') == context['child']['readers'],'reader mismatch')
                outputs[n['address']] = result
                pos += 1
            else:
                raise Hold('unresolved Ada decision: '+str(action))
            self.retire(frame,result,action)
        return outputs

    def run(self, capacity=1):
        with self.lock:
            require(not self.state.get('started'), 'reconcile existing run')
            self.state['started'] = True
            self.save()
        run = self.manifest['execution']
        rev = self.manifest['authority']
        with ThreadPoolExecutor(max_workers=capacity) as pool:
            for job, prior in self.execution['after'].items():
                require(set(prior)<=self.state['jobs'].keys(), 'missing admission')
                lanes = {}
                for n in self.execution['nodes']:
                    if n['job']==job:
                        lanes.setdefault(n['scope'],[]).append(n)
                while lanes:
                    ready = [k for k,v in lanes.items() if
                             set(v[0]['requires'])<=self.state['accepted'].keys()]
                    require(ready,'blocked join')
                    futures = [pool.submit(self.lane,lanes.pop(k),run,rev,
                               dict(predecessors=self.state['jobs'],
                                    admitted_inputs={p:v for p,v in self.state['accepted'].items()
                                        if p.split('/')[0] in prior})) for k in ready]
                    for future in futures:
                        results = future.result()
                        with self.lock:
                            self.state['accepted'].update(results)
                            self.save()
                frame = dict(ticket=uuid4().hex, address=job, run=run, revision=rev,
                             attempt=1, identity=self.execution['identity'], output='admission',
                             results={k:v for k,v in self.state['accepted'].items()
                                      if k.startswith(job+'/')})
                admission = self.invoke('lovelace','ada.checkpoint',frame,'admit')
                require(admission.get('decision')=='accept' and admission.get('current') is True,
                        'Ada withheld job')
                self.state['jobs'][job]=admission
                self.retire(frame,admission,'admit')
        require(not self.state['active'],'outstanding work')
        self.state['complete']=True
        self.save()
        return self.state['jobs']
