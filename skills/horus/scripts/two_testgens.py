"""Two Testgens for one scope, and the switch between them. No model is asked anything here.

A scope whose specification has rows goes to the mechanical Testgen first: the bound runner writes its tests from the
rows and empties the sieve of wrong versions while it does. An empty sieve closes the enclosure: the suite freezes at
once and its builder starts. What stays open, and only that, goes to the English Testgen (Hecate, Megistus). A step of
the mechanical one that fails gives the whole scope to English. Legis's switch.py decides, on what was reported.

With no rows, or with Run(settings={'mechanical': False}), nothing in this file does anything.

The state it keeps, only for scopes with rows:
  route[scope]        'mechanical' or 'english'
  mechanical[scope]   suite, open rows, the tests kept with their sentence numbers and keys, what is unclosed, the receipt
  built[card scope]   what the check of the built feature said, and for which bytes
"""
import copy
import hashlib
import json
from pathlib import Path

STEPS = {'hecate.enumerate': 'cases', 'megistus.testgen': 'write', 'megistus.root_integration_testgen': 'write'}
OWED = ('The mechanical Testgen has frozen its tests for the other rows. Write sentences for these rows only, at least one for '
        'each, and name the row in `spec`. A survivor is a wrong version that no test tells from the right one yet: give the '
        'inputs and the exact answer at which the two differ. For a row with a `number`, repeat that `number` in its sentence.')


def loaded(path):
    scope = {'__file__': str(path), '__name__': 'horus_bound_operator'}
    exec(compile(Path(path).read_bytes(), str(path), 'exec'), scope)
    return scope


