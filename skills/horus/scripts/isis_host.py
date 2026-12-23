"""Horus host methods for the patch operator: the AST kinds it writes, the mailbox it uses, scratch
copies of a repository, station commits, and the push of a draft. Mixed into `Run` by legis_host.py.

Nothing here runs a model. Every record is an AST node written through `node_put`; `state['mail']` holds
pointers only. A git error is raised as `Refused` so the caller's counted retry sees it.
"""
import copy
import hashlib
import os
import re
import shutil
import stat
import subprocess
import tempfile
import time
from pathlib import Path

NODE_KINDS = ('isis/knot', 'isis/counters', 'isis/pin', 'isis/rubric', 'isis/cases', 'isis/tests',
              'isis/plan', 'isis/choice', 'isis/verdict', 'isis/close', 'isis/mail', 'isis.refuted',
              'isis/label', 'report/base', 'report/run')
NODE_PREFIXES = ('claim/', 'isis/cut/', 'isis/matrix/', 'isis/step/')
MAIL_KEYS = ('also', 'action', 'missing', 'quoted', 'refused', 'reopen')


class Refused(Exception):
    """A host action failed validation or git refused it; the caller's retry counts it."""


def git(path, *args, check=True, input=None):
    run = subprocess.run(['git', '-C', str(path), *args], capture_output=True, input=input)
    if check and run.returncode:
        raise Refused(f"git {' '.join(args[:2])}: {run.stderr.decode(errors='replace').strip()[-300:]}")
    return run.stdout.decode(errors='replace')


