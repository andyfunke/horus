"""The engines' place on the rail: English to rows before Testgen, code from rows before a builder, repairs from what
a compiler says. No model is asked anything here, and nothing here knows a language.

Horus hands out the job and runs the checks. An engine lists the answers and writes the one that fits; Archimedes says
whether one fits, several or none. Every step stands beside the compiled rail. A step that fails is noted, and its part
of the rail runs as if there were no engine. With Run(settings={'mechanical': False}), without the engines in the
package or with their names left out of settings['engines'], nothing in this file does anything.

The state it keeps, each only once an engine has worked:
  holes             what the rows and types of the specification settle, by reference; None when that could not be read
  rowed[scope]      the rows made from its sentences: their file, their store and the sentences that are no row
  filled[scope]     the files an engine wrote for it, the spots left open and the builder's picks; None when it could not
  compiled[scope]   the bytes its compiler was last satisfied with, or why it is not
"""
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HOMES = dict(testgen='testgen/mechanical.py', codegen='codegen/engine.py', oraclecompiler='oraclecompiler/engine.py',
             english='legis/scripts/english.py')
BUILDER = ('megistus.lower_plan', 'megistus.lower_code')


class Engines:
    """Mixed into Run."""

    def engine_on(self, name, home):
        chosen = self.settings['engines'] if name else None
        return bool(self.settings['mechanical'] and self.packets and (chosen is None or name in chosen)
                    and (self.root/HOMES[home]).is_file())

    def tool_script(self, node):
        """The program a step beside the rail runs, or None when the rail names it."""
        home = {'mechanical': 'testgen', 'engine': node.get('engine')}.get(node.get('tool'), node.get('tool'))
        return self.root/HOMES[home] if home else None

    def counted(self, scope):
        with self.lock:
            count = self.state.setdefault('programs', {})
            count[scope] = count.get(scope, 0) + 1
            return count[scope]

    def program(self, operator, scope, job, **more):
        """One step of the bound runner beside the rail, recorded like any other. -> its reply; never raises."""
        was = getattr(self.local, 'ticket', None), getattr(self.local, 'address', None)
        try:
            address = f'{job}/{scope}/{operator}/{self.counted(scope):02}'
            frame, result = self.step(dict(self.book['operators'][operator], operator=operator, scope=scope, job=job,
                                           requires=[], address=address, **more), {})
            self.record_step(frame, result, status='failed' if result.get('error') else 'settled')
            self.retire(frame, result, 'rule')
            if result.get('error'):
                self.note(f"{address}: {result['error']}"[:600])
            return result
        except Exception as error:
            self.note(f'{operator} for {scope}: {type(error).__name__}: {error}'[:600])
            return dict(value=None, error=f'{type(error).__name__}: {error}'[:600])
        finally:
            self.local.ticket, self.local.address = was

    # what the rows settle

    def spec_file(self):
        """The whole specification, joined from the pieces that genesis stored."""
        top = json.loads(self.nodes.get(self.genesis))
        return self.text(self.slicer['joined']([json.loads(self.nodes.get(ref)) for ref in top['out']]))

    def holes(self):
        """What rows and types settle, read once for the run; None when that failed."""
        with self.reading:
            if 'holes' not in self.state:
                found = None
                if (self.root/HOMES['english']).is_file():
                    told = self.program('legis.holes', 'ROOT', 'Testgen', tool='english', do='holes',
                                        folder=str((self.directory/'rows').resolve()), spec=self.spec_file())
                    try:
                        self.need(not told.get('error'), told.get('error'))
                        found = self.text(json.dumps(json.loads(Path(told['value']).read_text()), sort_keys=True))
                    except Exception as error:
                        self.note(f'what the rows settle could not be read: {error}'[:600])
                with self.lock:
                    self.state['holes'] = found
                    self.save()
        return json.loads(Path(self.state['holes']).read_text()) if self.state['holes'] else None

    def feature(self, scope):
        """(what is settled of this feature, its open spots), or (None, [])."""
        found = self.holes() if scope.startswith('card:') else None
        name = scope[5:]
        if not found or name not in found['features']:
            return None, []
        why = [w for s in found['stops'] if s['feature'] == name for w in s['why']]
        self.need(not why, f'{name}: its rows cannot be read: ' + '; '.join(why))
        return found['features'][name], [s for s in found['spots'] if s['spot'].split('/')[0] == name]

    # English to rows

    def rowed(self, scope):
        return self.state.get('rowed', {}).get(scope)

    def rows_store(self, scope):
        """Where this scope's rows are read: its own store when they came from its sentences."""
        own = self.rowed(scope)
        return Path(own['store']) if own and own['store'] else (self.directory/'ast').resolve()

    def rows_first(self, scope):
        """Sentences and then rows, before Testgen of a feature with a spot that needs a rule. english.py says which
        steps can run now; its folder holds what is done, so a cut run goes on from there."""
        if not scope.startswith('card:') or self.rowed(scope) or not self.engine_on('english', 'english') \
                or scope in self.state.get('route', {}) or self.state['case_lists'].get(scope):
            return
        settled, spots = self.feature(scope)
        if not any(s['asks'] == 'rule' for s in spots):
            return
        name, folder, spec = scope[5:], (self.directory/'rows'/scope[5:]).resolve(), self.spec_file()
        tool, lane = self.legis_script('english.py'), getattr(self.local, 'lane', None)

        def one(step):
            self.local.lane = lane                          # each step of one round has a thread of its own
            operator = next(o for o in self.book['Engines']['rows']['steps'].split() if o.endswith('.' + step))
            if self.book['operators'][operator]['recipient'] == 'bound runner':
                told = self.program(operator, scope, 'Testgen', tool='english', do=step, folder=str(folder), spec=spec, feature=name)
                self.need(not told.get('error'), f"{operator}: {told.get('error')}")
                return told['value']
            why = None
            while True:
                node = dict(self.book['operators'][operator], operator=operator, scope=scope, job='Testgen', requires=[],
                            address=f'Testgen/{scope}/{operator}/{self.counted(scope):02}',
                            tell=tool['tell'](step, name, str(folder)) + (
                                f'\n\nYour last answer could not be used: {why}' if why else ''))
                frame, result = self.step(node, {})
                self.record_step(frame, result)
                self.retire(frame, result, 'rule')
                try:
                    return tool['take'](step, name, str(folder), result['value'])
                except ValueError as error:
                    self.need(why is None, f'{operator}: {error}')
                    why = str(error)
        try:
            folder.mkdir(parents=True, exist_ok=True)
            last = folder/'rows.json'                       # of a run that was cut after its last step
            while steps := tool['next'](name, str(folder), spec):
                with ThreadPoolExecutor(max_workers=len(steps)) as pool:
                    last = [*pool.map(one, steps)][-1]
            made = json.loads(Path(last).read_text())
            made = {k: made.get(k) for k in ('rows', 'store', 'left')}
        except Exception as error:
            self.note(f'{scope}: no rows from its sentences: {type(error).__name__}: {error}. The English Testgen writes its suite'[:600])
            made = dict(rows=None, store=None, left=[])
        with self.lock:
            self.state.setdefault('rowed', {})[scope] = made
            self.__dict__.get('rows_known', {}).pop(scope, None)
            self.note(f"{scope}: rows from its sentences: {'yes' if made['store'] else 'for its code only' if made['rows'] else 'none'}, "
                      f"{len(made['left'] or [])} sentences are left to English")
            self.save()

    def rows_left(self, scope):
        """The sentences that are no row, in the shape of the open rows English is owed."""
        return [dict(row=None, sentence=s['sentence'], why=[s['why']], tried=None, survivors=[])
                for s in (self.rowed(scope) or {}).get('left') or ()]

    # code from rows

    def emit(self, node, picks=None):
        """The engine writes this feature's files. True when no spot is left, so that no builder is needed."""
        scope = node['scope']
        if node['job'] != 'Build' or not scope.startswith('card:'):
            return False
        if picks is None and scope in self.state.get('filled', {}):
            held = self.state['filled'][scope]
            return bool(held) and not held['open']
        settled, _ = self.feature(scope) if any(self.engine_on(k, 'codegen') for k in ([None] if self.settings['engines'] is None else self.settings['engines'])) else (None, [])
        kinds = [k for k in (settled.get('emits') or [settled['language']]) if self.engine_on(k, 'codegen')] if settled else []
        files, left, chosen = {}, [], self.settings['engines']
        off = [] if chosen is None else sorted(p.stem for p in (self.root/HOMES['codegen']).parent.glob('emit/[a-z]*.py') if p.stem not in chosen)
        for kind in kinds:
            told = self.program('codegen.emit', scope, 'Build', tool='engine', engine='codegen', emit=kind,
                                rows=(self.rowed(scope) or {}).get('rows'), picks=picks or {}, **(dict(without=off) if off else {}))
            if told.get('error') or told['value']['state'] != 'written':
                if not told.get('error'):
                    self.note(f"{scope}: codegen wrote nothing: {told['value']['state']}")
                self.give_up(scope, keep=picks is not None)
                return False
            theirs = {spot['file'] for spot in told['value'].get('open', ()) if spot.get('file')}
            files.update({p: self.file_sha(p) for p in told['files'] if p not in theirs})
            left += told['value'].get('open', [])
        if not files:
            return False
        with self.lock:
            for path, sha in files.items():
                self.state['owned'][path].update(sha=sha, engine='codegen')
                self.hold_bytes(path)
            self.state.setdefault('filled', {})[scope] = dict(files=files, open=left, picks=picks or {})
            self.produced_by(dict(actor='codegen'))
            self.note(f'{scope}: {len(files)} files from its rows, {len(left)} spots left'
                      + ('' if left else ': no builder is needed'))
            self.save()
        return not left

    def give_up(self, scope, keep=False):
        """What an engine laid down goes, and the builder writes everything, as without it. Kept when the builder is done
        already: the files are then nobody's own, and Healing may mend them."""
        with self.lock:
            self.state.setdefault('filled', {})[scope] = None       # asked once: it is not asked again
            for path in [p for p, o in self.state['owned'].items() if o.get('scope') == scope and 'codegen' in (o.get('engine'), str(o.get('operator')).split('.')[0])]:
                if keep:
                    self.state['owned'][path].pop('engine', None)
                    continue
                Path(path).unlink(missing_ok=True)
                del self.state['owned'][path]
            self.save()

    def open_to_healing(self, scope, rows):
        """A red test in a feature whose files an engine wrote: from now on they are ordinary files of that feature. The
        engine does not lay them again, and a healer may change them."""
        red = [r['test'] for r in rows if r['status'] != 'seen']
        writes = self.touched(scope)[1]
        for card in ['card:' + c for c in self.packets] if red else ():
            if self.state.get('filled', {}).get(card) and self.touched(card)[1] <= writes:
                self.give_up(card, keep=True)
                self.note(f"{card}: a red test, so healing may change the engine's files: {', '.join(red)}"[:500])

    def nobody_needed(self, node):
        """A builder's step for a feature the engine has written whole."""
        if node['operator'] not in BUILDER or not self.emit(node):
            return False
        if node['operator'] == BUILDER[-1]:
            self.queue.finish(f"featuregen/{node['scope']}")
        return True

    def engine_wrote(self, node):
        """What stands for the builder's reply when the engine left nothing to build."""
        held = self.state.get('filled', {}).get(node['scope'])
        return dict(files=sorted(held['files'])) if held and node['operator'] == BUILDER[-1] else {}

    def engine_frame(self, node):
        """What an agent is told of the engine's files: which it may not change, and the spots it writes."""
        held = self.state.get('filled', {}).get(node['scope'])
        if not held or node.get('tool') or node.get('job') not in ('Build', 'Healing', 'Wiring'):
            return {}
        return dict(filled=sorted(held['files']), **(dict(spots=held['open']) if node['operator'] in BUILDER else {}))

    def picked(self, node, result):
        """After the builder: the engine's files as the engine left them, then once more with the picks."""
        scope = node['scope']
        if node['operator'] != BUILDER[-1] or not self.state.get('filled', {}).get(scope):
            return
        self.engine_bytes()
        if result.get('picks'):
            self.emit(node, dict(result['picks']))

    def engine_bytes(self):
        """A file an engine wrote is the engine's: a change by anyone else goes back."""
        with self.lock:
            for path, owner in self.state['owned'].items():
                if owner.get('engine') and self.file_sha(path) != owner['sha']:
                    Path(path).write_bytes((self.store/owner['sha']).read_bytes())
                    self.note('a file an engine wrote was changed, put back: ' + path)

    # what the compiler says

    def code_of(self, scope):
        """path -> hash of the files that are this feature's, tests aside."""
        with self.lock:
            tests = {p for b in self.state['born'].values() for p in b['files']} if 'born' in self.state else set()
            mine = [p for p, o in self.state['owned'].items() if p not in tests and not o.get('testgen') and o.get('scope')
                    and o['scope'] != 'CUT' and self.touched(o['scope'])[1] == self.touched(scope)[1]]
        return {p: self.file_sha(p) for p in sorted(mine)}

    def compile_feature(self, scope):
        """Compile, lay in the repair that fits, and again, until the compiler is satisfied. Where several fit or none, one
        fresh agent for that spot. A spot nobody mends, or one in an engine's own file, is passed over, and the other causes
        go on. What is left goes to Healing with the next red test."""
        if not self.engine_on('repair', 'oraclecompiler') or not self.code_of(scope) or \
                self.state.get('compiled', {}).get(scope, {}).get('files') == self.code_of(scope):
            return
        filled = sorted((self.state.get('filled', {}).get(scope) or {}).get('files', ()))
        seen, asked, out, left = set(), set(), [], {}

        def check(**more):
            told = self.program('oracle.check', scope, 'Build', tool='engine', engine='oraclecompiler', emit='repair',
                                filled=filled, ruled_out=out, **more)
            self.now_owned(told.get('files') or [])
            return told
        while True:
            told = check()
            said = told.get('value') or {}
            if told.get('error') or said['state'] == 'failed':
                left['the engine'] = told.get('error') or said.get('why')
                break
            if said['state'] == 'written':
                if said['answer'] == 'clean':
                    left = {}
                    break
                now = json.dumps(self.code_of(scope), sort_keys=True)
                if now in seen:                              # one repair undoes the other
                    left[str(said['answer'])] = 'the same files came back'
                    break
                seen.add(now)
                continue
            if not said.get('open'):                         # only spots left that were passed over
                left = left or {'its compiler': 'is not satisfied, and no cause is named'}
                break
            spot = said['open'][0]
            cause = str(spot['spot'])
            if cause in left:
                break
            if spot.get('asks') == 'engine' or cause in asked:
                left[cause] = 'in a file an engine wrote' if spot.get('asks') == 'engine' else 'a repair did not mend it'
                out.append(dict(change=cause, why=left[cause]))
                continue
            asked.add(cause)
            reply, why = self.ask_repair(scope, said, spot)
            if reply.get('pick'):
                why = check(pick=reply['pick']).get('error')
                if why:
                    out.append(dict(change=reply['pick'], why=why))
            elif why:
                self.note(f'{scope}: no repair for {cause}: {why}'[:500])
        left = '; '.join(f'{k}: {v}' for k, v in left.items()) or None
        with self.lock:
            self.state.setdefault('compiled', {})[scope] = dict(files=self.code_of(scope), left=left)
            self.note(f'{scope}: ' + ('its compiler is satisfied' if left is None else f'left to Healing: {left}')[:500])
            self.save()

    def now_owned(self, files):
        with self.lock:
            for path in files:
                self.state['owned'][path]['sha'] = self.file_sha(path)
                self.hold_bytes(path)
            self.save()

    def ask_repair(self, scope, said, spot):
        """One fresh agent, never one that touched this feature. -> (its reply, why nothing of it was laid in)."""
        operator = 'oracle.choose' if said['state'] == 'choose' else 'oracle.node'
        frame, result = None, {}
        try:
            node, number = self.outside(operator, scope, 'Healing')
            node.update(task=f'healing/{scope}#{operator}{number}', tell=self.book['directions'][operator] + '\n\n' + str(spot.get('text') or ''),
                        rivals=[r['name'] for r in said.get('rivals', ())])
            nodes, writes = self.touched(scope)
            self.queue.add(node['task'], nodes, (), writes)
            frame, result = self.step(node, {})
            files = result.get('files') or {}
            if result.get('pick'):
                self.need(result['pick'] in node['rivals'], 'not one of the repairs that fit: ' + str(result['pick']))
                return result, None
            self.need(files, 'no pick and no file came back')
            with self.landing:
                self.may_write(files, scope, False)
                for path, mine in files.items():
                    Path(path).write_bytes(Path(mine).read_bytes())
                with self.lock:
                    self.own(files, frame)
                    self.produced_by(result)
            return result, None
        except Exception as error:
            return {k: result[k] for k in ('notes',) if result.get(k)}, f'{type(error).__name__}: {error}'
        finally:
            self.stand()
            if frame:
                self.record_step(frame, dict(result, files=[]))
                self.retire(frame, result, 'repair')

    def compile_changed(self):
        """Before the central report: every feature whose files changed since its compiler was last satisfied."""
        scopes = ['card:' + c for c in self.manifest['cards']]
        lane = getattr(self.local, 'lane', None)

        def one(scope):
            self.local.lane = lane
            self.compile_feature(scope)
        with ThreadPoolExecutor(max_workers=len(scopes)) as pool:
            list(pool.map(one, scopes))