class TwoTestgens:
    """Mixed into Run."""

    def legis_script(self, name):
        """One of Legis's scripts, by key; a changed file is refused here."""
        return loaded(self.keys['script'](name, self.scripts)[1])

    def rows_tool(self):
        """The mechanical Testgen, in the engine's own folder; the package was verified when the run was bound."""
        return loaded(self.tool_script(dict(tool='mechanical')))

    # which Testgen

    def has_rows(self, scope):
        known = self.__dict__.setdefault('rows_known', {})
        if self.rowed(scope) and self.rowed(scope)['store']:
            return True
        if scope not in known:
            tool, name, first = self.rows_tool(), self.slice_of(scope), [p for _, some in self.packets.values() for p in some]
            known[scope] = any(map(tool['coded'], first)) and any(
                tool['coded'](p) and p['row'][0].endswith('-' + name) for p in tool['packet'](self.nodes, name))
        return known[scope]

    def undecided(self, scope):
        """A scope with rows whose Testgen has not been chosen yet."""
        return bool(self.settings['mechanical']) and (scope == 'ROOT' or scope.startswith('card:')) \
            and scope not in self.state.get('route', {}) and self.has_rows(scope)

    def waits_for_rows(self, job, scope, pending):
        """The whole app's rows are read together with what the features' firings settled: they come first."""
        return job == 'Testgen' and scope == 'ROOT' and self.undecided(scope) and any(
            key.startswith('Testgen/card:') for key in pending)

    def mechanical_node(self, node):
        """This step as the mechanical Testgen does it, or the step unchanged."""
        do, scope = STEPS.get(node['operator']), node['scope']
        if not do or node.get('part') or node['job'] != 'Testgen':
            return node
        with self.lock:
            if do == 'cases' and self.undecided(scope):
                lacking = [c for c in self.manifest['cards'] if scope == 'ROOT' and (     # rows of a store of their own are not the app's
                    not self.by_rows('card:' + c) or (self.rowed('card:' + c) or {}).get('store'))]
                self.state.setdefault('route', {})[scope] = 'english' if lacking else 'mechanical'
                if lacking:
                    self.note(f"{scope}: English writes the whole suite, no rows were settled for {', '.join(lacking)}")
                self.save()
            if self.state.get('route', {}).get(scope) != 'mechanical':
                return node
        more = dict(folder=str((self.directory/'mechanical'/scope.replace(':', '-')).resolve()))
        if scope == 'ROOT':
            more['read'] = [self.by_rows('card:' + c)['epoch'] for c in self.manifest['cards']]
        if do == 'write':
            english = self.english(scope)
            more['cases'] = self.text(json.dumps({k: english[k] for k in ('source', 'scope', 'cuts', 'cases')}, sort_keys=True))
        return dict(node, recipient='bound runner', tool='mechanical', do=do, store=str(self.rows_store(scope)), **more)

    def by_rows(self, scope):
        """What the mechanical Testgen settled here, once its tests are kept."""
        found = self.state.get('mechanical', {}).get(scope) or {}
        return found if 'tests' in found else None

    def kept_numbers(self, scope):
        return {t['number'] for t in (self.by_rows(scope) or {'tests': {}})['tests'].values()}

    # the runner's step

    def by_runner(self, node, frame):
        """The reply of the bound runner. One that is lost or fails is an `error`, never a held lane."""
        try:
            result = dict(self.invoke(node['recipient'], node['operator'], frame, 'execute'))
            if not result.get('error') and node['tool'] == 'mechanical' and node['do'] == 'cases':
                result['value'] = self.rows_suite(node, Path(result['value']))
        except Exception as error:
            result = dict(ticket=frame['ticket'], output=node['output'], value=None, current=True, consumed=True,
                          revision=frame['revision'], evidence='no usable reply', error=f'{type(error).__name__}: {error}'[:600])
            try:
                frame['read_instruction']()
            except Exception:
                pass                                                # it was read before it was lost
        return dict(result, tool=node['tool'])

    def rows_suite(self, node, path):
        """The mechanical cases have the shape of the English tree, so everything later reads them alike."""
        scope, tool = node['scope'], self.testgen()
        tree = tool['checked'](json.loads(path.read_text()))
        if not any(True for _ in tool['leaves'](tree)):
            raise ValueError('it wrote no case: ' + '; '.join(c['title'] for c in tree['children'])[:400])
        rows = json.loads(path.with_name('open.json').read_text()) + self.rows_left(scope)
        for i, row in enumerate(rows, 1):
            row['row'] = row['row'] or f'OPEN-{i}'                  # one that names no row gets a name to cite
        reference = self.put(node['address'] + '/cases', dict(tree=tree))
        with self.lock:
            self.state['case_lists'][scope] = reference
            self.state.setdefault('mechanical', {})[scope] = dict(
                suite=reference, folder=node['folder'], survivors=self.text(json.dumps(rows)), unclosed={}, owed=[dict(
                    {k: r[k] for k in ('row', 'sentence', 'why', 'tried')}, survivors=[s['why'] for s in r['survivors']])
                    for r in rows])
            self.save()
        return reference

    def to_english(self, scope, why):
        """The whole scope: what the mechanical one laid down goes, as if it had never run."""
        with self.lock:
            self.state['route'][scope] = 'english'
            self.state.get('mechanical', {}).pop(scope, None)
            self.state['case_lists'].pop(scope, None)
            for path in [p for p, o in self.state['owned'].items() if o.get('scope') == scope and o.get('testgen')]:
                Path(path).unlink(missing_ok=True)
                del self.state['owned'][path]
            self.state.setdefault('switched', {})[scope] = self.legis_script('switch.py')['resolve'](True, dict(error=why))
            self.note(f'{scope}: {why}. The English Testgen writes it'[:600])
            self.save()

    # its gate

    def rows_gate(self, node, before, run, revision, outputs):
        """horus.born after a mechanical step. -> (result, whether English takes over)."""
        scope, english, frame = node['scope'], self.english(node['scope']), None
        writes, over, back = before['operator'] != 'hecate.enumerate', False, []
        body = dict(kind='sentences', scope=scope, suite=english['source'], marks={}, testgen='mechanical')
        with self.lock:
            key = run + '/' + node['address']
            attempt = self.state['attempts'][key] = self.state['attempts'].get(key, 0) + 1
        frame, judged = self.gate_frame(node, run, revision, attempt)
        try:
            if writes:
                receipt = self.settle_rows(scope, english, outputs[before['address']])
                over, back = receipt['route'] != 'mechanical', receipt['missing']
                if not self.kept_numbers(scope):
                    self.to_english(scope, receipt['why'])
                else:
                    body, _ = self.read_tests(scope, before['operator'], english, self.words(english), frame)
        except Exception as error:
            over, back = True, [str(error)]
            self.to_english(scope, f'its tests could not be read: {type(error).__name__}: {error}')
        reference = self.put(node['address'], body)
        result = dict(output=node['output'], value=reference, current=True, revision=revision, by_rule=node['operator'],
                      evidence='rule: born red, born green', turned_back=sorted(back), to_english=over)
        if writes and not over:
            self.keep_tests(scope, before['operator'], body, frame, outputs[before['address']]['value'])
            self.queue.finish(f"testgen/{scope}")
        judged(result, 'the rest goes to English: ' + ', '.join(back)[:300] if over else None)
        return result, over

    def settle_rows(self, scope, english, reply):
        """The two booleans of every test, its number, and the switch's word on the whole."""
        tool, mech = self.rows_tool(), self.state['mechanical'][scope]
        made, laid = Path(mech['folder'])/'tests', {Path(p).name: Path(p) for p in reply['files']}
        for name, path in laid.items():
            self.need((made/name).read_bytes() == path.read_bytes(), 'not the test file that was made: ' + str(path))
        numbers, tests, epoch = {s['case']: n for n, s in english['sentences'].items()}, {}, None
        for file in sorted(made.glob('*.witness.json')):
            witness = json.loads(file.read_text())
            epoch = self.text(file.read_text())
            tests.update({name: dict(number=numbers[t['case']], keys=t['keys']) for name, t in witness['tests'].items()})
        said = tool['summary'](made, made.with_name('cases.json'))
        left = len(mech['owed']) - len(self.rows_left(scope))           # sentences that are no row stand last
        said['cut'] = [*said['cut'], *(r['row'] for r in mech['owed'][left:])]
        receipt = self.legis_script('switch.py')['resolve'](True, said)
        with self.lock:
            for name in said['rejected']:                           # its successor is written by English, under its number
                gone = tests.pop(name)
                stem, _, test = name.partition('.')
                path = laid[stem + '.py']
                path.write_text(tool['without'](path.read_text(), {test}))
                self.state['owned'][str(path)]['sha'] = self.file_sha(path)
                leaf = english['sentences'][gone['number']]
                mech['owed'].append(dict(row=leaf['spec'], number=gone['number'], sentence=leaf['title'],
                                         why=['its test was turned back'], survivors=[]))
            for path in laid.values():
                self.hold_bytes(str(path))
            mech.update(tests=tests, epoch=epoch, same=said['same'], enclosure='open' if mech['owed'] else 'closed')
            self.state.setdefault('switched', {})[scope] = receipt
            if receipt['route'] != 'mechanical':
                self.state['route'][scope] = 'english'
                self.note(f"{scope}: {len(tests)} tests kept, {receipt['why']}: " + ', '.join(receipt['missing'])[:400])
            else:
                self.note(f'{scope}: the enclosure is closed, {len(tests)} tests'
                          + (f"; no kind of state tells {len(said['same'])} apart: " + '; '.join(said['same'])[:400] if said['same'] else ''))
            self.save()
        return receipt

    def words(self, english):
        """The two booleans of every sentence. One that a kept mechanical test stands for is through already."""
        marks = self.testgen()['words'](english)
        for number in self.kept_numbers(english['scope']):
            marks[number] = dict(born_red=True, born_green=False, why=[])
        return marks

    def rows_marks(self, scope, files):
        """The mechanical tests in these files, read again, in the shape of testgen.py's marks."""
        tool, kept, out = self.rows_tool(), self.by_rows(scope)['tests'], {}
        for file in files:
            for name, m in tool['marks'](Path(file).read_text(), ['key']).items():
                test = kept.get(f'{Path(file).stem}.{name}')
                out[f'{Path(file).stem}.{name}'] = dict(
                    sentence=test and test['number'], sha=m['sha'], why=[] if m['admitted'] else [m['why']],
                    born_red=m['born_red'] and bool(test and test['keys']), born_green=m['born_green'])
        return out

    # what English owes

    def owed(self, scope):
        """For Hecate: the rows left, each with its survivors. None when the scope is hers from the start."""
        mech = self.by_rows(scope)
        return mech and dict(rows=copy.deepcopy(mech['owed']), say=OWED)

    def extra_names(self, scope):
        mech = self.by_rows(scope)
        return [r['row'] for r in mech['owed'] if r['row'].startswith('OPEN-')] if mech else []

    def with_rows(self, scope, reply):
        """One suite of both: the mechanical cases keep their numbers, the English sentences follow."""
        tool, mech = self.testgen(), self.by_rows(scope)
        tree = copy.deepcopy(self.read(mech['suite'])['tree'])
        tree['children'] = [c for c in tree['children'] if not c.get('cut')]
        places = {r['number']: int(r['number'][1:]) - 1 for r in mech['owed'] if r.get('number')}
        for _, leaf in tool['leaves'](tool['checked'](reply)):
            place = places.pop(str(leaf.pop('number', '')).upper(), None)
            if place is None:
                tree['children'].append(leaf)
            else:
                tree['children'][place] = leaf
        return tree

    def close_rows(self, node, scope, writer, english):
        """Run the survivors against what English wrote: a row is closed when one of its tests strikes each one off."""
        mech = self.by_rows(scope)
        if not mech:
            return
        with self.lock:
            files = [p for p, o in self.state['owned'].items() if o.get('scope') == scope and o.get('operator') == writer
                     and not o.get('testgen') and self.file_sha(p)]
        rows, still = [r['row'] for r in mech['owed'] if r['survivors']], {}
        if rows and files:
            result = self.beside_rail(node, 'closes', scope, open=mech['survivors'], tests=str(self.testgen()['folder'](files)))
            still = result['value'] if not result.get('error') else {r: ['the survivors could not be run: ' + result['error']] for r in rows}
        with self.lock:
            mech['unclosed'] = still if files else {r: ['English wrote no test'] for r in rows}
            self.state['switched'][scope] = self.legis_script('switch.py')['resolve'](
                True, dict(cases=1, cut=[r['row'] for r in mech['owed']], kept=mech['tests']), dict(kept=files, unclosed=mech['unclosed']))
            self.save()

    def rows_open(self, scope, english, words, marks):
        """(tests that let a survivor through, rows still open by name)."""
        mech, tool = self.by_rows(scope), self.testgen()
        back, left = {}, []
        for row in mech['owed']:
            if row.get('number'):
                continue                                            # its sentence is in the suite and speaks for itself
            naming = {n for n, s in english['sentences'].items() if n not in self.kept_numbers(scope)
                      and tool['admitted'](words[n]) and tool['cites'](s.get('spec', ''), [row['row']])}
            tests = {t: m for t, m in marks.items() if m['sentence'] in naming}
            why = [f'a survivor gets through: {w}' for w in mech['unclosed'].get(row['row'], ())]
            back.update({t: dict(test=t, number=m['sentence'], why=why) for t, m in tests.items() if why})
            if not tests:
                why.append('no test names this row')
            if why:
                left.append(dict(number=row['row'], title=(row['sentence'] or '; '.join(row['why']))[:200], why=why,
                                 case=hashlib.sha256(f"{scope} {row['row']}".encode()).hexdigest()))
        return back, left

    # the built feature

    def beside_rail(self, node, do, scope, **more):
        """One step of the bound runner beside the compiled rail, recorded like any other."""
        was = getattr(self.local, 'ticket', None), getattr(self.local, 'address', None)
        folder = self.state['mechanical'][scope]['folder']
        try:
            frame, result = self.step(dict(
                self.book['operators']['horus.epoch_qualify'], operator='horus.epoch_qualify', scope=scope, job=node['job'],
                requires=[], address=f"{node['address']}/{do}", recipient='bound runner', tool='mechanical', do=do,
                store=str(self.rows_store(scope)), folder=folder, **more), {})
            self.record_step(frame, result, status='failed' if result.get('error') else 'settled')
            self.retire(frame, result, 'rule')
            return result
        except Exception as error:
            return dict(value=None, error=f'{type(error).__name__}: {error}'[:600])
        finally:
            self.local.ticket, self.local.address = was

    def check_built(self, scope, node, again=False):
        """The comparison is an extra: one that cannot be made is noted, and the run goes on."""
        if self.by_rows(scope):
            try:
                self.compare_built(scope, node, again)
            except Exception as error:
                self.note(f'{scope}: the built feature could not be compared with its rows: {type(error).__name__}: {error}'[:600])

    def compare_built(self, scope, node, again):
        """After Build and before Wiring: does the feature do anything its rows don't ask for? A run it answers
        otherwise is a fault and goes to Healing. The other answers are listed; nothing is taken out."""
        mech = self.by_rows(scope)
        epoch = json.loads(Path(mech['epoch']).read_text())['epoch']
        module, = {o['module'] for o in epoch['ops'].values()}
        with self.lock:
            tests = self.state['born'][scope]['files']
            mine = [p for p, o in self.state['owned'].items() if o['scope'] and p not in tests
                    and self.touched(o['scope'])[1] == self.touched(scope)[1] and p.endswith('/' + module)]
            held = self.state.setdefault('built', {}).get(scope)
        if not mine:
            self.note(f'{scope}: {module} was not found, so it was not compared with its rows')
            return
        sha = self.file_sha(mine[0])
        if held and held['sha'] == sha:
            return
        result = self.beside_rail(node, 'built', scope, module=mine[0], tests=str(self.testgen()['folder'](tests)), again=again)
        found = json.loads(Path(result['value']).read_text()) if not result.get('error') else dict(error=result['error'])
        with self.lock:
            self.state['built'][scope] = dict(held or {}, sha=sha, **found)
            if found.get('error'):
                self.note(f"{scope}: the built feature could not be compared with its rows: {found['error']}")
            for what, name in (('open', 'pieces no test holds'), ('never_run', 'pieces no test runs'), ('surface', 'beyond the rows')):
                if found.get(what):
                    self.note(f'{scope}: {name}: ' + '; '.join(' '.join(map(str, one)) for one in found[what])[:500])
            if found.get('beside'):
                b = found['beside']
                self.find('beside its rows: ' + epoch['name'], scope[5:], 'The feature and its rows part ways. Run: ' + ', then '.join(
                    f"{s[0]}({', '.join(map(repr, s[1:]))})" for s in b['run']) + f". The rows give {b['want']}, it gives {b['got']}.")
            self.save()

    def check_built_again(self, node):
        """What was mended since is compared with its rows once more, before the last judgment."""
        for scope in list(self.state.get('built', {})):
            self.check_built(scope, node, again=True)