class IsisHost:
    """Methods of the Isis wiring (W2, W5, W6, W18, W20, W21)."""

    # -- the AST: one node per record, a superseding node is the same address with attempt + 1 --------

    @staticmethod
    def module(path):
        scope = {'__file__': str(path), '__name__': 'isis_bound'}
        exec(compile(Path(path).read_bytes(), str(path), 'exec'), scope)
        return scope

    def isis_kind(self, kind):
        if kind not in NODE_KINDS and not kind.startswith(NODE_PREFIXES):
            raise Refused(f'unknown node kind {kind}')

    def isis_node(self, kind, name, value, parents=()):
        """Write `value` as the next attempt of (kind, name). Returns {'ref', 'step', 'attempt'}."""
        self.isis_kind(kind)
        with self.lock:
            address = f'{kind}@{name}'
            last = self.state.setdefault('isis_nodes', {}).get(address)
            attempt = (last['attempt'] if last else 0) + 1
            step = f'{address}#{attempt}'
            kept = self.put(address, value)
            before = [dict(step=last['step'], node=last['ref'])] if last else []
            node = dict(op=kind, step=step, to=None, scope=name, status='settled',
                        **{'from': before + [dict(step=p['step'], node=p['ref']) if isinstance(p, dict) else p
                                             for p in parents]},
                        **{'in': [self.value_key(address, self.read(last['value']))] if last else []},
                        out=[self.value_key(address, value)], paths={})
            ref = self.node_put(node)
            self.state['ast'][step] = ref
            self.state['isis_nodes'][address] = dict(attempt=attempt, step=step, ref=ref, value=kept)
            self.save()
            return dict(ref=ref, step=step, attempt=attempt)

    def isis_latest(self, kind, name):
        """(value, attempt) of the newest attempt, or (None, 0)."""
        last = self.state.get('isis_nodes', {}).get(f'{kind}@{name}')
        return (self.read(last['value']), last['attempt']) if last else (None, 0)

    def isis_history(self, kind, name):
        """Every attempt's step in order: old attempts are kept."""
        return [s for s in self.state['ast'] if s.startswith(f'{kind}@{name}#')]

    # -- the mailbox (W20): pointers only; reading belongs to the one receiver (Ariadne's mail_get) ----------------------------------------------------------

    def mail_put(self, ref, counts, choices, patch=None):
        """Write the isis/mail node, then queue one pointer carrying the six keys Ariadne's entries have."""
        name = patch or (ref.get('key') if isinstance(ref, dict) else str(ref))
        if not isinstance(counts, dict) or not isinstance(choices, list):
            raise Refused('mail_put needs counts and a list of choices')
        node = self.isis_node('isis/mail', name, dict(ref=ref, counts=counts, choices=choices))
        with self.lock:
            entry = dict({k: [] if k != 'quoted' else None for k in MAIL_KEYS}, action='owner decides',
                         to='owner', subject=name, ref=node['ref'], kind='isis', name=name)
            self.state.setdefault('mail', []).append(entry)
            self.save()
        return node['ref']

    def isis_mail_read(self, entry):
        """Called by the mailbox receiver (Ariadne's `mail_get`) for each Isis entry it hands out: writes the
        read time as attempt 2 of the isis/mail node. This class has no `mail_get` of its own."""
        if entry.get('kind') == 'isis':
            value, _ = self.isis_latest('isis/mail', entry['name'])
            self.isis_node('isis/mail', entry['name'], dict(value or {}, read_at=int(time.time())))

    # -- start and coach (W1, W16) ----------------------------------------------------------------

    def start_isis(self, repo, base, request, workers, open_pr=None, spec=None):
        """Refuse a missing repo, an unresolved base or an empty request before anything is written; then run
        the rail from the bound Legis `isis.py`. Returns its result; a Held record has been mailed already."""
        if not repo or not Path(repo).is_dir():
            raise Refused('start_isis: no repository')
        if not request or not str(request).strip():
            raise Refused('start_isis: empty request')
        if git(repo, 'rev-parse', '--verify', f'{base}^{{commit}}', check=False).strip() == '':
            raise Refused('start_isis: the base does not resolve')
        rail = self.module(self.scripts / 'isis.py')
        ctx = rail['Ctx'](repo, base, request, self, workers, spec=spec, open_pr=open_pr)
        return rail['run'](ctx)

    def coach(self, ctx, frame):
        """Ask Lovelace for the one next move at a failed try. She is invoked as ada.checkpoint in phase review
        through the host's `invoke`, so the usual permit, reserve and ledger rules apply. Returns her decision
        with the choice she names; code in `isis.py` validates and spends it."""
        seed = hashlib.sha256((frame['occurrence'] + str(frame['tries'])).encode()).hexdigest()
        call = dict(ticket='isis-' + seed[:16], run=f'isis/{ctx.patch}', address=f"isis/{frame['occurrence']}",
                    attempt=frame['tries'], revision=seed[16:32], operator='ada.checkpoint', recipient='lovelace',
                    scope=f'patch:{ctx.patch}', output='continuation_decision', isis=frame)
        reply = self.invoke('lovelace', 'ada.checkpoint', call, 'review')
        return dict(decision=reply.get('decision'), choice=reply.get('choice') or {})

    # -- Ariadne's ruling (W18) --------------------------------------------------------------------

    def latest_audit_ruling(self, ctx=None):
        """The newest ruling Horus keeps for any lane of this run, or None."""
        rulings = self.state.get('rulings') or {}
        if not rulings:
            return None
        lane = list(rulings)[-1]
        found = rulings[lane]
        return dict(hold=found.get('hold'), repair_allowed=found.get('repair_allowed'),
                    next_action=found.get('next_action'), recipient=found.get('recipient'))

    # -- scratch copies and station commits (W5, W6) -----------------------------------------------

    def scratch(self, parent, repo=None, readonly=False):
        """A copy of `repo` at `parent` in a temp directory. The repo is never written."""
        repo = repo or getattr(self, 'isis_repo', None)
        if not repo or not Path(repo).is_dir():
            raise Refused('scratch needs a repository')
        if not re.fullmatch(r'[0-9a-f]{40}', parent):
            parent = git(repo, 'rev-parse', parent).strip()
        path = Path(tempfile.mkdtemp(prefix='isis-scratch-'))
        git(path.parent, 'clone', '-q', '--no-checkout', str(repo), str(path))
        git(path, 'checkout', '-q', '--detach', parent)
        remote = git(repo, 'remote', 'get-url', 'origin', check=False).strip()
        if remote:                                    # pushes go where the repository's own origin goes
            git(path, 'remote', 'set-url', 'origin', remote)
        for line in ('user.name', 'user.email'):
            git(path, 'config', line, 'isis' if line.endswith('name') else 'isis@localhost')
        self.state.setdefault('isis_scratch', []).append(str(path))
        if readonly:
            for item in path.rglob('*'):
                if '.git' not in item.relative_to(path).parts and item.is_file():
                    item.chmod(item.stat().st_mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))
        return path

    def release(self, path):
        for item in Path(path).rglob('*'):
            if item.is_file():
                item.chmod(item.stat().st_mode | stat.S_IWUSR)
        shutil.rmtree(path, ignore_errors=True)

    @staticmethod
    def tree_hash(path):
        """sha256 over (relative path, file sha256) of every file outside .git, sorted."""
        digest = hashlib.sha256()
        root = Path(path)
        for item in sorted(p for p in root.rglob('*') if p.is_file() and '.git' not in p.relative_to(root).parts
                           and '__pycache__' not in p.relative_to(root).parts):
            digest.update(item.relative_to(root).as_posix().encode() + b'\0'
                          + hashlib.sha256(item.read_bytes()).hexdigest().encode() + b'\n')
        return digest.hexdigest()

    def has_changes(self, ctx):
        """True when the scratch tree differs from the chain tip (a station may carry text already in place)."""
        work = Path(ctx.scratch)
        git(work, 'add', '-A')
        return bool(git(work, 'status', '--porcelain').strip())

    def commit_station(self, ctx, scope):
        """Commit the scratch tree as the next station of `isis/<patchkey>`, parent chained to the last one.
        `scope` None commits a whole-branch judge fix. Returns the new commit. The label `isis/unjudged`
        is written until I14 replaces it."""
        work = Path(ctx.scratch)
        branch = ctx.pin['branch']
        parent = ctx.tip if getattr(ctx, 'tip', None) else ctx.pin['parent']
        if git(work, 'rev-parse', 'HEAD').strip() != parent:
            raise Refused('scratch is not at the chain tip')
        git(work, 'add', '-A')
        if not git(work, 'status', '--porcelain').strip():
            raise Refused('nothing to commit')
        station = scope['id'] if isinstance(scope, dict) else 'judge-fix'
        git(work, 'checkout', '-q', '-B', branch)
        git(work, 'commit', '-q', '-F', '-', input=(
            f'Station {station}\n\nIsis-Patch: {ctx.pin["patch"]}\nIsis-Parent: {parent}\n').encode())
        tip = git(work, 'rev-parse', 'HEAD').strip()
        ctx.tip, ctx.branch = tip, branch
        self.isis_node('isis/label', ctx.pin['patch'], dict(branch=branch, tip=tip, label='isis/unjudged',
                                                            station=station))
        return tip

    def push_branch(self, ctx, branch):
        """Push `branch` from the scratch tree to origin and return the remote tip. A git error is Refused."""
        git(ctx.scratch, 'push', '-q', 'origin', f'{branch}:refs/heads/{branch}')
        seen = git(ctx.scratch, 'ls-remote', '--heads', 'origin', branch).split()
        if not seen:
            raise Refused(f'push of {branch} did not arrive')
        return seen[0]

    def draft_pr(self, ctx, body):
        """Open a draft pull request through `ctx.open_pr(branch, body)`, a host callback. The body must
        carry the five counts."""
        for field in ('red', 'not_run', 'changed tests', 'canary missing', 'canary unexpected'):
            if field not in body.lower():
                raise Refused(f'the draft body lacks the count "{field}"')
        opener = getattr(ctx, 'open_pr', None)
        if not callable(opener):
            raise Refused('no pull request opener is bound')
        try:
            return opener(ctx.branch, body)
        except Exception as error:
            raise Refused(f'draft pull request failed: {error}') from None
